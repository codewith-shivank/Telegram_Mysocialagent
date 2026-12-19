# MySocialAgent Feature Status

Tracks every command and requirement from the MySocialAgent feature comparison against the local stack (`Python`, `python-telegram-bot`, `asyncio`, `SQLite`, `Starlette`). Updated as implementation and verification progress.

Legend: **Local** (runs locally against SQLite/Telegram), **Simulated** (deterministic sandbox/simulator), **Provider-verified** (verified against live external API), **Unavailable** (requires external credentials/approval not yet configured).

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
| Razorpay / Stars / Crypto adapter | Stars + Razorpay; no crypto | `billing.py`, `portal.py`, `portal.html` | Unit + sandbox checks | Local + Simulated (Crypto), Provider-verified (Razorpay test capture) | Razorpay sandbox refund & Stars test bot |
| Custom Bot & Enterprise tenants | None | `tenants.py`, `member_panels.py` | 2-tenant isolation unit tests | Local + Simulated | Per-tenant live bot tokens |
| Versioned repeatable migrations | `Store` v1–v4; `Ledger` unversioned | `evidence_store.py`, `membership.py` | Synthetic old-DB + repeat migration tests | Local | — |
