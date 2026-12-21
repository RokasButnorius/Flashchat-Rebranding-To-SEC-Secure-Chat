"""
client/network/ws_client.py

Talks to the relay server. This layer only ever moves already-encrypted
blobs / public keys across the wire -- it has no access to plaintext
or private keys (those live in crypto/vault.py and stay in the crypto layer).
"""

import asyncio
import json
import ssl
import websockets

CLIENT_PROTO = 3


class RelayClient:
    def __init__(self, url: str, user_id: str):
        self.url = url
        self.user_id = user_id
        self.ws: websockets.WebSocketClientProtocol | None = None
        self._handlers = {}
        self._closed = False
        self._is_anonymous = False
        self._ssl_context = None

    def on(self, msg_type: str):
        def deco(fn):
            self._handlers[msg_type] = fn
            return fn
        return deco

    def _ssl(self):
        if self._ssl_context is not None:
            return self._ssl_context
        try:
            import certifi
            self._ssl_context = ssl.create_default_context(cafile=certifi.where())
            print("[ws_client] SSL: certifi CA bundle loaded")
        except Exception as e:
            print(f"[ws_client] SSL: certifi failed ({e}), trying requests.certs")
            try:
                import requests.certs
                self._ssl_context = ssl.create_default_context(cafile=requests.certs.where())
                print("[ws_client] SSL: requests.certs CA bundle loaded")
            except Exception as e2:
                print(f"[ws_client] SSL: NONE -- wss will fail ({e2})")
        return self._ssl_context

    async def connect(self, is_anonymous: bool = False):
        self._closed = False
        self._is_anonymous = is_anonymous
        await self._open()
        asyncio.create_task(self._listen())

    async def _open(self):
        connect_kwargs = {"ping_interval": 20, "ping_timeout": 20}
        context = self._ssl()
        if self.url.startswith("wss://") and context is not None:
            connect_kwargs["ssl"] = context

        self.ws = await websockets.connect(self.url, **connect_kwargs)
        await self.ws.send(json.dumps({
            "type": "hello", "user_id": self.user_id,
            "is_anonymous": self._is_anonymous,
            "proto": CLIENT_PROTO,
        }))

    async def close(self):
        """Drop the socket. Without this the old listener keeps delivering
        messages to a session the user already signed out of."""
        self._closed = True
        ws, self.ws = self.ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def _listen(self):
        while not self._closed:
            ws = self.ws
            if ws is None:
                break
            try:
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        print(f"[ws_client] received malformed JSON, skipping: {raw[:200]}")
                        continue

                    handler = self._handlers.get(msg.get("type"))
                    if handler:
                        try:
                            await handler(msg)
                        except Exception:
                            import traceback
                            print(f"[ws_client] handler for '{msg.get('type')}' raised an error (message dropped, listener stays alive):")
                            traceback.print_exc()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if not self._closed:
                    print(f"[ws_client] connection lost ({e}); reconnecting")

            if self._closed:
                break
            await self._reconnect()

    async def _reconnect(self):
        """A sleeping phone drops the socket constantly. Without this the
        background service would look alive while receiving nothing."""
        delay = 1.0
        while not self._closed:
            await asyncio.sleep(delay)
            try:
                await self._open()
                print("[ws_client] reconnected")
                if self.on_reconnect:
                    await self.on_reconnect()
                return
            except Exception as e:
                print(f"[ws_client] reconnect failed: {e}")
                delay = min(delay * 2, 30.0)

    on_reconnect = None

    async def register_device(self, public_registration: dict):
        await self.ws.send(json.dumps({
            "type": "register",
            "user_id": self.user_id,
            "proto": CLIENT_PROTO,
            **public_registration,
        }))

    async def fetch_prekey_bundle(self, target_user_id: str):
        await self.ws.send(json.dumps({"type": "fetch_bundle", "target_user_id": target_user_id}))

    async def set_recovery(self, kind: str, salt: str, sealed: str) -> None:
        await self.ws.send(json.dumps({
            "type": "set_recovery",
            "kind": kind,
            "salt": salt,
            "sealed": sealed,
        }))

    async def get_recovery(self, user_id: str, kind: str) -> None:
        await self.ws.send(json.dumps({
            "type": "get_recovery",
            "kind": kind,
            "user_id": user_id,
        }))

    async def send_envelope(self, envelope: dict):
        await self.ws.send(json.dumps({"type": "send_message", "envelope": envelope}))

    async def ack(self, envelope_id: str):
        await self.ws.send(json.dumps({"type": "ack", "envelope_id": envelope_id}))

    async def send_signal(self, kind: str, to_user: str, payload: str):
        msg_type = "rtc_ice_candidate" if kind == "ice" else f"rtc_{kind}"
        await self.ws.send(json.dumps({
            "type": msg_type, "to_user": to_user, "from_user": self.user_id, "payload": payload,
        }))

    async def send_session_reset(self, to_user: str):
        """Tells the recipient's client to drop its cached ratchet session
        for us, the same way we're dropping ours. Sent when we fail to
        decrypt one of their messages -- almost always means one side's
        session cache went stale (e.g. account recreated, or a bug),
        and only dropping our own side leaves the other side still
        stuck sending with the old, now-mismatched keys forever. Live-relay
        only, like the rtc_* signals -- if they're offline it's simply lost,
        which is fine: the next message that fails on their end will
        trigger the same reset from their side instead."""
        await self.ws.send(json.dumps({
            "type": "session_reset", "to_user": to_user, "from_user": self.user_id,
        }))

    # ---------- social graph ----------

    async def search_users(self, query: str):
        await self.ws.send(json.dumps({"type": "search_users", "query": query}))

    async def add_contact(self, contact_id: str):
        await self.ws.send(json.dumps({"type": "add_contact", "contact_id": contact_id}))

    async def remove_contact(self, contact_id: str):
        await self.ws.send(json.dumps({"type": "remove_contact", "contact_id": contact_id}))

    async def accept_friend_request(self, user_id: str):
        await self.ws.send(json.dumps({"type": "accept_friend_request", "user_id": user_id}))

    async def decline_friend_request(self, user_id: str):
        await self.ws.send(json.dumps({"type": "decline_friend_request", "user_id": user_id}))

    async def list_contacts(self):
        await self.ws.send(json.dumps({"type": "list_contacts"}))

    async def update_profile(self, bio: str = None, avatar_id: str = None):
        payload = {"type": "update_profile"}
        if bio is not None:
            payload["bio"] = bio
        if avatar_id is not None:
            payload["avatar_id"] = avatar_id
        await self.ws.send(json.dumps(payload))

    async def create_group(self, name: str):
        await self.ws.send(json.dumps({"type": "create_group", "name": name}))

    async def join_group(self, invite_token: str):
        await self.ws.send(json.dumps({"type": "join_group", "invite_token": invite_token}))

    async def list_groups(self):
        await self.ws.send(json.dumps({"type": "list_groups"}))

    async def add_group_member(self, group_id: str, user_id: str):
        await self.ws.send(json.dumps({
            "type": "add_group_member", "group_id": group_id, "user_id": user_id,
        }))

    async def leave_group(self, group_id: str):
        await self.ws.send(json.dumps({"type": "leave_group", "group_id": group_id}))

    async def upload_group_avatar(self, group_id: str, blob_b64: str):
        await self.ws.send(json.dumps({
            "type": "upload_group_avatar", "group_id": group_id, "blob": blob_b64,
        }))

    async def fetch_group_avatar(self, group_id: str):
        await self.ws.send(json.dumps({"type": "fetch_group_avatar", "group_id": group_id}))

    async def remove_group_avatar(self, group_id: str):
        await self.ws.send(json.dumps({"type": "remove_group_avatar", "group_id": group_id}))

    async def upload_avatar(self, blob_b64: str):
        await self.ws.send(json.dumps({"type": "upload_avatar", "blob": blob_b64}))

    async def fetch_avatar(self, user_id: str):
        await self.ws.send(json.dumps({"type": "fetch_avatar", "user_id": user_id}))

    async def remove_avatar(self):
        await self.ws.send(json.dumps({"type": "remove_avatar"}))
