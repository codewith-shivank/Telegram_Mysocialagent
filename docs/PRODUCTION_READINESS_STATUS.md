# Production readiness status

Audit date: 19 December 2026

## Current state

The private Telegram bot is running after a controlled restart. The process uses the local virtual environment, the startup error log is empty, `pip check` reports no broken requirements, and `health.py` returns success.

The bot remains in private mode. Public launch and payments were left disabled.

| Check | Result |
| --- | --- |
| Telegram poller | Running privately |
| Startup error log | Clear |
| Dependency check | Passed |
| Health check | Passed |
| Core + reliability offline suite | 96 passed (current branch, `python -m unittest discover -s tests`) |
| Public launch | Disabled |
| Razorpay | Disabled |
| Telegram Stars | Disabled |
| WhatsApp live delivery | Unverified |
| Instagram provider approval | Incomplete |
| Docker build | Not run because Docker is unavailable on this host |

## Fixes made during this phase

- Removed a monotonic-clock variable shadowing the localization function during `/start`. New-user trial onboarding no longer fails with `TypeError: 'float' object is not callable`.
- Removed `/cancel` from the reference-command count. It remains available as a normal control command and no longer changes the 17-command reference contract.
- Hardened the Windows background launcher so it tracks the child process, creates `private-data`, waits for early failure and does not report success from an unrelated PowerShell process.
- Increased Telegram bootstrap retries to three and changed transport error reporting to fixed safe diagnostics without exception payloads.
- Added the production build and launch sequence in `PRODUCTION_READINESS_PLAN.md`.

## Remaining release gates

Provider sandbox evidence, HTTPS portal deployment, encrypted off-site backup and restore, process supervision, alerting, policy approval, a clean release commit, and explicit public/live-payment approvals remain outstanding. Keep the current private configuration until those gates are complete.

Earlier feature-comparison test assumptions around Telegram `copy_text` rendering, rapid callback rate limits and edited callback messages were resolved. The checked-out branch passes all 96 offline tests. Provider sandbox, HTTPS portal, encrypted off-site backup and restore, process supervision, alerting and public/live approvals remain outside the offline suite and are still release gates.
