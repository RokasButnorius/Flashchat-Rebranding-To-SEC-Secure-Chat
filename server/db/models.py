from __future__ import annotations

"""
server/db/models.py
"""

import sqlite3
import time
import uuid
import secrets
from pathlib import Path
from typing import Optional
from contextlib import contextmanager

DB_PATH = Path(__file__).parent / "relay.db"
SCHEMA_PATH = Path(__file__).parent / "schema.sql"
DEV_PASSWORD_PATH = Path(__file__).parent / "dev_password.txt"


def init_db():
    conn = sqlite3.connect(DB_PATH)
    with open(SCHEMA_PATH) as f:
        conn.executescript(f.read())
    try:
        conn.execute("ALTER TABLE users ADD COLUMN is_dev INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    except Exception:
        pass
    try:
        conn.execute("ALTER TABLE users ADD COLUMN avatar_version INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    except Exception:
        pass
    try:
        conn.execute("ALTER TABLE groups ADD COLUMN avatar_version INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    except Exception:
        pass
    # Friendships are mutual now: older one-way contact rows become friends
    # on both sides so existing chats keep working.
    try:
        conn.execute(
            "INSERT OR IGNORE INTO contacts (owner_id, contact_id, added_at) "
            "SELECT contact_id, owner_id, added_at FROM contacts"
        )
        conn.commit()
    except Exception:
        pass
    conn.close()


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def check_dev_password(password: str) -> bool:
    if not DEV_PASSWORD_PATH.exists():
        return False
    stored = DEV_PASSWORD_PATH.read_text(encoding="utf-8").strip()
    return bool(stored) and password == stored


def set_user_dev(user_id: str, is_dev: bool = True):
    with get_conn() as conn:
        try:
            conn.execute("ALTER TABLE users ADD COLUMN is_dev INTEGER NOT NULL DEFAULT 0")
        except Exception:
            pass
        conn.execute("UPDATE users SET is_dev = ? WHERE id = ?", (1 if is_dev else 0, user_id))


def is_user_dev(user_id: str) -> bool:
    with get_conn() as conn:
        try:
            row = conn.execute("SELECT is_dev FROM users WHERE id = ?", (user_id,)).fetchone()
            return bool(row and row["is_dev"])
        except Exception:
            return False


def list_all_users(limit: int = 500) -> list[dict]:
    with get_conn() as conn:
        try:
            rows = conn.execute(
                "SELECT id, bio, avatar_id, is_anonymous, is_dev, last_seen, created_at "
                "FROM users ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        except Exception:
            rows = conn.execute(
                "SELECT id, bio, avatar_id, is_anonymous, last_seen, created_at "
                "FROM users ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.setdefault("is_dev", 0)
            out.append(d)
        return out


def get_or_create_user(user_id: str, is_anonymous: bool = False) -> dict:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row:
            return dict(row)
        try:
            conn.execute(
                "INSERT INTO users (id, bio, avatar_id, is_anonymous, is_dev, last_seen, created_at) "
                "VALUES (?, '', 'default', ?, 0, ?, ?)",
                (user_id, int(is_anonymous), time.time(), time.time()),
            )
        except Exception:
            conn.execute(
                "INSERT INTO users (id, bio, avatar_id, is_anonymous, last_seen, created_at) "
                "VALUES (?, '', 'default', ?, ?, ?)",
                (user_id, int(is_anonymous), time.time(), time.time()),
            )
        return {
            "id": user_id, "bio": "", "avatar_id": "default",
            "is_anonymous": int(is_anonymous), "is_dev": 0,
            "last_seen": time.time(), "created_at": time.time(),
        }


def update_profile(user_id: str, bio: Optional[str] = None, avatar_id: Optional[str] = None):
    """Bio is retired for now; only the avatar id is stored."""
    with get_conn() as conn:
        if avatar_id is not None:
            conn.execute("UPDATE users SET avatar_id = ? WHERE id = ?", (avatar_id, user_id))


def get_avatar_version(user_id: str) -> int:
    """Version of the user's uploaded (already encrypted) profile picture.
    0 means "none uploaded"."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT avatar_version FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return 0
        try:
            return int(row["avatar_version"] or 0)
        except (KeyError, IndexError, TypeError):
            return 0


def bump_avatar_version(user_id: str) -> int:
    """Store a new picture version and return it. Callers use it in the
    filename, so a replacement never races with someone downloading the
    previous picture."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT avatar_version FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        current = 0
        if row is not None:
            try:
                current = int(row["avatar_version"] or 0)
            except (KeyError, IndexError, TypeError):
                current = 0
        nxt = current + 1
        conn.execute(
            "UPDATE users SET avatar_version = ? WHERE id = ?", (nxt, user_id)
        )
        return nxt


def clear_avatar_version(user_id: str) -> int:
    """User removed their picture: reset to 0 so everyone falls back to the
    built-in avatar."""
    with get_conn() as conn:
        conn.execute("UPDATE users SET avatar_version = 0 WHERE id = ?", (user_id,))
    return 0


def get_profile(user_id: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def touch_last_seen(user_id: str):
    with get_conn() as conn:
        conn.execute("UPDATE users SET last_seen = ? WHERE id = ?", (time.time(), user_id))


def search_users(query: str, exclude_user_id: str, limit: int = 20) -> list[dict]:
    """Search only returns a public card for accepted friends; everyone else
    is just a username plus their relation to the searcher."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, bio, avatar_id, avatar_version, is_anonymous FROM users "
            "WHERE id LIKE ? AND id != ? AND is_anonymous = 0 LIMIT ?",
            (f"%{query}%", exclude_user_id, limit),
        ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        relation = friendship_status(exclude_user_id, item["id"])
        item["relation"] = relation
        item["bio"] = ""
        if relation != "friends":
            item["avatar_id"] = "default"
            item["avatar_version"] = 0
        out.append(item)
    return out


def add_contact(owner_id: str, contact_id: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO contacts (owner_id, contact_id, added_at) VALUES (?, ?, ?)",
            (owner_id, contact_id, time.time()),
        )


def remove_contact(owner_id: str, contact_id: str):
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM contacts WHERE (owner_id = ? AND contact_id = ?) "
            "OR (owner_id = ? AND contact_id = ?)",
            (owner_id, contact_id, contact_id, owner_id),
        )
        conn.execute(
            "DELETE FROM friend_requests WHERE (from_id = ? AND to_id = ?) "
            "OR (from_id = ? AND to_id = ?)",
            (owner_id, contact_id, contact_id, owner_id),
        )


def are_friends(a: str, b: str) -> bool:
    if not a or not b or a == b:
        return False
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM contacts WHERE owner_id = ? AND contact_id = ?",
            (a, b),
        ).fetchone()
        return row is not None


def friendship_status(a: str, b: str) -> str:
    if a == b:
        return "self"
    if are_friends(a, b):
        return "friends"
    with get_conn() as conn:
        if conn.execute(
            "SELECT 1 FROM friend_requests WHERE from_id = ? AND to_id = ?", (a, b)
        ).fetchone():
            return "outgoing"
        if conn.execute(
            "SELECT 1 FROM friend_requests WHERE from_id = ? AND to_id = ?", (b, a)
        ).fetchone():
            return "incoming"
    return "none"


def send_friend_request(from_id: str, to_id: str) -> str:
    """Returns 'self', 'friends', 'accepted' (they had requested us) or
    'pending' (new pending request stored)."""
    if from_id == to_id:
        return "self"
    with get_conn() as conn:
        if conn.execute(
            "SELECT 1 FROM contacts WHERE owner_id = ? AND contact_id = ?", (from_id, to_id)
        ).fetchone():
            return "friends"
        reverse = conn.execute(
            "SELECT 1 FROM friend_requests WHERE from_id = ? AND to_id = ?", (to_id, from_id)
        ).fetchone()
        if reverse is not None:
            now = time.time()
            conn.execute(
                "INSERT OR IGNORE INTO contacts (owner_id, contact_id, added_at) VALUES (?, ?, ?)",
                (from_id, to_id, now),
            )
            conn.execute(
                "INSERT OR IGNORE INTO contacts (owner_id, contact_id, added_at) VALUES (?, ?, ?)",
                (to_id, from_id, now),
            )
            conn.execute(
                "DELETE FROM friend_requests WHERE (from_id = ? AND to_id = ?) "
                "OR (from_id = ? AND to_id = ?)",
                (from_id, to_id, to_id, from_id),
            )
            return "accepted"
        conn.execute(
            "INSERT OR IGNORE INTO friend_requests (from_id, to_id, created_at) VALUES (?, ?, ?)",
            (from_id, to_id, time.time()),
        )
        return "pending"


def accept_friend_request(user_id: str, requester_id: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM friend_requests WHERE from_id = ? AND to_id = ?",
            (requester_id, user_id),
        ).fetchone()
        if row is None:
            return False
        now = time.time()
        conn.execute(
            "INSERT OR IGNORE INTO contacts (owner_id, contact_id, added_at) VALUES (?, ?, ?)",
            (user_id, requester_id, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO contacts (owner_id, contact_id, added_at) VALUES (?, ?, ?)",
            (requester_id, user_id, now),
        )
        conn.execute(
            "DELETE FROM friend_requests WHERE (from_id = ? AND to_id = ?) "
            "OR (from_id = ? AND to_id = ?)",
            (requester_id, user_id, user_id, requester_id),
        )
        return True


def decline_friend_request(user_id: str, requester_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM friend_requests WHERE from_id = ? AND to_id = ?",
            (requester_id, user_id),
        )
        return cur.rowcount > 0


def list_friend_requests(user_id: str) -> dict:
    with get_conn() as conn:
        incoming = [
            r["from_id"] for r in conn.execute(
                "SELECT from_id FROM friend_requests WHERE to_id = ? ORDER BY created_at",
                (user_id,),
            ).fetchall()
        ]
        outgoing = [
            r["to_id"] for r in conn.execute(
                "SELECT to_id FROM friend_requests WHERE from_id = ? ORDER BY created_at",
                (user_id,),
            ).fetchall()
        ]
    return {"incoming": incoming, "outgoing": outgoing}


def list_contacts(owner_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT u.id, u.bio, u.avatar_id, u.avatar_version, u.last_seen
               FROM contacts c JOIN users u ON u.id = c.contact_id
               WHERE c.owner_id = ?""",
            (owner_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def block_user(owner_id: str, blocked_id: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO blocks (owner_id, blocked_id, blocked_at) VALUES (?, ?, ?)",
            (owner_id, blocked_id, time.time()),
        )


def unblock_user(owner_id: str, blocked_id: str):
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM blocks WHERE owner_id = ? AND blocked_id = ?",
            (owner_id, blocked_id),
        )


def is_blocked(owner_id: str, blocked_id: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM blocks WHERE owner_id = ? AND blocked_id = ?",
            (owner_id, blocked_id),
        ).fetchone()
        return row is not None


def is_blocked_either(a: str, b: str) -> bool:
    return is_blocked(a, b) or is_blocked(b, a)


def list_blocked(owner_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT u.id FROM blocks b JOIN users u ON u.id = b.blocked_id
               WHERE b.owner_id = ? ORDER BY b.blocked_at DESC""",
            (owner_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_watchers(user_id: str) -> list[str]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT owner_id FROM contacts WHERE contact_id = ?", (user_id,)
        ).fetchall()
        return [r["owner_id"] for r in rows]


def set_recovery(user_id: str, kind: str, salt: str, sealed: str) -> bool:
    """Store a sealed key bundle. 'two_step' is write-once: once set it can
    never be replaced or removed (except with the account)."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM account_recovery WHERE user_id = ? AND kind = ?",
            (user_id, kind),
        ).fetchone()
        if row:
            if kind == "two_step":
                return False
            conn.execute(
                "UPDATE account_recovery SET salt = ?, sealed = ?, created_at = ? "
                "WHERE user_id = ? AND kind = ?",
                (salt, sealed, time.time(), user_id, kind),
            )
            return True
        conn.execute(
            "INSERT INTO account_recovery (user_id, kind, salt, sealed, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, kind, salt, sealed, time.time()),
        )
        return True


def get_recovery(user_id: str, kind: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT salt, sealed, created_at FROM account_recovery "
            "WHERE user_id = ? AND kind = ?",
            (user_id, kind),
        ).fetchone()
        if not row:
            return None
        return {
            "kind": kind,
            "salt": row["salt"],
            "sealed": row["sealed"],
            "created_at": row["created_at"],
        }


def has_recovery(user_id: str, kind: str) -> bool:
    with get_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM account_recovery WHERE user_id = ? AND kind = ?",
            (user_id, kind),
        ).fetchone() is not None


def identity_conflict(user_id: str, identity_pubkey: str) -> bool:
    """True when this user exists with different identity keys.

    Signing up with an existing name would otherwise replace the real
    account's keys and lock the owner out, so the relay refuses it and the
    client is told to sign in instead.
    """
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
            return False
        rows = conn.execute(
            "SELECT identity_pubkey FROM devices WHERE user_id = ?", (user_id,)
        ).fetchall()
        if not rows:
            return False
        return all(row["identity_pubkey"] != identity_pubkey for row in rows)


def register_device(
    user_id: str,
    identity_pubkey: str,
    identity_ed25519_pubkey: str,
    signed_prekey: str,
    signed_prekey_sig: str,
    one_time_prekeys: list[str],
) -> str:
    get_or_create_user(user_id)
    with get_conn() as conn:
        current = conn.execute(
            "SELECT * FROM devices WHERE user_id = ? ORDER BY registered_at DESC LIMIT 1",
            (user_id,),
        ).fetchone()

        if current and current["identity_pubkey"] == identity_pubkey:
            # The same identity signing in again: keep its row and its
            # prekeys, just make it the newest one. Replacing the row would
            # hand out keys that were already used, which is worse than
            # having none left.
            device_id = current["id"]
            conn.execute(
                "UPDATE devices SET identity_ed25519_pubkey = ?, signed_prekey = ?, "
                "signed_prekey_sig = ?, registered_at = ? WHERE id = ?",
                (identity_ed25519_pubkey, signed_prekey, signed_prekey_sig, time.time(), device_id),
            )
            known = {
                r["pubkey"] for r in conn.execute(
                    "SELECT pubkey FROM one_time_prekeys WHERE device_id = ?", (device_id,)
                ).fetchall()
            }
            for pk in one_time_prekeys:
                if pk not in known:
                    conn.execute(
                        "INSERT INTO one_time_prekeys (device_id, pubkey, used) VALUES (?, ?, 0)",
                        (device_id, pk),
                    )
            return device_id

        # Different identity key: the rows already there can never be used
        # again, because a bundle request only ever reads the newest one.
        for row in conn.execute("SELECT id FROM devices WHERE user_id = ?", (user_id,)).fetchall():
            conn.execute("DELETE FROM one_time_prekeys WHERE device_id = ?", (row["id"],))
        conn.execute("DELETE FROM devices WHERE user_id = ?", (user_id,))

        device_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO devices (id, user_id, identity_pubkey, identity_ed25519_pubkey,
               signed_prekey, signed_prekey_sig, registered_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                device_id, user_id, identity_pubkey, identity_ed25519_pubkey,
                signed_prekey, signed_prekey_sig, time.time(),
            ),
        )
        for pk in one_time_prekeys:
            conn.execute(
                "INSERT INTO one_time_prekeys (device_id, pubkey, used) VALUES (?, ?, 0)",
                (device_id, pk),
            )
    return device_id


def get_prekey_bundle(user_id: str) -> Optional[dict]:
    with get_conn() as conn:
        device = conn.execute(
            "SELECT * FROM devices WHERE user_id = ? ORDER BY registered_at DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if not device:
            return None
        otk_row = conn.execute(
            "SELECT id, pubkey FROM one_time_prekeys WHERE device_id = ? AND used = 0 LIMIT 1",
            (device["id"],),
        ).fetchone()
        one_time_prekey, prekey_id = None, None
        if otk_row:
            one_time_prekey, prekey_id = otk_row["pubkey"], otk_row["id"]
            conn.execute("UPDATE one_time_prekeys SET used = 1 WHERE id = ?", (prekey_id,))
        return {
            "user_id": user_id,
            "device_id": device["id"],
            "identity_pubkey": device["identity_pubkey"],
            "identity_ed25519_pubkey": device["identity_ed25519_pubkey"],
            "signed_prekey": device["signed_prekey"],
            "signed_prekey_sig": device["signed_prekey_sig"],
            "one_time_prekey": one_time_prekey,
            "prekey_id": prekey_id,
        }


def create_group(name: str, owner_id: str) -> dict:
    group_id = str(uuid.uuid4())
    invite_token = secrets.token_urlsafe(12)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO groups (id, name, owner_id, invite_token, created_at) VALUES (?, ?, ?, ?, ?)",
            (group_id, name, owner_id, invite_token, time.time()),
        )
        conn.execute(
            "INSERT INTO group_members (group_id, user_id, joined_at) VALUES (?, ?, ?)",
            (group_id, owner_id, time.time()),
        )
    return {"id": group_id, "name": name, "owner_id": owner_id, "invite_token": invite_token}


def join_group_by_token(invite_token: str, user_id: str) -> Optional[dict]:
    with get_conn() as conn:
        group = conn.execute(
            "SELECT * FROM groups WHERE invite_token = ?", (invite_token,)
        ).fetchone()
        if not group:
            return None
        conn.execute(
            "INSERT OR IGNORE INTO group_members (group_id, user_id, joined_at) VALUES (?, ?, ?)",
            (group["id"], user_id, time.time()),
        )
        return dict(group)


def list_group_members(group_id: str) -> list[str]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT user_id FROM group_members WHERE group_id = ?", (group_id,)
        ).fetchall()
        return [r["user_id"] for r in rows]


def list_user_groups(user_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT g.* FROM groups g JOIN group_members m ON m.group_id = g.id
               WHERE m.user_id = ?""",
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_group(group_id: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
        return dict(row) if row else None


def is_group_member(group_id: str, user_id: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?",
            (group_id, user_id),
        ).fetchone()
        return bool(row)


def add_group_member(group_id: str, user_id: str) -> bool:
    """Returns True when the user was not already in the group."""
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO group_members (group_id, user_id, joined_at) VALUES (?, ?, ?)",
            (group_id, user_id, time.time()),
        )
        return cur.rowcount > 0


def remove_group_member(group_id: str, user_id: str) -> bool:
    """Leaves the group. An empty group is deleted along with its queued
    messages, so no orphan rows keep piling up."""
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM group_members WHERE group_id = ? AND user_id = ?",
            (group_id, user_id),
        )
        left = conn.execute(
            "SELECT 1 FROM group_members WHERE group_id = ? LIMIT 1", (group_id,)
        ).fetchone()
        if not left:
            conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
            conn.execute("DELETE FROM message_queue WHERE group_id = ?", (group_id,))
        return True


def get_group_avatar_version(group_id: str) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT avatar_version FROM groups WHERE id = ?", (group_id,)
        ).fetchone()
        return int(row["avatar_version"] or 0) if row else 0


def bump_group_avatar_version(group_id: str) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT avatar_version FROM groups WHERE id = ?", (group_id,)
        ).fetchone()
        nxt = (int(row["avatar_version"] or 0) + 1) if row else 1
        conn.execute(
            "UPDATE groups SET avatar_version = ? WHERE id = ?", (nxt, group_id)
        )
        return nxt


def clear_group_avatar_version(group_id: str):
    with get_conn() as conn:
        conn.execute(
            "UPDATE groups SET avatar_version = 0 WHERE id = ?", (group_id,)
        )


def enqueue_message(envelope: dict):
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO message_queue
               (id, sender_id, recipient_id, sender_device_id, recipient_device_id,
                ciphertext, header, is_prekey_message, group_id, created_at, delivered)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
            (
                envelope["envelope_id"], envelope["sender_id"], envelope["recipient_id"],
                envelope["sender_device_id"], envelope["recipient_device_id"],
                envelope["ciphertext"], envelope["header"],
                int(envelope["is_prekey_message"]), envelope.get("group_id"), time.time(),
            ),
        )


def fetch_pending(recipient_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM message_queue WHERE recipient_id = ? AND delivered = 0",
            (recipient_id,),
        ).fetchall()
        envelopes = []
        for r in rows:
            d = dict(r)
            d["envelope_id"] = d.pop("id")
            envelopes.append(d)
        return envelopes


def ack_delivered(envelope_id: str):
    with get_conn() as conn:
        conn.execute("DELETE FROM message_queue WHERE id = ?", (envelope_id,))