# Insta Monitor — private Telegram evidence tracker

**Under development; not production-ready.** The existing bot uses local polling,
SQLite and local evidence files. The running process may use an earlier version until
it is restarted. See [test results](TEST_REPORT.md) for observed live and mocked results.

## Windows setup

From PowerShell in this folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
# Edit .env.telegram locally; enter bot token and numeric admin ID. Never share the token.
powershell -NoProfile -ExecutionPolicy Bypass -File .\test-telegram.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-telegram.ps1
```

The execution-policy change applies to that process only. Setup installs pinned
dependencies into `.venv-telegram` and preserves existing configuration. Stop with
Ctrl+C. **Anyone who finds the bot can use its public functions in a private chat**
while it is running. Each Telegram user has a separate local database and evidence
directory. `TELEGRAM_ADMIN_ID` identifies the owner and retains access to the original
data, the owner's Meta request workflow and linked Instagram integration; those two
owner-specific features are not shared with other users.

In groups and supergroups, commands receive only an **Open private chat** button;
case details, files and exports are handled in private chats, not inside the group.
Add the bot to a group and send `/start@YourBotUsername` to obtain the link. Telegram
privacy settings may limit which group messages reach a bot. Group workflow, public
access and cross-user isolation have not yet been live tested with a second account.
Public users' data consumes this computer's disk; leave the bot stopped if you do
not intend to accept public requests.

## What is implemented

### Prepare a Meta support response

Choose **Open Meta Case** (or send `/meta`) and create or resume a draft. **Add Form
Fields** lets you enter each exact label from the form, whether it is required, and
its character limit if shown. Add fields in form order; use **Edit Form Fields** to
correct their labels, requirements, or limits. The bot does not access the Meta page
or infer its fields. Authentication-secret fields are not supported: never send a
password, OTP, cookie or session token.

Choose **Enter Answers** to answer one field at a time; optional fields can be
skipped. **Back**, **Edit Answers**, and **Cancel** are available. Cancel leaves the
saved draft intact, including an in-progress field definition. Resume it through
`/meta` after restarting. Blank required answers are marked missing in Preview and
the TXT. A missing or skipped optional answer is marked not provided. Field labels
are limited to 200 characters, up to 50 fields per draft; the local answer ceiling
is 12,000 Unicode code points, and an individual Telegram text message may have a
lower length limit. If the form has a different counting rule, review it manually.

**Attach Evidence** stores received bytes locally with size and SHA-256. Use a file
attachment to avoid Telegram image compression. The TXT contains an evidence
inventory, not the attachments themselves. **Export Answers** sends a draft in the
entered form order; **Open Meta Request** opens the configured request link. You
must paste answers, attach evidence, review and submit yourself. No login, scraping,
form entry or submission is performed by the bot. Telegram and local storage are
not end-to-end encrypted; enter only the personal information needed for the request.

The menu links to case creation, evidence attachments, preview, export, search,
case listing, manual account observations and a basic dashboard. Cases require
confirmation before saving. Case details and statuses can be edited; deletion asks
for confirmation and removes database records, but **retains evidence files on disk**.
You can search up to 20 matching cases. Duplicate supported content pairs resolve
to the existing case; timestamp fields and entered URLs remain unaltered.

TXT, PDF, CSV, JSON and ZIP export are implemented. ZIP includes a manifest and
original file bytes, checked against SHA-256 before packaging, up to 40 MiB total
attachment size. PDF requires Arial on Windows or DejaVu Sans on Linux; verify
glyph rendering before relying on it. Preview, PDF, TXT and ZIP share the current
draft snapshot until case/evidence changes. CSV/JSON reflect stored current data.

Send files as documents to preserve bytes; Telegram may compress photos. Supported
files: PNG, JPEG, PDF, MP4 and UTF-8 TXT up to 10 MiB each. Text and URLs can be
stored as notes. Hashes establish byte integrity, not ownership or authenticity.
Drafts contain user-supplied unverified assertions and are for manual review only.
Telegram bot chats are **not end-to-end encrypted**; secure local files and backups.

Monitoring offers manual observations and an **optional official Instagram API**
check for the single authorized professional account represented by your API token.
The API can record follower/following/post counts and bio/username changes where
available, and notify the configured private admin on changes. This is not a general
availability/ban check: API errors are UNKNOWN, not evidence of a ban. Other users'
accounts are manual observations only; profile cards, mute/quiet hours, configurable
Telegram-side intervals and scheduled digests are not implemented. More details and
missing features are in [feature parity](FEATURE_PARITY.md) and [test report](TEST_REPORT.md).
The latest source can remove an account from the watchlist while keeping its history;
this specific addition requires another bot restart to appear.

### Optional official Instagram API setup

Default is off and the bot works without this integration. To try it, use Meta's
[Instagram API documentation](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api)
and [Instagram Login API information](https://developers.facebook.com/docs/instagram/platform/instagram-api/changelog/)
to obtain an authorized Instagram Login access token for your own professional
account with the applicable `instagram_business_basic` permission. Configuration,
developer access and app review may be required by Meta. Do not use an Instagram
session cookie or send any token to Telegram or chat. Add the following locally to
`.env.telegram` (do not overwrite its existing settings):

```dotenv
INSTAGRAM_MONITOR_ENABLED=true
INSTAGRAM_ACCESS_TOKEN=your_instagram_login_api_access_token
INSTAGRAM_API_VERSION=v24.0
INSTAGRAM_MONITOR_INTERVAL_SECONDS=3600
```

Replace the placeholder locally, and select an API version currently supported for
your app. Start with the command above and open Monitoring → Linked professional
account. The interval is 900–86400 seconds; the bot backs off on errors or rate limits,
including on-demand checks, and resumes scheduling after restart. Checks only run
while the bot is running. Existing `.env.telegram` files are not modified by setup.
Snapshot values and timestamps are stored locally. Notifications go only to the
configured admin; a failed delivery is not retried. No live Meta API call or token
has been tested in this project, so permissions, available fields and API version
must be verified for your account. Scheduled notifications require the bot to run.
There is no automated platform reporting or takedown function.

## Backup and restore

Stop the bot before copying both database and evidence for a consistent snapshot.
The following uses default paths and refuses to overwrite an existing destination:

```powershell
$backup = 'private-data/backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
New-Item -ItemType Directory -Path $backup
.\.venv-telegram\Scripts\python.exe telegram_evidence.py --backup "$backup/telegram.db"
if ($LASTEXITCODE) { throw 'Database backup failed' }
if (Test-Path private-data/evidence) { Copy-Item -LiteralPath private-data/evidence -Destination "$backup/evidence" -Recurse }
.\.venv-telegram\Scripts\python.exe verify-evidence.py
```

Use configured paths if customized. To restore, keep the current data, copy backup
files into a new private location, update the database and evidence paths in
`.env.telegram`, run `verify-evidence.py`, and restart. Do not commit credentials,
databases, evidence or backups; custom paths may need additional ignore rules.
The commands above back up **only the owner's database and evidence**, not other
users. Other users are stored under a `users/<numeric-user-id>/` directory alongside
the configured owner's database; back up that entire directory securely and while
the bot is stopped. A user's in-bot backup contains only that user's own database.

See [architecture](ARCHITECTURE.md), [migration report](MIGRATION_REPORT.md),
[security](SECURITY.md), [UI guide](UI_UX_GUIDE.md), and
[video analysis](VIDEO_FEATURE_ANALYSIS.md).
#   T e l e g r a m _ M y s o c i a l a g e n t  
 