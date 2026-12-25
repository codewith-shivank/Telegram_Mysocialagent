# MySocialAgent verification and security audit

**16 December 2026 · Private build · Release blocked**

The original 39 tests passed before changes. An intermediate expanded suite passed 57/57 on Windows, Python 3.15 and SQLite 3.53.4 (historical: SQLite has since been replaced by MongoDB as the only application database; old SQLite files are not read or migrated). The current checked-out branch passes its full offline suite (107 tests, including targeted MongoDB storage tests) in a clean Python environment, against isolated mongomock/test databases only. Tests use synthetic updates and transport fixtures. No customer was charged, messaged, granted membership or enrolled. No production poller was started, and no real MongoDB server was available in the verification sandbox, so real-server behaviour (including cross-process CLI sharing) still needs one run against a dedicated test instance before launch.

## Payment test report

| Check | Evidence and outcome |
|---|---|
| Razorpay account authentication | Test-mode orders read returned HTTP 200 and a valid collection. The test pair was read from the supplied, ignored RazorKeys directory. No live key used. |
| Real order lifecycle | One ₹199 Pro test order was created and fetched by ID. The amount was 19,900 paise, currency INR, receipt matched, status created and amount paid zero. The disposable account remained Basic. The unpaid order may remain visible in the provider's test dashboard. |
| Webhook secret | A locally generated HMAC using the configured test secret and a diagnostic body returned 200. Appending one byte returned 403. This verifies local processing only. |
| Checkout validation | Offline tests covered a one-use sign-in code, a secure session, origin rejection, wrong account, invalid signature, amount, order ID and currency mismatch, server-controlled pricing, captured status, failed and pending payment. |
| Idempotency and refund | Fixture-based duplicate confirmation and webhook replay produced one grant. A signed full refund reversed access once. Late capture replay did not re-enable access. Duplicate refund was rejected. |
| Stars | Fixture-based pre-checkout validated payer and amount. No grant until successful payment. Replay, cancellation and refund paths covered. Telegram production getMe succeeded for @Shivannk_Casebot. A separate Telegram test environment was not available. |
| Remaining provider tests | No real Checkout payment, capture, failed instrument, webhook delivery, payout, refund or Stars transaction was performed. No payment methods or recurring mandate capabilities were verified on this merchant account. No live release authorization. |

## Existing functionality and mitigations

- Reviewed Python storage, Meta drafts, official Instagram client, Telegram routing, native cards, operator scripts and preview separation. Existing manual observation history, owner-only workflows, case editing, attachment hashing, backup and TXT/CSV/JSON/PDF/ZIP paths remain covered. The development UI preview contains sample state and stays out of the production image.
- Fixed Unicode search by matching decoded fields and ending the scan after 20 matches. Removed repeated normalization of the incoming URL pair. Tightened evidence directory and ZIP size checks. File magic and hashes do not substitute for malware scanning.
- The old plans screen exposed no paid enforcement. The separate membership database now holds plans, grants, coupon usage, referral attribution, orders, tickets, queue and health records. In-chat evidence backups cannot include that shared database. Telegram callback routing requires the current panel stamp and an action actually offered on it. Restricted users can contact support.
- Original per-user database isolation is retained. The bot no longer automatically opens access on startup. Automated checks are restricted to a separately authorized professional account. The tenant scan uses separate database connections to avoid closing an active UI connection during cache eviction. An API failure is recorded as UNKNOWN.
- A real read-only check of the owner's configured professional account returned HTTP 400, Graph code 100 / subcode 33. Its configured ID matches the latest historical snapshot. The current token returned no assigned Instagram accounts in the pages lookup. Recheck the assigned Page and professional account, permissions, API version and token grant. No account ID was substituted and no live snapshot was overwritten.
- Membership tests covered over-limit writes, updating an existing target, pagination, expired access, interval changes, competing coupon claims on independent connections, reminders, retry, admin edits, restrictions, opt-in broadcasts and support routing. Command smoke tests check a response and callback size. They cannot establish every physical Telegram client interaction.
- Scheduler and dispatcher tests checked readiness and snapshot creation. A Windows short/long path discrepancy was corrected. A restored ledger preserved plan settings and a tenant database was present. Full disaster recovery, remote backup storage and a production-scale restore remain unverified.
- Instagram DM signature validation, replay suppression and WhatsApp opt-in and expiry gates passed using local transport fixtures. No real DM or WhatsApp message was sent. Live Meta template acceptance, permissions and message delivery remain unverified.
- Disabled and test-mode database initialization succeeded in temporary folders. pip check, a Linux CPython 3.14 wheel resolution dry run, Ruff E9/F checks, portal JavaScript syntax and git diff --check passed. Docker and hosted CI were unavailable locally. The QR decoded to the verified bot username and both H.264 videos decoded to 288 frames over 12 seconds.

## Remaining risks

1. **Release blockers** — complete the external checks in [LAUNCH.md](LAUNCH.md). The site has no configured public HTTPS deployment here. The operator needs to validate the draft policies and identify their support and privacy contact. Verify consent, provider permissions and applicable legal requirements before publishing.
2. **Service sizing** — one sequential Telegram poller, single-document atomic MongoDB writes (no multi-document transactions assumed, so standalone MongoDB suffices) and local evidence files are the deployment assumptions. Heavy media exports, billing calls and filesystem scans can delay other updates, including pre-checkout. The queue dispatches at most one item per second with bounded retries. Priority can delay routine traffic. Test under expected peak volume before selling access. No horizontal scalability or uptime claim.
3. **Reliability** — payment effects have database uniqueness protections. A process crash after an outbound message and before the queue update can cause duplicate notifications. A manual reconciliation procedure is still needed for provider outages, disputed payments, invalidated permissions and pending refunds. Queue and scheduler heartbeats do not prove upstream connectivity.
4. **Data protection** — local databases, original attachments and backups are not encrypted by the application. Use encrypted storage and access control, never serve private directories, and perform verified deletion requests manually. The attachment allowance excludes database history, logs and snapshot copies. Install host-level quotas and disk alarms. A Telegram owner account compromise would expose admin actions. Require two-step verification and protect the workstation.
5. **Review scope** — this was a source review and functional verification, not an independent penetration test or formal compliance certification. No tracked secret file was added. Keep all credential files outside build contexts and source control.

## Reproduce

Run the PowerShell test script from the repository root. Use provider_check.py for read-only diagnostics. It exits nonzero when optional provider settings or access are missing. Use check_test_order.py only when another unpaid Razorpay test order is intended. Follow [OPERATIONS.md](OPERATIONS.md) for the private sandbox, restore steps and failure handling.

