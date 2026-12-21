"""
client-mobile/session.py

Backend session logic for the desktop GUI. Reuses the exact same
X3DH + Double Ratchet crypto engine that was tested end-to-end in the
CLI client -- this file just adds Qt-friendly callback hooks and the
social graph calls (search/contacts/groups/profile/presence).
"""

import asyncio
import json
import secrets
import uuid
from pathlib import Path

from nacl.public import PrivateKey
from nacl.exceptions import CryptoError

from crypto import keygen, recovery, sodium_wrapper as sw
from crypto import vault
from crypto.vault import Vault, VaultError
from crypto.ratchet import (
    RatchetState, x3dh_initiate, x3dh_respond,
    init_ratchet_sender, init_ratchet_receiver,
    encrypt_message, decrypt_message,
)
from network.ws_client import RelayClient
from crypto.session_persist import SessionStore
from crypto.avatar_store import AvatarStore

import os

if "ANDROID_PRIVATE" in os.environ:
    DATA_DIR = Path(os.environ["ANDROID_PRIVATE"]) / "privacy-messenger"
else:
    DATA_DIR = Path.home() / ".privacy-messenger"  # lets this file also run via `python main.py` on desktop for fast local testing
RELAY_URL = "wss://relay.flashchat.store"

# Control messages travel over the ordinary encrypted channel but must never
# show up as chat text.
AVATAR_CTRL_PREFIX = "\x00sec/avatar\x00"
GROUP_AVATAR_SALT = b"sec-group-photo-v1"
GROUP_AVATAR_INFO = b"sec group photo key"


def _safe_filename(user_id: str) -> str:
    return "".join(c for c in user_id if c.isalnum() or c in ("-", "_")) or "user"


BUILT_IN_AVATARS = ["default", "red_fox", "blue_wolf", "green_frog", "purple_owl",
                     "orange_cat", "teal_bear", "pink_bunny", "yellow_duck"]


async def _fetch_recovery(user_id: str, kind: str) -> dict:
    relay = RelayClient(RELAY_URL, user_id)
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    @relay.on("recovery")
    async def _(msg):
        if not fut.done():
            fut.set_result(msg)

    @relay.on("error")
    async def _(msg):
        if msg.get("reason") in ("no_recovery", "bad_recovery") and not fut.done():
            fut.set_exception(VaultError("that account has no recovery key on the server"))

    await relay.connect()
    try:
        await relay.get_recovery(user_id, kind)
        return await asyncio.wait_for(fut, 20)
    finally:
        await relay.close()


async def recover_with_phrase(user_id: str, phrase: str, new_password: str) -> None:
    """Reset with the twelve-word key. Uses the local copy when it exists,
    otherwise the sealed copy the account stored on the relay, so a brand
    new device can get back in."""
    if not new_password or len(new_password) < 4:
        raise VaultError("choose a longer password")
    safe = _safe_filename(user_id)
    local = DATA_DIR / f"{safe}_recovery.json"
    if local.exists():
        payload = json.loads(local.read_text())
    else:
        data = await _fetch_recovery(user_id, "phrase")
        payload = {"salt": data["salt"], "blob": data["sealed"]}
    try:
        bundle = recovery.open_sealed(payload, phrase)
    except ValueError as exc:
        raise VaultError(str(exc))
    Vault(DATA_DIR / f"{safe}_vault.json").create(new_password, bundle)


async def fetch_two_step(user_id: str) -> dict:
    """Ask the relay for an account's sealed 4-word bundle (ciphertext only)."""
    relay = RelayClient(RELAY_URL, user_id)
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    @relay.on("recovery")
    async def _(msg):
        if not fut.done():
            fut.set_result(msg)

    @relay.on("error")
    async def _(msg):
        if msg.get("reason") in ("no_recovery", "bad_recovery") and not fut.done():
            fut.set_exception(VaultError("that account has no two-step key on the server"))

    await relay.connect()
    try:
        await relay.get_recovery(user_id, "two_step")
        return await asyncio.wait_for(fut, 20)
    finally:
        await relay.close()


async def recover_with_two_step(user_id: str, phrase: str, new_password: str) -> None:
    if not new_password or len(new_password) < 4:
        raise VaultError("choose a longer password")
    data = await fetch_two_step(user_id)
    try:
        bundle = recovery.open_bound(
            {"salt": data["salt"], "blob": data["sealed"]}, phrase, user_id)
    except ValueError as exc:
        raise VaultError(str(exc))
    safe = _safe_filename(user_id)
    Vault(DATA_DIR / f"{safe}_vault.json").create(new_password, bundle)


def recover_account(user_id: str, phrase: str, new_password: str) -> None:
    """Re-wrap an account's key bundle under a new password using the
    twelve-word recovery key. The identity keys do not change, so the relay
    and contacts see the same account."""
    safe = _safe_filename(user_id)
    path = DATA_DIR / f"{safe}_recovery.json"
    if not path.exists():
        raise VaultError("there is no recovery key for that account on this device")
    if not new_password or len(new_password) < 4:
        raise VaultError("choose a longer password")
    payload = json.loads(path.read_text())
    try:
        bundle = recovery.open_sealed(payload, phrase)
    except ValueError as exc:
        raise VaultError(str(exc))
    target = Vault(DATA_DIR / f"{safe}_vault.json")
    target.create(new_password, bundle)
    path.write_text(json.dumps(recovery.seal(bundle, phrase)))


class GuiSession:
    """
    Callback hooks the GUI should set (all optional, all called from the
    Qt/asyncio event loop so it's safe to touch widgets directly):

      on_message(peer_id, text, mine: bool)
      on_group_message(group_id, sender_id, text)
      on_session_established(peer_id)
      on_presence(user_id, online: bool)
      on_search_results(results: list[dict])
      on_contacts_list(contacts: list[dict])
      on_contact_added(contact: dict, online: bool)
      on_group_created(group: dict)
      on_group_joined(group: dict, members: list[str])
      on_group_member_joined(group_id, user_id)
      on_groups_list(groups: list[dict])
      on_rtc_signal(kind: str, from_user: str, payload: str)
      on_error(reason: str)
    """

    def __init__(self, user_id: str, is_anonymous: bool = False):
        self.user_id = user_id
        self.is_anonymous = is_anonymous
        self.device_id: str | None = None
        safe = _safe_filename(user_id)
        self.vault_path = DATA_DIR / f"{safe}_vault.json"
        self.recovery_path = DATA_DIR / f"{safe}_recovery.json"
        self.device_id_path = DATA_DIR / f"{safe}_device_id.txt"
        self.vault = Vault(self.vault_path)
        self.session_store = SessionStore(
            DATA_DIR / f"{safe}_sessions.json",
            DATA_DIR / f"{safe}_sessions_salt.bin",
        )
        self.avatar_store = AvatarStore(
            DATA_DIR / f"{safe}_avatar_keys.json",
            DATA_DIR / "avatar_cache",
            user_id,
        )
        self.group_tokens: dict[str, str] = {}
        self._avatar_upload_future: asyncio.Future | None = None
        self._group_avatar_future: asyncio.Future | None = None
        self.private_keys: dict | None = None
        self.new_recovery_phrase: str = ""
        self.new_two_step_phrase: str = ""
        self._recovery_future = None
        self._recovery_set_future = None
        self.relay: RelayClient | None = None
        # Kept for encrypted backups; never written to disk in plain form.
        self.login_passphrase = ""
        self.sessions: dict[str, RatchetState] = {}
        self._bundle_futures: dict[str, asyncio.Future] = {}

        # GUI hooks -- set these from the GUI layer
        self.on_message = None
        self.on_group_message = None
        self.on_session_established = None
        self.on_presence = None
        self.on_search_results = None
        self.on_contacts_list = None
        self.on_contact_added = None
        self.on_group_created = None
        self.on_group_joined = None
        self.on_group_member_joined = None
        self.on_groups_list = None
        self.on_rtc_signal = None
        self.on_error = None
        self.on_session_reset = None  # called with peer_id when a stale session (ours or theirs) gets dropped
        self.on_reset_prompt = None    # called with the server's message
        self.on_avatar = None          # called with (user_id, path|None)
        self.on_group_avatar = None    # called with (group_id, path|None)
        self.on_group_left = None      # called with group_id
        self.on_group_member_left = None  # called with (group_id, user_id)
        self.on_contact_removed = None    # called with user id
        self.on_friend_requests = None    # called with (incoming, outgoing)
        self.on_friend_event = None       # called with (kind, user_id)
        self._friend_ids: set[str] = set()
        self._avatar_key_b64: str | None = None
        self._legacy_avatar_key_b64: str | None = None

    # ---------- identity ----------

    def setup_new_identity(self, passphrase: str | None):
        bundle = keygen.bootstrap_new_device()
        self.login_passphrase = passphrase or ""
        if not self.is_anonymous:
            self.vault.create(passphrase, bundle["private_bundle"])
            self.session_store.unlock(passphrase)
            phrase = recovery.new_phrase()
            self.recovery_path.write_text(json.dumps(
                recovery.seal(bundle["private_bundle"], phrase)))
            self.new_recovery_phrase = phrase
        self.private_keys = bundle["private_bundle"]
        self._unlock_avatar_store()
        return bundle["public_registration"]

    def change_password(self, old_password: str, new_password: str) -> None:
        """Re-wrap the vault and the session store under a new password.

        The identity keys do not change, so contacts and the relay see the
        same account; only the local wrapping key moves."""
        if not new_password or len(new_password) < 4:
            raise VaultError("choose a longer password")
        if self.is_anonymous:
            raise VaultError("this account has no password")
        bundle = self.vault.unlock(old_password)
        sessions = self.session_store.load()
        self.vault.create(new_password, bundle)
        self.session_store.unlock(new_password)
        self.session_store.save(sessions)
        self.login_passphrase = new_password
        try:
            if self.vault.has_remember_me():
                platform = vault.current_platform()
                self.vault.save_remember_me(platform)
                self.session_store.save_remember_me(platform)
        except Exception as exc:
            print(f"[session] could not refresh the saved sign-in: {exc}")

    async def _store_recovery(self, kind: str, payload: dict) -> None:
        loop = asyncio.get_running_loop()
        self._recovery_set_future = loop.create_future()
        await self.relay.set_recovery(kind, payload["salt"], payload["blob"])
        msg = await asyncio.wait_for(self._recovery_set_future, 20)
        self._recovery_set_future = None
        if msg.get("type") == "error":
            raise VaultError(msg.get("message") or "the relay refused the recovery key")

    async def upload_recovery_keys(self) -> None:
        """Seal the unlocked bundle under both keys and store them on the
        relay: the 12-word one (rotatable) and the permanent 14-word one."""
        if not self.private_keys or self.is_anonymous:
            raise VaultError("recovery keys need a password-protected account")

        phrase = self.new_recovery_phrase or recovery.new_phrase()
        await self._store_recovery("phrase", recovery.seal(self.private_keys, phrase))
        self.new_recovery_phrase = phrase

        two_step = recovery.new_short_phrase()
        await self._store_recovery(
            "two_step",
            recovery.seal_bound(self.private_keys, two_step, self.user_id),
        )
        self.new_two_step_phrase = two_step

    def create_recovery_key(self) -> str:
        """(Re)seal the unlocked bundle under a fresh twelve-word key. Used by
        accounts that existed before recovery keys were introduced, and to
        rotate a key that was lost."""
        if not self.private_keys or self.is_anonymous:
            raise VaultError("recovery keys need a password-protected account")
        phrase = recovery.new_phrase()
        payload = recovery.seal(self.private_keys, phrase)
        self.recovery_path.write_text(json.dumps(payload))
        self.new_recovery_phrase = phrase
        try:
            if self.relay and self.relay.ws:
                asyncio.ensure_future(self._store_recovery("phrase", payload))
        except Exception as exc:
            print(f"[session] could not update the server copy of the key: {exc}")
        return phrase

    def unlock_existing_identity(self, passphrase: str, remember_me: bool = False):
        self.private_keys = self.vault.unlock(passphrase)
        self.login_passphrase = passphrase
        self.session_store.unlock(passphrase)
        self._unlock_avatar_store()
        if remember_me:
            platform = vault.current_platform()
            self.vault.save_remember_me(platform)
            self.session_store.save_remember_me(platform)

    def _unlock_avatar_store(self):
        if not self.private_keys:
            return
        try:
            self.avatar_store.unlock(sw.unb64(self.private_keys["identity_x25519_private"]))
            self._avatar_key_b64 = sw.b64(sw.hkdf(
                sw.unb64(self.private_keys["identity_x25519_private"]),
                b"sec-avatar", b"avatar-v1", 32,
            ))
        except Exception as exc:
            print(f"[session] avatar store unavailable: {exc}")

    def has_remembered_login(self) -> bool:
        return self.vault.has_remember_me()

    def try_auto_login(self) -> bool:
        """Call at startup before showing the login screen. Returns True
        and populates self.private_keys if a hardware-keystore-backed
        auto-unlock succeeds; False means show the passphrase screen as
        normal (nothing was left in a half-logged-in state)."""
        platform = vault.current_platform()
        bundle = self.vault.try_auto_unlock(platform)
        if bundle is None:
            return False
        self.private_keys = bundle
        self._unlock_avatar_store()
        session_bundle = self.session_store.try_auto_unlock(platform)
        if session_bundle is not None:
            self.sessions.update(session_bundle)
        return True

    def logout(self):
        """Wipes the remember-me blobs so the next launch requires the
        passphrase again. Does NOT delete the vault/sessions themselves --
        those still unlock normally with the passphrase."""
        self.vault.clear_remember_me()
        self.session_store.clear_remember_me()
        self.private_keys = None

    def load_device_id(self):
        if self.device_id_path.exists() and not self.is_anonymous:
            return self.device_id_path.read_text().strip()
        return None

    def save_device_id(self, device_id: str):
        self.device_id = device_id
        if not self.is_anonymous:
            self.device_id_path.parent.mkdir(parents=True, exist_ok=True)
            self.device_id_path.write_text(device_id)

    def my_identity_x25519_pub_b64(self) -> str:
        priv = sw.unb64(self.private_keys["identity_x25519_private"])
        return sw.b64(bytes(PrivateKey(priv).public_key))

    def rebuild_public_registration(self) -> dict:
        from nacl.signing import SigningKey
        pk = self.private_keys
        ed_sk = SigningKey(sw.unb64(pk["identity_ed25519_private"]))
        return {
            "identity_pubkey": self.my_identity_x25519_pub_b64(),
            "identity_ed25519_pubkey": sw.b64(bytes(ed_sk.verify_key)),
            "signed_prekey": pk["signed_prekey_public"],
            "signed_prekey_sig": sw.b64(sw.sign(sw.unb64(pk["identity_ed25519_private"]), sw.unb64(pk["signed_prekey_public"]))),
            "one_time_prekeys": pk.get("one_time_prekeys_public", []),
        }

    # ---------- networking ----------

    async def connect(self):
        self.sessions.update(self.session_store.load())
        self.relay = RelayClient(RELAY_URL, self.user_id)
        self.relay.on_reconnect = self._after_reconnect

        @self.relay.on("incoming_message")
        async def _(msg):
            await self._handle_incoming_envelope(msg["envelope"])

        @self.relay.on("prekey_bundle")
        async def _(msg):
            bundle = msg["bundle"]
            fut = self._bundle_futures.pop(bundle["user_id"], None)
            if fut and not fut.done():
                fut.set_result(bundle)

        @self.relay.on("presence_online")
        async def _(msg):
            if self.on_presence:
                self.on_presence(msg["user_id"], True)

        @self.relay.on("presence_offline")
        async def _(msg):
            if self.on_presence:
                self.on_presence(msg["user_id"], False)

        @self.relay.on("search_results")
        async def _(msg):
            if self.on_search_results:
                self.on_search_results(msg["results"])

        @self.relay.on("contacts_list")
        async def _(msg):
            contacts = msg.get("contacts") or []
            old_friends = set(self._friend_ids)
            self._friend_ids = {
                c.get("id") for c in contacts if isinstance(c, dict) and c.get("id")
            }
            # Friendships removed while this device was offline must also drop
            # the cached picture so non-friends never show a profile photo.
            for gone in old_friends - self._friend_ids:
                if gone and self.avatar_store.peer(gone):
                    self.avatar_store.clear_peer(gone)
                    self.avatar_store.clear_picture(gone)
                    self.avatar_store.save()
                    if self.on_avatar:
                        self.on_avatar(gone, None)
            if self.on_contacts_list:
                self.on_contacts_list(contacts)
            if self.on_friend_requests:
                self.on_friend_requests(
                    list(msg.get("incoming_requests") or []),
                    list(msg.get("outgoing_requests") or []),
                )
            me = msg.get("me")
            if isinstance(me, dict):
                self._apply_self_profile(me)
            for new_friend in self._friend_ids - old_friends:
                asyncio.ensure_future(self._share_avatar_key(new_friend))
            # Only accepted friends' pictures are checked, and only when the
            # server reports a version different from the cached one.
            for c in contacts:
                if not isinstance(c, dict):
                    continue
                uid = c.get("id")
                ver = int(c.get("avatar_version") or 0)
                if not uid or ver <= 0:
                    continue
                entry = self.avatar_store.peer(uid)
                if (entry and int(entry.get("version") or 0) == ver
                        and self.avatar_store.picture_path(uid)):
                    continue
                asyncio.ensure_future(self.request_avatar(uid))

        @self.relay.on("contact_added")
        async def _(msg):
            if self.on_contact_added:
                self.on_contact_added(msg["contact"], msg["online"])

        @self.relay.on("contact_removed")
        async def _(msg):
            contact_id = msg.get("contact_id") or ""
            self._friend_ids.discard(contact_id)
            if self.avatar_store.peer(contact_id):
                self.avatar_store.clear_peer(contact_id)
                self.avatar_store.clear_picture(contact_id)
                self.avatar_store.save()
                if self.on_avatar:
                    self.on_avatar(contact_id, None)
            if self.on_contact_removed:
                self.on_contact_removed(contact_id)

        async def _friend_event(kind, msg):
            if self.on_friend_event:
                target = (msg.get("user_id") or msg.get("from_user")
                          or msg.get("to_user") or "")
                self.on_friend_event(kind, target)

        @self.relay.on("friend_request")
        async def _(msg):
            await _friend_event("request", msg)

        @self.relay.on("friend_request_sent")
        async def _(msg):
            await _friend_event("sent", msg)

        @self.relay.on("friend_request_accepted")
        async def _(msg):
            await _friend_event("accepted", msg)

        @self.relay.on("friend_request_declined")
        async def _(msg):
            await _friend_event("declined", msg)

        @self.relay.on("friend_request_result")
        async def _(msg):
            await _friend_event("refresh", msg)

        @self.relay.on("profile_refresh")
        async def _(msg):
            await _friend_event("refresh", msg)

        @self.relay.on("group_created")
        async def _(msg):
            self._remember_group_token(msg["group"])
            if self.on_group_created:
                self.on_group_created(msg["group"])

        @self.relay.on("group_joined")
        async def _(msg):
            self._remember_group_token(msg["group"])
            if self.on_group_joined:
                self.on_group_joined(msg["group"], msg["members"])

        @self.relay.on("group_added")
        async def _(msg):
            self._remember_group_token(msg["group"])
            if self.on_group_joined:
                self.on_group_joined(msg["group"], msg.get("members") or [])

        @self.relay.on("group_member_joined")
        async def _(msg):
            if self.on_group_member_joined:
                self.on_group_member_joined(msg["group_id"], msg["user_id"])

        @self.relay.on("group_member_left")
        async def _(msg):
            if self.on_group_member_left:
                self.on_group_member_left(msg["group_id"], msg["user_id"])

        @self.relay.on("group_left")
        async def _(msg):
            group_id = msg.get("group_id") or ""
            print(f"[session] left group {group_id}")
            self.group_tokens.pop(group_id, None)
            self._clear_group_picture(group_id)
            if self.on_group_left:
                self.on_group_left(group_id)

        @self.relay.on("group_avatar_changed")
        async def _(msg):
            group_id = msg.get("group_id") or ""
            version = int(msg.get("version") or 0)
            if version <= 0:
                self._clear_group_picture(group_id)
                if self.on_group_avatar:
                    self.on_group_avatar(group_id, None)
                return
            asyncio.ensure_future(self.request_group_avatar(group_id))

        @self.relay.on("group_avatar_blob")
        async def _(msg):
            await self._handle_group_avatar_blob(msg)

        @self.relay.on("groups_list")
        async def _(msg):
            for group in msg["groups"]:
                self._remember_group_token(group)
            if self.on_groups_list:
                self.on_groups_list(msg["groups"])
            for group in msg["groups"]:
                if int(group.get("avatar_version") or 0) > 0:
                    asyncio.ensure_future(self.request_group_avatar(group["id"]))

        @self.relay.on("avatar_blob")
        async def _(msg):
            await self._handle_avatar_blob(msg)

        @self.relay.on("avatar_changed")
        async def _(msg):
            await self._handle_avatar_changed(msg)

        @self.relay.on("avatar_uploaded")
        async def _(msg):
            fut = self._avatar_upload_future
            if fut is not None and not fut.done():
                fut.set_result(int(msg.get("version") or 0))

        @self.relay.on("group_avatar_uploaded")
        async def _(msg):
            fut = self._group_avatar_future
            if fut is not None and not fut.done():
                fut.set_result((
                    msg.get("group_id") or "",
                    int(msg.get("version") or 0),
                ))

        @self.relay.on("rtc_offer")
        async def _(msg):
            if self.on_rtc_signal:
                self.on_rtc_signal("offer", msg["from_user"], msg["payload"])

        @self.relay.on("rtc_answer")
        async def _(msg):
            if self.on_rtc_signal:
                self.on_rtc_signal("answer", msg["from_user"], msg["payload"])

        @self.relay.on("rtc_ice_candidate")
        async def _(msg):
            if self.on_rtc_signal:
                self.on_rtc_signal("ice", msg["from_user"], msg["payload"])

        @self.relay.on("recovery_set")
        async def _(msg):
            fut = self._recovery_set_future
            if fut is not None and not fut.done():
                fut.set_result(msg)

        @self.relay.on("recovery")
        async def _(msg):
            fut = self._recovery_future
            if fut is not None and not fut.done():
                fut.set_result(msg)

        @self.relay.on("reset_prompt")
        async def _(msg):
            if self.on_reset_prompt:
                self.on_reset_prompt(msg.get("message", ""))

        @self.relay.on("session_reset")
        async def _(msg):
            peer_id = msg["from_user"]
            if peer_id in self.sessions:
                del self.sessions[peer_id]
                self.session_store.save(self.sessions)
                print(f"[session] dropped stale ratchet session with {peer_id} (they requested a reset)")
            if self.on_session_reset:
                self.on_session_reset(peer_id)

        @self.relay.on("error")
        async def _(msg):
            reason = msg.get("reason", "unknown error")
            for fut in self._bundle_futures.values():
                if not fut.done():
                    fut.set_exception(RuntimeError(reason))
            self._bundle_futures.clear()
            for fut in (self._avatar_upload_future, self._group_avatar_future):
                if fut is not None and not fut.done():
                    fut.set_exception(RuntimeError(reason))
            if self.on_error:
                self.on_error(msg.get("message") or reason)

        await self.relay.connect(is_anonymous=self.is_anonymous)

    async def _after_reconnect(self):
        """The relay forgets nothing, but a fresh socket should re-announce
        this device so bundles always point at the copy that is online."""
        try:
            await self.register(self.rebuild_public_registration())
        except Exception as exc:
            print(f"[session] re-register after reconnect failed: {exc}")

    async def register(self, public_registration: dict):
        got_response = asyncio.get_event_loop().create_future()

        @self.relay.on("registered")
        async def _(msg):
            if not got_response.done():
                got_response.set_result(msg["device_id"])

        await self.relay.register_device(public_registration)
        device_id = await asyncio.wait_for(got_response, timeout=10)
        self.save_device_id(device_id)

    # ---------- X3DH session bootstrap ----------

    async def start_session(self, peer_user_id: str) -> dict:
        bundle = await self._fetch_bundle(peer_user_id)
        valid = sw.verify(
            sw.unb64(bundle["identity_ed25519_pubkey"]),
            sw.unb64(bundle["signed_prekey"]),
            sw.unb64(bundle["signed_prekey_sig"]),
        )
        if not valid:
            raise RuntimeError(f"SECURITY: signed prekey signature invalid for {peer_user_id} -- possible MITM")

        my_identity_priv = sw.unb64(self.private_keys["identity_x25519_private"])
        ephemeral_priv, ephemeral_pub = sw.generate_x25519_keypair()

        root_key = x3dh_initiate(
            my_identity_priv=my_identity_priv,
            my_ephemeral_priv=ephemeral_priv,
            their_identity_pub=sw.unb64(bundle["identity_pubkey"]),
            their_signed_prekey_pub=sw.unb64(bundle["signed_prekey"]),
            their_one_time_prekey_pub=sw.unb64(bundle["one_time_prekey"]) if bundle.get("one_time_prekey") else None,
        )
        state = init_ratchet_sender(root_key, sw.unb64(bundle["signed_prekey"]))
        self.sessions[peer_user_id] = state
        self.session_store.save(self.sessions)

        return {
            "x3dh_ephemeral_pub": sw.b64(ephemeral_pub),
            "sender_identity_pub": self.my_identity_x25519_pub_b64(),
            "one_time_prekey_used": bundle.get("one_time_prekey"),
            "peer_device_id": bundle["device_id"],
        }

    async def _fetch_bundle(self, peer_user_id: str) -> dict:
        """Ask the relay for the peer's keys, retrying a couple of times: a
        single lost reply used to surface as a failed send."""
        last = None
        for attempt in range(3):
            fut = asyncio.get_event_loop().create_future()
            self._bundle_futures[peer_user_id] = fut
            try:
                await self.relay.fetch_prekey_bundle(peer_user_id)
                return await asyncio.wait_for(fut, timeout=5)
            except Exception as e:
                last = e
                print(f"[session] key fetch for {peer_user_id} failed "
                      f"(attempt {attempt + 1}/3): {e}")
                await asyncio.sleep(0.5 * (attempt + 1))
            finally:
                if self._bundle_futures.get(peer_user_id) is fut:
                    del self._bundle_futures[peer_user_id]
        raise RuntimeError(f"no answer from the relay: {last}")

    def _bootstrap_receiver_session(self, sender_identity_pub_b64, sender_ephemeral_pub_b64, one_time_prekey_used_b64):
        my_identity_priv = sw.unb64(self.private_keys["identity_x25519_private"])
        my_signed_prekey_priv = sw.unb64(self.private_keys["signed_prekey_private"])
        my_signed_prekey_pub = sw.unb64(self.private_keys["signed_prekey_public"])

        my_one_time_priv = None
        if one_time_prekey_used_b64:
            pub_list = self.private_keys.get("one_time_prekeys_public", [])
            priv_list = self.private_keys.get("one_time_prekeys_private", [])
            for pub_b64, priv_b64 in zip(pub_list, priv_list):
                if pub_b64 == one_time_prekey_used_b64:
                    my_one_time_priv = sw.unb64(priv_b64)
                    break

        root_key = x3dh_respond(
            my_identity_priv=my_identity_priv,
            my_signed_prekey_priv=my_signed_prekey_priv,
            my_one_time_prekey_priv=my_one_time_priv,
            their_identity_pub=sw.unb64(sender_identity_pub_b64),
            their_ephemeral_pub=sw.unb64(sender_ephemeral_pub_b64),
        )
        return init_ratchet_receiver(root_key, my_signed_prekey_priv, my_signed_prekey_pub)

    # ---------- send / receive ----------

    async def send_message(self, peer_user_id: str, plaintext: str, x3dh_init: dict | None = None):
        state = self.sessions.get(peer_user_id)
        if state is None:
            raise RuntimeError(f"no session with {peer_user_id}")

        ratchet_header, ciphertext = encrypt_message(state, plaintext.encode("utf-8"))
        header_payload = {"ratchet_header": ratchet_header}
        is_prekey_message = x3dh_init is not None
        if is_prekey_message:
            header_payload["x3dh_init"] = x3dh_init

        envelope = {
            "envelope_id": uuid.uuid4().hex,
            "sender_id": self.user_id,
            "recipient_id": peer_user_id,
            "sender_device_id": self.device_id or "unknown",
            "recipient_device_id": x3dh_init["peer_device_id"] if x3dh_init else "unknown",
            "ciphertext": sw.b64(ciphertext),
            "header": json.dumps(header_payload),
            "is_prekey_message": is_prekey_message,
        }
        await self.relay.send_envelope(envelope)
        self.session_store.save(self.sessions)

    async def send_to_peer(self, peer_user_id: str, text: str):
        """High-level helper: bootstraps a session automatically if needed."""
        if peer_user_id not in self.sessions:
            x3dh_init = await self.start_session(peer_user_id)
            await self.send_message(peer_user_id, text, x3dh_init=x3dh_init)
        else:
            await self.send_message(peer_user_id, text)
        if self.on_message:
            self.on_message(peer_user_id, text, True)
        if self.avatar_store.mine():
            asyncio.ensure_future(self._share_avatar_key(peer_user_id))

    async def _handle_incoming_envelope(self, envelope: dict):
        peer_id = envelope["sender_id"]
        header_payload = json.loads(envelope["header"])
        ciphertext = sw.unb64(envelope["ciphertext"])

        state = self.sessions.get(peer_id)
        if state is None:
            if not envelope.get("is_prekey_message") or "x3dh_init" not in header_payload:
                return
            init = header_payload["x3dh_init"]
            state = self._bootstrap_receiver_session(
                init["sender_identity_pub"], init["x3dh_ephemeral_pub"], init.get("one_time_prekey_used"),
            )
            self.sessions[peer_id] = state
            if self.on_session_established:
                self.on_session_established(peer_id)

        plaintext = None
        try:
            plaintext = decrypt_message(state, header_payload["ratchet_header"], ciphertext)
        except CryptoError:
            # Almost always means our cached ratchet session with this peer
            # is stale relative to what they're actually encrypting with
            # (e.g. one of us recreated an account, or hit a bug earlier in
            # this project's history) -- the message itself is unrecoverable,
            # but we can stop this from happening to every future message.
            # Drop our side, and tell them to drop theirs too, so the next
            # message either of us sends re-triggers a clean X3DH handshake
            # instead of reusing the broken keys forever.
            print(f"[session] decrypt failed for a message from {peer_id} -- "
                  f"dropping the (apparently stale) cached session and asking them to reset theirs too")
            self.sessions.pop(peer_id, None)
            self.session_store.save(self.sessions)
            try:
                await self.relay.ack(envelope["envelope_id"])  # can never decrypt this one even with a fresh session (forward secrecy) -- ack it so it stops re-queueing forever
            except Exception:
                pass
            try:
                await self.relay.send_session_reset(peer_id)
            except Exception as e:
                print(f"[session] couldn't notify {peer_id} of the reset (they may be offline): {e}")
            if self.on_session_reset:
                self.on_session_reset(peer_id)
            return

        await self.relay.ack(envelope["envelope_id"])
        self.session_store.save(self.sessions)
        text = plaintext.decode("utf-8")
        if text.startswith(AVATAR_CTRL_PREFIX):
            await self._handle_avatar_control(peer_id, text[len(AVATAR_CTRL_PREFIX):])
            return
        if self.on_message:
            self.on_message(peer_id, text, False)

    # ---------- social graph passthroughs ----------

    async def search_users(self, query: str):
        await self.relay.search_users(query)

    async def add_contact(self, contact_id: str):
        await self.relay.add_contact(contact_id)

    async def accept_friend_request(self, user_id: str):
        await self.relay.accept_friend_request(user_id)

    async def decline_friend_request(self, user_id: str):
        await self.relay.decline_friend_request(user_id)

    async def list_contacts(self):
        await self.relay.list_contacts()

    async def update_profile(self, bio: str = None, avatar_id: str = None):
        await self.relay.update_profile(bio=None, avatar_id=avatar_id)

    async def create_group(self, name: str):
        await self.relay.create_group(name)

    async def join_group(self, invite_token: str):
        await self.relay.join_group(invite_token)

    async def list_groups(self):
        await self.relay.list_groups()

    async def add_group_member(self, group_id: str, user_id: str):
        await self.relay.add_group_member(group_id, user_id)

    async def leave_group(self, group_id: str):
        await self.relay.leave_group(group_id)

    # ---------- custom profile picture ----------

    async def set_my_avatar(self, image_bytes: bytes) -> int:
        """Encrypt the picture with a fresh random key, upload only the
        ciphertext, then hand the key to contacts over the ratchet."""
        if not image_bytes:
            raise RuntimeError("empty picture")
        if len(image_bytes) > 1024 * 1024:
            raise RuntimeError("picture is too large (max 1 MB)")
        if not self.avatar_store.unlocked:
            raise RuntimeError("avatar storage is locked; sign in again")

        if not self._avatar_key_b64:
            raise RuntimeError("avatar key is not ready; sign in again")
        key = sw.unb64(self._avatar_key_b64)
        blob = sw.aead_encrypt(key, image_bytes, aad=self.user_id.encode("utf-8"))

        loop = asyncio.get_event_loop()
        self._avatar_upload_future = loop.create_future()
        await self.relay.upload_avatar(sw.b64(blob))
        version = await asyncio.wait_for(self._avatar_upload_future, timeout=20)
        if version <= 0:
            raise RuntimeError("the server rejected the picture")

        self.avatar_store.set_mine(self._avatar_key_b64, version)
        self.avatar_store.store_picture(image_bytes)
        self.avatar_store.save()
        self._legacy_avatar_key_b64 = None
        if self.on_avatar:
            self.on_avatar(self.user_id, str(self.avatar_store.cache_path()))
        await self._broadcast_avatar_key()
        return version

    async def remove_my_avatar(self):
        await self.relay.remove_avatar()
        self.avatar_store.set_mine(None, 0)
        self.avatar_store.clear_picture()
        self.avatar_store.save()
        if self.on_avatar:
            self.on_avatar(self.user_id, None)
        await self._broadcast_avatar_key()

    def my_avatar_path(self) -> str | None:
        path = self.avatar_store.picture_path()
        return str(path) if path else None

    def cached_avatar_paths(self) -> dict[str, str]:
        found = {}
        for peer in self.avatar_store.peer_ids():
            path = self.avatar_store.picture_path(peer)
            if path:
                found[peer] = str(path)
        return found

    async def request_avatar(self, peer_user_id: str):
        if self.relay is None or not self.avatar_store.unlocked:
            return
        if peer_user_id == self.user_id:
            if not self.avatar_store.mine() and not self._avatar_key_b64:
                return
        elif peer_user_id not in self._friend_ids or not self.avatar_store.peer(peer_user_id):
            return
        await self.relay.fetch_avatar(peer_user_id)

    def _apply_self_profile(self, me: dict):
        if not self.avatar_store.unlocked or not self._avatar_key_b64:
            return
        version = int(me.get("avatar_version") or 0)
        mine = self.avatar_store.mine() or {}
        mine_version = int(mine.get("version") or 0)
        old_key = mine.get("key")
        if version <= 0:
            if mine or self.avatar_store.picture_path():
                self.avatar_store.set_mine(self._avatar_key_b64, 0)
                self.avatar_store.clear_picture()
                self.avatar_store.save()
                if self.on_avatar:
                    self.on_avatar(self.user_id, None)
            return
        key_changed = bool(old_key and old_key != self._avatar_key_b64)
        if key_changed:
            self._legacy_avatar_key_b64 = old_key
        if (key_changed or mine_version != version
                or not self.avatar_store.picture_path()):
            self.avatar_store.set_mine(self._avatar_key_b64, version)
            self.avatar_store.save()
            asyncio.ensure_future(self.request_avatar(self.user_id))

    async def _share_avatar_key(self, peer_user_id: str):
        if self.relay is None or not self.avatar_store.unlocked:
            return
        mine = self.avatar_store.mine()
        version = int(mine.get("version") or 0) if mine else 0
        key = self._avatar_key_b64 if version > 0 else None
        payload = {"k": key, "v": version}
        try:
            await self._send_control(peer_user_id, AVATAR_CTRL_PREFIX + json.dumps(payload))
        except Exception as e:
            print(f"[session] couldn't share avatar key with {peer_user_id}: {e}")

    async def _broadcast_avatar_key(self):
        for peer in list(self._friend_ids):
            await self._share_avatar_key(peer)

    async def _send_control(self, peer_user_id: str, text: str):
        """Like send_to_peer but invisible to the chat UI."""
        if peer_user_id not in self.sessions:
            x3dh_init = await self.start_session(peer_user_id)
            await self.send_message(peer_user_id, text, x3dh_init=x3dh_init)
        else:
            await self.send_message(peer_user_id, text)

    async def _handle_avatar_control(self, peer_id: str, payload: str):
        try:
            data = json.loads(payload)
            version = int(data.get("v") or 0)
        except Exception:
            return
        key_b64 = data.get("k")
        if not key_b64 or version <= 0:
            self.avatar_store.clear_peer(peer_id)
            self.avatar_store.clear_picture(peer_id)
            self.avatar_store.save()
            if self.on_avatar:
                self.on_avatar(peer_id, None)
            return
        self.avatar_store.set_peer(peer_id, key_b64, version)
        self.avatar_store.save()
        await self.request_avatar(peer_id)

    async def _handle_avatar_blob(self, msg: dict):
        peer_id = msg.get("user_id")
        if not peer_id or msg.get("denied"):
            return
        version = int(msg.get("version") or 0)
        if peer_id == self.user_id:
            if version <= 0:
                self.avatar_store.set_mine(self._avatar_key_b64, 0)
                self.avatar_store.clear_picture()
                self.avatar_store.save()
                if self.on_avatar:
                    self.on_avatar(peer_id, None)
                return
            blob_b64 = msg.get("blob")
            if not blob_b64:
                return
            candidates = []
            mine = self.avatar_store.mine() or {}
            if mine.get("key"):
                candidates.append(("current", mine["key"]))
            if self._avatar_key_b64 and self._avatar_key_b64 not in [k for _, k in candidates]:
                candidates.append(("current", self._avatar_key_b64))
            if self._legacy_avatar_key_b64 and self._legacy_avatar_key_b64 not in [k for _, k in candidates]:
                candidates.append(("legacy", self._legacy_avatar_key_b64))
            data = None
            used_legacy = False
            for label, key_b64 in candidates:
                try:
                    data = sw.aead_decrypt(
                        sw.unb64(key_b64), sw.unb64(blob_b64), aad=peer_id.encode("utf-8")
                    )
                    used_legacy = label == "legacy"
                    break
                except CryptoError:
                    continue
            if data is None:
                return
            self.avatar_store.set_mine(self._avatar_key_b64 or mine.get("key"), version)
            self.avatar_store.save()
            path = self.avatar_store.store_picture(data)
            if self.on_avatar:
                self.on_avatar(peer_id, str(path))
            if used_legacy:
                asyncio.ensure_future(self.set_my_avatar(data))
            return
        if peer_id not in self._friend_ids:
            return
        if version <= 0:
            self.avatar_store.clear_peer(peer_id)
            self.avatar_store.clear_picture(peer_id)
            self.avatar_store.save()
            if self.on_avatar:
                self.on_avatar(peer_id, None)
            return
        entry = self.avatar_store.peer(peer_id)
        blob_b64 = msg.get("blob")
        if not entry or not blob_b64:
            return
        try:
            data = sw.aead_decrypt(
                sw.unb64(entry["key"]), sw.unb64(blob_b64), aad=peer_id.encode("utf-8")
            )
        except CryptoError:
            print(f"[session] avatar blob for {peer_id} failed to decrypt (stale key)")
            return
        self.avatar_store.set_peer(peer_id, entry["key"], version)
        self.avatar_store.save()
        path = self.avatar_store.store_picture(data, peer_id)
        if self.on_avatar:
            self.on_avatar(peer_id, str(path))

    async def _handle_avatar_changed(self, msg: dict):
        user_id = msg.get("user_id")
        if not user_id:
            return
        version = int(msg.get("version") or 0)
        if user_id == self.user_id:
            if not self._avatar_key_b64:
                return
            if version <= 0:
                self.avatar_store.set_mine(self._avatar_key_b64, 0)
                self.avatar_store.clear_picture()
                self.avatar_store.save()
                if self.on_avatar:
                    self.on_avatar(user_id, None)
                return
            mine = self.avatar_store.mine() or {}
            if int(mine.get("version") or 0) != version or not self.avatar_store.picture_path():
                if mine.get("key") and mine.get("key") != self._avatar_key_b64:
                    self._legacy_avatar_key_b64 = mine.get("key")
                self.avatar_store.set_mine(self._avatar_key_b64, version)
                self.avatar_store.save()
                await self.request_avatar(user_id)
            return
        if user_id not in self._friend_ids:
            return
        if version <= 0:
            self.avatar_store.clear_peer(user_id)
            self.avatar_store.clear_picture(user_id)
            self.avatar_store.save()
            if self.on_avatar:
                self.on_avatar(user_id, None)
            return
        if self.avatar_store.peer(user_id):
            await self.request_avatar(user_id)

    # ---------- group picture ----------

    def _remember_group_token(self, group: dict):
        group_id = (group or {}).get("id") or ""
        token = (group or {}).get("invite_token") or ""
        if group_id and token:
            self.group_tokens[group_id] = token

    def _group_photo_key(self, group_id: str) -> bytes | None:
        token = self.group_tokens.get(group_id)
        if not token:
            return None
        return sw.hkdf(token.encode("utf-8"), GROUP_AVATAR_SALT, GROUP_AVATAR_INFO, 32)

    def _group_pic_path(self, group_id: str, version: int) -> Path:
        return DATA_DIR / "group_pics" / f"{_safe_filename(group_id)}_v{version}.img"

    def _clear_group_picture(self, group_id: str):
        root = DATA_DIR / "group_pics"
        for path in root.glob(f"{_safe_filename(group_id)}_v*.img"):
            try:
                path.unlink()
            except Exception:
                pass

    def cached_group_avatars(self) -> dict[str, str]:
        found: dict[str, tuple[str, int]] = {}
        root = DATA_DIR / "group_pics"
        if not root.exists():
            return {}
        for path in root.glob("*_v*.img"):
            group_id, _, version = path.stem.rpartition("_v")
            if not group_id or not version.isdigit():
                continue
            current = found.get(group_id)
            if current is None or int(version) > current[1]:
                found[group_id] = (str(path), int(version))
        return {gid: path for gid, (path, _) in found.items()}

    async def set_group_avatar(self, group_id: str, image_bytes: bytes):
        key = self._group_photo_key(group_id)
        if key is None:
            raise RuntimeError("group invite token missing; refresh groups first")
        if not image_bytes:
            raise RuntimeError("empty picture")
        if len(image_bytes) > 1024 * 1024:
            raise RuntimeError("picture is too large (max 1 MB)")
        blob = sw.aead_encrypt(key, image_bytes, aad=group_id.encode("utf-8"))

        loop = asyncio.get_event_loop()
        self._group_avatar_future = loop.create_future()
        await self.relay.upload_group_avatar(group_id, sw.b64(blob))
        uploaded_group, version = await asyncio.wait_for(
            self._group_avatar_future, timeout=20
        )
        if uploaded_group != group_id or version <= 0:
            raise RuntimeError("the server rejected the group photo")

    async def remove_group_avatar(self, group_id: str):
        await self.relay.remove_group_avatar(group_id)

    async def request_group_avatar(self, group_id: str):
        if self.relay is None or self._group_photo_key(group_id) is None:
            return
        await self.relay.fetch_group_avatar(group_id)

    async def _handle_group_avatar_blob(self, msg: dict):
        group_id = msg.get("group_id") or ""
        version = int(msg.get("version") or 0)
        blob_b64 = msg.get("blob")
        key = self._group_photo_key(group_id)
        if version <= 0 or not key or not blob_b64:
            return
        try:
            data = sw.aead_decrypt(key, sw.unb64(blob_b64), aad=group_id.encode("utf-8"))
        except CryptoError:
            print(f"[session] group picture for {group_id} failed to decrypt")
            return
        path = self._group_pic_path(group_id, version)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if self.on_group_avatar:
            self.on_group_avatar(group_id, str(path))

    async def send_rtc_signal(self, kind: str, to_user: str, payload: str):
        await self.relay.send_signal(kind, to_user, payload)
