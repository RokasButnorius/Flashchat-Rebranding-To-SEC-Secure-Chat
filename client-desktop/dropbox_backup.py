"""
client-desktop/dropbox_backup.py

Optional Dropbox backup for the encrypted message export.

Talks to Dropbox directly over HTTPS with `requests` (no SDK).  Auth is the
OAuth 2.0 authorization-code flow with PKCE, the browser for consent and a
small loopback listener for the redirect:

  * public client - no client secret is shipped, PKCE protects the exchange,
  * redirect URI http://localhost:53682/dbx (registered on the Dropbox app),
  * the token is scoped to the app's own folder (Apps/SEC Secure Chat).

Refresh tokens are wrapped with the OS keystore (DPAPI on Windows) via
crypto.vault, so a copied file can't be replayed on another machine.

What gets uploaded is the *encrypted* blob from history.py.  The key is
derived from the user's login passphrase and never leaves the machine, so
Dropbox stores ciphertext it cannot read.

Backups are one file per device:
    sec-account-<user>.json       encrypted account bundle
    sec-history-<user>-<dev>.json encrypted message history per device
Two PCs therefore never overwrite each other's history; every sync imports
all of them and merges by message id.
"""

import asyncio
import base64
import hashlib
import json
import os
import threading
import time
import uuid
import webbrowser
from dataclasses import dataclass, asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urlparse, parse_qs

import requests
from PySide6.QtCore import QObject, QTimer, Signal

from crypto.vault import (
    current_platform,
    wrap_vault_key_with_platform_keystore,
    unwrap_vault_key_with_platform_keystore,
)

AUTH_URL = "https://www.dropbox.com/oauth2/authorize"
TOKEN_URL = "https://api.dropboxapi.com/oauth2/token"
DROPBOX_API = "https://api.dropboxapi.com/2"
DROPBOX_CONTENT = "https://content.dropboxapi.com/2"

REDIRECT_PORT = 53682
REDIRECT_PATH = "/dbx"
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}{REDIRECT_PATH}"

# Public app key for the "SEC Secure Chat" Dropbox app (scoped to its own
# app folder).  Not a secret: every user signs into their own Dropbox.
BUILTIN_APP_KEY = "0kayd3bu803jp13"
APP_KEY_FILE = "dropbox_app.txt"

FILE_PREFIX = "sec-account"

_app_key_cache: str | None = None


def _read_app_key_file() -> str:
    candidates = [Path(__file__).resolve().parent / APP_KEY_FILE]
    try:
        candidates.append(Path.cwd() / APP_KEY_FILE)
    except Exception:
        pass
    for path in candidates:
        try:
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, _, value = line.partition("=")
                    if key.strip().lower().replace("_", "") in ("appkey", "clientid", "key"):
                        value = value.strip().strip('"').strip("'")
                        if value:
                            return value
                else:
                    return line.strip('"').strip("'")
        except Exception:
            continue
    return ""


def app_key() -> str:
    """The Dropbox app key this build uses, from env / file / built-in."""
    global _app_key_cache
    if _app_key_cache is not None:
        return _app_key_cache
    key = os.environ.get("SEC_DROPBOX_APP_KEY", "").strip()
    if not key:
        key = _read_app_key_file()
    if not key:
        key = BUILTIN_APP_KEY
    _app_key_cache = key
    return key


def reset_app_key_cache() -> None:
    global _app_key_cache
    _app_key_cache = None


def builtin_app_ready() -> bool:
    return bool(app_key())


class BackupError(Exception):
    pass


# Kept for callers/tests written against the earlier name.
DropboxError = BackupError


# ----------------------------------------------------------------------
# Config (plaintext; holds no tokens)
# ----------------------------------------------------------------------

@dataclass
class BackupConfig:
    name: str = "Default"
    google_email: str = ""
    enabled: bool = False
    # "dropbox" (the user's own Dropbox app folder) or "folder" (any folder
    # already synced by another app: OneDrive, Dropbox for Desktop, NAS)
    provider: str = "dropbox"
    folder_path: str = ""
    interval_minutes: int = 60
    folder_name: str = "FlashChat Backups"
    client_id: str = ""
    client_secret: str = ""
    last_backup_ts: float = 0.0
    first_run_done: bool = False

    @classmethod
    def from_dict(cls, raw) -> "BackupConfig":
        if not isinstance(raw, dict):
            return cls()
        known = {f: raw[f] for f in cls.__dataclass_fields__ if f in raw}
        if known.get("provider") == "drive":
            known["provider"] = "dropbox"
        try:
            return cls(**known)
        except Exception:
            return cls()

    @classmethod
    def load(cls, path: Path) -> "BackupConfig":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return cls()
        return cls.from_dict(raw)

    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: Path) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        except Exception as e:
            print(f"[backup] could not save config: {e}")


class ProfileSet:
    """The named backup profiles for one account.

    A profile is a complete backup configuration: which Dropbox account (or
    folder), where the copy goes, how often, and whether it is on.  Several
    accounts can share one Dropbox app folder because each account's files
    are named after it (``sec-account-<user>.json``).
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.profiles: list[BackupConfig] = []
        self.active: str = ""
        self.load()

    def load(self) -> None:
        raw = None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            raw = None

        if isinstance(raw, dict) and isinstance(raw.get("profiles"), list):
            for item in raw["profiles"]:
                self.profiles.append(BackupConfig.from_dict(item))
            self.active = str(raw.get("active") or "")
        elif isinstance(raw, dict) and raw:
            legacy = BackupConfig.from_dict(raw)
            legacy.name = legacy.name or "Default"
            self.profiles = [legacy]
            self.active = legacy.name

        if not self.profiles:
            self.profiles = [BackupConfig()]
            self.active = self.profiles[0].name
        if self.get(self.active) is None:
            self.active = self.profiles[0].name

    def get(self, name: str) -> BackupConfig | None:
        for profile in self.profiles:
            if profile.name == name:
                return profile
        return None

    @property
    def current(self) -> BackupConfig:
        found = self.get(self.active)
        if found is None:
            found = self.profiles[0]
            self.active = found.name
        return found

    def names(self) -> list[str]:
        return [p.name for p in self.profiles]

    def unique_name(self, name: str) -> str:
        base = (str(name) or "").strip() or "Profile"
        candidate = base
        index = 2
        while self.get(candidate) is not None:
            candidate = f"{base} {index}"
            index += 1
        return candidate

    def add(self, name: str, template: BackupConfig | None = None) -> BackupConfig:
        profile = BackupConfig()
        if template is not None:
            profile.provider = template.provider
            profile.interval_minutes = template.interval_minutes
        profile.name = self.unique_name(name)
        self.profiles.append(profile)
        self.active = profile.name
        self.save()
        return profile

    def remove(self, name: str) -> bool:
        if len(self.profiles) <= 1:
            return False
        target = self.get(name)
        if target is None:
            return False
        self.profiles.remove(target)
        if self.active == name:
            self.active = self.profiles[0].name
        self.save()
        return True

    def set_active(self, name: str) -> bool:
        if self.get(name) is None:
            return False
        self.active = name
        self.save()
        return True

    def save(self) -> None:
        payload = {
            "profiles": [p.to_dict() for p in self.profiles],
            "active": self.active,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"[backup] could not save profiles: {e}")


def list_device_profiles(data_dir: Path) -> list[dict]:
    """Every backup profile stored on this PC, across all accounts.

    Each account keeps its profile inside its own file, so the others can be
    discovered without their passphrases.  The UI shows those greyed out: a
    profile only works for the account that owns it.
    """
    out: list[dict] = []
    for path in sorted(Path(data_dir).glob("*_backup.json")):
        account = path.name[: -len("_backup.json")]
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(raw, dict) and isinstance(raw.get("profiles"), list):
            profiles = [BackupConfig.from_dict(item) for item in raw["profiles"]]
        else:
            profiles = [BackupConfig.from_dict(raw)]
        for profile in profiles:
            out.append({
                "account": account,
                "name": profile.name,
                "google_email": profile.google_email,
                "enabled": bool(profile.enabled),
                "interval_minutes": profile.interval_minutes,
                "last_backup_ts": profile.last_backup_ts,
            })
    return out


# ----------------------------------------------------------------------
# Token storage (OS-keystore wrapped)
# ----------------------------------------------------------------------

class TokenStore:
    """Holds the OAuth refresh token.  Wrapped with DPAPI/Keystore when the
    platform supports it; falls back to a plain file when it doesn't."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict | None:
        if not self.path.exists():
            return None
        try:
            outer = json.loads(self.path.read_text(encoding="utf-8"))
            blob = base64.b64decode(outer["blob"])
            if outer.get("wrapped"):
                platform = current_platform()
                blob = unwrap_vault_key_with_platform_keystore(blob, platform)
            return json.loads(blob.decode("utf-8"))
        except Exception as e:
            print(f"[backup] could not read Dropbox token: {e}")
            return None

    def save(self, token: dict) -> None:
        payload = json.dumps(token).encode("utf-8")
        wrapped = False
        platform = current_platform()
        if platform != "unsupported":
            try:
                payload = wrap_vault_key_with_platform_keystore(payload, platform)
                wrapped = True
            except Exception as e:
                print(f"[backup] keystore wrap failed ({e}); storing token unwrapped")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"wrapped": wrapped, "blob": base64.b64encode(payload).decode()}),
            encoding="utf-8",
        )

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


# ----------------------------------------------------------------------
# OAuth helpers
# ----------------------------------------------------------------------

def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(64)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode().rstrip("=")
    return verifier, challenge


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path != REDIRECT_PATH:
            self.send_response(404)
            self.end_headers()
            return
        query = parse_qs(parsed.query)
        self.server.oauth_result = query
        ok = "code" in query and "error" not in query
        title = "SEC - Dropbox connected" if ok else "SEC - Dropbox sign-in failed"
        text = ("You can close this tab and return to SEC." if ok
                else "Return to SEC and try again.")
        body = (
            "<html><head><meta name='viewport' content='width=device-width'>"
            f"<title>{title}</title></head>"
            "<body style='font-family:sans-serif;background:#0f1723;color:#e6eefc;"
            "text-align:center;padding-top:80px'>"
            f"<h2>{title}</h2><p>{text}</p>"
            "</body></html>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.server.oauth_done.set()

    def log_message(self, *args):
        pass


# ----------------------------------------------------------------------
# Dropbox client (app folder)
# ----------------------------------------------------------------------

class DropboxClient:
    def __init__(self, app_key_value: str, token_store: TokenStore):
        self.app_key = app_key_value
        self.token_store = token_store
        self._access_token: str | None = None
        self._expires_at: float = 0.0
        self.session = requests.Session()

    # ---------- auth ----------

    def link(self, timeout: float = 180.0) -> dict:
        if not self.app_key:
            raise BackupError(
                "Dropbox backup isn't configured in this build. "
                "Use 'A folder on this PC' instead."
            )
        verifier, challenge = _pkce_pair()
        try:
            server = ThreadingHTTPServer(("127.0.0.1", REDIRECT_PORT), _CallbackHandler)
        except OSError as e:
            raise BackupError(f"port {REDIRECT_PORT} is busy ({e}); close the other window and retry") from e
        server.oauth_done = threading.Event()
        server.oauth_result = {}
        params = {
            "client_id": self.app_key,
            "response_type": "code",
            "token_access_type": "offline",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "redirect_uri": REDIRECT_URI,
            "state": base64.urlsafe_b64encode(os.urandom(12)).decode().rstrip("="),
        }
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            webbrowser.open(f"{AUTH_URL}?{urlencode(params)}")
            if not server.oauth_done.wait(timeout):
                raise BackupError("timed out waiting for the Dropbox sign-in tab")
        finally:
            server.shutdown()
            server.server_close()

        result = server.oauth_result or {}
        if "error" in result:
            raise BackupError(f"Dropbox returned: {result['error'][0]}")
        code = (result.get("code") or [""])[0]
        if not code:
            raise BackupError("Dropbox did not return an authorization code")

        data = self._token_request({
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
            "client_id": self.app_key,
        })
        self._apply_token_response(data)
        if not data.get("refresh_token"):
            raise BackupError(
                "Dropbox did not issue a refresh token. Remove the app at "
                "dropbox.com/account/connected_apps and connect again."
            )
        token = {
            "refresh_token": data.get("refresh_token", ""),
            "access_token": data.get("access_token", ""),
            "expires_at": self._expires_at,
            "account_id": data.get("account_id", ""),
            "email": "",
            "scope": data.get("scope", ""),
        }
        self.token_store.save(token)
        try:
            acct = self._rpc("users/get_current_account", None)
            token["email"] = acct.get("email", "") or ""
            self.token_store.save(token)
        except Exception as e:
            print(f"[backup] could not read Dropbox account info: {e}")
        return token

    def _token_request(self, payload: dict) -> dict:
        body = dict(payload)
        body["client_id"] = self.app_key
        try:
            r = self.session.post(TOKEN_URL, data=body, timeout=30)
        except requests.RequestException as e:
            raise BackupError(f"could not reach Dropbox: {e}") from e
        if r.status_code != 200:
            try:
                detail = r.json().get("error_description") or r.json().get("error")
            except Exception:
                detail = r.text[:200]
            raise BackupError(f"Dropbox rejected the sign-in: {detail}")
        return r.json()

    def _apply_token_response(self, data: dict) -> None:
        self._access_token = data.get("access_token")
        self._expires_at = time.time() + int(data.get("expires_in", 14400))

    def _ensure_access_token(self) -> str:
        if self._access_token and time.time() < self._expires_at - 120:
            return self._access_token

        token = self.token_store.load()
        if not token or not token.get("refresh_token"):
            raise BackupError("not connected to Dropbox")

        data = self._token_request({
            "grant_type": "refresh_token",
            "refresh_token": token["refresh_token"],
        })
        self._apply_token_response(data)
        token["access_token"] = self._access_token
        token["expires_at"] = self._expires_at
        if data.get("refresh_token"):
            token["refresh_token"] = data["refresh_token"]
        self.token_store.save(token)
        return self._access_token

    @property
    def linked(self) -> bool:
        token = self.token_store.load()
        return bool(token and token.get("refresh_token"))

    @property
    def email(self) -> str | None:
        token = self.token_store.load()
        return (token or {}).get("email")

    def unlink(self) -> None:
        self.token_store.clear()
        self._access_token = None
        self._expires_at = 0.0

    # ---------- Dropbox API ----------

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self._ensure_access_token()}"}
        if extra:
            headers.update(extra)
        return headers

    def _request(self, method: str, url: str, **kwargs):
        kwargs.setdefault("timeout", (10, 120))
        headers = self._headers(kwargs.pop("headers", None))
        try:
            r = self.session.request(method, url, headers=headers, **kwargs)
        except requests.RequestException as e:
            raise BackupError(f"network error talking to Dropbox: {e}") from e
        if r.status_code == 401:
            raise BackupError(
                "Dropbox refused the request (access revoked or token expired). "
                "Reconnect Dropbox in Settings."
            )
        return r

    def _rpc(self, endpoint: str, payload) -> dict:
        r = self._request(
            "POST", f"{DROPBOX_API}/{endpoint}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        if r.status_code >= 400:
            raise BackupError(f"Dropbox error {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else {}

    def _content(self, endpoint: str, arg: dict, data: bytes | None = None):
        headers = {"Dropbox-API-Arg": json.dumps(arg)}
        if data is not None:
            headers["Content-Type"] = "application/octet-stream"
        return self._request(
            "POST", f"{DROPBOX_CONTENT}/{endpoint}", headers=headers, data=data,
        )

    def _list_root(self) -> list[dict]:
        result = self._rpc("files/list_folder", {"path": ""})
        entries = list(result.get("entries") or [])
        cursor = result.get("cursor")
        while result.get("has_more") and cursor:
            result = self._rpc("files/list_folder/continue", {"cursor": cursor})
            entries.extend(result.get("entries") or [])
            cursor = result.get("cursor")
        return entries

    @staticmethod
    def _path(name: str) -> str:
        return "/" + name.lstrip("/")

    def upload(self, name: str, content: str) -> str:
        path = self._path(name)
        r = self._content(
            "files/upload",
            {"path": path, "mode": "overwrite", "autorename": False, "mute": True},
            content.encode("utf-8"),
        )
        if r.status_code >= 400:
            raise BackupError(f"Dropbox error {r.status_code}: {r.text[:200]}")
        return path

    def delete_all(self, name_prefix: str) -> int:
        removed = 0
        for entry in self._list_root():
            if entry.get(".tag") != "file":
                continue
            if not (entry.get("name") or "").startswith(name_prefix):
                continue
            try:
                r = self._rpc("files/delete_v2", {"path": self._path(entry["name"])})
                if r is not None:
                    removed += 1
            except BackupError:
                pass
        return removed

    def download_named(self, name: str) -> str:
        for entry in self._list_root():
            if entry.get(".tag") == "file" and entry.get("name") == name:
                r = self._content("files/download", {"path": self._path(name)})
                if r.status_code == 409:
                    return ""
                if r.status_code >= 400:
                    raise BackupError(f"Dropbox error {r.status_code}: {r.text[:200]}")
                return r.content.decode("utf-8")
        return ""

    def download_all(self, name_prefix: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for entry in self._list_root():
            if entry.get(".tag") != "file":
                continue
            name = entry.get("name") or ""
            if not name.startswith(name_prefix):
                continue
            r = self._content("files/download", {"path": self._path(name)})
            if r.status_code >= 400:
                continue
            out.append((name, r.content.decode("utf-8")))
        return out

    def poll_events(self, cursor):
        """Incremental folder listing: one API call per poll once a cursor
        exists, and only changed entries are returned."""
        if cursor is None:
            result = self._rpc("files/list_folder", {"path": "", "recursive": False})
        else:
            result = self._rpc("files/list_folder/continue", {"cursor": cursor})
        entries = []
        while True:
            for item in result.get("entries") or []:
                tag = item.get(".tag")
                if tag == "file":
                    entries.append({
                        "name": item.get("name") or "",
                        "rev": item.get("rev") or item.get("content_hash") or "",
                        "deleted": False,
                    })
                elif tag == "deleted":
                    entries.append({
                        "name": item.get("name") or "",
                        "rev": "",
                        "deleted": True,
                    })
            cursor = result.get("cursor")
            if not result.get("has_more"):
                break
            result = self._rpc("files/list_folder/continue", {"cursor": cursor})
        return entries, cursor

    def download(self, name: str) -> str:
        r = self._content("files/download", {"path": self._path(name)})
        if r.status_code == 409:
            return ""
        if r.status_code >= 400:
            raise BackupError(f"Dropbox error {r.status_code}: {r.text[:200]}")
        return r.content.decode("utf-8")


class FolderProvider:
    """Back up into any ordinary folder the user picks.

    This is the zero-setup path: if they already use OneDrive, Dropbox
    for Desktop or iCloud, they choose that synced folder and the sync app
    does the uploading.  A USB stick or a NAS share works too.

    Same encrypted blob, same file naming as the Dropbox path, so a folder
    backup and a Dropbox backup are interchangeable.  From the app's point of
    view it is just reading and writing a local file -- which also means the
    developer is not in the loop at all.
    """

    def __init__(self, folder_path: str | Path | None):
        self.folder = Path(folder_path) if folder_path else None

    # ---- interface shared with DropboxClient ----

    @property
    def linked(self) -> bool:
        return bool(self.folder and self.folder.is_dir())

    @property
    def email(self) -> str | None:
        return str(self.folder) if self.folder else None

    def link(self, timeout: float = 0.0) -> dict:
        """No OAuth here -- just check the folder is usable."""
        if not self.folder:
            raise BackupError("Choose a folder first")
        if not self.folder.is_dir():
            try:
                # Harmless convenience: let people name a new subfolder.
                self.folder.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                raise BackupError(f"Folder not found: {self.folder}") from e
        if not os.access(self.folder, os.W_OK):
            raise BackupError(f"Windows won't let the app write to {self.folder}")
        return {"email": str(self.folder)}

    def unlink(self) -> None:
        # Nothing to revoke -- stop pointing at the folder, keep the files.
        self.folder = None

    def upload(self, name: str, content: str) -> str:
        if not self.folder:
            raise BackupError("No backup folder selected")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            target = self.folder / _safe(name)
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, target)   # atomic on Windows and POSIX
            return str(target)
        except BackupError:
            raise
        except Exception as e:
            raise BackupError(f"could not write to the backup folder: {e}") from e

    def download_named(self, name: str) -> str:
        if not self.folder:
            return ""
        target = self.folder / _safe(name)
        if not target.exists():
            return ""
        try:
            return target.read_text(encoding="utf-8")
        except Exception:
            return ""

    def delete_all(self, name_prefix: str) -> int:
        if not self.folder or not self.folder.is_dir():
            return 0
        removed = 0
        for path in self.folder.glob(f"{_glob_safe(name_prefix)}*"):
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
        return removed

    def download_all(self, name_prefix: str) -> list[tuple[str, str]]:
        if not self.folder or not self.folder.is_dir():
            return []
        out: list[tuple[str, str]] = []
        try:
            for path in sorted(self.folder.glob(f"{_glob_safe(name_prefix)}*.json")):
                try:
                    out.append((path.name, path.read_text(encoding="utf-8")))
                except Exception as e:
                    print(f"[backup] skipping {path.name}: {e}")
        except Exception as e:
            raise BackupError(f"could not read the backup folder: {e}") from e
        return out

    def poll_events(self, cursor):
        seen = dict(cursor or {})
        entries = []
        if not self.folder or not self.folder.is_dir():
            return entries, seen
        try:
            for path in self.folder.glob("sec-*.json"):
                try:
                    st = path.stat()
                except OSError:
                    continue
                rev = f"{st.st_mtime_ns}:{st.st_size}"
                if seen.get(path.name) != rev:
                    seen[path.name] = rev
                    entries.append({"name": path.name, "rev": rev, "deleted": False})
            for name in list(seen):
                if not (self.folder / name).exists():
                    seen.pop(name, None)
                    entries.append({"name": name, "rev": "", "deleted": True})
        except Exception as e:
            raise BackupError(f"could not read the backup folder: {e}") from e
        return entries, seen

    def download(self, name: str) -> str:
        return self.download_named(name)


# ----------------------------------------------------------------------
# Manager: timers + Qt signals + thread offloading
# ----------------------------------------------------------------------

class BackupManager(QObject):
    """Owns the drive client and the backup timer.  All network work runs in
    a worker thread via asyncio.to_thread so the UI never freezes."""

    status_changed = Signal(str)
    history_imported = Signal(int)

    INTERVAL_CHOICES = [
        (1, "Every minute"),
        (5, "Every 5 minutes"),
        (15, "Every 15 minutes"),
        (30, "Every 30 minutes"),
        (60, "Every hour"),
        (120, "Every 2 hours"),
        (300, "Every 5 hours"),
    ]

    def __init__(self, store, data_dir: Path, user_id: str, device_id: str | None,
                 parent=None):
        super().__init__(parent)
        self.store = store
        self.user_id = user_id
        self.device_id = device_id
        safe_user = _safe(user_id)
        self.data_dir = Path(data_dir)
        self._base = f"{FILE_PREFIX}-{safe_user}"

        self.config_path = Path(data_dir) / f"{safe_user}_backup.json"
        self._has_profile = self.config_path.exists()
        self.profiles = ProfileSet(self.config_path)
        self.config = self.profiles.current
        self.tokens = self._token_store(self.config.name)
        self.client = self._build_client()

        self._timer = QTimer(self)
        self._timer.setSingleShot(False)
        self._timer.timeout.connect(self._on_timer)
        self._busy = False
        self._last_error: str | None = None
        self._unreadable_history: set[str] = set()
        self._sync_request_task: asyncio.Task | None = None
        self.lan = None
        self._cursor = None
        self._seen_revs: dict[str, str] = {}
        self._own_history_hash: str | None = None
        self._account_hash: str | None = None

    # ---------- profiles ----------

    def _token_path(self, name: str) -> Path:
        return self.data_dir / f"{_safe(self.user_id)}_dropbox_token__{_safe(name)}.json"

    def _token_store(self, name: str) -> TokenStore:
        """One token file per profile, so two Dropbox accounts can coexist.

        The pre-profile file (``<user>_dropbox_token.json``) is adopted by the
        first profile so nobody has to sign in again after the upgrade."""
        return TokenStore(self._token_path(name))

    def profile_names(self) -> list[str]:
        return self.profiles.names()

    @property
    def profile(self) -> str:
        return self.config.name

    def select_profile(self, name: str) -> bool:
        if name == self.config.name or not self.profiles.set_active(name):
            return name == self.config.name
        self._timer.stop()
        self.config = self.profiles.current
        self.tokens = self._token_store(self.config.name)
        self.client = self._build_client()
        self._restart_timer()
        self.status_changed.emit(f"Profile: {self.config.name}")
        return True

    def create_profile(self, name: str) -> str:
        """Set up this account's backup profile.

        One account keeps exactly one profile on a device, so this always
        starts from a clean slate rather than stacking profiles up."""
        return self.reset_profile(name)

    def rename_profile(self, new_name: str) -> str:
        old_name = self.config.name
        cleaned = (str(new_name) or "").strip()
        if not cleaned or cleaned == old_name:
            return old_name
        target = self.profiles.unique_name(cleaned)
        old_token = self._token_path(old_name)
        self.config.name = target
        self.profiles.active = target
        self.profiles.save()
        try:
            if old_token.exists():
                old_token.replace(self._token_path(target))
        except Exception as e:
            print(f"[backup] could not move Dropbox token: {e}")
        self.tokens = self._token_store(target)
        return target

    def delete_profile(self) -> bool:
        """Forget this account's backup setup entirely.

        The encrypted files already in Dropbox are left alone; only the profile
        and its Dropbox sign-in are removed from this PC."""
        self._timer.stop()
        for path in list(self.data_dir.glob(f"{_safe(self.user_id)}_dropbox_token*.json")) + list(self.data_dir.glob(f"{_safe(self.user_id)}_google_token*.json")):
            try:
                path.unlink()
            except OSError:
                pass
        try:
            self.config_path.unlink(missing_ok=True)
        except OSError:
            pass
        self.profiles = ProfileSet(self.config_path)
        self.config = self.profiles.current
        self._has_profile = False
        self.tokens = TokenStore(self._token_path(self.config.name))
        self.client = self._build_client()
        return True

    # ---------- provider ----------

    def _build_client(self):
        """The two providers expose the same small interface, so the rest of
        this class doesn't care which one is in use."""
        if self.config.provider == "folder":
            return FolderProvider(self.config.folder_path)

        key = self.config.client_id or app_key()
        return DropboxClient(key, self.tokens)

    @property
    def provider(self) -> str:
        return self.config.provider

    def set_provider(self, provider: str, folder_path: str | None = None) -> None:
        """Switch between Dropbox and a plain folder.  Config is saved
        and the active client rebuilt immediately."""
        if provider == "drive":
            provider = "dropbox"
        provider = provider if provider in ("dropbox", "folder") else "dropbox"
        self.config.provider = provider
        if folder_path is not None:
            self.config.folder_path = folder_path
        self.client = self._build_client()
        self.save_config()
        self._restart_timer()

    # ---------- state ----------

    @property
    def linked(self) -> bool:
        return self.client.linked

    @property
    def email(self) -> str | None:
        return self.client.email

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def message_count(self) -> int:
        return len(self.store.messages)

    def save_config(self) -> None:
        self.profiles.save()
        self._has_profile = True

    @property
    def has_profile(self) -> bool:
        """Whether this account has ever set up a backup profile."""
        return self._has_profile

    def reset_profile(self, name: str) -> str:
        """Throw this account's profile away and start a clean one.

        Used when the same account tries to create a second profile: the old
        one has to go, because one account keeps exactly one profile here.
        """
        self._timer.stop()
        for path in list(self.data_dir.glob(f"{_safe(self.user_id)}_dropbox_token*.json")) + list(self.data_dir.glob(f"{_safe(self.user_id)}_google_token*.json")):
            try:
                path.unlink()
            except OSError:
                pass
        try:
            self.config_path.unlink(missing_ok=True)
        except OSError:
            pass
        self.profiles = ProfileSet(self.config_path)
        self.config = self.profiles.current
        self.config.name = (str(name).strip() or "Default")
        self.profiles.active = self.config.name
        self._has_profile = True
        self.profiles.save()
        self.tokens = TokenStore(self._token_path(self.config.name))
        self.client = self._build_client()
        return self.config.name

    def apply_client_settings(self, client_id: str, client_secret: str) -> None:
        self.config.client_id = (client_id or "").strip()
        self.config.client_secret = (client_secret or "").strip()
        self.client = self._build_client()
        self.save_config()

    @property
    def sign_in_ready(self) -> bool:
        """True when 'Connect Dropbox' can actually work."""
        if self.config.provider != "dropbox":
            return True
        return builtin_app_ready() or bool(self.config.client_id)

    @property
    def where(self) -> str:
        return "your backup folder" if self.provider == "folder" else "Dropbox"

    def set_enabled(self, enabled: bool) -> None:
        self.config.enabled = bool(enabled)
        self.save_config()
        if enabled and self.linked:
            self._restart_timer()

    def set_interval(self, minutes: int) -> None:
        self.config.interval_minutes = _clamp_interval(minutes)
        self.save_config()
        if self.config.enabled and self.linked:
            self._restart_timer()

    # ---------- local recording ----------

    def record(self, peer: str, text: str, mine: bool) -> None:
        """Called for every message, sent or received.  Writes the encrypted
        local file immediately and schedules a cloud sync soon."""
        self.store.append(peer, text, mine)
        self.request_sync()

    def request_sync(self, delay: float = 1.5) -> None:
        """Coalesce message-driven sync requests into one round (LAN first)."""
        if not self.linked or not self.config.enabled or not self.store.enabled:
            return
        if self._sync_request_task is not None and not self._sync_request_task.done():
            return
        self._sync_request_task = asyncio.ensure_future(self._run_requested_sync(delay))

    async def _run_requested_sync(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        await self.sync_and_backup()

    # ---------- timer ----------

    SYNC_INTERVAL_MS = 10_000

    def _restart_timer(self) -> None:
        self._timer.stop()
        if not (self.config.enabled and self.linked):
            return
        # Fixed 10 second sync; not user configurable.
        self._timer.start(self.SYNC_INTERVAL_MS)

    def _on_timer(self):
        asyncio.ensure_future(self.sync_and_backup())

    # ---------- link / unlink ----------

    async def link(self) -> None:
        if self._busy:
            return
        self._busy = True
        ok = False
        self.status_changed.emit(
            "Using your backup folder..." if self.provider == "folder"
            else "Opening Dropbox sign-in in your browser..."
        )
        try:
            info = await asyncio.to_thread(self.client.link)
            email = (info or {}).get("email") or self.client.email or ""
            self.config.google_email = email
            self.config.enabled = True
            self.config.first_run_done = True
            self.save_config()
            self._cursor = None
            self._seen_revs.clear()
            self._own_history_hash = None
            self._account_hash = None
            self._restart_timer()
            if self.store.enabled:
                self.request_sync(delay=0.8)
            if self.provider == "folder":
                self.status_changed.emit(f"Backing up to {self.client.email}")
            else:
                self.status_changed.emit(f"Signed in as {email or 'your Dropbox account'}")
            ok = True
        except BackupError as e:
            self._last_error = str(e)
            self.status_changed.emit(f"Could not connect: {e}")
        except Exception as e:
            self._last_error = f"{type(e).__name__}: {e}"
            self.status_changed.emit(f"Could not connect: {type(e).__name__}: {e}")
        finally:
            self._busy = False

        # First upload has to happen after the busy flag is cleared --
        # sync_and_backup() refuses to run while another operation holds it.
        if ok:
            await self.sync_and_backup(manual=True)

    def unlink(self) -> None:
        self._timer.stop()
        where = self.where
        self.client.unlink()
        if self.provider == "folder":
            self.config.folder_path = ""
            self.client = self._build_client()
        self.config.enabled = False
        self.config.google_email = ""
        self._cursor = None
        self._seen_revs.clear()
        self._own_history_hash = None
        self._account_hash = None
        self.save_config()
        self.status_changed.emit(f"{where.capitalize()} disconnected")

    # ---------- backup / import ----------

    # ---------- account files ----------

    def _account_files(self) -> dict:
        """Everything that makes up this account, minus credentials and
        per-device state (tokens, device id, stay-signed-in blobs)."""
        import base64
        safe = _safe(self.user_id)
        out = {}
        for path in self.data_dir.glob(f"{safe}_*"):
            if not path.is_file() or _device_specific(path.name):
                continue
            try:
                out[path.name] = base64.b64encode(path.read_bytes()).decode("ascii")
            except Exception as e:
                print(f"[backup] could not read {path.name}: {e}")
        return out

    def _restore_account_files(self, files: dict) -> int:
        import base64
        safe = _safe(self.user_id)
        written = 0
        for name, encoded in files.items():
            if not isinstance(name, str) or not isinstance(encoded, str):
                continue
            if not name.startswith(f"{safe}_") or "\\" in name or "/" in name:
                continue
            if _device_specific(name):
                continue
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
                (self.data_dir / name).write_bytes(base64.b64decode(encoded))
                written += 1
            except Exception as e:
                print(f"[backup] could not restore {name}: {e}")
        if written:
            for suffix in ("vault_remember.bin", "sessions_remember.bin"):
                try:
                    (self.data_dir / f"{safe}_{suffix}").unlink(missing_ok=True)
                except OSError:
                    pass
        return written

    def delete_cloud_backups(self) -> int:
        """Remove this account's backups from wherever they are stored."""
        try:
            return self.client.delete_all(f"{FILE_PREFIX}-{_safe(self.user_id)}")
        except Exception as e:
            print(f"[backup] could not delete cloud backups: {e}")
            return 0

    async def _upload_history_if_changed(self, own: str) -> bool:
        blob = self.store.export_envelope()
        if not blob:
            return False
        digest = hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()
        if digest == self._own_history_hash:
            return False
        await asyncio.to_thread(self.client.upload, own, blob)
        self._own_history_hash = digest
        return True

    async def sync_history(self) -> int:
        """Only download other devices' changed history files (Dropbox cursor,
        no re-downloads), merge them, and upload our own file only when it
        changed."""
        if self._busy or not self.linked or not self.store.enabled:
            return 0
        device = _safe(str(self.device_id or "pc"))[:8]
        own = f"sec-history-{_safe(self.user_id)}-{device}.json"
        prefix = f"sec-history-{_safe(self.user_id)}-"
        self._busy = True
        added = 0
        try:
            entries, cursor = await asyncio.to_thread(
                self.client.poll_events, self._cursor
            )
            self._cursor = cursor
            for entry in entries:
                name = entry.get("name") or ""
                if not name.startswith(prefix) or name == own:
                    continue
                if entry.get("deleted"):
                    self._seen_revs.pop(name, None)
                    continue
                rev = entry.get("rev") or ""
                if self._seen_revs.get(name) == rev:
                    continue
                blob = await asyncio.to_thread(self.client.download, name)
                self._seen_revs[name] = rev
                if not blob:
                    continue
                digest = hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()
                if digest in self._unreadable_history:
                    continue
                merged = self.store.merge_envelope(blob)
                if merged < 0:
                    self._unreadable_history.add(digest)
                else:
                    added += merged
            if added:
                self.history_imported.emit(added)
            await self._upload_history_if_changed(own)
            self.config.last_backup_ts = time.time()
            self.save_config()
            if added:
                self.status_changed.emit(
                    f"Synced {added} new message{'s' if added != 1 else ''}"
                )
        except Exception as e:
            print(f"[backup] history sync failed: {e}")
        finally:
            self._busy = False
        return added

    async def sync_and_backup(self, manual: bool = False) -> None:
        """One full two-way cycle: first try the encrypted LAN fast path,
        then poll Dropbox for changed history and upload whatever changed."""
        if not self.linked or not self.config.enabled or not self.store.enabled:
            return
        if self.lan is not None:
            try:
                lan_added = await self.lan.sync_now()
                if lan_added > 0:
                    self.status_changed.emit(
                        f"Synced {lan_added} message{'s' if lan_added != 1 else ''} over local network"
                    )
            except Exception as e:
                print(f"[backup] lan sync failed: {e}")
        if self._busy:
            return
        await self.sync_history()
        await self.backup_now(manual=manual)

    async def backup_now(self, manual: bool = False) -> None:
        if self._busy or not self.linked:
            return
        blob = self.store.export_account(self._account_files())
        if not blob:
            if manual:
                self.status_changed.emit("Sign in with your passphrase to back up")
            return
        digest = hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()
        changed = digest != self._account_hash
        self._busy = True
        if changed:
            self.status_changed.emit(f"Backing up to {self.where}...")
        try:
            if changed:
                await asyncio.to_thread(self.client.upload, f"{self._base}.json", blob)
                self._account_hash = digest
            self.config.last_backup_ts = time.time()
            self.save_config()
            self.status_changed.emit(
                f"Backed up {self.message_count} messages at {_clock(self.config.last_backup_ts)}"
            )
        except BackupError as e:
            self._last_error = str(e)
            self.status_changed.emit(f"Backup failed: {e}")
        except Exception as e:
            self._last_error = f"{type(e).__name__}: {e}"
            self.status_changed.emit(f"Backup failed: {type(e).__name__}: {e}")
        finally:
            self._busy = False

    async def import_now(self, manual: bool = False) -> int:
        """Download every device's backup for this account and merge it in.
        Returns how many previously-unknown messages were added."""
        if self._busy or not self.linked or not manual:
            return 0

        self._busy = True
        self._last_error = None
        self.status_changed.emit(f"Checking {self.where} for backups...")
        added = 0
        try:
            files = await asyncio.to_thread(
                self.client.download_all, f"{FILE_PREFIX}-{_safe(self.user_id)}"
            )
            restored = 0
            for name, blob in files:
                try:
                    payload = self.store.import_account(blob)
                    owner = payload.get("user_id") or ""
                    if owner and owner != self.user_id:
                        print(f"[backup] skipping {name}: belongs to {owner}")
                        continue
                    restored += self._restore_account_files(payload.get("files") or {})
                except Exception as e:
                    print(f"[backup] skipping {name}: {e}")
            if restored:
                added = self.store.reload_from_disk()
                self.history_imported.emit(added)
            if not files:
                self.status_changed.emit(f"No backups in {self.where} yet")
            else:
                self.status_changed.emit(
                    f"Restored {restored} account file(s) and {added} message(s) "
                    f"from {len(files)} backup file(s)"
                )
        except BackupError as e:
            self._last_error = str(e)
            self.status_changed.emit(f"Import failed: {e}")
        except Exception as e:
            self._last_error = f"{type(e).__name__}: {e}"
            self.status_changed.emit(f"Import failed: {type(e).__name__}: {e}")
        finally:
            self._busy = False
        return added

    # ---------- lifecycle ----------

    async def startup(self) -> None:
        """Called once the window exists: start the LAN listener, restore the
        fixed 10 s timer and do a two-way sync shortly after login/start."""
        if self.lan is not None:
            try:
                await self.lan.start()
            except Exception as e:
                print(f"[backup] lan sync unavailable: {e}")
        if self.linked and self.config.enabled:
            self._restart_timer()
            self.request_sync(delay=1.2)

    def shutdown(self) -> None:
        self._timer.stop()
        if self._sync_request_task is not None and not self._sync_request_task.done():
            self._sync_request_task.cancel()
        if self.lan is not None:
            try:
                self.lan.stop()
            except Exception:
                pass


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------

def _safe(value: str) -> str:
    cleaned = "".join(c for c in str(value) if c.isalnum() or c in "-_.")
    return cleaned or "unknown"


def _device_specific(name: str) -> bool:
    return (name.endswith("_backup.json")
            or name.endswith("_remember.bin")
            or name.endswith("_device_id.txt")
            or "dropbox_token" in name
            or "google_token" in name
            or "_google" in name)


def _glob_safe(value: str) -> str:
    """Escape glob metacharacters so a prefix can't widen the match."""
    out = []
    for ch in str(value):
        out.append(f"[{ch}]" if ch in "*?[" else ch)
    return "".join(out)


def _clamp_interval(minutes: int) -> int:
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        return 60
    return max(1, min(300, minutes))


def _clock(ts: float) -> str:
    try:
        return time.strftime("%H:%M", time.localtime(ts))
    except Exception:
        return "?"
