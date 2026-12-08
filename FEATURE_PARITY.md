# Feature inventory and Phase 1 parity

> Current update: an optional official Instagram API integration checks one
> authorized linked professional account and stores profile-count snapshots. It
> sends private change notifications while running; it cannot determine bans or
> automatically monitor arbitrary personal accounts. Manual observations remain.
> Muting, quiet hours, trends graphs and scheduled digests are not implemented.
> API and Telegram delivery have not been live tested for this integration.

> Latest: uncommitted working-tree cleanup removed legacy tracked application files
> and its dependency/config templates, at the user's request; Git history remains.
> Telegram now also has search, confirmed record deletion, ZIP and PDF, two-column
> navigation and a database-only backup button. These features have offline tests;
> live verification is pending. Video-specific parity remains unverified; see
> VIDEO_FEATURE_ANALYSIS.md. Below is a historical inventory, not a claim that those
> removed files still exist in the working tree.

> Expansion in progress: basic manual observations, dashboard, case statuses and
> JSON/CSV are now present in source and offline-tested, but not live-verified.

| Existing capability | Source | Classification / Telegram disposition |
|---|---|---|
| `/ban`, `/unban`, `/stop`, `/watch`, `/list` | bot.py | Requires Telegram adaptation; monitoring deferred. Names only start observations, not enforcement. |
| `/status`, `/account`; availability and profile metadata | instagram.py, bot.py | Access-method review required; legacy Instaloader/session-cookie access not imported. |
| UNKNOWN, confirmation checks, bounded retry, 429 backoff | instagram.py, bot.py | Platform-independent concepts reusable; retained only in unchanged Discord implementation. |
| Persisted monitors/history/stats and restart recovery | database.py | Reusable patterns, not shared tables; separate Telegram store protects legacy data. |
| Profile cards, trend graphs, metadata snapshots | cards.py, bot.py | Requires adaptation; deferred; remote image downloads not used by Telegram. |
| `/history`, `/export` CSV, `/stats` | bot.py | Requires adaptation; deferred. Telegram export is evidence TXT only. |
| `/mute`, `/unmute`, `/mention`, `/interval`, quiet hours | bot.py | Requires adaptation; deferred. |
| `/digest`, daily/weekly scheduling | bot.py | Requires refactoring for Telegram destinations and settings persistence; deferred. |
| Logging/configuration/error handling | bot.py, instagram.py | Requires refactoring; Telegram uses separate env and suppresses credential-bearing library logging. |
| Recent-post retrieval | instagram.py | Unsupported: source defines post data but no implemented get_recent_posts method. Not promised. |
| Private authorization, confirmed cases, evidence, duplicate warning, preview/TXT | new Telegram modules | Newly implemented Phase 1; mocked verification passed, live pending. |

Direct runtime reuse of legacy modules is intentionally zero: importing the Discord
entry point initializes its database and checker. Only standard-library SQLite and
configuration patterns were reused. No claims of live Discord regression coverage.
Proxy evasion, automated reporting, false ownership assertions and enforcement
operations are excluded, not deferred.
