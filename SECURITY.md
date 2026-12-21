# Security Policy

SEC is an end-to-end encrypted messenger and calling app for Windows and
Android. The relay only stores ciphertext, public keys and the social graph.

## Reporting a security issue

Please report suspected vulnerabilities privately first so there is time to
fix them before details are public.

- **Email:** rokasbutnorius12@gmail.com (subject: `SEC security report`)
- **GitHub:** [open an issue](https://github.com/RokasButnorius/Flashchat-Rebranding-To-SEC-Secure-Chat/issues)
- **security.txt:** https://flashchat.store/.well-known/security.txt

Useful details to include:

- affected version (`MUO26 V1.1.1` or newer) and platform (Windows / Android)
- steps to reproduce and what you expected to happen
- any proof-of-concept or logs (never include your own password, recovery
  key or private keys - nobody from SEC will ask for them)

Please allow a reasonable window to investigate and release a fix before
publishing details.

## Audits and scans

Security audit reports and third-party scans for current and past releases:

**https://flashchat.store/security/**

For MUO26 V1.1.1 (21 December 2026):

- self-conducted static audit report (PDF, Android APK + Windows desktop),
  including review of the encrypted LAN sync, friend-request enforcement and
  profile/avatar privacy code
- Bandit 0 high / 0 medium / 91 low across 9,640 lines of first-party Python;
  pip-audit 0 known vulnerabilities across 34 packages
- VirusTotal - 0/67 detections on `SEC-MUO26-V1.1.1.apk`, 0/66 on
  `SECSetup-1.1.1.exe` (21 December 2026)

For MUO26 V1.1 (20 December 2026):

- self-conducted static audit report (PDF, Android APK + Windows desktop)
- AppKavo automated APK audit - 89/100 (0 critical, 1 high, 2 medium, 0 low; PDF mirrored on the site)
- VirusTotal - 0/67 detections on `SEC-MUO26-V1.1.apk`, 0/65 on `SECSetup-1.1.exe` (20 December 2026)

The self-audit is not a substitute for an independent third-party penetration
test or certification. Findings and limitations are listed in the report.
