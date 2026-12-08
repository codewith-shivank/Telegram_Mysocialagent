# Phase 1 migration report — 2026-12-09

> Latest: the user explicitly requested a Telegram-only working tree. Legacy tracked
> source, legacy dependency manifest and legacy configuration template have been
> removed as uncommitted deletions; Git history and existing databases/configuration
> remain untouched. The user subsequently supplied a more extensive UI/feature brief.
> Search, record deletion, ZIP/PDF and a redesigned menu were added. SQLite and source
> backups were created before the later UI changes; the SQLite backup passed integrity
> check. The updated bot was restarted; live interaction remains to be confirmed.

> Later expansion is in progress: v2 adds case statuses, manual observation history,
> dashboard and JSON/CSV. The screenshot confirmed a live admin menu on the older
> running code. Discord removal and full-spec implementation are not complete.

Work continued in the existing `feature/telegram-evidence-bot` checkout. Initial
state: modified `.gitignore`, eight untracked Telegram source/config/script files
and test file (see Git status); existing edits were retained. No reset, clone,
commit, push or Discord database migration was performed.

Existing implementation retained: standalone Telegram application, guided ten-field
form with optional skips and final confirmation, notes/files, case editing,
case listing, local store, deterministic draft, TXT, Windows setup/start/test.

Corrections: canonical YouTube shorts/embed/live and Instagram reel/post variants;
content-ID duplicate matching across viewing offsets without rewriting original
sources; stable preview/export snapshot with mutation invalidation; downloaded-byte
count check; stricter filenames; nonexistent edit protection; safe generic runtime
error notice. Added six regression tests and read-only evidence verifier.

Schema version stays 1; historical normalized pairs are checked through the new
identity function. Previously duplicated records, if any, are not deleted or merged.
No original `monitor.db` was present at checkout root during inspection. No legacy
database was opened by the Telegram implementation. Nonempty foreign-schema database
rejection is tested byte-for-byte on a fixture.

See [test results](TEST_REPORT.md) and [security limits](SECURITY.md). Independent
offline work is complete. Live startup was attempted and failed closed because
local credentials are invalid/missing. Enter credentials only in `.env.telegram`.
The legacy runtime import check is blocked by absent `discord` dependency in `.venv`;
the original dependency manifest and source remain unchanged. Python 3.15.0 was
actually used, not a claimed Python 3.11 run.

Phase 1 is not production-ready. Monitoring/dashboard/additional exports and broader
case lifecycle remain deferred. Windows clean-machine installation and complete
live Telegram round trip have not been validated.
