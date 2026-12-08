# Telegram Phase 1 security

## Public-mode update

The bot now accepts private-chat requests from any Telegram user. Each user is routed
to a separate SQLite database and evidence directory; the configured admin retains
the pre-existing owner database, private Meta request and linked Instagram account.
Those two owner-specific features are hidden and guarded for other users. In groups,
commands produce only a private-chat link; no group case data is stored or exported.
This routing and isolation have mocked tests but have **not** been live-tested with
multiple Telegram accounts. Group members can still see anything a person sends to
the group themselves. Telegram bot chats are not end-to-end encrypted.

Public operation permits any Telegram user to consume local disk and processing
capacity. Per-user message throttling exists, but there is no aggregate storage quota,
registration approval, retention policy or production abuse protection. The owner's
ordinary backup does not include other user directories. The older private-only
description below is historical; it does not describe current access.

The optional Instagram integration uses only `graph.instagram.com` over HTTPS with
an Instagram API access token in the Authorization header, redirects disabled, and
no user-supplied URLs or session-cookie extraction. It is disabled by default.
Failures are UNKNOWN, back off, and do not classify accounts as unavailable. It
checks only the linked account represented by the configured token. Protect your
local configuration and never send the token to Telegram. Background notifications
may be lost on delivery errors; no silent inference about availability is made.

Current additions: ZIP export rechecks each recorded size/hash and rejects missing,
tampered, or unsafe paths. The database backup button sends only SQLite, not evidence
files. Confirmed record deletion retains evidence bytes on disk, which then need
separate private-data management. PDF and ZIP are generated in memory. The user
requested deletion of the legacy application files; Git history and existing databases
were not destroyed, so history may still contain legacy material.

Only configured numeric admin ID in its own private chat is authorized. The guard
runs before callback processing, download, state access and export. Unauthorized
users/groups receive no case data or response. Old button nonces are rejected after
navigation, confirmation, cancellation or restart. Updates are processed serially;
the private admin is limited to 20 updates per rolling 10 seconds.

Telegram bot chats are **not end-to-end encrypted**. Files are stored locally in
plaintext and also traverse Telegram. Protect the Windows account, disk and backups;
the bot does not encrypt files or configure ACLs. Never put tokens in chat or Git.
Only edit `.env.telegram` locally. Environment variables override its values.

Uploads: 10 MiB maximum; PNG/JPEG/PDF signatures, MP4 ftyp marker, UTF-8 text without
NUL; UUID disk paths and filename checks. This is basic format validation, not a
malware scanner or full file parser. Never execute evidence. Compressed Telegram
photos are Telegram's received bytes, not original source bytes: use Send as File
for integrity comparison. SHA-256 proves byte consistency, not ownership/authenticity.
Network download is buffered; Telegram-reported size is checked before download,
actual size and equality afterward. No arbitrary source URLs are fetched.

SQL is parameterized; foreign schemas fail closed. Database and evidence directory
configuration must remain under your control. Run only one launcher instance; the
Windows mutex does not protect deliberate direct Python invocations or other sessions.
Do not edit the database externally while previewing/exporting.

Logging is suppressed at the CLI boundary, including HTTP debug URLs. Runtime error
handler prints a generic message only. LOG_LEVEL is reserved, not applied in Phase 1.
Monitoring is absent regardless of MONITORING_ENABLED; EXPORT_DIRECTORY is reserved
because TXT is delivered from memory. No temporary export cleanup is required.

Git ignores local env, private-data, databases, venvs and bytecode. Place custom
evidence/backup locations outside Git or extend ignore rules. Secret heuristic scan
scope and results are in TEST_REPORT; this is not a full Git-history credential audit.
