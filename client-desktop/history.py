"""
client-desktop/history.py

Encrypted local message history, plus a self-contained encrypted export
that the optional Dropbox or folder backup uploads.

Why this exists: the GUI used to keep chat history in a plain in-memory
dict (main.py's ``self.chat_history``), so every message vanished as soon
as the app closed.  This module makes history survive restarts without
ever writing plaintext to disk.

Construction is deliberately identical to crypto/session_persist.py --
Argon2id-derived key from the login passphrase, XChaCha20-Poly1305 for the
payload -- but with its own independent salt file, so compromising one
doesn't help decrypt the other.

Two files on disk:

  <user>_messages_salt.bin   random Argon2id salt (not secret)
  <user>_messages.json       {"app", "version", "salt", "blob"}

``blob`` is the AEAD ciphertext of a JSON list of message records.  The
*same* envelope shape is what gets uploaded to Drive, salt included --
a salt is not a secret, and including it is what lets a backup made on
one PC be opened on another PC that knows the same passphrase.  The
derived key itself never leaves the machine, so Google only ever stores
ciphertext.

Anonymous-mode accounts have no passphrase to derive a key from, so the
store simply stays locked and every write is a no-op -- consistent with
the rest of the app's anonymous mode (vault + ratchet sessions behave the
same way).
"""

import json
import os
import time
import uuid
from pathlib import Path

from crypto import sodium_wrapper as sw


class MessageStoreError(Exception):
    """Raised when a message file can't be read: wrong passphrase, wrong
    account, or a corrupted/tampered file.  Callers should show this to the
    user rather than silently starting from an empty history."""


APP_TAG = "flashchat"
KIND = "messages"
VERSION = 1


class MessageStore:
    """Encrypted, append-only-ish message history for one account."""

    def __init__(self, path: Path, salt_path: Path, user_id: str):
        self.path = Path(path)
        self.salt_path = Path(salt_path)
        self.user_id = user_id
        self.messages: list[dict] = []
        self._key: bytes | None = None
        self._salt: bytes | None = None
        self._passphrase: str | None = None
        # Argon2id is intentionally slow, so cache keys derived from foreign
        # salts (i.e. imports) for the lifetime of this login.
        self._key_cache: dict[bytes, bytes] = {}
        self._alt_keys: list[bytes] = []
        self._shared_key = False

    # ------------------------------------------------------------------
    # Key handling
    # ------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        """True once a passphrase has been supplied (i.e. not anonymous)."""
        return self._key is not None

    def unlock(self, passphrase: str) -> None:
        """Derive the history key.  Safe to call once per login."""
        if not passphrase:
            self._key = None
            return

        if self.salt_path.exists():
            self._salt = self.salt_path.read_bytes()
        else:
            # Random salt, same size Argon2id itself defaults to (16 bytes).
            self._salt = os.urandom(16)
            self.salt_path.parent.mkdir(parents=True, exist_ok=True)
            self.salt_path.write_bytes(self._salt)

        key, _ = sw.derive_vault_key(passphrase, salt=self._salt)
        self._key = key
        self._passphrase = passphrase
        self._key_cache = {self._salt: key}
        self._shared_key = False

    def unlock_with_key(self, key: bytes, alt_keys: list[bytes] | None = None) -> None:
        """Use the account's shared history key (from the vault bundle)
        instead of deriving one from the passphrase."""
        self._key = key
        self._salt = b""
        self._passphrase = None
        self._key_cache = {b"": key}
        self._alt_keys = list(alt_keys or [])
        self._shared_key = True

    def lock(self) -> None:
        self._key = None
        self._salt = None
        self._passphrase = None
        self._key_cache = {}
        self._shared_key = False
        self.messages = []

    # ------------------------------------------------------------------
    # Local file
    # ------------------------------------------------------------------

    def load(self) -> list[dict]:
        """Read + decrypt the local file into ``self.messages``."""
        self.messages = []
        if not self.enabled or not self.path.exists():
            return self.messages
        try:
            envelope = json.loads(self.path.read_text(encoding="utf-8"))
            try:
                self.messages = self._decrypt_envelope(envelope, self._key)
            except MessageStoreError:
                # Older files were sealed with a key derived from the
                # passphrase. Try those before giving up, then re-save under
                # the shared history key so this never happens again.
                for alt in self._alt_keys:
                    try:
                        self.messages = self._decrypt_envelope(envelope, alt)
                    except MessageStoreError:
                        continue
                    # Only used the old key to read; rewrite the file under
                    # the shared history key so other devices can open it.
                    self.save()
                    break
                else:
                    raise
        except MessageStoreError:
            raise
        except Exception as e:
            raise MessageStoreError(f"could not read message history: {e}") from e
        self.messages.sort(key=_sort_key)
        return self.messages

    def save(self) -> None:
        """Atomically rewrite the local file.  Called after every message,
        so it must stay cheap: the payload is plain JSON text."""
        if not self.enabled:
            return
        envelope = self._encrypt_envelope(self.messages, self._key, self._salt)
        text = json.dumps(envelope)

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)  # atomic on Windows and POSIX

    # ------------------------------------------------------------------
    # Records
    # ------------------------------------------------------------------

    def append(self, peer: str, text: str, mine: bool) -> dict:
        """Store one message.  Returns the record (empty dict if locked)."""
        if not self.enabled:
            return {}
        record = {
            "id": uuid.uuid4().hex,
            "peer": peer,
            "sender": self.user_id if mine else peer,
            "text": text,
            "mine": bool(mine),
            "ts": _now(),
        }
        self.messages.append(record)
        self.messages.sort(key=_sort_key)
        try:
            self.save()
        except Exception as e:
            print(f"[history] local save failed (message kept in memory): {e}")
        return record

    def merge(self, records: list[dict]) -> int:
        """Add records that aren't already present (by id).  Returns how many
        were genuinely new.  Used for Drive import; duplicates are expected
        because our own uploads come back down too."""
        if not self.enabled:
            return 0
        known = {m.get("id") for m in self.messages}
        added = 0
        for rec in records:
            rec = _clean_record(rec)
            if rec is None or rec["id"] in known:
                continue
            self.messages.append(rec)
            known.add(rec["id"])
            added += 1
        if added:
            self.messages.sort(key=_sort_key)
            try:
                self.save()
            except Exception as e:
                print(f"[history] save after import failed: {e}")
        return added

    def by_peer(self) -> dict[str, list[tuple]]:
        """History shaped for the existing UI: peer -> [(sender, text, mine)]."""
        out: dict[str, list[tuple]] = {}
        for rec in self.messages:
            out.setdefault(rec["peer"], []).append(
                (rec["sender"], rec["text"], rec["mine"])
            )
        return out

    # ------------------------------------------------------------------
    # Portable encrypted export (what Drive stores)
    # ------------------------------------------------------------------

    def reload_from_disk(self) -> int:
        """Re-derive the key after files were replaced by a restore."""
        if self._passphrase:
            self.unlock(self._passphrase)
        return len(self.load())

    def export_envelope(self) -> str:
        """The current on-disk envelope, ready to hand to another device."""
        if not self.enabled or not self.path.exists():
            return ""
        try:
            return self.path.read_text(encoding="utf-8")
        except Exception:
            return ""

    def merge_envelope(self, text: str) -> int:
        """Merge another device's envelope into this store. Returns the
        number of messages that were new, or -1 if the envelope could not
        be opened (wrong key or damaged)."""
        if not self.enabled or not text:
            return 0
        try:
            envelope = json.loads(text)
            remote = self._decrypt_envelope(envelope, self._key)
        except Exception as e:
            print(f"[history] could not merge remote history: {e}")
            return -1
        known = {m.get("id") for m in self.messages}
        added = 0
        for record in remote:
            rid = record.get("id")
            if not rid or rid in known:
                continue
            known.add(rid)
            self.messages.append(record)
            added += 1
        if added:
            self.messages.sort(key=_sort_key)
            self.save()
        return added

    def export_blob(self) -> str:
        """Serialize the whole history as one encrypted, self-contained
        envelope.  Returns '' when the store is locked."""
        if not self.enabled:
            return ""
        envelope = self._encrypt_envelope(self.messages, self._key, self._salt)
        envelope["user"] = self.user_id
        return json.dumps(envelope)

    def import_blob(self, blob: str) -> int:
        """Decrypt a blob produced by export_blob() (possibly on another PC)
        and merge it in.  Raises MessageStoreError on a passphrase mismatch
        or a file that isn't one of ours."""
        if not self.enabled:
            return 0
        try:
            envelope = json.loads(blob)
        except Exception as e:
            raise MessageStoreError(f"not a message backup file: {e}") from e

        if envelope.get("app") != APP_TAG or envelope.get("kind") != KIND:
            raise MessageStoreError("this file was not created by FlashChat")

        # The blob carries the salt it was encrypted with.  Usually that's our
        # own salt (our own upload coming back down); a file from another PC
        # has its own, so derive a second key from the same passphrase.
        try:
            salt = sw.unb64(envelope["salt"])
        except Exception as e:
            raise MessageStoreError("backup file is missing its salt") from e

        key = self._key_cache.get(salt)
        if key is None:
            if not self._passphrase:
                raise MessageStoreError("message history is locked")
            key, _ = sw.derive_vault_key(self._passphrase, salt=salt)
            self._key_cache[salt] = key

        records = self._decrypt_envelope(envelope, key)
        return self.merge(records)

    # ------------------------------------------------------------------
    # Portable account bundle (vault + keys + messages in one envelope)
    # ------------------------------------------------------------------

    def export_account(self, files: dict) -> str:
        """Seal every account file into a single encrypted envelope.

        ``files`` maps a file name to base64 bytes.  The result hides the
        names and the contents behind one Argon2id key, so a stolen backup
        is a single opaque blob.
        """
        if self._key is None or self._salt is None:
            return ""
        plaintext = json.dumps({
            "user_id": self.user_id,
            "exported_at": time.time(),
            "files": files,
        }).encode("utf-8")
        blob = sw.aead_encrypt(self._key, plaintext)
        return json.dumps({
            "app": APP_TAG,
            "kind": "account",
            "version": 1,
            "kdf": "argon2id",
            "salt": sw.b64(self._salt),
            "blob": sw.b64(blob),
        })

    def import_account(self, blob: str) -> dict:
        """Open an account bundle made here or on another device.

        The bundle carries its own salt, so a backup from a phone (different
        salt) still opens with the same passphrase.
        """
        if not self.enabled:
            raise MessageStoreError("message history is locked")
        try:
            envelope = json.loads(blob)
        except Exception as e:
            raise MessageStoreError(f"not a SEC backup file: {e}") from e
        if envelope.get("app") != APP_TAG or envelope.get("kind") != "account":
            if isinstance(envelope.get("files"), dict):
                # Phone backups made after an auto-login are not sealed in an
                # outer envelope; every file inside is already encrypted.
                return envelope
            raise MessageStoreError("that file is not a SEC account backup")
        try:
            salt = sw.unb64(envelope["salt"])
        except Exception as e:
            raise MessageStoreError("backup file is missing its salt") from e
        key = self._key_cache.get(salt)
        if key is None:
            if not self._passphrase:
                raise MessageStoreError(
                    "sign in with your passphrase to open a backup"
                )
            key, _ = sw.derive_vault_key(self._passphrase, salt=salt)
            self._key_cache[salt] = key
        try:
            plaintext = sw.aead_decrypt(key, sw.unb64(envelope["blob"]))
        except Exception as e:
            raise MessageStoreError(
                "could not open the backup (wrong passphrase, or it was modified)"
            ) from e
        payload = json.loads(plaintext.decode("utf-8"))
        if not isinstance(payload.get("files"), dict):
            raise MessageStoreError("backup contained no files")
        return payload

    # ------------------------------------------------------------------
    # Envelope internals
    # ------------------------------------------------------------------

    @staticmethod
    def _encrypt_envelope(messages: list[dict], key: bytes, salt: bytes) -> dict:
        plaintext = json.dumps({"messages": messages}).encode("utf-8")
        blob = sw.aead_encrypt(key, plaintext)
        return {
            "app": APP_TAG,
            "kind": KIND,
            "version": VERSION,
            "kdf": "shared" if not salt else "argon2id",
            "salt": sw.b64(salt or b""),
            "blob": sw.b64(blob),
        }

    @staticmethod
    def _decrypt_envelope(envelope: dict, key: bytes) -> list[dict]:
        if envelope.get("app") != APP_TAG or envelope.get("kind") != KIND:
            raise MessageStoreError("this file was not created by FlashChat")
        if int(envelope.get("version", 0)) > VERSION:
            raise MessageStoreError("this backup was made by a newer version of the app")
        try:
            blob = sw.unb64(envelope["blob"])
            plaintext = sw.aead_decrypt(key, blob)
        except Exception as e:
            raise MessageStoreError(
                "could not decrypt message history (wrong passphrase, "
                "or the file was modified)"
            ) from e
        payload = json.loads(plaintext.decode("utf-8"))
        raw = payload.get("messages", [])
        out = []
        for rec in raw:
            cleaned = _clean_record(rec)
            if cleaned is not None:
                out.append(cleaned)
        return out


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

def _now() -> float:
    return time.time()


def _sort_key(rec: dict):
    return (rec.get("ts") or 0.0, rec.get("id") or "")


def _clean_record(rec) -> dict | None:
    """Validate/coerce one record from disk or an import.  Anything that
    isn't shaped like a message is dropped rather than crashing a load."""
    if not isinstance(rec, dict):
        return None
    text = rec.get("text")
    peer = rec.get("peer")
    if not isinstance(text, str) or not isinstance(peer, str) or not peer:
        return None
    try:
        ts = float(rec.get("ts") or 0.0)
    except (TypeError, ValueError):
        ts = 0.0
    if ts > 100_000_000_000:
        ts /= 1000.0
    rid = rec.get("id")
    if not isinstance(rid, str) or not rid:
        # Older/foreign records may lack an id; derive a stable one so the
        # same record imported twice doesn't duplicate.
        rid = uuid.uuid5(uuid.NAMESPACE_URL, f"{peer}|{rec.get('sender')}|{ts}|{text}").hex
    return {
        "id": rid,
        "peer": peer,
        "sender": rec.get("sender") or peer,
        "text": text,
        "mine": bool(rec.get("mine")),
        "ts": ts,
    }
