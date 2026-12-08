# Phase 1 architecture

> Current expansion: schema v2, search, record deletion, PDF/CSV/JSON/TXT/ZIP and
> manual observations are implemented. Legacy tracked source has been removed from
> the working tree on request, but remains in Git history; older text below is
> historical and does not describe all current features.

> Expansion in progress: current source migrates schema v1 to v2 and adds manual
> observation tables, case statuses, a basic dashboard, JSON and CSV exports.
> Remaining text documents the previous Phase 1 baseline and is not the final design.

The original Discord entry point and modules remain unchanged. Telegram does not
import them, load the Discord configuration, or use the Discord database.
Normal source inspection was used; REA and the optional visual reference were not needed.

## Components

- `telegram_evidence.py`: official Bot API long polling, one central authorization
  guard, serial update handling, nonce-bound inline buttons, guided form, upload,
  paginated preview, in-memory UTF-8 TXT delivery, CLI initialization and backup.
- `evidence_store.py`: validation, conservative URL normalization and supported
  content IDs, parameterized SQLite transactions, local immutable attachment bytes,
  SHA-256 receipts, deterministic factual template.
- `verify-evidence.py`: read-only database and stored attachment integrity check.
- Separate pinned Telegram environment and Windows launcher mutex.

## Storage and state

SQLite application ID `0x45564944`, schema version 1; cases and evidence tables,
foreign key and evidence-case index, unique normalized URL pair. Content-ID matching
also scans existing version-1 cases before saving, preserving old records and URLs.
This is appropriate for a private small collection, not a large multi-user service.
Supported YouTube IDs and Instagram shortcodes deduplicate viewing-offset variants;
original URLs and timestamp fields remain verbatim in the first saved record.
Unknown platforms compare normalized full URLs. No source URL is fetched.

Case records and attachment receipts persist across process restarts. Unconfirmed
forms, current navigation, preview snapshot, and rate-limit window are in memory;
restart discards these and invalidates old buttons. Resume saved cases via `/cases`.
Preview pages and TXT export share a snapshot until evidence/details change or a
fresh preview is requested. A new session generates a new dated snapshot.

Files use UUID names under case UUID directories. File write followed by database
transaction removes the file on ordinary insertion failure; sudden process/power
failure can leave an unreferenced file. Backups must include both DB and evidence.
Receipts are UTC; draft generation uses configured timezone (Asia/Kolkata default).

## Deliberate boundaries

No Instagram integration, dashboard, PDF/CSV/JSON/ZIP exports, reporting endpoints,
cloud services, or AI APIs. Search, archive/delete, status workflow and persisted
unfinished forms remain future full-spec work outside this Phase 1 slice.
