# MySocialAgent Feature Status

Tracks every command and requirement from the MySocialAgent feature comparison against the local stack (`Python`, `python-telegram-bot`, `asyncio`, `MongoDB`, `Starlette`). Updated as implementation and verification progress.

Legend: **Local** (runs locally against MongoDB/Telegram), **Simulated** (deterministic sandbox/simulator), **Provider-verified** (verified against live external API), **Unavailable** (requires external credentials/approval not yet configured).

| Area / Command | Starting behavior | Implementation location | Verification evidence | Classification | Remaining dependency |
| --- | --- | --- | --- | --- | --- |
| `/start`, `/menu` | Opens 12-button home card; `/start` registers member | `telegram_evidence.py`, `northstar_panels.py`, `commands.py` | Unit tests + live `@Shivannk_Casebot` | Local | Optional animated header GIF via `HOME_HEADER_GIF` |
| `/dashboard` | Button only; local case/manual counts | `telegram_evidence.py`, `northstar_panels.py` | Unit tests | Local | — |
| `/mystatus` | Absent; `/profile` pointed to `/plans` | `member_panels.py`, `commands.py` | Unit tests | Local | — |
| `/id` | Masked on Home only; no command | `telegram_evidence.py`, `commands.py` | Unit tests (private vs group) | Local | — |
| `/language` | English only placeholder | `i18n.py`, `northstar_panels.py`, `membership.py` | 7-language unit tests (`en,es,ar,fr,pt,ru,id`) | Local | — |
| `/cmd` | Menu editor + polling selector only | `northstar_panels.py`, `commands.py` | Unit tests | Local | — |
| `/help` | Alias to basic support text | `telegram_evidence.py`, `commands.py` | Unit tests | Local | — |
| `/extras` | Case tools only | `northstar_panels.py`, `member_panels.py`, `tenants.py` | Unit tests | Local | Custom Bot live tokens |
| `/support`, `/paysupport` | Ticket form | `member_panels.py` | Unit tests | Local | — |
| `/cancel` | Clears form and opens home | `telegram_evidence.py` | Unit tests | Local | — |
| `/add`, `/list`, `/remove` | Manual `@handle` only; rejects URLs | `telegram_evidence.py`, `watches.py`, `providers.py` | Unit + simulated clock tests | Local + Simulated | Live provider tokens per platform |
| `/plans`, `/invite` | Local plans; join count only | `member_panels.py`, `membership.py`, `billing.py` | Unit + reversal tests | Local + Simulated | Live payouts disabled |
| `/waconnect`, `/wastatus` | Operator env only; no chat commands | `member_panels.py`, `workers.py` | Unit + fixture tests | Local + Simulated | Unexpired `WHATSAPP_TOKEN` + Meta WABA template |
| Home 12-button layout + Developer | `Add` on Home; no Developer screen | `telegram_evidence.py`, `northstar_panels.py` | Unit tests | Local | Supply public developer contact if desired |
| Unknown command guidance | Silently showed Home | `telegram_evidence.py` | Unit tests | Local | — |
| Monitoring providers (IG/YT/Reddit/FB/TikTok/Web) | Linked IG profile only | `providers.py`, `watches.py`, `workers.py` | Unit + SSRF + simulator tests | Local + Simulated | Official API scopes / keys for live platforms |
| SSRF-safe public web monitor | None | `providers.py` | Private/loopback/DNS/redirect unit tests | Local | Pilot domain list |
| Two-step confirmation + state separation | Immediate single observation | `watches.py`, `workers.py` | Simulated clock workflow tests | Local + Simulated | — |
| Master / Removed / Recovered switches & channels | Linked mute + WA + news only | `member_panels.py`, `workers.py`, `membership.py` | Unit + muted-removed simulation | Local + Simulated | Discord webhook / WA live token |
| Owner WhatsApp routing | `workers.scan` skipped owner | `workers.py`, `instagram_monitor.py` | Unit tests | Local | Verified `WHATSAPP_TO_<owner>` + opt-in |
| WhatsApp number presence | Not supported | `providers.py`, `member_panels.py` | Simulated leave/return tests | Unavailable live / Simulated | Approved Meta/WhatsApp presence signal |
| Trial (5d / 15 watches) & expiry pause/resume | Free Basic only | `membership.py`, `watches.py`, `workers.py` | Unit + simulated expiry/renewal tests | Local | — |
| 20% referral commission & 6h bonus | Attribution only | `membership.py`, `billing.py`, `member_panels.py` | Unit + refund reversal tests | Local + Simulated | Payouts remain disabled |
| Razorpay / Stars / Crypto adapter | Stars + Razorpay; no crypto | `billing.py`, `portal.py`, `portal.html` | Unit + unpaid Razorpay sandbox order | Local + Simulated (all three; no provider capture verified) | Razorpay sandbox capture/refund & Stars test bot |
| Custom Bot & Enterprise tenants | None | `tenants.py`, `member_panels.py` | 2-tenant isolation unit tests | Local + Simulated (sandbox gated) | Per-tenant live bot tokens |
| Versioned repeatable migrations | `Store` v1–v4; `Ledger` v1–v2 | `evidence_store.py`, `membership.py`, `watches.py` | Synthetic old-DB + repeat migration tests | Local | — |

## Feature flag review (sandbox verification)

`.env.telegram.example` keeps all release gates (`PUBLIC_LAUNCH_APPROVED`, `STARS_ENABLED`, `RAZORPAY_ENABLED`, `LIVE_PAYMENTS_APPROVED`, `PAYMENT_TESTS_APPROVED`, `IG_DM_ENABLED`, `INSTAGRAM_MONITOR_ENABLED`, `CRYPTO_ENABLED`, `SIMULATOR_ENABLED`, `TRIAL_ENABLED`) at `false` and `PAYMENTS_MODE=off`. Sandbox flags are enforced in code: `PAYMENTS_MODE=test` requires a directory literally named `sandbox` and private access, live mode requires all payment approvals, and `member_panels.simulation_enabled()` gates guided WhatsApp/tenant sandbox flows.

`tests/test_feature_flags.py` enables the sandbox-only set in an isolated environment and exercises Stars offers, web sign-in code, invoice creation, crypto checkout plus signed paid/refund webhooks, web portal routes, linked Instagram Graph API checks, simulated provider checks, and WhatsApp delivery — all without external network calls. `tests/test_feature_flags.py` also dry-runs the public-launch Instagram DM webhook with mocked signatures and outbound transport. No live public-launch, external capture, or paid-delivery flag was enabled; those remain explicit operator approvals.
