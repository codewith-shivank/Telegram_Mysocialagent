# MySocialAgent Telegram Bot

MySocialAgent is a private Telegram bot for manual social account watchlists, evidence and case records, membership management, and (when configured) Instagram account checks and WhatsApp alerts. It includes an owner operations panel and a separate web account and payment portal.

> **Release state:** Private release candidate. Public launch and live transactions are gated. Test every integration in its intended sandbox and complete the checklist in [docs/LAUNCH.md](docs/LAUNCH.md) before enabling public access or live payments.

## Contents

- [Reference bot comparison and missing features](docs/reference/README.md)
- [Design system](docs/DESIGN.md)
- [Features](#features)
- [Plans and limits](#plans-and-limits)
- [Bot commands and menus](#bot-commands-and-menus)
- [Web portal](#web-portal)
- [Integrations](#integrations)
- [Install and run on Windows](#install-and-run-on-windows)
- [Configuration](#configuration)
- [Data, privacy, and security](#data-privacy-and-security)
- [Backup and recovery](#backup-and-recovery)
- [Project files](#project-files)
- [Verification and launch readiness](#verification-and-launch-readiness)
- [More documentation](#more-documentation)

## Features

### Watchlists and monitoring

- Add a social account handle and record a manual status: `ACTIVE`, `UNAVAILABLE`, or `UNKNOWN`.
- View the current watchlist and observation history; remove a target while retaining its history.
- Open a monitor card by sending an ordinary private message.
- Automatic checks cover one authorized Instagram professional account per eligible workspace. They compare username, followers, following, post count and bio. A failed request is recorded as `UNKNOWN` and delays the next check.
- Open **My Targets → Linked account** to see the latest result, request a check when due or view the last 15 snapshots. Adding a handle to the manual watchlist does not schedule checks for it.
- Mute future notifications while scheduled checks continue.

### Cases and evidence

- Create, search, and review private cases; attach and export evidence.
- Accepted attachments: PNG, JPEG, PDF, MP4, or UTF-8 TXT, up to 10 MiB per file.
- ZIP export checks SHA-256 hashes and includes the draft, a manifest and up to 40 MiB of attachments. Customers can have up to 5,000 active attachments.
- Export case materials as TXT, PDF, CSV, JSON, and ZIP.
- Hashes verify file bytes only. Review generated drafts before using them. Deleting a case does not remove the original evidence files from disk.

### Accounts and membership

- Basic, Pro, and Premium fixed-term access; there is no automatic renewal.
- View plan, usage, purchase receipts, referrals, support, notification preferences, terms, privacy, and refund policy.
- Referral links attribute a first visit; they do not pay cash or credit.
- Promotional codes grant a configured term, use count, and expiry.
- Existing records remain viewable and exportable when a quota is reached; new records are subject to current limits.

### Owner operations

The private `/admin` panel includes member and usage review, plan configuration, coupons, referrals, support tickets, broadcast preview, payment review, and event history. The owner can block/unblock users, grant or revoke terms, manage a member's targets, respond to support, and review full refunds. Revoking a grant does not refund a payment. Broadcasts require a preview confirmation and recipient opt-in.

### Diagnostics and recovery

- `/status` reports runtime and integration state; `/logs` supports checks, filtering, paging, and clearing recent session events.
- `/settings` provides a database backup; `/recover env` is an owner-only local configuration diagnostic.
- `health.py` checks scheduler and dispatcher heartbeats for deployments that expose the portal health endpoint.
- `/meta` prepares a local support draft; it does not submit a Meta form.

## Plans and limits

Defaults are configurable by the owner in `/admin` and stored in the membership ledger. These are the approved starting prices and limits documented in the launch checklist.

| Feature | Basic | Pro | Premium |
| --- | ---: | ---: | ---: |
| Web purchase, 30 / 365 days | Free | ₹199 / ₹1,990 | ₹499 / ₹4,990 |
| Telegram Stars, 30 / 365 days | Free | 150 / 1,500 | 375 / 3,750 |
| Manual watchlist targets | 5 | 30 | 100 |
| Cases | 10 | 100 | 500 |
| Attachment storage | 25 MiB | 250 MiB | 1,024 MiB |
| Authorized professional Instagram accounts | 0 | 1 | 1 |
| Minimum scheduled check interval | Disabled | 60 minutes | 15 minutes |
| WhatsApp alerts | No | No | Yes, with approved setup and opt-in |
| Priority delivery | No | No | Yes |

Terms are prepaid fixed durations, not calendar-month subscriptions. Same-tier purchases extend access. Premium starts immediately while remaining Pro time continues. Lower-tier terms queue after current access. At expiry, the highest remaining entitlement applies, or Basic. Plan changes affect new orders; existing invoices retain their quoted amount.

## Bot commands and menus

Use these commands in a private chat with the bot. Button menus may vary by account role and current state. `/cancel` exits an active form. Stale buttons can expire after navigating away.

| Command | Purpose |
| --- | --- |
| `/start`, `/menu` | Open the account, watchlist, and system panel |
| `/add @handle [status]` | Record a manual observation; status defaults to `UNKNOWN` |
| `/list`, `/monitor` | List manual targets and open the linked account when configured |
| `/history` | View observations |
| `/remove @handle` | Remove target while keeping history |
| `/status` | Check runtime and latest monitoring status |
| `/settings` | Review settings or download a database backup |
| `/cmd` | Preview and save Telegram menu entries. The owner can set the Telegram long-poll timeout, independent of Instagram check frequency. |
| `/logs` | Check, filter, page through, or clear recent session events |
| `/recover`, `/recover env` | Owner-only environment checks and recovery helpers |
| `/admin` | Open the owner's operations panel in private chat |
| `/newcase`, `/cases`, `/export` | Create, search, review, or export cases and evidence |
| `/meta` | Prepare a local support draft (owner only) |
| `/plans`, `/profile` | View access, term dates, quotas, promotional codes and purchase options |
| `/webcode` | Request a one-time web sign-in code valid for two minutes when web sign-in is enabled |
| `/receipts` | Review the latest 12 orders or cancel a pending Stars invoice |
| `/invite` | Open referral link information |
| `/notifications` | Configure notifications and optional WhatsApp alerts |
| `/help` | Show usage tips, policy links and the support button |
| `/support`, `/paysupport` | Open the same ticket form. Send one message of 1–800 characters. |
| `/privacy`, `/terms`, `/refund` | View current policy drafts |
| `/cancel` | Exit an active form |

The table covers 30 command names across roles. The editable Telegram menu has 16 standard entries and two additional owner entries. Other commands can be typed directly. Unknown commands return to Home.

**Home buttons** include Dashboard, My Targets, Add, Plans, Notifications, Settings, Commands, Language, Invite, Extras, Support and Refresh. Dashboard shows case counts, attachments, manual observations and database health. Extras opens evidence tools, history and diagnostics. Language currently reports English only. The panel masks the Telegram ID and this version has no `/id` command.

During private release, the bot ignores group commands and serves the owner and configured testers in private chat. After public launch, group commands offer a link to private chat. Cases and evidence stay in private chat.

## Web portal

`portal.py` provides the HTTPS web account and checkout service, separate from the Telegram bot process. Its routes are:

| Route | Purpose |
| --- | --- |
| `/` | Web account interface |
| `/privacy`, `/terms`, `/refund` | Policy text |
| `/health` | Returns ready only when scheduler and dispatcher heartbeats are recent |
| `/login`, `/logout` | Authenticated web session operations |
| `/account` | Plan, price, and receipt data for the signed-in account |
| `/checkout`, `/confirmation` | Razorpay checkout lifecycle |
| `/crypto/checkout` | Sandbox-only simulated USDC invoice adapter (`CRYPTO_ENABLED`, `PAYMENTS_MODE=test`) |
| `/hooks/razorpay` | Signed payment and refund webhook processing |
| `/hooks/crypto` | Signed sandbox crypto payment/refund webhook |
| `/hooks/instagram` | Optional verified Instagram messaging webhook |
| `/hooks/whatsapp` | Optional signed Meta WhatsApp delivery-status webhook |

When Razorpay is enabled, request `/webcode` in private chat and enter it on the separate HTTPS portal within two minutes. Sessions use secure, HTTP-only, same-site cookies with a 30-minute lifetime. The account and checkout routes are closed when Razorpay is disabled. See [docs/OPERATIONS.md](docs/OPERATIONS.md).

## Integrations

### Telegram

The main bot uses long polling and should run as one instance per bot token. A Windows mutex prevents a second local instance. Payment sandbox mode uses a dedicated Telegram test-environment bot and the test API endpoint; do not use the main bot for test billing.

### Razorpay

The independent web checkout supports Razorpay orders, signed webhooks, payment reconciliation, manual capture support, receipts, and full refund processing. Configure payment mode, test/live credentials, webhook URL and secret deliberately. Test key material belongs in protected local configuration; never put it in the website, Git, chat, or container image. Capture and refund flows still require end-to-end provider verification as listed in the launch checklist.

### Telegram Stars

The bot can issue invoices for digital membership terms, validate pre-checkout, record successful payment, and process Telegram-reported refunds. Exercise successful payment, cancellation, replay protection, and refund in a separate test environment before enabling it for customers.

### Instagram monitoring

Monitoring requires a linked professional Instagram account and valid Meta permissions. Owner monitoring uses `INSTAGRAM_ACCESS_TOKEN`; choose the matching login method and API version. Customer-linked monitoring uses per-user account and token settings as described in [docs/OPERATIONS.md](docs/OPERATIONS.md). Configure an interval from 900 to 86400 seconds for the owner monitor. API errors and throttling are surfaced as check failures.

### Instagram messaging

Optional inbound Instagram message handling is disabled by default and requires Meta app review and webhook configuration. With the feature approved and enabled, the webhook verifies signatures and recipient, ignores echoes, deduplicates message IDs, and only responds to the configured `MONITOR` keyword within its supported time window. This is separate from account availability monitoring.

### WhatsApp alerts

Optional WhatsApp template alerts require a Meta-approved template, WhatsApp access token and phone-number ID, destination in international digits without `+`, configured language, an eligible plan, and explicit member opt-in. The sender reports API acceptance; delivery and read status need independent confirmation. Verify consent and opt-out handling before launch. Provider messaging charges may apply.

**Owner limitation** — [the member scanner](workers.py) scans the owner's scheduled watch workspace alongside member workspaces; separately, the [owner monitor](instagram_monitor.py) checks the owner's linked professional account and routes changes through `enqueue_owner_instagram_alert()` in `workers.py`. That path queues Telegram alerts by default and also queues Discord or WhatsApp only if the owner explicitly enabled those channels with a verified destination. A `WHATSAPP_TO_<owner>` mapping alone cannot enable delivery without opt-in and verification. Eligible members can opt in under `/notifications` after setup. This integration sends profile changes and does not monitor whether phone numbers are registered on WhatsApp.

## Install and run on Windows

Use Python 3.11 or newer. Open PowerShell in the project directory:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
# Configure TELEGRAM_BOT_TOKEN and TELEGRAM_ADMIN_ID in the local .env.telegram.
powershell -NoProfile -ExecutionPolicy Bypass -File .\test-telegram.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-telegram.ps1
```

Setup preserves existing configuration. Process environment variables take priority over `.env.telegram`. Run a single polling instance. Stop a foreground bot with Ctrl+C and restart it after code or configuration changes. Check `/status` and `/logs` after startup. Keep tokens, backups, and evidence out of Git and chat.

For a separate isolated UI preview, run `powershell -NoProfile -ExecutionPolicy Bypass -File .\start-preview.ps1` and open `http://127.0.0.1:8765`. The preview is only a design reference; it does not run the bot or payment portal. Do not expose it to the internet.

## Configuration

The checked-in `.env.telegram.example` documents variable names. The active `.env.telegram` is local configuration and must stay untracked. Values from process environment override file values. `settings.py` can also load an alternate file through `BOT_ENV_FILE`.

Core bot settings:

| Variable | Purpose |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Main bot token |
| `TELEGRAM_ADMIN_ID` | Numeric owner Telegram ID |
| `MONGODB_URI` | MongoDB connection URI (only application database; never commit a real value). |
| `MONGODB_DB` | MongoDB database name (default `mysocialagent`). Test mode requires a name containing `sandbox`. |
| `EVIDENCE_DIRECTORY` | Private evidence storage path |
| `BOT_TIMEZONE` | Display and schedule timezone |
| `TESTER_IDS` | Comma-separated tester IDs for private testing |
| `PUBLIC_LAUNCH_APPROVED` | Explicit public access gate; keep false until launch approval |

Case exports are sent directly to Telegram. The current export handlers do not read `EXPORT_DIRECTORY`.

Owner monitoring uses `INSTAGRAM_MONITOR_ENABLED`, `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_FACEBOOK_IG_ID`, `INSTAGRAM_API_VERSION` and `INSTAGRAM_MONITOR_INTERVAL_SECONDS`. Member monitoring uses `IG_ACCOUNT_<Telegram user ID>` and `IG_TOKEN_<Telegram user ID>`. WhatsApp uses `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_ID`, `WHATSAPP_TEMPLATE`, `WHATSAPP_LANGUAGE` and `WHATSAPP_TO_<Telegram user ID>`. See the [operations guide](docs/OPERATIONS.md) for setup.

Payment settings include `PAYMENTS_MODE`, `STARS_ENABLED`, `RAZORPAY_ENABLED`, Razorpay credentials and webhook secret, plus pricing, test, and live approval gates. Keep the mode `off` unless a separately configured test or live deployment is intended. Test mode requires an isolated sandbox MongoDB database (a `MONGODB_DB` name containing `sandbox`), a sandbox evidence path, and a dedicated Telegram test bot. Follow [docs/OPERATIONS.md](docs/OPERATIONS.md) and [docs/LAUNCH.md](docs/LAUNCH.md), not production credentials copied into a test setup.

## Data, privacy, and security

- Owner data uses the configured database. Other allowed users have separate databases and evidence under `users/<user-id>` beside the ledger.
- Telegram messages and the local database are not end-to-end encrypted. Protect the host and backups; never send passwords, cookies, or authentication codes to the bot.
- Public access is gated until launch approval. Group commands are ignored during private release.
- Plan limits apply to targets, cases, and retained attachment bytes. Review generated exports and drafts before sharing.
- Meta support forms are never submitted by the bot. Linked Instagram checks require authorized account access.
- Keep secrets in local untracked files or a secret manager. Rotate exposed tokens promptly. Do not commit `.env.telegram`, `RazorKeys`, databases, evidence, or backups.

## Backup and recovery

Stop the bot before making a filesystem copy. Back up the complete private-data directory, including member directories and evidence, plus any custom database or evidence paths. An in-chat backup contains only the requesting user's database. Preserve the current data before restoring, restore to a separate directory, update local paths, and verify the database and attachments before restarting:

```powershell
.\.venv-telegram\Scripts\python.exe verify-evidence.py
```

The deployment scheduler retains up to seven daily local snapshots beside the membership ledger. These are not encrypted off-site backups. Keep separate protected copies and rehearse restoration. For payments, reconcile pending provider events and revoke web sessions as described in the operations guide.

## Project files

| File or directory | Role |
| --- | --- |
| `telegram_evidence.py` | Telegram bot UI, watchlist, case handling, routing, and startup |
| `membership.py`, `member_panels.py` | Membership ledger, plans, user panels, and owner operations |
| `billing.py` | Stars and Razorpay billing, reconciliation, receipts, and refunds |
| `portal.py`, `portal.html` | Web account, checkout, policy, health, and webhook service |
| `instagram_monitor.py`, `workers.py` | Instagram checks, notification dispatch, scheduled jobs, and backups |
| `evidence_store.py`, `meta_workflow.py` | Local evidence storage and support draft preparation |
| `settings.py` | Local configuration loading and sandbox credential loading |
| `.env.telegram.example` | Safe configuration template with no active credentials |
| `requirements-telegram.txt` | Pinned Python dependencies |
| `setup.ps1`, `test-telegram.ps1` | Windows setup and project verification scripts |
| `start-telegram.ps1`, `start-telegram-background.ps1` | Windows bot startup scripts |
| `start-preview.ps1`, `ui/` | Isolated design preview only |
| `docs/` | Operations, verification, and launch material |

## Verification and launch readiness

Install the declared dependencies with `setup.ps1`. Run the project verification script with `test-telegram.ps1`; `python -m pip check` can check installed dependency consistency. `provider_check.py` performs read-only provider diagnostics. `check_test_order.py` deliberately creates an unpaid Razorpay test order; use it only when that side effect is intended.

Provider credentials being present does not mean a provider flow is production-ready. The launch checklist tracks remaining Meta account assignment, WhatsApp consent and delivery verification, Instagram messaging approval, Stars test flows, Razorpay capture/refund and webhook scenarios, policy review, backup and deployment checks, separate live-payment approval, and public-launch approval. Keep each feature disabled until its requirements are complete.

## More documentation

- [Deployment and operator guide](docs/OPERATIONS.md)
- [Plans, prices, and launch checklist](docs/LAUNCH.md)
- [Verification report](docs/VERIFICATION.md)
- [Instagram launch materials](launch/README.md)
