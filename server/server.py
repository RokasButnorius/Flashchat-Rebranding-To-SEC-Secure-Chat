"""
server/server.py

Dumb relay + social graph + SEC developer tools.
"""

import asyncio
import base64
import hashlib
import json
import logging
import time
from pathlib import Path

import websockets

from db import models

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("relay")

CONNECTED: dict[str, set] = {}

# online / away / dnd / invisible. "invisible" keeps the connection open so
# messages still arrive, but contacts are shown "offline".
STATUSES = {"online", "away", "dnd", "invisible"}
USER_STATUS: dict[str, str] = {}

# Encrypted profile pictures live next to this file. The server only ever
# handles ciphertext: the key never leaves the two clients' devices.
PROFILE_PICS_DIR = Path(__file__).parent / "Profile Pictures"
GROUP_PICS_DIR = Path(__file__).parent / "Group Pictures"
MAX_AVATAR_BYTES = 1024 * 1024  # 1 MiB encrypted blob

# Version gate. Clients put this in hello and register; older builds do not
# send it and are turned away instead of half-working without the current
# key and recovery flow.
CLIENT_PROTO = 3
UPDATE_REQUIRED = (
    "This version of SEC is out of date. Download the latest version "
    "from https://flashchat.store"
)
NOT_FRIENDS_MESSAGE = (
    "Oh! Looks Like This User Hasnt Accepted Your Friend Request! "
    "Wait Until The Persons Profile Isnt Grayed Out"
)


async def _reject_old(ws):
    await ws.send(json.dumps({
        "type": "error",
        "reason": "update_required",
        "message": UPDATE_REQUIRED,
    }))
    await ws.close(code=4001, reason="update_required")


def _safe_user(user_id: str) -> str:
    cleaned = "".join(c for c in user_id if c.isalnum() or c in ("-", "_"))
    return cleaned[:64] or "user"


def _avatar_path(user_id: str, version: int) -> Path | None:
    """Files are named <user>_<blobhash>_v<version>.pic, so replacing a
    picture never overwrites one somebody is downloading right now."""
    if version <= 0:
        return None
    matches = sorted(PROFILE_PICS_DIR.glob(f"{_safe_user(user_id)}_*_v{version}.pic"))
    return matches[0] if matches else None


RESET_PROMPT_PATH = Path(__file__).parent / "reset_prompt.json"

# Sealed recovery blobs are ciphertext, but a four-word key is short:
# cap how often one account can hand its blob out, so guessing has to
# happen against a blob the attacker already pulled, not in a loop.
RECOVERY_FETCH: dict[str, list[float]] = {}


def _reset_prompt() -> str:
    """Message shown to every client while a fresh start is being offered.

    Put {"active": true, "message": "..."} next to server.py to turn it on;
    set it to false (or delete the file) to stop offering it."""
    try:
        data = json.loads(RESET_PROMPT_PATH.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if not data.get("active"):
        return ""
    return data.get("message") or (
        "SEC is starting fresh. Delete this device's account data and its "
        "Google Drive backup?"
    )


async def broadcast_presence(user_id: str, online: bool):
    watchers = models.get_watchers(user_id)
    status = effective_status(user_id) if online else "offline"
    visible = bool(online and status != "offline")
    legacy = json.dumps({
        "type": "presence_online" if visible else "presence_offline",
        "user_id": user_id,
    })
    detailed = json.dumps({
        "type": "presence_status", "user_id": user_id, "status": status,
    })
    for watcher_id in watchers:
        for ws in list(CONNECTED.get(watcher_id, ())):
            try:
                await ws.send(legacy)
                await ws.send(detailed)
            except Exception:
                CONNECTED.get(watcher_id, set()).discard(ws)


def effective_status(user_id: str) -> str:
    """What contacts are allowed to see. Invisible users look offline."""
    if not CONNECTED.get(user_id):
        return "offline"
    status = USER_STATUS.get(user_id, "online")
    return "offline" if status == "invisible" else status


async def push_pending(user_id: str, ws):
    for envelope in models.fetch_pending(user_id):
        await ws.send(json.dumps({"type": "incoming_message", "envelope": envelope}))


def _prune_old_pictures(user_id: str, keep: int = 3):
    """Keep a couple of previous versions around for in-flight downloads."""
    files = sorted(
        PROFILE_PICS_DIR.glob(f"{_safe_user(user_id)}_*_v*.pic"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in files[keep:]:
        try:
            old.unlink()
        except Exception:
            pass


async def _notify_avatar_changed(user_id: str, version: int, exclude=None):
    """Tell accepted friends AND the account's other devices to refetch the
    picture if their cached version is older."""
    payload = json.dumps({
        "type": "avatar_changed", "user_id": user_id, "version": version,
    })
    targets = set(models.get_watchers(user_id)) | {user_id}
    for watcher_id in targets:
        for peer_ws in list(CONNECTED.get(watcher_id, ())):
            if peer_ws is exclude:
                continue
            try:
                await peer_ws.send(payload)
            except Exception:
                pass


def _safe_group(group_id: str) -> str:
    cleaned = "".join(c for c in group_id if c.isalnum() or c in ("-", "_"))
    return cleaned[:64] or "group"


def _group_pic_path(group_id: str, version: int) -> Path | None:
    if version <= 0:
        return None
    matches = sorted(GROUP_PICS_DIR.glob(f"{_safe_group(group_id)}_*_v{version}.pic"))
    return matches[0] if matches else None


def _prune_group_pictures(group_id: str, keep: int = 3):
    files = sorted(
        GROUP_PICS_DIR.glob(f"{_safe_group(group_id)}_*_v*.pic"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in files[keep:]:
        try:
            old.unlink()
        except Exception:
            pass


async def _send_to_users(user_ids, payload: dict, skip=()):
    raw = json.dumps(payload)
    for user in user_ids:
        if user in skip:
            continue
        for peer_ws in list(CONNECTED.get(user, ())):
            try:
                await peer_ws.send(raw)
            except Exception:
                CONNECTED.get(user, set()).discard(peer_ws)


async def _notify_group_avatar(group_id: str, version: int):
    await _send_to_users(
        models.list_group_members(group_id),
        {"type": "group_avatar_changed", "group_id": group_id, "version": version},
    )


async def handler(ws):
    user_id = None
    welcomed = False
    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await ws.send(json.dumps({"type": "error", "reason": "bad_json"}))
                continue

            msg_type = msg.get("type")

            if not welcomed and msg_type not in (
                "hello", "dev_hello", "verify_dev_password", "get_recovery",
            ):
                log.info("turned away old client before %s", msg_type)
                await _reject_old(ws)
                return

            if msg_type == "hello":
                if msg.get("proto") != CLIENT_PROTO:
                    log.info("turned away old client %s", msg.get("user_id"))
                    await _reject_old(ws)
                    return
                welcomed = True
                user_id = msg["user_id"]
                is_anon = msg.get("is_anonymous", False)
                models.get_or_create_user(user_id, is_anonymous=is_anon)
                models.touch_last_seen(user_id)
                CONNECTED.setdefault(user_id, set()).add(ws)
                USER_STATUS.setdefault(user_id, "online")
                await push_pending(user_id, ws)
                await broadcast_presence(user_id, online=True)
                prompt = _reset_prompt()
                if prompt:
                    await ws.send(json.dumps({
                        "type": "reset_prompt",
                        "message": prompt,
                    }))
                continue

            if msg_type == "set_status":
                status = (msg.get("status") or "").strip().lower()
                if status not in STATUSES:
                    await ws.send(json.dumps({"type": "error", "reason": "bad_status"}))
                    continue
                USER_STATUS[user_id] = status
                await broadcast_presence(user_id, online=True)
                await ws.send(json.dumps({"type": "status_set", "status": status}))
                continue

            if msg_type == "verify_dev_password":
                ok = models.check_dev_password(msg.get("password", ""))
                await ws.send(json.dumps({"type": "dev_password_result", "ok": ok}))
                continue

            if msg_type == "dev_hello":
                if not models.check_dev_password(msg.get("password", "")):
                    await ws.send(json.dumps({"type": "error", "reason": "bad_dev_password"}))
                    continue
                welcomed = True
                user_id = msg["user_id"]
                is_anon = msg.get("is_anonymous", False)
                models.get_or_create_user(user_id, is_anonymous=is_anon)
                models.set_user_dev(user_id, True)
                models.touch_last_seen(user_id)
                CONNECTED.setdefault(user_id, set()).add(ws)
                USER_STATUS.setdefault(user_id, "online")
                await push_pending(user_id, ws)
                await broadcast_presence(user_id, online=True)
                await ws.send(json.dumps({"type": "dev_session_ok", "user_id": user_id}))
                log.info("dev session for %s", user_id)
                continue

            if msg_type == "list_all_users":
                if not user_id or not models.is_user_dev(user_id):
                    await ws.send(json.dumps({"type": "error", "reason": "dev_only"}))
                    continue
                users = models.list_all_users()
                for u in users:
                    u["online"] = bool(CONNECTED.get(u["id"]))
                await ws.send(json.dumps({"type": "all_users_list", "users": users}))
                continue

            if msg_type == "dev_broadcast":
                if not user_id or not models.is_user_dev(user_id):
                    await ws.send(json.dumps({"type": "error", "reason": "dev_only"}))
                    continue
                text = (msg.get("message") or "").strip()
                duration = int(msg.get("duration_sec") or 10)
                duration = max(3, min(duration, 300))
                kind = (msg.get("kind") or "info").strip().lower()
                if kind not in ("info", "success", "warning", "critical"):
                    kind = "info"
                if not text:
                    await ws.send(json.dumps({"type": "error", "reason": "empty_message"}))
                    continue
                payload = json.dumps({
                    "type": "live_notice",
                    "message": text,
                    "duration_sec": duration,
                    "kind": kind,
                    "from_user": user_id,
                })
                for uid, sockets in list(CONNECTED.items()):
                    for peer_ws in list(sockets):
                        try:
                            await peer_ws.send(payload)
                        except Exception:
                            pass
                await ws.send(json.dumps({"type": "dev_broadcast_ok"}))
                log.info("dev broadcast from %s: %s", user_id, text[:80])
                continue

            if msg_type == "set_recovery":
                kind = (msg.get("kind") or "").strip()
                user = msg.get("user_id") or user_id
                if kind not in ("two_step", "phrase") or not user:
                    await ws.send(json.dumps({
                        "type": "error", "reason": "bad_recovery",
                    }))
                    continue
                stored = models.set_recovery(
                    user, kind, msg.get("salt", ""), msg.get("sealed", "")
                )
                if not stored:
                    await ws.send(json.dumps({
                        "type": "error",
                        "reason": "already_set",
                        "message": "This recovery key is permanent and is already set.",
                    }))
                    continue
                await ws.send(json.dumps({"type": "recovery_set", "kind": kind}))
                continue

            if msg_type == "get_recovery":
                kind = (msg.get("kind") or "two_step").strip()
                user = msg.get("user_id") or user_id
                now = time.time()
                recent = [t for t in RECOVERY_FETCH.get(user, []) if now - t < 600]
                if len(recent) >= 5:
                    await ws.send(json.dumps({
                        "type": "error",
                        "reason": "too_many_requests",
                        "message": "Too many recovery attempts. Wait a few minutes.",
                    }))
                    continue
                recent.append(now)
                RECOVERY_FETCH[user] = recent
                record = models.get_recovery(user, kind) if user else None
                if not record:
                    await ws.send(json.dumps({
                        "type": "error", "reason": "no_recovery",
                    }))
                    continue
                await ws.send(json.dumps({"type": "recovery", **record}))
                continue

            if msg_type == "register":
                if msg.get("proto") != CLIENT_PROTO:
                    await _reject_old(ws)
                    return
                if models.identity_conflict(msg["user_id"], msg["identity_pubkey"]):
                    await ws.send(json.dumps({
                        "type": "error",
                        "reason": "account_exists",
                        "message": "That username already belongs to an account. Sign in instead.",
                    }))
                    continue
                device_id = models.register_device(
                    user_id=msg["user_id"],
                    identity_pubkey=msg["identity_pubkey"],
                    identity_ed25519_pubkey=msg["identity_ed25519_pubkey"],
                    signed_prekey=msg["signed_prekey"],
                    signed_prekey_sig=msg["signed_prekey_sig"],
                    one_time_prekeys=msg["one_time_prekeys"],
                )
                await ws.send(json.dumps({"type": "registered", "device_id": device_id}))
                continue

            if msg_type == "fetch_bundle":
                target = msg["target_user_id"]
                if models.is_blocked_either(user_id, target) if user_id else False:
                    await ws.send(json.dumps({"type": "error", "reason": "no_such_user"}))
                    continue
                bundle = models.get_prekey_bundle(target)
                if bundle is None:
                    await ws.send(json.dumps({"type": "error", "reason": "no_such_user"}))
                else:
                    await ws.send(json.dumps({"type": "prekey_bundle", "bundle": bundle}))
                continue

            if msg_type == "send_message":
                envelope = msg["envelope"]
                group_id = envelope.get("group_id")
                if group_id:
                    models.enqueue_message(envelope)
                    for member_id in models.list_group_members(group_id):
                        if member_id == envelope["sender_id"]:
                            continue
                        for peer_ws in CONNECTED.get(member_id, ()):
                            await peer_ws.send(json.dumps({
                                "type": "incoming_message", "envelope": envelope,
                            }))
                else:
                    recipient = envelope["recipient_id"]
                    if models.is_blocked(recipient, envelope["sender_id"]):
                        # Blocked: the relay silently drops it. The sender gets
                        # no hint, and nothing is ever queued for the blocker.
                        continue
                    if not models.are_friends(envelope["sender_id"], recipient):
                        await ws.send(json.dumps({
                            "type": "error", "reason": "not_friends",
                            "message": NOT_FRIENDS_MESSAGE,
                        }))
                        continue
                    models.enqueue_message(envelope)
                    for peer_ws in CONNECTED.get(recipient, ()):
                        await peer_ws.send(json.dumps({
                            "type": "incoming_message", "envelope": envelope,
                        }))
                continue

            if msg_type == "ack":
                models.ack_delivered(msg["envelope_id"])
                continue

            if msg_type == "session_reset":
                # Live only, like the rtc_* signals: tell the peer to drop a
                # stale ratchet session so both sides rebuild the handshake.
                target = msg.get("to_user")
                if target:
                    for peer_ws in CONNECTED.get(target, ()):
                        try:
                            await peer_ws.send(json.dumps({
                                "type": "session_reset",
                                "from_user": user_id,
                            }))
                        except Exception:
                            pass
                continue

            if msg_type in ("rtc_offer", "rtc_answer", "rtc_ice_candidate", "rtc_end"):
                target = msg["to_user"]
                if not models.are_friends(user_id, target):
                    if msg_type == "rtc_offer":
                        await ws.send(json.dumps({
                            "type": "error", "reason": "not_friends",
                            "message": NOT_FRIENDS_MESSAGE,
                        }))
                    continue
                for peer_ws in list(CONNECTED.get(target, ())):
                    await peer_ws.send(raw)
                continue

            if msg_type == "search_users":
                results = models.search_users(msg["query"], exclude_user_id=user_id)
                results = [
                    r for r in results
                    if not models.is_blocked_either(user_id, r["id"])
                ]
                await ws.send(json.dumps({"type": "search_results", "results": results}))
                continue

            if msg_type == "add_contact":
                # Sends a friend request; messaging/calling only unlocks once
                # the other person accepts.
                target_id = msg.get("contact_id") or msg.get("user_id")
                if not target_id or target_id == user_id:
                    continue
                if models.is_blocked_either(user_id, target_id):
                    await ws.send(json.dumps({"type": "error", "reason": "cannot_add"}))
                    continue
                if models.get_profile(target_id) is None:
                    await ws.send(json.dumps({"type": "error", "reason": "no_such_user"}))
                    continue
                outcome = models.send_friend_request(user_id, target_id)
                if outcome == "pending":
                    await ws.send(json.dumps({
                        "type": "friend_request_sent", "to_user": target_id,
                    }))
                    for peer_ws in list(CONNECTED.get(target_id, ())):
                        try:
                            await peer_ws.send(json.dumps({
                                "type": "friend_request", "from_user": user_id,
                            }))
                        except Exception:
                            pass
                elif outcome == "accepted":
                    await ws.send(json.dumps({
                        "type": "friend_request_accepted", "user_id": target_id,
                    }))
                    for peer_ws in list(CONNECTED.get(target_id, ())):
                        try:
                            await peer_ws.send(json.dumps({
                                "type": "friend_request_accepted", "user_id": user_id,
                            }))
                        except Exception:
                            pass
                elif outcome == "friends":
                    await ws.send(json.dumps({
                        "type": "friend_request_result", "to_user": target_id,
                        "status": "friends",
                    }))
                continue

            if msg_type == "accept_friend_request":
                requester = msg.get("user_id") or msg.get("from_user")
                if requester and models.accept_friend_request(user_id, requester):
                    await ws.send(json.dumps({
                        "type": "friend_request_accepted", "user_id": requester,
                    }))
                    for peer_ws in list(CONNECTED.get(requester, ())):
                        try:
                            await peer_ws.send(json.dumps({
                                "type": "friend_request_accepted", "user_id": user_id,
                            }))
                        except Exception:
                            pass
                continue

            if msg_type == "decline_friend_request":
                requester = msg.get("user_id") or msg.get("from_user")
                if requester and models.decline_friend_request(user_id, requester):
                    await ws.send(json.dumps({
                        "type": "friend_request_declined", "user_id": requester,
                    }))
                    for peer_ws in list(CONNECTED.get(requester, ())):
                        try:
                            await peer_ws.send(json.dumps({
                                "type": "friend_request_declined", "user_id": user_id,
                            }))
                        except Exception:
                            pass
                continue

            if msg_type == "remove_contact":
                target = msg["contact_id"]
                models.remove_contact(user_id, target)
                await ws.send(json.dumps({
                    "type": "contact_removed", "contact_id": target,
                }))
                for peer_ws in list(CONNECTED.get(target, ())):
                    try:
                        await peer_ws.send(json.dumps({
                            "type": "contact_removed", "contact_id": user_id,
                        }))
                    except Exception:
                        pass
                continue

            if msg_type == "block_user":
                target_id = msg["user_id"]
                if target_id == user_id:
                    continue
                models.block_user(user_id, target_id)
                models.remove_contact(user_id, target_id)
                models.remove_contact(target_id, user_id)
                await ws.send(json.dumps({"type": "blocked", "user_id": target_id}))
                for peer_ws in list(CONNECTED.get(target_id, ())):
                    try:
                        await peer_ws.send(json.dumps({
                            "type": "contact_removed", "contact_id": user_id,
                        }))
                    except Exception:
                        pass
                log.info("%s blocked %s", user_id, target_id)
                continue

            if msg_type == "unblock_user":
                target_id = msg["user_id"]
                models.unblock_user(user_id, target_id)
                await ws.send(json.dumps({"type": "unblocked", "user_id": target_id}))
                continue

            if msg_type == "list_blocked":
                await ws.send(json.dumps({
                    "type": "blocked_list", "users": models.list_blocked(user_id),
                }))
                continue

            if msg_type == "list_contacts":
                contacts = models.list_contacts(user_id)
                for c in contacts:
                    status = effective_status(c["id"])
                    c["status"] = status
                    c["online"] = status != "offline"
                    c["bio"] = ""
                reqs = models.list_friend_requests(user_id)
                me = models.get_profile(user_id) or {}
                await ws.send(json.dumps({
                    "type": "contacts_list",
                    "contacts": contacts,
                    "incoming_requests": reqs["incoming"],
                    "outgoing_requests": reqs["outgoing"],
                    "me": {
                        "id": user_id,
                        "avatar_id": me.get("avatar_id") or "default",
                        "avatar_version": int(me.get("avatar_version") or 0),
                    },
                }))
                continue

            if msg_type == "update_profile":
                models.update_profile(
                    user_id, bio=None, avatar_id=msg.get("avatar_id"),
                )
                await ws.send(json.dumps({"type": "profile_updated"}))
                for peer_ws in list(CONNECTED.get(user_id, ())):
                    if peer_ws is ws:
                        continue
                    try:
                        await peer_ws.send(json.dumps({"type": "profile_refresh"}))
                    except Exception:
                        pass
                continue

            if msg_type == "upload_avatar":
                raw_b64 = msg.get("blob") or ""
                try:
                    blob = base64.b64decode(raw_b64, validate=True)
                except Exception:
                    await ws.send(json.dumps({"type": "error", "reason": "bad_avatar"}))
                    continue
                if not blob:
                    await ws.send(json.dumps({"type": "error", "reason": "bad_avatar"}))
                    continue
                if len(blob) > MAX_AVATAR_BYTES:
                    await ws.send(json.dumps({"type": "error", "reason": "avatar_too_large"}))
                    continue
                PROFILE_PICS_DIR.mkdir(parents=True, exist_ok=True)
                version = models.bump_avatar_version(user_id)
                digest = hashlib.sha256(blob).hexdigest()[:16]
                path = PROFILE_PICS_DIR / f"{_safe_user(user_id)}_{digest}_v{version}.pic"
                path.write_bytes(blob)
                _prune_old_pictures(user_id)
                await ws.send(json.dumps({"type": "avatar_uploaded", "version": version}))
                await _notify_avatar_changed(user_id, version, exclude=ws)
                log.info("avatar v%s uploaded for %s (%s bytes)", version, user_id, len(blob))
                continue

            if msg_type == "fetch_avatar":
                target = msg["user_id"]
                if target != user_id and not models.are_friends(user_id, target):
                    await ws.send(json.dumps({
                        "type": "avatar_blob", "user_id": target,
                        "version": 0, "blob": None, "denied": True,
                    }))
                    continue
                version = models.get_avatar_version(target)
                path = _avatar_path(target, version)
                blob_b64 = None
                if path is None:
                    version = 0
                else:
                    try:
                        blob_b64 = base64.b64encode(path.read_bytes()).decode("ascii")
                    except Exception:
                        version = 0
                await ws.send(json.dumps({
                    "type": "avatar_blob", "user_id": target,
                    "version": version, "blob": blob_b64,
                }))
                continue

            if msg_type == "remove_avatar":
                models.clear_avatar_version(user_id)
                for old in PROFILE_PICS_DIR.glob(f"{_safe_user(user_id)}_*_v*.pic"):
                    try:
                        old.unlink()
                    except Exception:
                        pass
                await ws.send(json.dumps({"type": "avatar_uploaded", "version": 0}))
                await _notify_avatar_changed(user_id, 0, exclude=ws)
                continue

            if msg_type == "create_group":
                group = models.create_group(msg["name"], user_id)
                await ws.send(json.dumps({"type": "group_created", "group": group}))
                continue

            if msg_type == "join_group":
                group = models.join_group_by_token(msg["invite_token"], user_id)
                if group is None:
                    await ws.send(json.dumps({"type": "error", "reason": "invalid_invite"}))
                else:
                    members = models.list_group_members(group["id"])
                    await ws.send(json.dumps({
                        "type": "group_joined", "group": group, "members": members,
                    }))
                    for member_id in members:
                        if member_id == user_id:
                            continue
                        for peer_ws in CONNECTED.get(member_id, ()):
                            await peer_ws.send(json.dumps({
                                "type": "group_member_joined",
                                "group_id": group["id"],
                                "user_id": user_id,
                            }))
                continue

            if msg_type == "list_groups":
                groups = models.list_user_groups(user_id)
                for g in groups:
                    g["members"] = models.list_group_members(g["id"])
                await ws.send(json.dumps({"type": "groups_list", "groups": groups}))
                continue

            if msg_type == "add_group_member":
                group_id = msg.get("group_id") or ""
                target = msg.get("user_id") or ""
                if not group_id or not target:
                    await ws.send(json.dumps({"type": "error", "reason": "bad_request"}))
                    continue
                if not models.is_group_member(group_id, user_id):
                    await ws.send(json.dumps({"type": "error", "reason": "not_in_group"}))
                    continue
                if models.get_profile(target) is None:
                    await ws.send(json.dumps({"type": "error", "reason": "no_such_user"}))
                    continue
                if models.is_blocked_either(user_id, target):
                    await ws.send(json.dumps({"type": "error", "reason": "cannot_add"}))
                    continue
                added = models.add_group_member(group_id, target)
                group = models.get_group(group_id)
                members = models.list_group_members(group_id)
                if added:
                    await _send_to_users(
                        [target],
                        {"type": "group_added", "group": group, "members": members},
                    )
                    await _send_to_users(
                        members,
                        {"type": "group_member_joined", "group_id": group_id, "user_id": target},
                        skip=(user_id, target),
                    )
                await ws.send(json.dumps({
                    "type": "group_member_added", "group_id": group_id,
                    "user_id": target, "members": members,
                }))
                continue

            if msg_type == "leave_group":
                group_id = msg.get("group_id") or ""
                if not group_id or not models.is_group_member(group_id, user_id):
                    await ws.send(json.dumps({"type": "error", "reason": "not_in_group"}))
                    continue
                remaining = [m for m in models.list_group_members(group_id) if m != user_id]
                models.remove_group_member(group_id, user_id)
                await ws.send(json.dumps({"type": "group_left", "group_id": group_id}))
                await _send_to_users(
                    remaining,
                    {"type": "group_member_left", "group_id": group_id, "user_id": user_id},
                )
                continue

            if msg_type == "upload_group_avatar":
                group_id = msg.get("group_id") or ""
                if not models.is_group_member(group_id, user_id):
                    await ws.send(json.dumps({"type": "error", "reason": "not_in_group"}))
                    continue
                try:
                    blob = base64.b64decode(msg.get("blob") or "", validate=True)
                except Exception:
                    await ws.send(json.dumps({"type": "error", "reason": "bad_avatar"}))
                    continue
                if not blob:
                    await ws.send(json.dumps({"type": "error", "reason": "bad_avatar"}))
                    continue
                if len(blob) > MAX_AVATAR_BYTES:
                    await ws.send(json.dumps({"type": "error", "reason": "avatar_too_large"}))
                    continue
                GROUP_PICS_DIR.mkdir(parents=True, exist_ok=True)
                version = models.bump_group_avatar_version(group_id)
                digest = hashlib.sha256(blob).hexdigest()[:16]
                path = GROUP_PICS_DIR / f"{_safe_group(group_id)}_{digest}_v{version}.pic"
                path.write_bytes(blob)
                _prune_group_pictures(group_id)
                await ws.send(json.dumps({
                    "type": "group_avatar_uploaded", "group_id": group_id, "version": version,
                }))
                await _notify_group_avatar(group_id, version)
                log.info("group avatar v%s uploaded for %s (%s bytes)", version, group_id, len(blob))
                continue

            if msg_type == "fetch_group_avatar":
                group_id = msg.get("group_id") or ""
                if not models.is_group_member(group_id, user_id):
                    await ws.send(json.dumps({"type": "error", "reason": "not_in_group"}))
                    continue
                version = models.get_group_avatar_version(group_id)
                path = _group_pic_path(group_id, version)
                blob_b64 = None
                if path is None:
                    version = 0
                else:
                    try:
                        blob_b64 = base64.b64encode(path.read_bytes()).decode("ascii")
                    except Exception:
                        version, blob_b64 = 0, None
                await ws.send(json.dumps({
                    "type": "group_avatar_blob", "group_id": group_id,
                    "version": version, "blob": blob_b64,
                }))
                continue

            if msg_type == "remove_group_avatar":
                group_id = msg.get("group_id") or ""
                if not models.is_group_member(group_id, user_id):
                    await ws.send(json.dumps({"type": "error", "reason": "not_in_group"}))
                    continue
                models.clear_group_avatar_version(group_id)
                for old in GROUP_PICS_DIR.glob(f"{_safe_group(group_id)}_*_v*.pic"):
                    try:
                        old.unlink()
                    except Exception:
                        pass
                await ws.send(json.dumps({
                    "type": "group_avatar_uploaded", "group_id": group_id, "version": 0,
                }))
                await _notify_group_avatar(group_id, 0)
                continue

            await ws.send(json.dumps({"type": "error", "reason": "unknown_type"}))

    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        if user_id and ws in CONNECTED.get(user_id, ()):
            CONNECTED[user_id].discard(ws)
            if not CONNECTED[user_id]:
                models.touch_last_seen(user_id)
                await broadcast_presence(user_id, online=False)
                # Statuses are per-session (so invisible never sticks after a
                # restart and a fresh login starts as Online).
                USER_STATUS.pop(user_id, None)


async def main(host="0.0.0.0", port=8765):
    models.init_db()
    PROFILE_PICS_DIR.mkdir(parents=True, exist_ok=True)
    GROUP_PICS_DIR.mkdir(parents=True, exist_ok=True)
    log.info("Relay listening on %s:%s", host, port)
    async with websockets.serve(handler, host, port, max_size=2 * 1024 * 1024):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())