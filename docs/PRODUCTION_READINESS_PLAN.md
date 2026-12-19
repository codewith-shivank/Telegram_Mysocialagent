# MySocialAgent production readiness plan

## Decision

Current status is **NO-GO for public production**.

The bot is running as a private Windows long-polling process and can be tested in Telegram. The current configuration has `PUBLIC_LAUNCH_APPROVED=false`, `PAYMENTS_MODE=off`, `STARS_ENABLED=false`, and `RAZORPAY_ENABLED=false`. That is the correct safe state for private testing. It is not a production release configuration.

The isolated QA snapshot passed 107 offline tests, including the reliability and refund regressions. A full test run against the active Windows workspace was blocked by `WinError 5` while Python 3.15 tried to create temporary test directories. This is an environment permission problem that must be resolved before claiming a clean main-workspace test run.

## Current blockers

1. Provider acceptance is incomplete. Razorpay capture, delayed and duplicate webhooks, full refunds, Telegram Stars, Instagram permissions, WhatsApp template delivery, opt-out behavior and Meta webhook verification still need sandbox evidence.
2. Public access is intentionally disabled. Do not change `PUBLIC_LAUNCH_APPROVED` until the private acceptance checklist is signed off.
3. Live payments are disabled and there is no approved live-payment cutover. A fresh live ledger and fresh live credentials are required.
4. WhatsApp is configured locally but has not been independently verified. The owner Instagram monitor currently routes changes to Telegram and is not covered by the member WhatsApp scanner.
5. The Windows launcher is suitable for private testing, but production needs a supervised service with automatic restart, structured logs, alerting and a tested recovery procedure.
6. Backups are local snapshots. Encrypted off-site backups and a restore drill are still required.
7. The web portal needs an approved HTTPS reverse proxy, exact `PORTAL_ORIGIN`, request limits, secret injection and external health monitoring.
8. Policy, privacy, retention, refund wording, operator contact details and provider account ownership need final approval.
9. The active workspace has uncommitted source changes. Release must be cut from a reviewed commit or tagged build, with no accidental local files or credentials included.

## Production architecture

Use one Telegram bot worker, one portal process and one reverse proxy on an approved Linux host or a managed Windows service host. Run exactly one poller per bot token. Keep the bot and portal on the same private data volume until the SQLite and queue design is migrated for multi-host use.

The reverse proxy terminates TLS and forwards only to the loopback portal. The bot uses long polling and has no public listener. Secrets come from a secret manager or protected deployment environment. The data volume contains the ledger, member databases, evidence, local backups and no source-controlled credentials.

Required operational components are a process supervisor, daily encrypted backup upload, restore verification job, disk-space alert, heartbeat alert, provider webhook alert, payment reconciliation report, error log retention and a documented rollback command.

## Build sequence

### Phase 0 — Freeze and inventory

- Stop the current private bot during the release cutover window.
- Create a protected backup of `private-data` and verify the SQLite databases and attachment hashes.
- Record the current commit, Python version, dependency lock state and environment variable names without recording secret values.
- Remove temporary test directories and resolve the Windows permission issue.
- Run the full suite in a clean disposable environment and publish the result.

Exit condition is a reviewed release commit with a clean dependency check and a restorable backup.

### Phase 1 — Private acceptance

- Test `/start`, `/menu`, `/status`, `/logs`, `/settings`, `/support`, `/plans`, `/receipts`, `/refund` and all owner actions from Telegram mobile and desktop.
- Test a second tester account and confirm data, evidence, exports, tickets, quotas and callbacks stay isolated per user.
- Verify stale buttons, blocked users, cancellation, restart recovery, backup download and evidence export.
- Run Instagram monitoring with a permitted professional account and record success, change, mute, throttling and recovery evidence.

Exit condition is a signed private acceptance checklist with no P0 or P1 defects.

### Phase 2 — Provider sandbox

- Use a dedicated Telegram test bot and isolated sandbox database.
- Verify Razorpay order creation, invalid signatures, payment capture, delayed settlement, duplicate webhooks, refund timeout, refund failure and duplicate refund protection.
- Verify Telegram Stars invoice, pre-checkout rejection, successful payment, replay and refund behavior.
- Verify WhatsApp template approval, explicit opt-in, opt-out, destination formatting, accepted API response and delivery receipt.
- Verify Instagram messaging signature challenge, recipient validation, keyword behavior and deduplication.

Exit condition is provider evidence attached to the release record and all reconciliation queues are empty.

### Phase 3 — Production hardening

- Build and scan the container from a reviewed commit.
- Run the bot as a non-root user with a read-only image, a writable data volume and dropped capabilities.
- Put the portal behind TLS with strict host and origin configuration.
- Inject secrets from the deployment secret store. Rotate every test credential before live cutover.
- Configure restart policy, health checks, structured logs, alert routing, disk alarms and backup upload.
- Test a failed bot process, failed portal process, full disk warning, provider outage and host restart.
- Perform an encrypted backup restore to a separate directory and verify the restored bot before cutover.

Exit condition is a successful disaster-recovery drill and an operator who can execute rollback without code changes.

### Phase 4 — Controlled launch

- Obtain explicit approval for public launch and live payments.
- Provision a fresh live ledger. Never reuse the sandbox database.
- Set live payment gates only after the approved live keys and webhook secret are installed.
- Keep WhatsApp, Instagram messaging and optional monitoring disabled until each integration has its own approval.
- Add a small allowlist of real testers, observe health and payment reconciliation, then expand access gradually.
- Review logs, support tickets, provider dashboards and backup status daily during the first launch week.

## Release gates

The release is ready only when all of the following are true.

- Full tests pass in a clean environment.
- `pip check` passes and the dependency version is fixed for the release.
- `PUBLIC_LAUNCH_APPROVED` is approved by the owner.
- Live payment approvals are documented and `PAYMENTS_MODE=live` uses a fresh live ledger.
- Razorpay and Stars test evidence is complete.
- WhatsApp and Instagram provider checks are complete.
- TLS, `PORTAL_ORIGIN`, reverse-proxy limits and webhook routes are verified externally.
- Encrypted backup and restore have passed.
- Health alerts and process restart have been tested.
- Policies and data-retention decisions are approved.
- The release commit contains no `.env`, `RazorKeys`, database, evidence, log or temporary files.

Until these gates are complete, keep the current private configuration and use Telegram testing only.
