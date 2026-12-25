# @Mysocialagent compared with the local Telegram bot

[Reference chat](https://web.telegram.org/k/#@Mysocialagent) · [Local project guide](../../README.md) · Review date 16 December 2026

**The main difference is what happens after Add.** The reference bot offers ongoing watches for links and accounts. Its interface shows when a target was last checked and promises separate removal and recovery alerts. In the local bot, `/add` saves the status a person enters. Automatic checks run separately for one authorized Instagram professional account per eligible workspace.

Both home screens have 12 buttons. Counting buttons alone would miss the difference.

## What was checked

I read the reference chat history, inspected Telegram's command picker and opened informational menus. The local comparison uses the working Python source and the README as it stood before this review. No target was added, removed or checked. No settings, purchases, account connections or referrals were submitted. No private chat identifiers, watch targets or referral links are included here.

| Evidence | What the screen establishes |
| --- | --- |
| R1 · Monitor Panel and Dashboard | A GIF header, account and plan information, days left, quota, live/down totals, removed/recovered counters, online status, latency and a displayed 30-second check cycle. The dashboard has a recent alerts area and an empty state. |
| R2 · Telegram command picker and Commands | Both list the same 17 commands. The guide describes supported target types, alert cards and a WhatsApp bridge. |
| R3 · Earlier Add and target messages | Instagram username or profile URL prompt, a target detail card with availability, elapsed live time, last check in UTC, source link, Check now, Remove and Back to list. |
| R4 · Settings, Language and Notifications | Settings displays account identity and shortcuts. Seven language choices and three independent-looking alert controls are visible. No preference was changed. |
| R5 · Plans, My status, Extras and expiry notice | Prices, watch allowances, trial terms, grant and expiry timestamps, a pause notice, crypto payment wording and a branded bot offer. |
| R6 · Invite & Earn | Referral link, friends joined, earnings, referral statistics, a 20% commission offer and six extra trial hours for a referred user. |

**Observed** means a control, value or message was visible. **Advertised** means the bot says a service works. Actual scan frequency, accuracy, delivery, purchases, payouts and paid access remain unverified. Features outside the reviewed menus may exist.

## Command comparison

**10 shared names and 7 missing names.** A shared command can perform a different operation. The local router sends unrecognized slash commands back to Home, which can make a missing command look like a successful response.

| Reference command | Reference purpose | Local behavior |
| --- | --- | --- |
| `/start` | Monitor Panel | Same entry point. The local card adds Unknown, uptime, cases and evidence. |
| `/add <link or @username>` | Start adding a watch | `/add @handle [status]` records a manual observation. The watchlist rejects URLs. |
| `/remove <ID>` | Remove by target ID | Uses a handle and preserves observation history. |
| `/list` | Monitored targets | Manual list with 20 entries per page. Linked account details are separate. |
| **`/dashboard`** | Status and recent alerts | Button only. Local Dashboard shows cases, attachments, manual statuses and database health. |
| `/plans` | Plan selection | Local membership, quotas, grants, codes, receipts and optional Stars offers. |
| **`/extras`** | Paid add-ons | Button only. Opens case, export, history and diagnostic tools. |
| **`/mystatus`** | Plan, days left and quota | `/profile` or `/plans` shows usage and term dates. `/status` checks the system. |
| `/invite` | Referral link and earnings | First-visit attribution and join count. No commission ledger or trial bonus. |
| **`/language`** | Choose interface language | Language button reports English only. |
| `/cmd` | Command and monitoring guide | Edits Telegram's menu for this chat. The owner can also adjust long polling. |
| `/support` | Contact support | Opens a ticket form. `/paysupport` uses the same form. |
| **`/id`** | Display the user's Telegram ID | Home masks the ID. No dedicated command to retrieve it. |
| `/cancel` | Cancel adding a target | Clears the current form and returns home. |
| `/help` | Usage help | Help panel with support and policy shortcuts. |
| **`/waconnect`** | Premium WhatsApp setup guide | Operator provisions recipients. Eligible members opt in through `/notifications`. |
| **`/wastatus`** | WhatsApp bridge status | No equivalent connection or delivery diagnostic in chat. |

Local dispatch is defined in [telegram_evidence.py](../../telegram_evidence.py), [northstar_panels.py](../../northstar_panels.py) and [member_panels.py](../../member_panels.py). Those maps contain 30 distinct command names across roles. The editable menu contains a smaller selection.

## What is missing or different

### Watching a target

| Area | Reference evidence | Local implementation |
| --- | --- | --- |
| Instagram | R2 advertises accounts, posts, Reels and Stories. It says Stories require the bot's Instagram login. R3 shows a profile example. | Profile snapshots compare username, followers, following, post count and bio. There is no per-post, Reel or Story availability check. |
| Other platforms | R2 lists YouTube channels/videos, Reddit posts, Facebook Pages/posts and general links or articles. The trial description mentions TikTok without specifying target types. | Case records can contain URLs. Saving a URL does not schedule a watch. No automatic watchers for these platforms were found. |
| Removal and recovery | R2 describes removal by Reddit moderators, missing pages, deletion and redirects to a homepage. It promises a card on removal and another on recovery. | Manual ACTIVE, UNAVAILABLE and UNKNOWN states. A failed Instagram API call yields UNKNOWN and delays the next attempt. No automatic removal/recovery event stream. |
| Timing | R1 displays 30 seconds. R3 shows elapsed live time, last check and a Check now button. | Pro defaults to a 60-minute minimum and Premium to 15 minutes. The owner's interval is 900–86,400 seconds. Check linked account respects the next eligible time. |
| Alert history | R1 shows removed/recovered totals and a recent alerts area. | `/history` lists manual observations. Linked account history shows the last 15 snapshots. Neither gives a combined alert timeline. |

**Timing detail** — the 15, 30 and 60 second choices in the local `/cmd` panel control how long Telegram waits for new updates. Changing them cannot speed up Instagram checks.

See [watchlist storage](../../evidence_store.py), [Instagram snapshots](../../instagram_monitor.py) and [member scheduling](../../workers.py).

### Menus, languages and notifications

- **Home** — the reference offers Dashboard, My targets, Plans, Extras, Notifications, Settings, Commands, Language, Invite & earn, Developer, Support and Refresh. Local Home gives Add its own button in place of Developer. Local cards are rendered as images with Pillow.
- **Language** — R4 offers English, Spanish, Arabic, French, Portuguese, Russian and Indonesian. The reference claims a bot-wide choice. Translation coverage was not tested.
- **Alert preferences** — R4 shows a master switch plus Removed and Recovered switches. Local preferences cover linked-account mute, announcements, eligible member intervals and optional WhatsApp delivery.
- **Discord** — R5 advertises Discord starting at Pro. No local Discord delivery path was found.
- **WhatsApp** — R2 describes checking whether a number leaves or returns to WhatsApp and exposes setup and bridge status commands. R5 also advertises WhatsApp as a plan benefit. These screens do not establish which provider handles either function. The local sender uses Meta's Graph API to send approved templates about linked Instagram changes. It has no number-presence watcher or delivery receipt endpoint.
- **Owner limitation** — [workers.py](../../workers.py) skips the owner in the member scan. [InstagramMonitor.run](../../instagram_monitor.py) queues an `owner_alert` for Telegram. Setting `WHATSAPP_TO_<owner_id>` alone cannot make that path deliver WhatsApp alerts.

### Pricing, access and referrals

The reference prices below are advertised starting prices per month. Local figures are approved defaults for 30 days. Annual terms and storage limits are in the [local plans table](../../README.md#plans-and-limits). The two products count different things in their quotas.

| Offer | Reference bot, R5 | Local bot |
| --- | --- | --- |
| Trial | One-time first start, 15 watches for Instagram, TikTok and Facebook | Free Basic by default. Promotional codes and owner grants are available. |
| Basic | $20, 80 watches, Telegram alerts | Free, 5 manual targets |
| Pro | $25, 150 watches, adds Discord | ₹199 or 150 Stars, 30 manual targets and one linked account |
| Premium | $30, unlimited watches, adds WhatsApp | ₹499 or 375 Stars, 100 manual targets, one linked account, priority and optional WhatsApp |
| Enterprise | $55, own bot, branding and sales, contact required | No Enterprise tier or reseller controls |
| Custom Bot | $5 extra per month, requires Basic, branded alerts | No per-customer branded bot provisioning |

- **Trial discrepancy** — Plans states three days. Commands states five days. My status showed an actual five-day interval between grant and expiry for the reviewed account. The universal trial rule remains unclear. The expired account showed 0/1 and an instruction to renew, which does not establish a usable free watch.
- **Expiry** — the reference says targets pause until renewal. Locally the highest remaining grant applies, with Basic as the fallback. Existing data remains accessible subject to the user's access rights.
- **Payments** — the reference offers a choice of term and advertises crypto. No processor, wallet, network, successful payment or refund was verified. Local code uses Telegram Stars in chat and Razorpay on the separate web portal, subject to configuration.
- **Referrals** — R6 advertises 20% of referred payments and a six-hour trial extension for new referrals. The local [ledger](../../membership.py) records who referred a new user. It has no earnings or payout workflow.

## Which technology does the reference use?

| Confidence | Finding |
| --- | --- |
| Visible in Telegram | A Telegram bot with a native command list, media messages, button menus, panels that update during navigation, and account-specific status. The inspected flows stayed in Telegram chat. |
| Reasonable inference | A service retains account, target and plan information. The advertised operation would need scheduled checks, a way to compare successive results and alert delivery. A single process or several services could provide this behavior. |
| Unknown | Programming language, Telegram framework, polling versus webhooks, database, hosting, scheduler, network architecture, platform data sources, WhatsApp bridge library, Discord transport and crypto provider. Telegram Web is the client. Its code cannot identify the remote bot's server stack. |

The **local stack** is directly visible in [requirements](../../requirements-telegram.txt), [startup](../../telegram_evidence.py), [workers](../../workers.py), [billing](../../billing.py) and the [portal](../../portal.py). It uses Python, python-telegram-bot 22.6 with long polling, asyncio, MongoDB, HTTPX, Pillow, ReportLab, Starlette and Uvicorn. The presence of these components locally is no evidence that the reference uses them.

## What the local project already adds

The local project includes case management, attachment hashes, PDF/CSV/JSON/TXT/ZIP exports, database backups, owner diagnostics, Meta support drafts, ticket replies, coupons, receipts, refund review and a separate web portal. These were outside the visible reference menus. A private owner panel or paid account could expose other features.

## Suggested order of work

1. **Resolve identification and status first.** Add private `/id`, route `/dashboard` to the existing panel, and show days left and quota under `/mystatus`. Explain the current WhatsApp recipient setup and owner limitation in a status view.
2. **Make watch behavior explicit.** Label manual observations separately from automatic checks. Give authorized targets a detail view with last successful check, next due time, source and recent events. Keep temporary failures distinct from confirmed changes.
3. **Build the alert history before adding channels.** Store confirmed transitions, suppress duplicate alerts and expose master and event-specific preferences. Decide whether the owner should receive template alerts and verify delivery separately.
4. **Treat product choices separately.** Languages, Discord, trials, referral rewards and branded bots change scope or costs. The reference's prices and commercial claims do not change the local plan defaults.

This review changes documentation only. It does not add commands, alter pricing, enable integrations or validate production delivery.
