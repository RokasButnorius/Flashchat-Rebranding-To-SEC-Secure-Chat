# Changelog

All notable changes to SEC are recorded here. Versions use the app's own naming
(`MUO26 V1.0` = Major Update Of 2026, build 1.0).

## MUO26 V1.1.1 - 2026-12-21

Patch update focused on faster sync, friend requests and profile privacy.
Relay protocol bumped to 3; older builds are asked to update.

### Faster message sync
- LAN fast path on PC and Android: devices signed in to the same account on
  the same network discover each other with a small UDP broadcast (account
  tag only) and exchange their encrypted history envelopes directly over
  TCP. Everything is sealed with XChaCha20-Poly1305 using a key derived from
  the account identity key; nonces and timestamps block replays, and only
  devices holding the account identity key can read or forge the exchange.
- Dropbox stays as the long-distance backup path. Sync now uses an
  incremental cursor: one listing call per poll, downloads only changed
  history files, and uploads only when local history or account data changed.
- Automatic sync interval fixed at every 10 seconds (interval picker removed);
  message sent/received trigger, manual "Sync & back up now" and
  login/start triggers are kept.
- Android now applies incoming LAN history events while running.

### Friend requests
- Adding someone now sends a friend request; messaging and calling unlock
  only after the other person accepts. Incoming requests have Accept and
  Decline on PC and Android; outgoing ones show "request sent".
- Before acceptance, messages and calls are refused with:
  "Oh! Looks Like This User Hasnt Accepted Your Friend Request! Wait Until
  The Persons Profile Isnt Grayed Out". The relay enforces this
  (`not_friends`) and does not forward non-friend calls.
- Removing a friend removes the friendship on both sides.
- Pictures of removed friends are deleted from the cache, and a non-friend
  never gets a profile photo shown on PC or Android (grey placeholder only).

### Profiles and privacy
- Profiles and avatars are visible to accepted friends only: search results
  hide pictures (grey placeholder) until accepted, and the relay refuses
  avatar downloads for non-friends.
- The avatar encryption key is derived from the account identity key, so a
  picture set on one device opens on the account's other devices; avatar
  changes notify friends and every device of the account.
- Profiles are re-checked at launch and every 10 seconds, downloading a
  picture only when the server avatar version changed.
- Bio field removed from both clients.

### Security
- Relay protocol v3.
- Updated security audit report and VirusTotal scans on the site.

### Versions
- Desktop: MUO26 V1.1.1, installer `SECSetup-1.1.1.exe`, portable
  `SEC-MUO26-V1.1.1-win64.zip`.
- Android: versionCode 4, versionName `V1.1.1 (Major Update Of 2026) Code
  (MUO26-V1.1.1)`, `SEC-MUO26-V1.1.1.apk`.

## MUO26 V1.1 - 2026-12-20

Major update of 2026: Dropbox backup and two-way sync between devices, call
and screen-share fixes, and Android security hardening.

### Backup and sync
- Google Drive backup replaced with Dropbox (App Folder, PKCE public client,
  no app secret; refresh token wrapped with the OS keystore). Dropbox only
  ever stores ciphertext and the app can only see its own app folder.
- Encrypted account bundle (`sec-account-<user>.json`) plus per-device
  history files (`sec-history-<user>-<device>.json`) merged by message id.
- Two-way sync on PC and Android: on login/start, after every sent or
  received message (debounced ~2.5 s), on "Sync & back up now", and on the
  interval timer. A device that was offline pulls and merges the other
  device's history as soon as it is back and syncs.
- Restore from Dropbox on the login screen (new-device recovery) on PC and
  Android; the in-account restore button was removed.
- Fixed the desktop history key mismatch: manual sign-in now uses the shared
  account history key and migrates older passphrase-keyed history files.
- Fixed the PC/Android timestamp-unit mismatch when merging history
  (seconds vs milliseconds).
- Account bundles no longer include per-device files (device id,
  stay-signed-in blobs, cloud tokens) and stale remember blobs are cleared on
  restore.
- File export / import kept on both platforms.

### Calls
- Fixed calls to the PC: ICE candidates that arrived while the PC was ringing
  were dropped; they are now queued and added when the call is answered.
- Fixed phone ICE signaling (`rtc_ice_candidate`) so the relay forwards it,
  and fixed desktop candidate parsing on aiortc 1.15.
- Remote hang-up / decline (`rtc_end`) is handled on desktop.
- Voice calls are audio-only; Android camera capture raised to 720p / 30 fps.

### Screen sharing and connection quality
- Android captures at the phone's real aspect ratio (capped at 1920 on the
  long side) instead of squeezing a portrait screen into landscape 720p;
  hardware H.264 baseline is preferred for encoding, with higher bitrate
  targets on both clients.
- Adaptive quality on both clients: WebRTC stats polled every 2 s; on weak
  or bad connections bitrate, fps and resolution step down and recover
  automatically.
- "Weak Wi-Fi" / "Bad Wi-Fi" badge on the Android call screen and
  "Weak connection" / "Poor connection" badge on the PC call overlay.

### Security hardening (Android)
- Build is non-debuggable (including CI) and no longer permits cleartext
  traffic; added a network security config with SPKI pins for flashchat.store.
- Removed the debug manifest overlay, set BootReceiver exported=false, added a
  RootBeer startup integrity check with a warning in Settings.
- Removed leftover Google Drive / Google OAuth UI and strings; removed test
  fixtures from the desktop bundle and moved call logs to the user data folder.
- Self-run security audit report and bug-reporting policy:
  https://flashchat.store/security/ (see also `SECURITY.md`).
- Third-party automated scans for this release: AppKavo APK audit 89/100
  (https://appkavo.com/report/2cfe5032e190, PDF mirrored on the security page)
  and VirusTotal 0/67 detections for the APK and 0/65 for the Windows installer
  (20 December 2026).

### Versions
- Desktop: MUO26 V1.1, installer `SECSetup-1.1.exe`, portable
  `SEC-MUO26-V1.1-win64.zip`.
- Android: versionName `V1.1 (Major Update Of 2026) Code (MUO26-V1.1)`,
  versionCode 3, `SEC-MUO26-V1.1.apk`.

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
