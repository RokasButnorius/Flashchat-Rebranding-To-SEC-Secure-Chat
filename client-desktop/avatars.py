"""
client-desktop/avatars.py

Local storage for custom profile pictures.

The relay only ever sees ciphertext: every uploaded picture is encrypted
with a fresh random key, and that key is handed to contacts inside the
normal end-to-end encrypted chat channel. This module keeps those keys
(encrypted at rest under a key derived from the local identity key) and
caches the decrypted pictures so the UI can show them instantly at
startup.
"""

import json
from pathlib import Path
from typing import Optional

from crypto import sodium_wrapper as sw

_STORE_SALT = b"sec-avatar-store-v1"
_STORE_INFO = b"sec avatar key storage"


def _safe(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in ("-", "_")) or "user"


class AvatarStore:
    """Encrypted key store + plaintext (local-only) picture cache."""

    def __init__(self, keys_path: Path, cache_dir: Path, user_id: str):
        self.keys_path = keys_path
        self.cache_dir = cache_dir
        self.user_id = user_id
        self._key: Optional[bytes] = None
        # {"mine": {"key": b64, "version": n} | None,
        #  "peers": {peer_id: {"key": b64, "version": n}}}
        self._data: dict = {"mine": None, "peers": {}}

    # ---------- lifecycle ----------

    @property
    def unlocked(self) -> bool:
        return self._key is not None

    def unlock(self, identity_private_key: bytes):
        """Derive the storage key from the identity private key. Available
        whenever the account is unlocked, including remember-me auto-login,
        without needing the passphrase again."""
        self._key = sw.hkdf(identity_private_key, _STORE_SALT, _STORE_INFO, 32)
        self._load()

    def _load(self):
        if self._key is None or not self.keys_path.exists():
            return
        try:
            raw = json.loads(self.keys_path.read_text())
            blob = sw.unb64(raw["blob"])
            plaintext = sw.aead_decrypt(self._key, blob)
            data = json.loads(plaintext)
            if isinstance(data, dict):
                self._data = {
                    "mine": data.get("mine"),
                    "peers": data.get("peers") or {},
                }
        except Exception as e:
            print(f"[avatars] couldn't read the key store, starting fresh: {e}")
            self._data = {"mine": None, "peers": {}}

    def save(self):
        if self._key is None:
            return
        plaintext = json.dumps(self._data).encode("utf-8")
        blob = sw.aead_encrypt(self._key, plaintext)
        self.keys_path.parent.mkdir(parents=True, exist_ok=True)
        self.keys_path.write_text(json.dumps({"version": 1, "blob": sw.b64(blob)}))

    # ---------- my key ----------

    def mine(self) -> Optional[dict]:
        return self._data.get("mine")

    def set_mine(self, key_b64: Optional[str], version: int):
        if not key_b64 or version <= 0:
            self._data["mine"] = None
        else:
            self._data["mine"] = {"key": key_b64, "version": int(version)}

    # ---------- contact keys ----------

    def peer(self, user_id: str) -> Optional[dict]:
        return (self._data.get("peers") or {}).get(user_id)

    def set_peer(self, user_id: str, key_b64: str, version: int):
        if not key_b64 or version <= 0:
            self.clear_peer(user_id)
            return
        self._data.setdefault("peers", {})[user_id] = {
            "key": key_b64, "version": int(version),
        }

    def clear_peer(self, user_id: str):
        (self._data.get("peers") or {}).pop(user_id, None)

    def peer_ids(self) -> list[str]:
        return list((self._data.get("peers") or {}).keys())

    # ---------- picture cache (local only, never uploaded) ----------

    def cache_path(self, peer_user_id: Optional[str] = None) -> Path:
        who = _safe(peer_user_id or self.user_id)
        return self.cache_dir / f"{_safe(self.user_id)}_avatar_{who}.img"

    def store_picture(self, data: bytes, peer_user_id: Optional[str] = None) -> Path:
        path = self.cache_path(peer_user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def picture_path(self, peer_user_id: Optional[str] = None) -> Optional[Path]:
        path = self.cache_path(peer_user_id)
        return path if path.exists() else None

    def clear_picture(self, peer_user_id: Optional[str] = None):
        path = self.cache_path(peer_user_id)
        try:
            if path.exists():
                path.unlink()
        except Exception:
            pass
