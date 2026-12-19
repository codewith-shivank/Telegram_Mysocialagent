# MySocialAgent release checklist

## Approved prices and configurable defaults

| Feature | Basic | Pro | Premium |
|---|---:|---:|---:|
| Independent web purchase, 30 / 365 days | Free | ₹199 / ₹1,990 | ₹499 / ₹4,990 |
| Telegram Stars, 30 / 365 days | Free | 150 / 1,500 | 375 / 3,750 |
| Manual watchlist targets | 5 | 30 | 100 |
| Cases | 10 | 100 | 500 |
| Attachment storage | 25 MiB | 250 MiB | 1,024 MiB |
| Authorized professional Instagram accounts | 0 | 1 | 1 |
| Minimum interval | — | 60 min | 15 min |
| Maximum scheduled attempts per day at default minimum | 0 | 24 | 96 |
| Priority delivery | No | No | Yes |
| WhatsApp with verified setup and opt-in | No | No | Yes |

These are starting limits for disk usage, Graph API volume and paid messaging. They are not measured profitability. Include seven local backup copies, storage overhead, off-site backups, messaging charges, payment fees, refunds and provider limits in the operating budget. All plans retain case management, history and exports. Single-file cap 10 MiB. ZIP attachment cap 40 MiB. The customer file count guard is 5,000 active attachments. Deleted case originals still count toward storage.

Memberships are prepaid fixed terms. No mandate, recurring debit or calendar-month billing. Same-tier purchases extend service. Premium starts immediately and does not pause any remaining Pro term. Lower-tier terms queue after existing access. A member returns automatically to the highest remaining entitlement or Basic. New records are restricted at quota. Previously saved records can be reviewed and exported. Referrals attribute first visits through opaque links and do not issue cash or credit. Promotional codes grant one term per member within the configured use and expiry limits.

## Provider gates

- [x] Prices approved for both channels.
- [x] Confirm official bot identity by getMe and decode the onboarding QR.
- [x] Authenticate Razorpay test credentials and create and retrieve an unpaid test order.
- [ ] Resolve Meta account assignment and verify a scheduled snapshot, change, mute, backoff and recovery for each tenant type.
- [ ] Confirm WhatsApp template, consent, opt-out, delivery and account charges. Keep WhatsApp disabled until then.
- [ ] Verify Instagram message permissions, signature challenge, keyword reply and deduplication with a reviewed app before enabling DMs.
- [ ] Exercise Stars invoices in the separate Telegram test environment. Validate successful payment, cancellation, replay and refund.
- [ ] Run Razorpay Standard Checkout over HTTPS with the actual enabled UPI, card and net banking test methods. Exercise failure, closure, bad signature, delayed and duplicate webhook, captured amount, receipt, full refund and reversal. Reconcile dashboard records.
- [ ] Approve the final test evidence, operator identity and contact information, terms, privacy, retention, refund terms and local compliance. Publish approved policies through BotFather and web channels. /terms, /privacy and /refund currently contain working drafts in member_panels.py.
- [ ] Complete Docker build, external TLS, secrets rotation, encrypted backup restore drill, outage recovery, monitoring, storage alarms and representative concurrent-user/load tests. Verify all real-client buttons and chat scopes on mobile and desktop.
- [ ] Obtain separate explicit live-payment approval before selecting a fresh non-sandbox ledger, provider live keys and webhook secret, PRICING_APPROVED=true, PAYMENT_TESTS_APPROVED=true, LIVE_PAYMENTS_APPROVED=true and PAYMENTS_MODE=live. Do not reuse the sandbox ledger.
- [ ] Obtain explicit public-launch approval before setting PUBLIC_LAUNCH_APPROVED=true. Verify /start and /invite with a new account. Only then publish the Instagram campaign. DMs and marketing broadcasts require independent opt-in and channel setup.

## Reference links

The payment implementation follows the [Telegram digital goods guide](https://core.telegram.org/bots/payments-stars), [Razorpay Standard Checkout](https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/integration-steps/), [webhook validation](https://razorpay.com/docs/webhooks/validate-test/) and [refund API](https://razorpay.com/docs/api/refunds/create-normal/). Review the [Meta Instagram messaging requirements](https://developers.facebook.com/documentation/business-messaging/instagram-messaging/) for the deployed app.

