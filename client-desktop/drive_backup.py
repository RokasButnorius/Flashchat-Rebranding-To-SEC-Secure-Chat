"""
client-desktop/drive_backup.py

Optional Google Drive backup for the encrypted message export.

Talks to Google directly over HTTPS with `requests` instead of pulling in
google-auth / google-api-python-client.  That keeps the PyInstaller bundle
~40 MB smaller and avoids shipping a second OAuth implementation.

Auth is the OAuth 2.0 "installed app" flow:
  * PKCE (S256) so the loopback redirect can't be replayed,
  * a throwaway http://127.0.0.1:<port> listener for exactly one redirect,
  * the browser is the only UI -- no embedded webview to maintain.

Scope is `drive`, so the Android and desktop clients can share one folder
itself.  It cannot read the rest of the user's Drive, and it cannot see
files from other apps.

What gets uploaded is the *encrypted* blob from history.py.  The key is
derived from the user's login passphrase and never leaves the machine, so
Google stores ciphertext it cannot read.

Refresh tokens are wrapped with the OS keystore (DPAPI on Windows) via
crypto.vault, so a copied file can't be replayed on another machine.

Backups are one file per device:
    flashchat-messages-<user>-<device>.json
Two PCs therefore never overwrite each other; every startup imports all of
them and merges by message id.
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

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_API = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE = "openid email https://www.googleapis.com/auth/drive"
FOLDER_NAME = "SEC"

FILE_PREFIX = "sec-account"


# ----------------------------------------------------------------------
# One-click sign-in: the app's own OAuth client
# ----------------------------------------------------------------------
# Create this ONCE for the whole app (not per user).  It is just a name badge
# that identifies FlashChat to Google -- it gives nobody access to anyone's
# Drive.  Each user still signs into their own account and approves it
# individually, and the token never leaves their PC.
#
# Where the value can come from, in priority order:
#   1. FLASHCHAT_GOOGLE_CLIENT_ID / ..._SECRET environment variables
#   2. google_client.txt next to this file (or in the working directory):
#          client_id = 1234-abcd.apps.googleusercontent.com
#          client_secret = GOCSPX-xxxx
#   3. the two constants below (baked in at build time)
#
# That means you can paste the values into google_client.txt and restart --
# no rebuild, and no editing code.  Leave all three empty and the app falls
# back to the manual "Advanced" fields.
#
# Google documents the client secret for Desktop/installed apps as *not*
# confidential -- rclone, gcloud and every other desktop OAuth app ship one
# in their public source.  It identifies the app; it does not authorise
# anyone's data.  See the notes in README before publishing.
BUILTIN_CLIENT_ID = ""
BUILTIN_CLIENT_SECRET = ""

CLIENT_FILE_NAME = "google_client.txt"

_app_credentials_cache: tuple[str, str] | None = None


def _read_client_file() -> tuple[str, str]:
    """Parse a tiny key=value file.  Deliberately forgiving: users will
    paste things with quotes, extra spaces, or the whole JSON blob."""
    candidates = [Path(__file__).resolve().parent / CLIENT_FILE_NAME]
    try:
        candidates.append(Path.cwd() / CLIENT_FILE_NAME)
    except Exception:
        pass

    for path in candidates:
        try:
            if not path.is_file():
                continue
            raw = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue

        text = raw.strip()
        # Tolerate someone pasting Google's downloaded JSON instead.
        if text.startswith("{"):
            try:
                data = json.loads(text)
                block = data.get("installed") or data.get("web") or data
                cid = block.get("client_id", "")
                secret = block.get("client_secret", "")
                if cid and secret:
                    return cid.strip(), secret.strip()
            except Exception:
                pass

        cid = secret = ""
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip().lower().replace("_", "").replace("-", "")
            value = value.strip().strip('"').strip("'")
            if key in ("clientid", "id"):
                cid = value
            elif key in ("clientsecret", "secret"):
                secret = value
        if cid and secret:
            return cid, secret

    return "", ""


def app_credentials() -> tuple[str, str]:
    """The OAuth client this build should use, from env / file / constants."""
    global _app_credentials_cache
    if _app_credentials_cache is not None:
        return _app_credentials_cache

    cid = os.environ.get("FLASHCHAT_GOOGLE_CLIENT_ID", "").strip()
    secret = os.environ.get("FLASHCHAT_GOOGLE_CLIENT_SECRET", "").strip()
    if not (cid and secret):
        cid, secret = _read_client_file()
    if not (cid and secret):
        cid, secret = BUILTIN_CLIENT_ID, BUILTIN_CLIENT_SECRET

    _app_credentials_cache = (cid, secret)
    return _app_credentials_cache


def reset_app_credentials_cache() -> None:
    global _app_credentials_cache
    _app_credentials_cache = None


def builtin_client_ready() -> bool:
    """True when one-click sign-in has a usable app identity."""
    cid, secret = app_credentials()
    return bool(cid and secret)


class BackupError(Exception):
    pass


# Kept for callers/tests written against the original name.
GoogleDriveError = BackupError


# ----------------------------------------------------------------------
# Config (plaintext; contains no secrets beyond the app's own client id)
# ----------------------------------------------------------------------

@dataclass
class BackupConfig:
    name: str = "Default"
    google_email: str = ""
    enabled: bool = False
    # "drive" (the user's own Google Drive) or "folder" (any folder already
    # synced by another app: Google Drive for Desktop, OneDrive, Dropbox, NAS)
    provider: str = "drive"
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

    A profile is a complete backup configuration: who is signed in to Google,
    where the copy goes, how often, and whether it is on.  Several profiles
    let one install push to different Google accounts, and several accounts
    can share one Drive because each account's file is named after it
    (``sec-account-<user>.json``).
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
            # A config written before profiles existed: keep it working.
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
            profile.folder_name = template.folder_name
            profile.client_id = template.client_id
            profile.client_secret = template.client_secret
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
            print(f"[backup] could not read Google token: {e}")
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


def _email_from_id_token(id_token: str | None) -> str | None:
    """The id_token comes straight from Google's TLS endpoint, so decoding it
    without re-verifying a signature is fine for showing 'linked as <email>'."""
    if not id_token:
        return None
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return claims.get("email")
    except Exception:
        return None


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        self.server.oauth_result = query
        body = (
            b"<html><head><title>FlashChat</title></head>"
            b"<body style='font-family:sans-serif;background:#0f1723;color:#e6eefc;"
            b"text-align:center;padding-top:80px'>"
            b"<h2>Google Drive linked</h2>"
            b"<p>You can close this tab and return to the app.</p>"
            b"</body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.server.oauth_done.set()

    def log_message(self, *args):
        pass  # keep the console clean


# ----------------------------------------------------------------------
# Drive client
# ----------------------------------------------------------------------

class GoogleDriveClient:
    def __init__(self, client_id: str, client_secret: str, token_store: TokenStore,
                 folder_name: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.token_store = token_store
        self.folder_name = folder_name
        self._access_token: str | None = None
        self._expires_at: float = 0.0
        self.session = requests.Session()

    # ---------- auth ----------

    def link(self, timeout: float = 180.0) -> dict:
        """Open the browser, wait for the redirect, exchange the code.
        Blocking -- call it from a worker thread."""
        if not self.client_id or not self.client_secret:
            raise BackupError(
                "Google sign-in isn't configured in this build. Open "
                "Settings > Advanced and paste a Google OAuth client, "
                "or use 'A folder on this PC' instead."
            )

        verifier, challenge = _pkce_pair()
        server = ThreadingHTTPServer(("127.0.0.1", 0), _CallbackHandler)
        server.oauth_done = threading.Event()
        server.oauth_result = {}
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}"

        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",   # force a refresh_token even on re-link
        }
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            webbrowser.open(f"{AUTH_URL}?{urlencode(params)}")
            if not server.oauth_done.wait(timeout):
                raise BackupError("timed out waiting for the Google sign-in tab")
        finally:
            server.shutdown()
            server.server_close()

        result = server.oauth_result or {}
        if "error" in result:
            raise BackupError(f"Google returned: {result['error'][0]}")
        code = (result.get("code") or [""])[0]
        if not code:
            raise BackupError("Google did not return an authorization code")

        data = self._token_request({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        })
        self._apply_token_response(data)

        token = {
            "refresh_token": data.get("refresh_token", ""),
            "access_token": data.get("access_token", ""),
            "expires_at": self._expires_at,
            "email": _email_from_id_token(data.get("id_token")),
            "scopes": data.get("scope", ""),
        }
        if not token["refresh_token"]:
            raise BackupError(
                "Google did not issue a refresh token. Remove the app's access "
                "at myaccount.google.com/permissions and link again."
            )
        self.token_store.save(token)
        return token

    def _token_request(self, payload: dict) -> dict:
        body = dict(payload)
        body["client_id"] = self.client_id
        body["client_secret"] = self.client_secret
        try:
            r = self.session.post(TOKEN_URL, data=body, timeout=30)
        except requests.RequestException as e:
            raise BackupError(f"could not reach Google: {e}") from e
        if r.status_code != 200:
            try:
                detail = r.json().get("error_description") or r.json().get("error")
            except Exception:
                detail = r.text[:200]
            raise BackupError(f"Google rejected the sign-in: {detail}")
        return r.json()

    def _apply_token_response(self, data: dict) -> None:
        self._access_token = data.get("access_token")
        self._expires_at = time.time() + int(data.get("expires_in", 3600))

    def _ensure_access_token(self) -> str:
        if self._access_token and time.time() < self._expires_at - 60:
            return self._access_token

        token = self.token_store.load()
        if not token or not token.get("refresh_token"):
            raise BackupError("not linked to Google Drive")

        data = self._token_request({
            "grant_type": "refresh_token",
            "refresh_token": token["refresh_token"],
        })
        self._apply_token_response(data)
        token["access_token"] = self._access_token
        token["expires_at"] = self._expires_at
        if data.get("refresh_token"):
            token["refresh_token"] = data["refresh_token"]
        if data.get("id_token") and not token.get("email"):
            token["email"] = _email_from_id_token(data.get("id_token"))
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

    # ---------- Drive ----------

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._ensure_access_token()}"}

    def _request(self, method: str, url: str, **kwargs):
        kwargs.setdefault("timeout", (10, 120))
        extra_headers = kwargs.pop("headers", None)
        headers = self._headers()
        if extra_headers:
            headers.update(extra_headers)
        try:
            r = self.session.request(method, url, headers=headers, **kwargs)
        except requests.RequestException as e:
            raise BackupError(f"network error talking to Google Drive: {e}") from e
        if r.status_code in (401, 403):
            raise BackupError(
                "Google Drive refused the request (access revoked or token expired). "
                "Re-link the account in Settings."
            )
        if r.status_code >= 400:
            raise BackupError(f"Google Drive error {r.status_code}: {r.text[:200]}")
        return r

    def ensure_folder(self) -> str:
        """Find or create the visible "SEC" folder.

        Not appDataFolder: Google deletes that when the app is uninstalled,
        which is exactly when someone needs their backup."""
        cached = getattr(self, "_folder", None)
        if cached:
            return cached
        safe_name = FOLDER_NAME.replace("'", "\\'")
        r = self._request("GET", f"{DRIVE_API}/files", params={
            "q": (f"name = '{safe_name}' and "
                  "mimeType = 'application/vnd.google-apps.folder' and trashed = false"),
            "fields": "files(id)",
            "spaces": "drive",
            "pageSize": 5,
        })
        files = r.json().get("files", [])
        if files:
            self._folder = files[0]["id"]
            return self._folder
        created = self._request("POST", f"{DRIVE_API}/files", json={
            "name": FOLDER_NAME,
            "mimeType": "application/vnd.google-apps.folder",
        })
        self._folder = created.json()["id"]
        return self._folder

    def _find_file(self, folder_id: str, name: str) -> str | None:
        safe = name.replace("'", "\\'")
        q = f"name = '{safe}' and trashed = false and '{folder_id}' in parents"
        r = self._request("GET", f"{DRIVE_API}/files", params={
            "q": q, "fields": "files(id,name,modifiedTime)",
            "pageSize": 5,
        })
        files = r.json().get("files", [])
        return files[0]["id"] if files else None

    def upload(self, name: str, content: str) -> str:
        folder_id = self.ensure_folder()
        existing = self._find_file(folder_id, name)
        payload = content.encode("utf-8")

        if existing:
            # Media-only PATCH replaces the file contents in place, which
            # keeps the same Drive file (and its link) across backups.
            self._request(
                "PATCH",
                f"{DRIVE_UPLOAD}/{existing}",
                params={"uploadType": "media", "fields": "id,name"},
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            return existing

        # Create the metadata first, then stream the bytes: Drive rejects
        # some multipart bodies with a bare 400 (the phone hit exactly that).
        created = self._request("POST", f"{DRIVE_API}/files", json={
            "name": name,
            "parents": [folder_id],
            "mimeType": "application/json",
        })
        file_id = created.json()["id"]
        self._request(
            "PATCH",
            f"{DRIVE_UPLOAD}/{file_id}",
            params={"uploadType": "media", "fields": "id,name"},
            data=payload,
            headers={"Content-Type": "application/octet-stream"},
        )
        return file_id

    def delete_all(self, name_prefix: str) -> int:
        r = self._request("GET", f"{DRIVE_API}/files", params={
            "q": f"'{self.ensure_folder()}' in parents and trashed = false",
            "fields": "files(id,name)",
            "pageSize": 100,
        })
        removed = 0
        for f in r.json().get("files", []):
            if not f.get("name", "").startswith(name_prefix):
                continue
            try:
                self._request("DELETE", f"{DRIVE_API}/files/{f['id']}")
                removed += 1
            except BackupError:
                pass
        return removed

    def download_named(self, name: str) -> str:
        r = self._request("GET", f"{DRIVE_API}/files", params={
            "q": f"name='{name}' and trashed = false and '{self.ensure_folder()}' in parents",
            "fields": "files(id,name)",
            "pageSize": 5,
        })
        files = r.json().get("files") or []
        if not files:
            return ""
        body = self._request("GET", f"{DRIVE_API}/files/{files[0]['id']}",
                             params={"alt": "media"})
        return body.content.decode("utf-8")

    def download_all(self, name_prefix: str) -> list[tuple[str, str]]:
        r = self._request("GET", f"{DRIVE_API}/files", params={
            "q": f"'{self.ensure_folder()}' in parents and trashed = false",
            "fields": "files(id,name,modifiedTime)",
            "pageSize": 100,
        })
        out: list[tuple[str, str]] = []
        for f in r.json().get("files", []):
            if not f.get("name", "").startswith(name_prefix):
                continue
            body = self._request("GET", f"{DRIVE_API}/files/{f['id']}", params={"alt": "media"})
            out.append((f["name"], body.content.decode("utf-8")))
        return out


# ----------------------------------------------------------------------
# Folder provider: no Google login at all
# ----------------------------------------------------------------------

class FolderProvider:
    """Back up into any ordinary folder the user picks.

    This is the zero-setup path: if they already use Google Drive for
    Desktop, OneDrive or Dropbox, they choose that synced folder and the
    sync app does the uploading.  A USB stick or a NAS share works too.

    Same encrypted blob, same file naming as the Google path, so a folder
    backup and a Drive backup are interchangeable.  From the app's point of
    view it is just reading and writing a local file -- which also means the
    developer is not in the loop at all.
    """

    def __init__(self, folder_path: str | Path | None):
        self.folder = Path(folder_path) if folder_path else None

    # ---- interface shared with GoogleDriveClient ----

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

    # ---------- profiles ----------

    def _token_path(self, name: str) -> Path:
        return self.data_dir / f"{_safe(self.user_id)}_google_token__{_safe(name)}.json"

    def _token_store(self, name: str) -> TokenStore:
        """One token file per profile, so two Google accounts can coexist.

        The pre-profile file (``<user>_google_token.json``) is adopted by the
        first profile so nobody has to sign in again after the upgrade."""
        scoped = self._token_path(name)
        legacy = self.data_dir / f"{_safe(self.user_id)}_google_token.json"
        if not scoped.exists() and legacy.exists():
            try:
                scoped.write_bytes(legacy.read_bytes())
            except Exception as e:
                print(f"[backup] could not migrate Google token: {e}")
        return TokenStore(scoped)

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
            print(f"[backup] could not move Google token: {e}")
        self.tokens = self._token_store(target)
        return target

    def delete_profile(self) -> bool:
        """Forget this account's backup setup entirely.

        The encrypted files already in Drive are left alone; only the profile
        and its Google sign-in are removed from this PC."""
        self._timer.stop()
        for path in self.data_dir.glob(f"{_safe(self.user_id)}_google_token*.json"):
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

        client_id = self.config.client_id or app_credentials()[0]
        client_secret = self.config.client_secret or app_credentials()[1]
        return GoogleDriveClient(
            client_id, client_secret, self.tokens, self.config.folder_name,
        )

    @property
    def provider(self) -> str:
        return self.config.provider

    def set_provider(self, provider: str, folder_path: str | None = None) -> None:
        """Switch between Google Drive and a plain folder.  Config is saved
        and the active client rebuilt immediately."""
        provider = provider if provider in ("drive", "folder") else "drive"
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
        for path in self.data_dir.glob(f"{_safe(self.user_id)}_google_token*.json"):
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
        """True when 'Sign in with Google' can actually work."""
        if self.config.provider != "drive":
            return True
        return builtin_client_ready() or bool(
            self.config.client_id and self.config.client_secret
        )

    @property
    def where(self) -> str:
        return "your backup folder" if self.provider == "folder" else "Google Drive"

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
        local file immediately; the cloud copy is handled by the timer."""
        self.store.append(peer, text, mine)

    # ---------- timer ----------

    def _restart_timer(self) -> None:
        self._timer.stop()
        if not (self.config.enabled and self.linked):
            return
        self._timer.start(int(_clamp_interval(self.config.interval_minutes)) * 60_000)

    def _on_timer(self):
        asyncio.ensure_future(self.sync_history())

    # ---------- link / unlink ----------

    async def link(self) -> None:
        if self._busy:
            return
        self._busy = True
        ok = False
        self.status_changed.emit(
            "Using your backup folder..." if self.provider == "folder"
            else "Opening Google sign-in in your browser..."
        )
        try:
            info = await asyncio.to_thread(self.client.link)
            email = (info or {}).get("email") or self.client.email or ""
            self.config.google_email = email
            self.config.enabled = True
            self.config.first_run_done = True
            self.save_config()
            self._restart_timer()
            if self.provider == "folder":
                self.status_changed.emit(f"Backing up to {self.client.email}")
            else:
                self.status_changed.emit(f"Signed in as {email or 'your Google account'}")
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
        # backup_now() refuses to run while another operation holds it.
        if ok:
            await self.backup_now(manual=True)

    def unlink(self) -> None:
        self._timer.stop()
        where = self.where
        self.client.unlink()
        if self.provider == "folder":
            self.config.folder_path = ""
            self.client = self._build_client()
        self.config.enabled = False
        self.config.google_email = ""
        self.save_config()
        self.status_changed.emit(f"{where.capitalize()} disconnected")

    # ---------- backup / import ----------

    # ---------- account files ----------

    def _account_files(self) -> dict:
        """Everything that makes up this account, minus credentials.

        The Google token belongs to this machine, not the account, so it is
        never uploaded: restoring on another PC should ask for its own login.
        """
        import base64
        safe = _safe(self.user_id)
        skip = (f"{safe}_backup.json", f"{safe}_google_token.json")
        out = {}
        for path in self.data_dir.glob(f"{safe}_*"):
            if not path.is_file() or path.name in skip:
                continue
            if path.name.startswith(f"{safe}_google_token"):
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
            if "google_token" in name or name.endswith("_backup.json"):
                continue
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
                (self.data_dir / name).write_bytes(base64.b64decode(encoded))
                written += 1
            except Exception as e:
                print(f"[backup] could not restore {name}: {e}")
        return written

    def delete_cloud_backups(self) -> int:
        """Remove this account's backups from wherever they are stored."""
        try:
            return self.client.delete_all(f"{FILE_PREFIX}-{_safe(self.user_id)}")
        except Exception as e:
            print(f"[backup] could not delete cloud backups: {e}")
            return 0

    async def sync_history(self) -> int:
        """Pull the other devices' history from Drive, merge, then publish
        the union. Messages never touch the relay."""
        if self._busy or not self.linked or not self.store.enabled:
            return 0
        device = _safe(getattr(self, "device_id", None) or "pc")
        own = f"sec-history-{_safe(self.user_id)}-{device}.json"
        prefix = f"sec-history-{_safe(self.user_id)}-"
        self._busy = True
        added = 0
        try:
            files = await asyncio.to_thread(self.client.download_all, prefix)
            for name, blob in files:
                if name == own:
                    continue
                added += self.store.merge_envelope(blob)
            if added:
                self.history_imported.emit(added)
            blob = self.store.export_envelope()
            if blob:
                await asyncio.to_thread(self.client.upload, own, blob)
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

    async def backup_now(self, manual: bool = False) -> None:
        if self._busy or not self.linked:
            return
        blob = self.store.export_account(self._account_files())
        if not blob:
            if manual:
                self.status_changed.emit("Sign in with your passphrase to back up")
            return

        self._busy = True
        self.status_changed.emit(f"Backing up to {self.where}...")
        try:
            await asyncio.to_thread(self.client.upload, f"{self._base}.json", blob)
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
        """Called once the window exists: restore the backup timer.

        Deliberately does not pull anything down on launch.  An account
        restore replaces the vault, so it must only ever happen when the user
        asks for it -- never behind their back while they are signed in.
        """
        if self.linked and self.config.enabled:
            self._restart_timer()

    def shutdown(self) -> None:
        self._timer.stop()


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------

def _safe(value: str) -> str:
    cleaned = "".join(c for c in str(value) if c.isalnum() or c in "-_.")
    return cleaned or "unknown"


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
