# SEC Secure Chat

[![Build](https://github.com/RokasButnorius/Flashchat-Rebranding-To-SEC-Secure-Chat/actions/workflows/build.yml/badge.svg)](https://github.com/RokasButnorius/Flashchat-Rebranding-To-SEC-Secure-Chat/actions/workflows/build.yml)

**End-to-end encrypted messaging and calling for Windows and Android.**

Project started 2026-06 · Current release **MUO26 V1.1.1** (Major Update Of 2026)
Made by [Rokas Butnorius](https://github.com/RokasButnorius)

Desktop and mobile clients talk to a **dumb relay**: it stores ciphertext and the
social graph, never message plaintext or private keys.

> **Status:** early release. The protocol is stable but the apps are young.
> Not independently audited by a third party. Security audit reports and
> third-party scans: **https://flashchat.store/security/** - found a problem?
> Report it privately: see [SECURITY.md](SECURITY.md) or email
> rokasbutnorius12@gmail.com.

---

## Downloads

Everything is on the website: **https://flashchat.store**

| Platform | Build | Notes |
|----------|-------|-------|
| **Windows** | Installer (`SECSetup-1.1.1.exe`) | Per-user install, shortcuts, uninstaller. No admin needed. |
| **Windows** | Portable (`SEC-MUO26-V1.1.1-win64.zip`) | Unpack and run `Sec.exe`. |
| **Android** | `SEC-MUO26-V1.1.1.apk` | Android 9+, arm64 and x86_64. |

The website also lists every previous build, so older versions stay downloadable.

---

## Features

- **E2EE messaging** - X3DH session setup + Double Ratchet (libsodium via PyNaCl)
- **Voice and video calls** - WebRTC (DTLS-SRTP encrypted media)
  - Desktop: microphone, camera, screen share, per-device pickers
  - Android: microphone, camera, screen share, speaker/earpiece/bluetooth
- **Encrypted local vault** - private keys never leave the device and are
  protected by your password (Argon2id)
- **Recovery keys**
  - 12-word key: resets your password, can be changed
  - 14-word key: permanent, also lets you reset everything
  - both are sealed with Argon2id and stored as ciphertext
- **Backup, sync and restore** - encrypted account bundle exported to a file
  or your own Dropbox app folder; two-way history sync between PC and phone
  (on login/start, after messages, on demand and on the timer); restore from
  Dropbox right on the sign-in screen for a new device
- **Friend requests and private profiles** - adding someone sends a request
  that must be accepted before messaging or calling; profiles and pictures
  are only visible to accepted friends
- **Fast encrypted LAN sync** - same-account devices on the same network
  exchange history directly (account-key sealed), with Dropbox as the
  long-distance backup and a fixed 10 second background check
- **Adaptive screen sharing and calls** - H.264 hardware encoding and
  bitrate/fps/resolution tuning from live connection stats, with a weak/bad
  Wi-Fi badge on the phone and a connection badge on the PC
- **Themes** - Midnight Blue, Royal Purple, Ember, Teal (same on both clients)
- **Profiles, avatars, presence, contacts, blocking**
- **Background service on Android** - stock notifications for messages and calls
- **Anonymous mode** - temporary identity, nothing written to disk

The relay never receives message content, media, or private keys.

---

## Clients

| Client | Stack | Location |
|--------|-------|----------|
| **Windows** | Python 3, PySide6, qasync, aiortc | `client-desktop/` |
| **Android** | Kotlin, Jetpack Compose, Chaquopy (Python core), WebRTC | `client_android_latest/` |
| **Android (old)** | Kivy / Buildozer - superseded, kept for history | `client_mobile_outdated/` |

Both clients connect to **`wss://relay.flashchat.store`**.

---

## Quick start (from source)

### Windows

```powershell
cd client-desktop
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Build the release yourself:

```powershell
pip install pyinstaller
pyinstaller Sec.spec --noconfirm
```

The installer is built with Inno Setup:

```powershell
iscc installer\sec.iss
```

### Android

```bash
cd client_android_latest
./gradlew :app:assembleDebug
```

The APK lands in `app/build/outputs/apk/debug/app-debug.apk`.
Requires JDK 17, the Android SDK, and Python 3.10+ on PATH for Chaquopy.

---

## How it works

```
client  <-- wss (ciphertext + social graph) -->  relay  <-- wss -->  client
```

- Each account has one identity key pair; every device holds the same identity
  (restored from your encrypted backup) so contacts keep working across devices.
- The relay stores: public keys, contacts, presence, ciphertext message
  envelopes, and encrypted avatars. Nothing else.
- Calls are peer-to-peer WebRTC. The relay only carries SDP/ICE signalling, and
  each SDP fingerprint is signed with the caller's identity key so a relay
  cannot silently insert itself into a call.
- Message history is encrypted at rest with a key derived from the account
  identity, so a backup taken on one device can be restored and merged on
  another.

---

## Repository layout

```
client-desktop/         Windows client + Inno Setup script
client_android_latest/  Android client (current)
client_mobile_outdated/ Old Kivy client (no longer maintained)
server/                 Relay (websockets + SQLite)
shared/                 Protocol notes and shared assets
.github/workflows/      CI: portable build, installer, APK, release
```

---

## Changelog

See [CHANGELOG.md](CHANGELOG.md). Latest:

### MUO26 V1.1.1 - 2026-12-21
- Friend requests (accept/decline) required before messaging or calling; profiles and photos visible to accepted friends only
- Encrypted LAN sync between same-account devices on the same network; Dropbox cursor polling and change-only uploads
- Fixed 10 second automatic sync; bio removed; profile picture key synced across devices
- Relay protocol v3

### MUO26 V1.1 - 2026-12-20
- Dropbox encrypted backup, two-way history sync and login-screen restore on PC and Android
- Sync triggers: login/start, after every message, manual button and timer
- Calls fixed both ways (ICE queue on PC, correct signaling + candidate parsing, rtc_end)
- Sharper screen share with hardware H.264 and adaptive bitrate/fps/resolution; weak/bad Wi-Fi badge
- Android hardening: non-debuggable, cleartext blocked, certificate pins, root check
- Security audit reports: https://flashchat.store/security/

### MUO26 V1.0.1 - 2026-12-20
- Relay protocol gate: outdated clients that do not send the current protocol
  version are refused at connect, so old builds can no longer sign up or sign in
- Recovery-key lookups fixed on the relay (missing clock import)
- Desktop and Android clients send protocol version 2 on connect and register

### MUO26 V1.0 - Major Update Of 2026
- Android client rewritten in Kotlin/Compose with the Python crypto core
- Encrypted backup/restore of the whole account between devices
- Voice/video calls on Android, including screen sharing
- 12-word and permanent 14-word recovery keys
- Themes shared by both clients; new app icon
- Windows installer (Inno Setup) alongside the portable zip
- Relay: tamper/version gate removed, announcements kept, account-exists
  protection on signup, stale-session handling

---

## License

See [LICENSE](LICENSE).
