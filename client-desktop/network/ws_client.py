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

    def on(self, msg_type: str):
        def deco(fn):
            self._handlers[msg_type] = fn
            return fn
        return deco

    async def connect(self, is_anonymous: bool = False):
        ssl_context = None
        try:
            import certifi
            ssl_context = ssl.create_default_context(cafile=certifi.where())
            print("[ws_client] SSL: certifi CA bundle loaded")
        except Exception as e:
            print(f"[ws_client] SSL: certifi failed ({e}), trying requests.certs")
            try:
                import requests.certs
                ssl_context = ssl.create_default_context(cafile=requests.certs.where())
                print("[ws_client] SSL: requests.certs CA bundle loaded")
            except Exception as e2:
                print(f"[ws_client] SSL: NONE -- wss will fail ({e2})")

        connect_kwargs = {"ping_interval": 20, "ping_timeout": 20}
        if self.url.startswith("wss://") and ssl_context is not None:
            connect_kwargs["ssl"] = ssl_context

        self.ws = await websockets.connect(self.url, **connect_kwargs)
        await self.ws.send(json.dumps({
            "type": "hello", "user_id": self.user_id,
            "is_anonymous": is_anonymous, "proto": CLIENT_PROTO,
        }))
        asyncio.create_task(self._listen())

    async def _send(self, payload: str):
        await self._ensure()
        await self.ws.send(payload)

    async def _ensure(self):
        """Reconnect before sending if the socket dropped (relay restart,
        sleep, network change). Without this every send raised
        "'NoneType' object has no attribute 'send'"."""
        ws = self.ws
        if ws is not None and not getattr(ws, "closed", False):
            return
        print("[ws_client] reconnecting...")
        last = None
        for attempt in range(10):
            try:
                await self.connect()
                print("[ws_client] reconnected")
                return
            except Exception as exc:
                last = exc
                delay = min(20, 2 ** min(attempt, 4))
                print(f"[ws_client] reconnect failed ({exc}); retry in {delay}s")
                await asyncio.sleep(delay)
        raise ConnectionError(f"relay unreachable: {last}")

    async def _listen(self):
        try:
            async for raw in self.ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    print(f"[ws_client] received malformed JSON, skipping: {raw[:200]}")
                    continue

                handler = self._handlers.get(msg.get("type"))
                if handler:
                    try:
                        await handler(msg)
                    except Exception as e:
                        import traceback
                        print(f"[ws_client] handler for '{msg.get('type')}' raised an error (message dropped, listener stays alive):")
                        traceback.print_exc()
        except websockets.exceptions.ConnectionClosed as e:
            print(f"[ws_client] relay closed the connection (code {e.code}). "
                  f"Reconnect or check that the server is up to date.")
            self.ws = None

    async def register_device(self, public_registration: dict):
        await self._send(json.dumps({
            "type": "register",
            "user_id": self.user_id,
            "proto": CLIENT_PROTO,
            **public_registration,
        }))

    async def fetch_prekey_bundle(self, target_user_id: str):
        await self._send(json.dumps({"type": "fetch_bundle", "target_user_id": target_user_id}))

    async def set_recovery(self, kind: str, salt: str, sealed: str) -> None:
        await self._send(json.dumps({
            "type": "set_recovery", "kind": kind, "salt": salt, "sealed": sealed,
        }))

    async def get_recovery(self, user_id: str, kind: str) -> None:
        await self._send(json.dumps({
            "type": "get_recovery", "kind": kind, "user_id": user_id,
        }))

    async def send_envelope(self, envelope: dict):
        await self._send(json.dumps({"type": "send_message", "envelope": envelope}))

    async def ack(self, envelope_id: str):
        await self._send(json.dumps({"type": "ack", "envelope_id": envelope_id}))

    async def send_signal(self, kind: str, to_user: str, payload: str):
        msg_type = "rtc_ice_candidate" if kind == "ice" else f"rtc_{kind}"
        await self._send(json.dumps({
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
        await self._send(json.dumps({
            "type": "session_reset", "to_user": to_user, "from_user": self.user_id,
        }))

    # ---------- social graph ----------

    async def search_users(self, query: str):
        await self._send(json.dumps({"type": "search_users", "query": query}))

    async def add_contact(self, contact_id: str):
        await self._send(json.dumps({"type": "add_contact", "contact_id": contact_id}))

    async def remove_contact(self, contact_id: str):
        await self._send(json.dumps({"type": "remove_contact", "contact_id": contact_id}))

    async def accept_friend_request(self, user_id: str):
        await self._send(json.dumps({"type": "accept_friend_request", "user_id": user_id}))

    async def decline_friend_request(self, user_id: str):
        await self._send(json.dumps({"type": "decline_friend_request", "user_id": user_id}))

    async def block_user(self, user_id: str):
        await self._send(json.dumps({"type": "block_user", "user_id": user_id}))

    async def unblock_user(self, user_id: str):
        await self._send(json.dumps({"type": "unblock_user", "user_id": user_id}))

    async def list_blocked(self):
        await self._send(json.dumps({"type": "list_blocked"}))

    async def set_status(self, status: str):
        await self._send(json.dumps({"type": "set_status", "status": status}))

    async def list_contacts(self):
        await self._send(json.dumps({"type": "list_contacts"}))

    async def update_profile(self, bio: str = None, avatar_id: str = None):
        payload = {"type": "update_profile"}
        if bio is not None:
            payload["bio"] = bio
        if avatar_id is not None:
            payload["avatar_id"] = avatar_id
        await self._send(json.dumps(payload))

    async def upload_avatar(self, blob_b64: str):
        await self._send(json.dumps({"type": "upload_avatar", "blob": blob_b64}))

    async def fetch_avatar(self, user_id: str):
        await self._send(json.dumps({"type": "fetch_avatar", "user_id": user_id}))

    async def remove_avatar(self):
        await self._send(json.dumps({"type": "remove_avatar"}))

    async def create_group(self, name: str):
        await self._send(json.dumps({"type": "create_group", "name": name}))

    async def join_group(self, invite_token: str):
        await self._send(json.dumps({"type": "join_group", "invite_token": invite_token}))

    async def list_groups(self):
        await self._send(json.dumps({"type": "list_groups"}))
