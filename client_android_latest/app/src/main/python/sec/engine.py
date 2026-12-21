"""
sec/engine.py -- the only module Kotlin talks to.

Threading model
---------------
One daemon thread owns a single asyncio loop for the whole app lifetime.
That matters: the old version called asyncio.run() during login, which closes
the loop (and therefore the relay websocket) the moment login returns.

  * blocking calls from Kotlin hop onto that loop with
    run_coroutine_threadsafe(...).result(timeout)
  * UI events are pushed into a thread-safe deque and Kotlin polls
    poll_events() every ~200 ms as a list of JSON objects

Nothing here touches Android APIs, so the same file still works on desktop.
"""

import asyncio
import collections
import json
import re
import threading
import time
import traceback

from crypto import sodium_wrapper as sw

_loop = None
_loop_lock = threading.Lock()
_session = None          # current GuiSession
_events = collections.deque(maxlen=2000)


# --------------------------------------------------------------------------
# loop plumbing
# --------------------------------------------------------------------------

def _ensure_loop():
    """Start (once) and return the background asyncio loop."""
    global _loop
    with _loop_lock:
        if _loop is not None and _loop.is_running():
            return _loop
        loop = asyncio.new_event_loop()

        def _runner():
            asyncio.set_event_loop(loop)
            loop.run_forever()

        threading.Thread(target=_runner, name="sec-asyncio", daemon=True).start()
        _loop = loop
        return loop


def _call(coro, timeout=30):
    """Run a coroutine on the shared loop and block for its result."""
    loop = _ensure_loop()
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=timeout)


def _emit(kind, **payload):
    payload["kind"] = kind
    payload.setdefault("ts", time.time())
    _events.append(payload)
    _push_to_android(payload)


_bridge = None


def _push_to_android(payload):
    """Wake the Android side immediately instead of making it poll.

    Chaquopy only: fails silently when this module runs on a desktop."""
    global _bridge
    if _bridge is None:
        try:
            from java import jclass
            _bridge = jclass("com.example.sec.bg.Bridge")
        except Exception:
            _bridge = False
    if _bridge is False:
        return
    try:
        _bridge.push(json.dumps(payload))
    except Exception as exc:
        print(f"[bridge] push failed: {exc}")


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def _norm_contact(contact, online=None):
    contact = contact or {}
    return {
        "user_id": contact.get("user_id") or contact.get("id") or "",
        "bio": "",
        "avatar_id": contact.get("avatar_id") or "default",
        "avatar_version": int(contact.get("avatar_version") or 0),
        "relation": contact.get("relation") or "",
        "online": bool(contact.get("online") if online is None else online),
    }


def _norm_group(group, members=None):
    group = group or {}
    return {
        "id": group.get("id") or group.get("group_id") or "",
        "name": group.get("name") or "Group",
        "invite_token": group.get("invite_token") or "",
        "members": list(members if members is not None else (group.get("members") or [])),
    }


def _error_text(exc):
    text = str(exc).strip()
    if not text:
        text = type(exc).__name__
    return text


def _hook(session):
    """Point every GuiSession callback at the event queue."""
    session.on_message = lambda peer, text, mine: _emit(
        "message", peer=peer, text=text, mine=bool(mine))
    session.on_presence = lambda user, online: _emit(
        "presence", user=user, online=bool(online))
    session.on_contacts_list = lambda contacts: _emit(
        "contacts", contacts=[_norm_contact(c) for c in contacts])
    session.on_contact_added = lambda contact, online: _emit(
        "contact_added", contact=_norm_contact(contact, online))
    session.on_friend_requests = lambda incoming, outgoing: _emit(
        "friend_requests", incoming=list(incoming or []), outgoing=list(outgoing or []))
    session.on_friend_event = lambda kind, user: _emit(
        "friend_event", event=kind, user=user or "")
    session.on_search_results = lambda results: _emit(
        "search", results=[_norm_contact(r) for r in results])
    session.on_groups_list = lambda groups: _emit(
        "groups", groups=[_norm_group(g) for g in groups])
    session.on_group_created = lambda group: _emit(
        "group_created", group=_norm_group(group))
    session.on_group_joined = lambda group, members: _emit(
        "group_joined", group=_norm_group(group, members), members=list(members or []))
    session.on_group_member_joined = lambda group_id, user: _emit(
        "group_member", group=group_id, user=user)
    session.on_group_member_left = lambda group_id, user: _emit(
        "group_member_left", group=group_id, user=user)
    session.on_group_left = lambda group_id: _emit(
        "group_left", group=group_id)
    session.on_group_avatar = lambda group_id, path: _emit(
        "group_avatar", group=group_id, path=path or "")
    session.on_avatar = lambda user, path: _emit(
        "avatar", user=user, path=path or "")
    session.on_contact_removed = lambda user: _emit(
        "contact_removed", user=user)
    session.on_rtc_signal = lambda kind, from_user, payload: _emit(
        "rtc", rtc_kind=kind, peer=from_user, payload=payload)
    session.on_session_established = lambda peer: _emit(
        "session", peer=peer, state="established")
    session.on_session_reset = lambda peer: _emit(
        "session", peer=peer, state="reset")
    session.on_error = lambda reason: _emit("error", reason=str(reason))


_lan_sync = None


def _stop_lan():
    global _lan_sync
    if _lan_sync is not None:
        try:
            _lan_sync.stop()
        except Exception:
            pass
    _lan_sync = None


def _lan_get_blob() -> str:
    path = _history_file()
    if path is None or not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _lan_merge_blob(blob_text: str) -> int:
    try:
        res = merge_history(blob_text)
    except Exception as exc:
        print(f"[lan] merge failed: {exc}")
        return 0
    if not res.get("ok"):
        return 0
    added = int(res.get("added") or 0)
    if added > 0:
        _emit("lan_history", added=added, json=res.get("json") or "")
    return added


async def _start_lan(session):
    global _lan_sync
    _stop_lan()
    try:
        from sec.lan_sync import LanSync
        if session.is_anonymous or not getattr(session, "private_keys", None):
            return
        device = str(getattr(session, "device_id", None) or "android")[:8]
        sync = LanSync(
            session.user_id,
            device,
            session.private_keys["identity_x25519_private"],
            _lan_get_blob,
            _lan_merge_blob,
            log=lambda message: print(f"[lan] {message}"),
        )
        await sync.start()
        _lan_sync = sync
    except Exception as exc:
        print(f"[lan] sync unavailable: {exc}")


async def _lan_sync_now():
    if _lan_sync is None:
        return {"ok": True, "added": 0, "error": None}
    try:
        added = await _lan_sync.sync_now()
        return {"ok": True, "added": int(added or 0), "error": None}
    except Exception as exc:
        return {"ok": False, "added": 0, "error": _error_text(exc)}


def lan_sync_now() -> dict:
    if _session is None:
        return {"ok": False, "added": 0, "error": "not signed in"}
    try:
        return _call(_lan_sync_now(), timeout=8)
    except Exception as exc:
        return {"ok": False, "added": 0, "error": _error_text(exc)}


async def _close_current():
    global _session
    old = _session
    _session = None
    _stop_lan()
    if old is not None and getattr(old, "relay", None) is not None:
        try:
            await old.relay.close()
        except Exception:
            pass


async def _after_connect(session):
    """Requests that populate the UI right after the socket is up."""
    for coro in (session.list_contacts, session.list_groups):
        try:
            await coro()
        except Exception as exc:
            print("[engine] refresh failed:", exc)
    for user, path in session.cached_avatar_paths().items():
        _emit("avatar", user=user, path=path)
    mine = session.my_avatar_path()
    if mine:
        _emit("avatar", user=session.user_id, path=mine)
    for group_id, path in session.cached_group_avatars().items():
        _emit("group_avatar", group=group_id, path=path)
    await _start_lan(session)
    for peer in list(session._friend_ids):
        if session.avatar_store.peer(peer):
            try:
                await session.request_avatar(peer)
            except Exception:
                pass


# --------------------------------------------------------------------------
# lifecycle
# --------------------------------------------------------------------------

def version():
    return "MUO26 V1.1.1"


def configure(data_dir: str) -> dict:
    """Point the crypto vault at the app's private directory.

    Android gives Kotlin an absolute path (context.filesDir); Python has no
    reliable way to guess it, and it must not end up on shared storage.
    """
    from pathlib import Path
    import sec.session as session_mod

    path = Path(data_dir)
    path.mkdir(parents=True, exist_ok=True)
    session_mod.DATA_DIR = path
    return {"ok": True, "data_dir": str(path)}


def warm_up():
    """Pay the import cost on a background thread before the user types."""
    _ensure_loop()
    try:
        from sec import session as _s  # noqa: F401
        from crypto import vault as _v  # noqa: F401
        from network.ws_client import RelayClient  # noqa: F401
        return {"ok": True, "version": version()}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def test_import():
    result = warm_up()
    if result.get("ok"):
        return "OK - session, crypto, network imported"
    return f"Import error: {result.get('error')}"


async def _do_login(user_id, passphrase, is_anonymous, remember_me, create_account):
    global _session
    from sec.session import GuiSession
    from crypto import vault

    await _close_current()

    session = GuiSession(user_id, is_anonymous=is_anonymous)
    _hook(session)

    public_reg = None
    is_new_identity = False
    has_vault = session.vault.exists()

    # A username maps to one vault on this phone. Signing in must not quietly
    # create a second identity for a name that was never registered here, and
    # signing up must not overwrite a vault that already exists.
    if not is_anonymous and has_vault and create_account:
        raise RuntimeError(
            "That username is already registered on this phone. Sign in instead.")
    if not is_anonymous and not has_vault and not create_account:
        raise RuntimeError(
            "No account with that username on this phone. Sign up to create it.")

    if not is_anonymous and has_vault:
        try:
            session.unlock_existing_identity(passphrase, remember_me=remember_me)
        except Exception as exc:
            # A broken platform keystore must never block a correct
            # passphrase -- fall back to a normal unlock.
            if session.private_keys is None:
                raise
            print(f"[engine] remember-me unavailable (non-fatal): {exc}")
        session.device_id = session.load_device_id()
    else:
        public_reg = session.setup_new_identity(
            None if is_anonymous else passphrase)
        is_new_identity = True

    await session.connect()

    # Register on every launch: the relay hands out whichever registration is
    # newest, so an install that registered once and then sat unused ends up
    # behind someone else's keys the moment the account signs in elsewhere.
    try:
        await session.register(public_reg or session.rebuild_public_registration())
    except Exception as exc:
        if is_new_identity or not session.device_id:
            raise
        print(f"[engine] re-register failed, keeping saved device id: {exc}")

    if remember_me and not is_anonymous:
        try:
            platform = vault.current_platform()
            session.vault.save_remember_me(platform)
            session.session_store.save_remember_me(platform)
        except Exception as exc:
            print(f"[engine] remember-me failed (non-fatal): {exc}")

    if create_account and not is_anonymous:
        try:
            await session.upload_recovery_keys()
        except Exception as exc:
            print(f"[engine] could not store the two-step key: {exc}")

    _session = session
    _emit("connected", user=user_id, anonymous=bool(is_anonymous))
    await _after_connect(session)


async def _do_auto_login(user_id):
    global _session
    from sec.session import GuiSession

    await _close_current()

    session = GuiSession(user_id)
    if not session.vault.exists():
        raise RuntimeError("no saved account for that user")

    _hook(session)
    if not session.try_auto_login():
        raise RuntimeError("saved sign-in is no longer valid")

    session.device_id = session.load_device_id()
    await session.connect()
    try:
        await session.register(session.rebuild_public_registration())
    except Exception as exc:
        if not session.device_id:
            raise
        print(f"[engine] re-register failed, keeping saved device id: {exc}")

    _session = session
    _emit("connected", user=user_id, anonymous=False)
    await _after_connect(session)


async def _do_logout():
    global _session
    session = _session
    _session = None
    if session is not None:
        try:
            session.logout()
        except Exception:
            pass
        if getattr(session, "relay", None) is not None:
            try:
                await session.relay.close()
            except Exception:
                pass


def login(user_id: str, passphrase: str = "", is_anonymous: bool = False,
          remember_me: bool = False, create_account: bool = False) -> dict:
    user_id = (user_id or "").strip()
    if not user_id:
        return {"ok": False, "user_id": user_id, "error": "Enter a username."}
    if not is_anonymous and not (passphrase or "").strip():
        return {"ok": False, "user_id": user_id,
                "error": "Enter your password."}
    try:
        # Generous: a cold start on slow hardware spends a long time in the
        # Argon2id unlock before the socket ever opens.
        _call(_do_login(user_id, passphrase, is_anonymous, remember_me,
                        create_account),
              timeout=180)
        return {"ok": True, "user_id": user_id, "error": None}
    except Exception as exc:
        traceback.print_exc()
        return {"ok": False, "user_id": user_id, "error": _error_text(exc)}


def auto_login(user_id: str) -> dict:
    user_id = (user_id or "").strip()
    if not user_id:
        return {"ok": False, "user_id": user_id, "error": "no user"}
    try:
        _call(_do_auto_login(user_id), timeout=120)
        return {"ok": True, "user_id": user_id, "error": None}
    except Exception as exc:
        print(f"[engine] auto-login skipped: {exc}")
        return {"ok": False, "user_id": user_id, "error": _error_text(exc)}


def logout():
    try:
        _call(_do_logout(), timeout=10)
    except Exception:
        pass
    return True


def is_logged_in() -> bool:
    return _session is not None


def get_user_id():
    return _session.user_id if _session is not None else None


# --------------------------------------------------------------------------
# events
# --------------------------------------------------------------------------

def poll_events() -> str:
    drained = []
    while True:
        try:
            drained.append(_events.popleft())
        except IndexError:
            break
    if not drained:
        return "[]"
    try:
        return json.dumps(drained)
    except (TypeError, ValueError):
        safe = []
        for item in drained:
            safe.append({k: v for k, v in item.items()
                         if isinstance(v, (str, int, float, bool, list, dict, type(None)))})
        return json.dumps(safe)


# --------------------------------------------------------------------------
# messaging
# --------------------------------------------------------------------------

def send_message(peer: str, text: str) -> dict:
    if _session is None:
        return {"ok": False, "error": "not signed in"}
    if not (text or "").strip():
        return {"ok": False, "error": "empty message"}
    try:
        _call(_session.send_to_peer(peer, text), timeout=30)
        return {"ok": True, "error": None}
    except Exception as exc:
        _emit("send_failed", peer=peer, error=_error_text(exc))
        return {"ok": False, "error": _error_text(exc)}


# --------------------------------------------------------------------------
# social graph
# --------------------------------------------------------------------------

def _fire(coro_factory, **event):
    """Send a request; results arrive as events."""
    if _session is None:
        return {"ok": False, "error": "not signed in"}
    try:
        _call(coro_factory(_session), timeout=20)
        if event:
            _emit(**event)
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def search_users(query: str) -> dict:
    return _fire(lambda s: s.search_users(query))


def add_contact(contact_id: str) -> dict:
    return _fire(lambda s: s.add_contact(contact_id))


def accept_friend_request(user_id: str) -> dict:
    return _fire(lambda s: s.accept_friend_request(user_id))


def decline_friend_request(user_id: str) -> dict:
    return _fire(lambda s: s.decline_friend_request(user_id))


def remove_contact(contact_id: str) -> dict:
    return _fire(lambda s: s.relay.remove_contact(contact_id))


def list_contacts() -> dict:
    return _fire(lambda s: s.list_contacts())


def update_profile(bio=None, avatar_id=None) -> dict:
    return _fire(lambda s: s.update_profile(bio=None, avatar_id=avatar_id))


def create_group(name: str) -> dict:
    return _fire(lambda s: s.create_group(name))


def join_group(invite_token: str) -> dict:
    # Accept a full invite link as well as a bare token.
    token = (invite_token or "").strip().rstrip("/")
    if "/" in token:
        token = token.rsplit("/", 1)[-1]
    return _fire(lambda s: s.join_group(token))


def add_group_member(group_id: str, user_id: str) -> dict:
    return _fire(lambda s: s.add_group_member(group_id, user_id))


def leave_group(group_id: str) -> dict:
    return _fire(lambda s: s.leave_group(group_id))


def list_groups() -> dict:
    return _fire(lambda s: s.list_groups())


def _read_picture(path: str) -> bytes:
    from pathlib import Path as _Path
    data = _Path(path).read_bytes()
    if not data:
        raise RuntimeError("empty picture")
    if len(data) > 1024 * 1024:
        raise RuntimeError("picture is too large (max 1 MB)")
    return data


def set_avatar_image(path: str) -> dict:
    if _session is None:
        return {"ok": False, "error": "not signed in"}
    try:
        version = _call(_session.set_my_avatar(_read_picture(path)), timeout=30)
        return {"ok": True, "version": version, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def remove_avatar_image() -> dict:
    if _session is None:
        return {"ok": False, "error": "not signed in"}
    try:
        _call(_session.remove_my_avatar(), timeout=20)
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def set_group_avatar_image(group_id: str, path: str) -> dict:
    if _session is None:
        return {"ok": False, "error": "not signed in"}
    try:
        _call(_session.set_group_avatar(group_id, _read_picture(path)), timeout=30)
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def remove_group_avatar_image(group_id: str) -> dict:
    if _session is None:
        return {"ok": False, "error": "not signed in"}
    try:
        _call(_session.remove_group_avatar(group_id), timeout=20)
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def cached_avatars() -> str:
    """JSON map of user_id -> cached picture path ('' if none)."""
    if _session is None:
        return "{}"
    data = dict(_session.cached_avatar_paths())
    mine = _session.my_avatar_path()
    if mine:
        data[_session.user_id] = mine
    return json.dumps(data)


def cached_group_avatars() -> str:
    if _session is None:
        return "{}"
    return json.dumps(_session.cached_group_avatars())


def two_step_phrase() -> dict:
    if _session is None:
        return {"ok": True, "phrase": ""}
    phrase = getattr(_session, "new_two_step_phrase", "") or ""
    _session.new_two_step_phrase = ""
    return {"ok": True, "phrase": phrase}


def recover_two_step(user_id: str, phrase: str, new_password: str) -> dict:
    try:
        from sec.session import recover_with_two_step
        _call(recover_with_two_step((user_id or "").strip(), phrase or "",
                                    new_password or ""), timeout=90)
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def recovery_phrase() -> dict:
    """Returns the phrase generated for the account just created, then
    forgets it -- it is only ever shown once."""
    if _session is None:
        return {"ok": True, "phrase": ""}
    phrase = getattr(_session, "new_recovery_phrase", "") or ""
    _session.new_recovery_phrase = ""
    return {"ok": True, "phrase": phrase}


def change_password(old_password: str, new_password: str) -> dict:
    if _session is None:
        return {"ok": False, "error": "not signed in"}
    try:
        _session.change_password(old_password or "", new_password or "")
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def make_recovery_key() -> dict:
    if _session is None:
        return {"ok": False, "phrase": "", "error": "not signed in"}
    try:
        phrase = _session.create_recovery_key()
        _session.new_recovery_phrase = ""
        return {"ok": True, "phrase": phrase, "error": None}
    except Exception as exc:
        return {"ok": False, "phrase": "", "error": _error_text(exc)}


def recover_account(user_id: str, phrase: str, new_password: str) -> dict:
    try:
        from sec.session import recover_with_phrase
        _call(recover_with_phrase((user_id or "").strip(), phrase or "",
                                  new_password or ""), timeout=90)
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}



def _device_specific_file(name: str) -> bool:
    """Files that belong to one install and must never travel in an account
    bundle: device id, stay-signed-in blobs and cloud tokens."""
    return (name.endswith("_backup.json")
            or name.endswith("_remember.bin")
            or name.endswith("_device_id.txt")
            or "google_token" in name
            or "dropbox_token" in name
            or "_google" in name)


def _clear_remember_blobs(safe: str) -> None:
    from sec.session import DATA_DIR
    for suffix in ("vault_remember.bin", "sessions_remember.bin"):
        try:
            (DATA_DIR / f"{safe}_{suffix}").unlink()
        except OSError:
            pass


def export_data() -> dict:
    from sec.session import DATA_DIR, _safe_filename
    import base64

    if _session is None:
        return {"ok": False, "error": "not signed in"}
    safe = _safe_filename(_session.user_id)
    files = {}
    for path in DATA_DIR.glob(f"{safe}_*"):
        if not path.is_file():
            continue
        if _device_specific_file(path.name):
            continue
        try:
            files[path.name] = base64.b64encode(path.read_bytes()).decode("ascii")
        except Exception as exc:
            print(f"[engine] could not export {path.name}: {exc}")
    payload = {
        "version": 1,
        "user_id": _session.user_id,
        "exported_at": time.time(),
        "files": files,
    }

    # Seal the whole bundle when we know the passphrase (any explicit sign-in).
    # After an auto-login only the vault key is remembered, so fall back to the
    # plain bundle: every file inside is already encrypted at rest.
    passphrase = getattr(_session, "login_passphrase", "")
    if passphrase:
        salt = _backup_salt(_session.user_id)
        key, _ = sw.derive_vault_key(passphrase, salt=salt)
        blob = sw.aead_encrypt(key, json.dumps(payload).encode("utf-8"))
        sealed = {
            "app": "flashchat",
            "kind": "account",
            "version": 1,
            "kdf": "argon2id",
            "salt": sw.b64(salt),
            "blob": sw.b64(blob),
        }
        return {"ok": True, "json": json.dumps(sealed), "encrypted": True, "error": None}

    return {"ok": True, "json": json.dumps(payload), "encrypted": False, "error": None}


def _backup_salt(user_id: str) -> bytes:
    """Stable per-account salt for the backup key (not a secret)."""
    from sec.session import DATA_DIR, _safe_filename

    path = DATA_DIR / f"{_safe_filename(user_id)}_backup_salt.bin"
    if path.exists():
        try:
            return path.read_bytes()
        except Exception:
            pass
    salt = sw.new_salt()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(salt)
    return salt


def import_data_with_password(payload_json: str, password: str) -> dict:
    """Restore a sealed account bundle using a password typed on the login
    screen, where there is no session yet."""
    from sec.session import DATA_DIR, _safe_filename
    import base64

    try:
        data = json.loads(payload_json)
    except Exception as exc:
        return {"ok": False, "error": f"not valid backup json: {exc}"}

    if data.get("kind") == "account" and data.get("blob"):
        try:
            salt = sw.unb64(data["salt"])
            key, _ = sw.derive_vault_key(password, salt=salt)
            plain = sw.aead_decrypt(key, sw.unb64(data["blob"]))
            data = json.loads(plain.decode("utf-8"))
        except Exception:
            return {"ok": False, "error": "Wrong password for that backup."}

    user_id = str(data.get("user_id") or "").strip()
    files = data.get("files")
    if not user_id or not isinstance(files, dict):
        return {"ok": False, "error": "backup is missing the account id or files"}

    safe = _safe_filename(user_id)
    written = 0
    for name, encoded in files.items():
        if not isinstance(name, str) or not isinstance(encoded, str):
            continue
        if not name.startswith(safe + "_") or "/" in name or "\\" in name:
            continue
        if _device_specific_file(name):
            continue
        try:
            raw = base64.b64decode(encoded)
        except Exception:
            continue
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        (DATA_DIR / name).write_bytes(raw)
        written += 1
    if written == 0:
        return {"ok": False, "error": "backup contained no usable files"}
    _clear_remember_blobs(safe)
    return {"ok": True, "user_id": user_id, "error": None}


def import_data(payload_json: str) -> dict:
    from sec.session import DATA_DIR, _safe_filename
    import base64

    try:
        data = json.loads(payload_json)
    except Exception as exc:
        return {"ok": False, "error": f"not valid backup json: {exc}"}

    if data.get("kind") == "account" and data.get("blob"):
        passphrase = getattr(_session, "login_passphrase", "") if _session else ""
        if not passphrase:
            return {"ok": False,
                    "error": "Sign in with your password first to open an encrypted backup."}
        try:
            salt = sw.unb64(data["salt"])
            key, _ = sw.derive_vault_key(passphrase, salt=salt)
            plain = sw.aead_decrypt(key, sw.unb64(data["blob"]))
            data = json.loads(plain.decode("utf-8"))
        except Exception:
            return {"ok": False,
                    "error": "Could not open that backup: wrong password or damaged file."}

    user_id = str(data.get("user_id") or "").strip()
    files = data.get("files")
    if not user_id or not isinstance(files, dict):
        return {"ok": False, "error": "backup is missing the account id or files"}

    safe = _safe_filename(user_id)
    written = 0
    for name, encoded in files.items():
        if not isinstance(name, str) or not isinstance(encoded, str):
            continue
        if not name.startswith(safe + "_") or "/" in name or "\\" in name:
            continue
        if _device_specific_file(name):
            continue
        try:
            raw = base64.b64decode(encoded)
        except Exception:
            continue
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        (DATA_DIR / name).write_bytes(raw)
        written += 1
    if written == 0:
        return {"ok": False, "error": "backup contained no usable files"}
    _clear_remember_blobs(safe)
    return {"ok": True, "user_id": user_id, "error": None}


def wipe_local_data() -> dict:
    from sec.session import DATA_DIR, _safe_filename

    if _session is None:
        return {"ok": False, "error": "not signed in"}
    safe = _safe_filename(_session.user_id)
    removed = 0
    for path in DATA_DIR.glob(f"{safe}_*"):
        if path.is_file():
            try:
                path.unlink()
                removed += 1
            except Exception as exc:
                print(f"[engine] could not delete {path.name}: {exc}")
    try:
        _session.avatar_store.clear_picture()
    except Exception:
        pass
    return {"ok": True, "removed": removed, "error": None}


def avatars() -> list:
    from sec.session import BUILT_IN_AVATARS
    return list(BUILT_IN_AVATARS)


def relay_url() -> str:
    from sec.session import RELAY_URL
    return RELAY_URL

# --------------------------------------------------------------------------
# calls
# --------------------------------------------------------------------------

_DTLS_RE = re.compile(r"^a=fingerprint:(\S+ \S+)\s*$", re.MULTILINE)


def _dtls_fingerprint(sdp: str):
    match = _DTLS_RE.search(sdp or "")
    return match.group(1) if match else None


def call_send(kind: str, peer: str, payload: str) -> dict:
    if _session is None:
        return {"ok": False, "error": "not signed in"}
    try:
        _call(_session.send_rtc_signal(kind, peer, payload), timeout=15)
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def sign_sdp(sdp: str) -> dict:
    if _session is None or not _session.private_keys:
        return {"ok": False, "error": "not signed in"}
    fingerprint = _dtls_fingerprint(sdp)
    if not fingerprint:
        return {"ok": False, "error": "no DTLS fingerprint in the SDP"}
    try:
        signature = sw.b64(sw.sign(
            sw.unb64(_session.private_keys["identity_ed25519_private"]),
            fingerprint.encode(),
        ))
        return {"ok": True, "fingerprint": fingerprint, "signature": signature,
                "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def verify_sdp(peer: str, sdp: str, signature_b64: str) -> dict:
    if _session is None:
        return {"ok": False, "error": "not signed in"}
    fingerprint = _dtls_fingerprint(sdp)
    if not fingerprint or not signature_b64:
        return {"ok": False, "error": "the call carried no signed fingerprint"}
    try:
        bundle = _call(_session._fetch_bundle(peer), timeout=20)
        pub = sw.unb64(bundle["identity_ed25519_pubkey"])
        if not sw.verify(pub, fingerprint.encode(), sw.unb64(signature_b64)):
            return {"ok": False,
                    "error": "call fingerprint signature does not match that account"}
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}

# --------------------------------------------------------------------------
# message history (encrypted with the session-store key)
# --------------------------------------------------------------------------

def _history_file():
    from sec.session import DATA_DIR, _safe_filename
    if _session is None:
        return None
    return DATA_DIR / f"{_safe_filename(_session.user_id)}_history.bin"


def _history_key():
    if _session is None:
        return None
    bundle = getattr(_session, "private_keys", None) or {}
    try:
        return sw.history_key(bundle)
    except Exception:
        return getattr(_session.session_store, "_key", None)


def _history_envelope(payload: str, key: bytes) -> str:
    blob = sw.aead_encrypt(key, payload.encode("utf-8"))
    return json.dumps({
        "app": "flashchat",
        "kind": "messages",
        "version": 1,
        "kdf": "shared",
        "salt": "",
        "blob": sw.b64(blob),
    })


def save_history(payload: str) -> dict:
    path = _history_file()
    key = _history_key()
    if path is None or key is None:
        return {"ok": False, "error": "not signed in"}
    try:
        text = _history_envelope(payload or '{"messages": []}', key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def load_history() -> dict:
    path = _history_file()
    key = _history_key()
    if path is None or key is None:
        return {"ok": False, "json": "{}", "error": "not signed in"}
    if not path.exists():
        return {"ok": True, "json": "{}", "error": None}
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        plaintext = sw.aead_decrypt(key, sw.unb64(envelope["blob"]))
        return {"ok": True, "json": plaintext.decode("utf-8"), "error": None}
    except Exception as exc:
        return {"ok": False, "json": "{}", "error": _error_text(exc)}


def merge_history(blob_text: str) -> dict:
    """Merge another device's history envelope into this device's file.

    Same shared key, so this works without the password and without the
    relay: it is the Dropbox / folder sync path."""
    path = _history_file()
    key = _history_key()
    if path is None or key is None:
        return {"ok": False, "error": "not signed in"}
    try:
        incoming = json.loads(blob_text)
        plain = sw.aead_decrypt(key, sw.unb64(incoming["blob"]))
        remote = json.loads(plain.decode("utf-8")).get("messages", [])
    except Exception as exc:
        return {"ok": False, "error": f"could not read that history: {exc}"}

    local = []
    if path.exists():
        try:
            env = json.loads(path.read_text(encoding="utf-8"))
            local = json.loads(
                sw.aead_decrypt(key, sw.unb64(env["blob"])).decode("utf-8")
            ).get("messages", [])
        except Exception:
            local = []

    def _ms(record):
        if not isinstance(record, dict):
            return record
        ts = record.get("ts")
        if isinstance(ts, (int, float)) and 0 < ts < 100_000_000_000:
            record = dict(record)
            record["ts"] = ts * 1000
        return record

    local = [_ms(m) for m in local if isinstance(m, dict)]
    seen = {m.get("id") for m in local}
    added = 0
    for raw in remote:
        record = _ms(raw)
        if not isinstance(record, dict):
            continue
        rid = record.get("id")
        if not rid or rid in seen:
            continue
        seen.add(rid)
        local.append(record)
        added += 1

    local.sort(key=lambda m: (m.get("ts") or 0, m.get("id") or ""))
    payload = json.dumps({"version": 2, "messages": local})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_history_envelope(payload, key), encoding="utf-8")
    return {"ok": True, "added": added, "json": payload, "error": None}


def history_blob() -> dict:
    path = _history_file()
    if path is None or not path.exists():
        return {"ok": False, "error": "nothing saved yet"}
    try:
        return {"ok": True, "blob": path.read_text(), "error": None}
    except Exception as exc:
        return {"ok": False, "error": _error_text(exc)}


def restore_history(blob_b64: str) -> dict:
    path = _history_file()
    key = _history_key()
    if path is None or key is None:
        return {"ok": False, "json": "{}", "error": "not signed in"}
    try:
        envelope = json.loads(blob_b64) if blob_b64.strip().startswith("{") else None
        if envelope is None:
            raise ValueError("not an SEC history file")
        plaintext = sw.aead_decrypt(key, sw.unb64(envelope["blob"]))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(envelope), encoding="utf-8")
        return {"ok": True, "json": plaintext.decode("utf-8"), "error": None}
    except Exception as exc:
        return {"ok": False, "json": "{}", "error": _error_text(exc)}
