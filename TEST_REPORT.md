# Phase 1 verification — 2026-12-09

## Public user routing — 2026-12-09

The user requested public access. Existing owner data stays in the original store;
other private Telegram users receive isolated databases and evidence directories.
Owner-only Meta request and linked Instagram integration are unavailable to other
users. Group commands are limited to a link to the private bot; uploads and callbacks
in group chat do not access case data. A full group-visible case workflow is not
implemented pending the user's privacy preference.

`powershell -NoProfile -ExecutionPolicy Bypass -File .\test-telegram.ps1` passed
**28 tests**. New mocked tests check owner/other user isolation, copied case IDs,
separate attachments and backup, reopen persistence, hidden owner features, and
group link routing with no download or data creation. Ruff and Python syntax checks
passed. An intermediate test edit introduced a syntax error; it was corrected and
the complete suite rerun. No second-account or group live test was performed.
The user previously stopped the bot; it has not been restarted for this update.

## Optional linked Instagram monitoring — 2026-12-09

Schema v4 adds linked-account API snapshots and a persisted next-check/backoff state,
without changing case, evidence, Meta draft or manual observation tables. Official
API monitoring defaults off; no account or credentials were configured during this
run, and the previously stopped bot remains stopped. The new integration is limited
to an authorized professional account represented by its token, not arbitrary
third-party accounts. API failures are UNKNOWN and never identify a ban.

Mocked tests cover valid API data and change notification to the admin, API token in
the Authorization header (not URL), scheduling/minimum interval, 429 backoff,
UNKNOWN handling, unauthorized access, disabled mode and persisted restart state.
No live Instagram API check, Telegram change notification, or account setup was
performed. `powershell -NoProfile -ExecutionPolicy Bypass -File .\test-telegram.ps1`
passed **26 tests**, including migration from schema v3 preserving example cases,
Meta answers and manual observation history. `ruff check` passed after fixing an
import-order warning. A read-only SQLite backup was created as
`private-data/backup-before-instagram-v4.db`; its integrity was `ok` and its schema
was v3. The real database has not yet been migrated: that happens on next start.
PDF/Meta and earlier test observations remain documented below.

## Meta support response workflow — 2026-12-09

Added schema v3 tables for user-defined Meta drafts, ordered fields, in-progress
wizard state and local evidence receipts. No Meta page was accessed, scraped or
submitted. Before migrating the existing database, a SQLite online backup was saved
in `private-data/backup-before-meta-workflow/telegram.db`; its integrity check was
`ok`. The existing bot was restarted using the unchanged Windows launcher; process
presence and startup message observed, and read-only verification showed schema 3,
SQLite integrity PASS and 0 stored attachments checked.

`powershell -NoProfile -ExecutionPolicy Bypass -File .\test-telegram.ps1`: **22 tests
PASS**, including mocked Meta permissions for a second user and group, field limits,
required/optional, editing, back, skip, cancellation, stale callbacks, reopening
SQLite and resuming in-progress state, mocked file bytes/hash, and ordered UTF-8 TXT
and exact Meta URL button. Ruff check, Python syntax compilation and `pip check` PASS.
The initial expanded run exposed a duplicated home button; the keyboard layout was
fixed and the suite rerun successfully.

Not yet live-verified: new Meta menu, all field prompts/buttons, real attachment
upload/hash and TXT delivery, restart/resume in Telegram, second-account/group
rejection, and whether the linked Meta page is accessible to the user. No form
fields have been assumed. Tests do not cover screenshots or Meta's own validation.

## Further work and restart — 2026-12-09

After the restart described below, a further source change added manual watchlist
removal while retaining observation history. It passes its regression test but is
**not in the currently running process** until the next restart. The latest full
offline suite has **19 passing tests** (0.561 seconds), plus clean Ruff and pip check.

Current source adds confirmed record deletion (files retained), case search, ZIP
with manifest and integrity verification, PDF, two-column home, case progress,
system information and downloadable SQLite backup. The original authorized admin
menu was live-observed in the user's screenshot; the updated UI is not yet confirmed
by the user. After a read-only SQLite backup with `PRAGMA integrity_check = ok`, the
old local bot process was stopped and the updated process started. Process presence
and startup message observed; `verify-evidence.py` returned SQLite integrity PASS,
0 attachments checked. This is not proof of a live upload or new-menu interaction.

Final offline: `powershell -NoProfile -ExecutionPolicy Bypass -File .\test-telegram.ps1`
**18 tests PASS**; `ruff check evidence_store.py telegram_evidence.py
test_telegram_evidence.py verify-evidence.py` PASS; `pip check` PASS; `py_compile`
PASS. Tests include all home menu buttons in mocked Telegram, a backup readback,
search/delete confirmation, PDF header/snapshot and ZIP contents/tamper rejection.
PDF rendering has not been visually inspected, and full submenu coverage is not
claimed. The direct sandboxed pip download failed on network access; an authorized
unsandboxed install of reportlab 4.4.10 and pinned transitive dependencies succeeded.

Telegram-only cleanup removed the tracked legacy source/manifest/config template
from the working tree at the user's explicit request; deletions are uncommitted and
recoverable from Git. Git history and any old database/configuration are retained.
Search/filter by status, full lifecycle controls, most settings, automated compliant
monitoring, alerts, profiles/trends, quiet hours and digests remain unsupported.
Reference video and desired premium screenshot remain unverified: see
VIDEO_FEATURE_ANALYSIS.md. Live second-account/group denial, real file hash, all
export deliveries and persistence after restart still require controlled testing.

The previous dated sections are historical and may describe features as pending that
were subsequently implemented; this section supersedes them.

## Expansion in progress — 2026-12-09

The user requested the full specification and a Telegram-only project. A screenshot
shows an admin `/start` response and menu: **live private admin menu PASS**. All other
live checks below remain pending. Subsequent work adds schema v2, manual observations,
case status, a basic dashboard and JSON/CSV. The running bot has not been restarted
onto this new code. `powershell -NoProfile -ExecutionPolicy Bypass -File .\test-telegram.ps1`
passes **14 tests** including a synthetic v1 migration and CSV formula-injection check.
Ruff and py_compile also pass. Full specification is NOT complete or live-verified.
PDF/ZIP, case search/deletion, full monitoring controls and reliable automated
monitoring, rich dashboard, settings and additional tests are still outstanding.
Discord removal is not yet complete. Older sections below describe the Phase 1
baseline, not the current implementation status.

Windows PowerShell, Python 3.15.0, python-telegram-bot 22.6. All commands below run
from the existing project checkout. No token values were printed. Results are
observations from this run, not claims about a clean installation or live service.

## Offline commands and results

| Command / check | Actual result |
|---|---|
| `git status --short --branch` | Expected feature/telegram-evidence-bot; uncommitted Telegram work retained |
| `.\test-telegram.ps1` | BLOCKED by Windows script execution policy |
| `powershell -NoProfile -ExecutionPolicy Bypass -File .\test-telegram.ps1` baseline | PASS, original 6 tests |
| Same command after changes | PASS, 12 tests; final functional run 0.353 seconds |
| `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1` | PASS; pinned packages already installed, DB initialized, pip check clean |
| `.\.venv-telegram\Scripts\python.exe -m pip check` | PASS, no broken requirements |
| `.\.venv\Scripts\python.exe -m pip check` | PASS for packages actually installed; does not prove legacy dependencies are installed |
| `.\.venv\Scripts\python.exe -m ruff check evidence_store.py telegram_evidence.py test_telegram_evidence.py verify-evidence.py` | PASS after narrowing verifier exception handling |
| `.\.venv-telegram\Scripts\python.exe -m py_compile evidence_store.py telegram_evidence.py test_telegram_evidence.py verify-evidence.py bot.py cards.py database.py instagram.py` | PASS |
| `git diff --exit-code HEAD -- bot.py cards.py database.py instagram.py requirements.txt .env.example` | PASS, unchanged original source/dependency/config template |
| `git diff --check` | PASS |
| Editor Problems inspection | No errors reported |
| `.\.venv-telegram\Scripts\python.exe telegram_evidence.py --backup private-data/phase1-verification-backup.db` | PASS, new ignored backup created |
| Read-only SQLite `PRAGMA integrity_check` on that backup | `ok` |
| `.\.venv-telegram\Scripts\python.exe verify-evidence.py` | PASS database integrity; 0 attachments checked, NOT a live upload result |
| `powershell -NoProfile -ExecutionPolicy Bypass -File .\start-telegram.ps1` | FAILED CLOSED; invalid/missing local credentials; no live polling verified |
| `.\.venv\Scripts\python.exe -c "import discord, instaloader, PIL, aiohttp; import database, cards"` | BLOCKED: ModuleNotFoundError for discord; other imports not reached |

An intermediate new backup test failed Windows cleanup because a SQLite connection
context manager does not close its handle. Explicit closing fixed it; rerun passed.
An intermediate verifier lint run flagged broad exception handling; narrowed before
final lint. Neither intermediate failure is hidden by the final pass count.

## Automated test coverage (mock Telegram, real temporary files/SQLite)

1. Invalid credentials and non-disclosure of supplied value.
2. Form confirmation, no record before Confirm, cancel, upload, preview, UTF-8 TXT,
   missing ownership, factual assertions and SHA-256.
3. Private admin acceptance; second-user, group/supergroup and callback rejection.
4. Canonical pair duplicate, edit, reopened DB, schema v1 and timestamp distinction.
5. Invalid URL, traversal, bad signatures, oversized upload, foreign DB unchanged.
6. Local 20-in-10-second rate limiter (not Telegram HTTP 429 testing).
7. Unauthorized uploads/callbacks with existing state: no download, export or mutation.
8. Stale Confirm after cancel and repeated Confirm replay: no unintended record.
9. Shorts/embed/watch/shortlink offsets and Instagram post/reel identity, source preserved.
10. Exact preview snapshot equals delivered TXT; new evidence invalidates snapshot.
11. Mismatched download size rejected; binary attachment exact bytes/hash after reopen.
12. Failed evidence insert rolls back and removes file; SQLite backup/reopen integrity.

## Compatibility and credential checks

Source inspection covered all four legacy modules, manifest and config template;
Discord slash commands, UNKNOWN handling, retries/backoff, confirmation, stored
monitor recovery, cards/trends, quiet hours and digest were inventoried. Syntax and
Git equality checks passed. The Discord app was NOT imported/run because it has
startup database side effects and missing dependencies. No live Discord, Instagram,
UNKNOWN behavior or monitoring-recovery regression test was run. Those are deferred.
No root monitor.db existed; no claim of real legacy database backup verification.

A read-only Python heuristic scanned `git ls-files` UTF-8 content for numeric Telegram
tokens, Discord MFA tokens and three-part Discord-token shapes: no matches. Only
filenames would have been reported. This is not a full history or entropy scan.

## Live Windows / Telegram smoke test — ALL PENDING

Blocker: local credentials failed syntax validation. Do not send credentials in chat.
Enter TELEGRAM_BOT_TOKEN and numeric TELEGRAM_ADMIN_ID in `.env.telegram`, then start
with the command above. A second Telegram account and disposable group are also needed.
No live admin acceptance, rejection, upload, delivery or restart pass is claimed.

1. Admin private chat: `/start`; menu appears. `/newcase`; complete fields with test
   URLs and note title. Cancel once and try old Confirm: no case should appear.
2. Create again and Confirm: record ID appears. `/cases` shows exactly one record.
3. Repeat with the same YouTube ID via another URL form/timestamp and same copy:
   duplicate warning and the original case ID, no extra case.
4. Second account: `/start`, `/cases`, send a file; no private response/data. Group:
   `/start@YourBotUsername`, `/cases@YourBotUsername`, file; no case access. If group
   privacy prevents file delivery this is not proof of upload guard; mark that check
   pending. Callback denial is mock-verified; do not pretend a second user can press
   buttons in the admin's private chat.
5. Admin: Add evidence; send a harmless real file using Send as File. Locally run
   `Get-FileHash -Algorithm SHA256 -LiteralPath 'C:\your\original.txt'`, then
   `.\.venv-telegram\Scripts\python.exe verify-evidence.py`. Compare the original hash,
   stored hash and draft inventory; verify exactly matching file size.
6. Preview every page, Export TXT and download it. Compare full concatenated preview
   text, date, missing fields and evidence hash against delivered TXT.
7. Stop with Ctrl+C, restart launcher, `/cases`: same case/files. Verify hashes again.
   Old buttons must be inert; generate new preview and TXT using new navigation.

Record actual observations, date/time, case ID and hash (never token) here once run.
Current observed live result: startup blocked only. Second-account/group availability
has not been confirmed. The bot is not production-ready until this smoke test passes.
