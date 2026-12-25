# Running MySocialAgent

## Private installation

Use one long-polling process and local disk. Python 3.14 or 3.15 with SQLite 3.35+ is recommended. Avoid network shares for active SQLite WAL databases. Copy existing stores and evidence to an encrypted offline location before upgrading. Stop any previous poller yourself during a planned cutover. Do not run two bots with one token.

1. Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1` from the project directory. This initializes the owner database and a separate members.db. Review .env.telegram.example and add settings to the untracked .env.telegram. Existing settings are preserved. Process variables take precedence.
2. Set TELEGRAM_ADMIN_ID and TELEGRAM_BOT_TOKEN locally. Keep PAYMENTS_MODE=off, PUBLIC_LAUNCH_APPROVED=false and LIVE_PAYMENTS_APPROVED=false. Add numeric Telegram IDs separated by commas without spaces to TESTER_IDS. Existing public installations will become restricted after restart unless launch is separately approved.
3. Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\test-telegram.ps1`. When ready for a private test, use `.\start-telegram.ps1`. Check /admin, /status and /logs. Use Ctrl+C to shut down.
4. The original ui/ preview is isolated from the service. Never expose the repository or that preview over the internet. Only portal.py serves the web account and endpoints.

## Payment sandbox

Use a separate .env.sandbox and a dedicated Telegram test-environment bot. For a fresh shell set `$env:BOT_ENV_FILE = '.env.sandbox'` for both processes. Remove inherited live credentials first. Do not use the main bot or copy live data. Configure the following in that untracked file.

- PAYMENTS_MODE=test, PUBLIC_LAUNCH_APPROVED=false, STARS_ENABLED=true and RAZORPAY_ENABLED=true. Disable either unused provider. Use TELEGRAM_TEST_BOT_TOKEN, TELEGRAM_ADMIN_ID and TESTER_IDS from Telegram's test environment.
- Set TELEGRAM_DATABASE_PATH=private-data/sandbox/telegram.db and EVIDENCE_DIRECTORY=private-data/sandbox/evidence. Keep Instagram disabled unless using separate authorized test credentials.
- In test mode the Windows installation also reads RazorKeys/razorpay-keys.env for RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET. RAZORPAY_TEST_ENV can override the path. Supply a distinct RAZORPAY_WEBHOOK_SECRET matching Razorpay Test Mode. If no value is set, the test loader checks for that field in a single *.test file next to the key pair. Never put a private key in the website, Telegram, version control or a container image.
- PORTAL_ORIGIN must be the exact HTTPS origin without a trailing slash. Use a dedicated host with TLS. Forward the original Host header. Enforce a small body limit, request timeouts and per-client limits at the reverse proxy. Suppress access logs on credential-bearing routes, especially Meta verification queries. The app also rate limits non-hook requests at 60/minute per connecting IP. With proxy headers disabled a proxy shares that limit. Configure trusted ingress IPs explicitly before scaling.
- Run `.\.venv-telegram\Scripts\python.exe -m uvicorn portal:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log --no-proxy-headers` alongside the test bot. The public text routes /privacy, /terms and /refund serve the same policy drafts as the bot. GET /health returns 503 until the scheduler and dispatcher report recent heartbeats.
- Set the Razorpay webhook URL to the portal origin plus /hooks/razorpay. Subscribe to payment.captured, order.paid, payment.failed, refund.processed and refund.failed. Use automatic capture. Reconcile account settings and enabled payment methods in the provider dashboard.
- Independently open the web portal, request /webcode in private, sign in within two minutes, and choose a term. Verify the exact site first. Secure sessions last 30 minutes. A new login replaces the previous session. Only the public Razorpay Checkout key ID is delivered to the browser. No links to web payments appear inside Telegram.
- Run provider_check.py for read-only provider diagnostics. Running check_test_order.py deliberately creates one real **unpaid** test order in Razorpay for ₹199 and checks it by ID. It uses a disposable local ledger. It cannot capture funds or validate webhook delivery. Do not run it repeatedly for routine health checks.

## Admin and incidents

/admin requires the configured numeric owner ID in a private chat. Enable two-step verification on that Telegram account. Plan edits take the ordered fields shown in chat. Target, case and storage limits apply immediately. Prices apply to new orders. Existing invoices keep their quoted amount. Use integer rupees and integer Stars. Do not grant moderator access by username.

Use Users to review usage, manage watchlists, block, grant or revoke access. Revoking terms does not refund a payment. For refunds, review the local order reference under Payments and explicitly confirm. The service handles full refunds. Reconcile unresolved refunding, review, partial refunds, chargebacks, delayed settlements and abandoned notifications against provider records manually. Never retry a refund before checking the provider. Support tickets are private to the operator. Broadcasts require an explicit preview confirmation and recipient opt-in.

Linked Instagram monitoring for customers uses Facebook Login. After validating the user's authorization and exact assigned professional account ID, provision IG_ACCOUNT_<numeric Telegram ID> and IG_TOKEN_<numeric Telegram ID> through a secret manager or local env. Restart to load changes. Never collect tokens via bot chat. One professional account per member. Remove both variables on unlink. Owner Instagram settings remain separate. The dashboard counts completed attempts, including failures.

For WhatsApp, verify control of the destination independently and set WHATSAPP_TO_<numeric Telegram ID> to international digits without +. Configure WHATSAPP_PHONE_ID, WHATSAPP_TOKEN, WHATSAPP_TEMPLATE and WHATSAPP_LANGUAGE for a Meta-approved template with one body text variable. Members must explicitly opt in under Notifications. Confirm provider opt-out processing before launch. The integration checks API acceptance only. Delivery and read receipts require independent confirmation.

IG_DM_ENABLED is off by default. After approval and Meta app review, set IG_DM_ACCOUNT, IG_DM_TOKEN, META_VERIFY_TOKEN, META_APP_SECRET, TELEGRAM_USERNAME and a supported INSTAGRAM_API_VERSION. Subscribe to inbound Instagram messages at /hooks/instagram. The handler checks the signature and recipient, ignores echoes, deduplicates message IDs and only answers MONITOR received within the past hour. It also requires public launch approval.

WhatsApp template delivery statuses can be posted to /hooks/whatsapp with the same META_APP_SECRET X-Hub-Signature-256 header and a whatsapp_business_account payload; verified sent/delivered/read/failed statuses update delivery_log and are deduplicated. The guided 6-digit /waconnect verification code and the sandbox Custom Bot/Enterprise demo and tenant sales screens require both PAYMENTS_MODE=test (isolated sandbox) and SIMULATOR_ENABLED=true — the flag alone never enables them in live mode; in production, verify phone ownership out of band before enabling WhatsApp alerts.

The optional crypto adapter is disabled by default and only operates with PAYMENTS_MODE=test and CRYPTO_ENABLED=true. It exposes /crypto/checkout and signed /hooks/crypto (X-Crypto-Signature with CRYPTO_WEBHOOK_SECRET) for simulated USDC invoices; it never issues live transactions.

## Containers, recovery and scaling

Use Linux Docker Compose with one bot, one portal and a shared local volume. For a fresh private deployment verify all paths are relative to private-data or under /srv/bot/private-data. Compose reads .env.telegram. Supply secrets through the deployment environment or a protected env_file. The untracked RazorKeys directory is excluded from the image and must be provisioned separately in test containers. Run `docker compose build` and `docker compose up -d` on an approved host. Inspect health with `docker compose ps`. The portal binds to host loopback. Never run the host poller simultaneously. Mounting a new volume does not migrate Windows data.

The daily scheduler creates up to seven UTC snapshots under backups/daily-<day number> beside members.db. It copies each SQLite database through SQLite backup and checks integrity before promotion. Retained originals are included. These snapshots share the host, are not encrypted by application code, and are not a transaction across databases. Keep encrypted, access-controlled off-site copies. Before restoring, stop both processes and preserve the current directory. Restore a single snapshot to a different directory, point owner data and evidence paths to it, verify each database and evidence hash, revoke outstanding web sessions and reconcile payments, queue entries and webhook retries before enabling traffic. verify-evidence.py checks only the owner store.

CI validates tests and builds a container. Manual workflow dispatch produces a downloadable image artifact. No automatic public deployment. Pin a reviewed image digest for rollout. Restore the previous code and backed-up data on a failed migration. Before scaling beyond one host, move the ledger and queue to a transactional service with worker leases, migrate attachment storage to encrypted object storage and validate load and restore objectives.

