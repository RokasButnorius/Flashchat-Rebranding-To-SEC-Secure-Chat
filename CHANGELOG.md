# Changelog

All notable changes to SEC are recorded here. Versions use the app's own naming
(`MUO26 V1.0` = Major Update Of 2026, build 1.0).

## MUO26 V1.0.1 - 2026-12-20

### Relay (server)
- Protocol gate: `hello` and `register` must carry `"proto": 2`. Connections
  from older clients are answered with `update_required` and closed, so old
  builds cannot register or sign in any more.
- Fixed `get_recovery` crashing with a missing `time` import.
- Relayed source synced to the version running in production (recovery keys,
  session reset, group avatars, admin tools).

### Clients
- Desktop and Android send `"proto": 2` in `hello` and `register`.
- Version bumped to MUO26 V1.0.1 (Android versionCode 2, installer SECSetup-1.0.1).

## MUO26 V1.0 - 2026-12-13

Major update of 2026.

### Android (client_android_latest)
- Rewritten in Kotlin + Jetpack Compose with the Python crypto core running
  through Chaquopy (replaces the old Kivy client).
- End-to-end encrypted messaging with X3DH + Double Ratchet.
- Voice and video calls over WebRTC, with camera, screen sharing, mute,
  deafen and audio output switching.
- Background foreground-service with stock Android message and call
  notifications; reconnects and re-registers after network changes.
- Encrypted local message history that survives restarts.
- Encrypted account backup and restore to a file.
- 12-word recovery key (changeable) and permanent 14-word 2-step key.
- Sign-in / sign-up flows: sign-up is refused when the username already exists
  on the relay; incorrect password offers recovery-key reset.
- Four themes shared with the desktop client, new app icon.
- Privacy policy consent on first launch, developer mode removed.

### Windows (client-desktop)
- New installer built with Inno Setup: per-user install, Start Menu and
  Desktop shortcuts, uninstall entry in Apps & Features.
- Portable build remains available as a zip.
- Themes matching the mobile client (Midnight Blue, Royal Purple, Ember, Teal)
  and the same Carlito typography.
- Recovery keys (12-word and permanent 14-word) and password change.
- Encrypted account export/import with password restore at sign-in.
- Sharing one message-history format with Android so a backup from one client
  can be read and merged by the other.
- Automatic reconnect with backoff when the relay drops.
- Call fixes: correct connected detection (audio can flow while the peer
  connection still reports "connecting"), end/decline signals are sent and
  handled, ringtone stops reliably, drawn icons replace glyph fonts.
- Groups and built-in avatars removed; profiles use uploaded pictures or
  initials.
- Console window removed; logs go to `%USERPROFILE%\.privacy-messenger\app.log`.

### Relay (server)
- Signup protection: registering a different identity for an existing username
  is refused (`account_exists`) instead of replacing the account's keys.
- `session_reset` forwarding so clients can recover from stale ratchet state.
- Account recovery storage: write-once permanent key and replaceable 12-word
  key, with fetch throttling.
- Version gate, tamper checks and tester PINs removed; live announcements kept.
- Admin tools for announcements (`manage_server.bat`).

### Removed
- Google Drive backup. The OAuth scope is restricted, requires Google
  verification and a paid CASA assessment, and per-client file access broke
  cross-device sync. Backups are encrypted files the user owns.
