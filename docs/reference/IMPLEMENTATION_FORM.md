# MySocialAgent implementation form

Use this with the [implementation prompt](IMPLEMENTATION_PROMPT.md) and [reference comparison](README.md). Edit the last column to override a proposed default. You can leave every field blank and begin local development. These choices guide implementation. They do not authorize a public launch, real transactions or sending messages.

## 1. Product choices

| Decision | Default if blank | Your choice |
| --- | --- | --- |
| Bot display name | MySocialAgent | |
| Interface language | English with a seven-language selector | |
| Developer contact | Show project information and a Support button until a public contact is supplied | |
| Home artwork | Original locally generated card with optional operator-provided animation | |
| Automatic monitoring in existing workspaces | Preserve existing linked Instagram checks. Require explicit enrollment for new watches. | |
| Trial duration | Five days in the sandbox. The reference Plans screen says three days, but Commands and the observed grant indicate five. | |
| Trial allowance | 15 automatic watches across supported Instagram, TikTok and Facebook target types | |
| Paid automatic watch allowances | Simulate 80 Basic, 150 Pro and unlimited Premium only in a separate reference scenario. Keep new production allowances unset. | |
| Check frequency | Use the strictest provider, plan and user interval. Demonstrate 30 seconds with a simulated clock. | |
| Alert confirmation | Two consecutive reliable observations for a change. A definitive provider event may confirm it immediately. | |
| Owner WhatsApp alerts | Implement opt-in. Keep delivery off until the owner explicitly enables it and the recipient has been verified. | |
| Discord alerts | Pro and Premium in sandbox. Enterprise access configurable. | |
| Referral terms | Sandbox only. Model 20% commission and a one-time six-hour bonus for the referred user. | |
| Custom Bot and Enterprise | Demonstrate both using isolated sample tenants. Keep sales disabled. | |
| Crypto provider and network | None selected. Simulate the independent web flow locally. | |
| First deployment target | Local Windows development with an isolated sandbox | |

## 2. Existing prices to preserve

| Plan | Web, 30 / 365 days | Telegram, 30 / 365 days | Manual targets |
| --- | --- | --- | ---: |
| Basic | Free | Free | 5 |
| Pro | ₹199 / ₹1,990 | 150 / 1,500 Stars | 30 |
| Premium | ₹499 / ₹4,990 | 375 / 3,750 Stars | 100 |

These are the approved starting values. Preserve owner edits already stored in the ledger. The reference bot's dollar prices are comparison data. Its paid Basic plan differs from this project's free Basic plan.

## 3. Integration readiness

Enter only provider names, permitted target types, approved scopes or a readiness status such as **sandbox available** or **pending**. Store credentials privately outside this document. Leave unconfirmed providers in simulation.

| Integration | What to specify | Your entry |
| --- | --- | --- |
| Instagram | Authorized account and media types, including any Story access | |
| TikTok | Approved target types and access method | |
| Facebook | Page and post permissions | |
| YouTube and Reddit | Available channel, video and post access | |
| Web pages | Permitted public domains for the initial pilot | |
| Telegram | Separate test environment available, yes or no | |
| WhatsApp | Approved template name, locale and webhook readiness | |
| Discord | Approved test server and destination readiness | |
| Razorpay and Stars | Test checkout, capture, refund and webhook readiness by provider | |
| Custom Bot | Branding assets and test tenant availability | |

## 4. Optional delivery preferences

- First workflow to demonstrate — ______________________________
- Other languages or terminology — ______________________________
- Features to defer — __________________________________________
- Other constraints — __________________________________________

The default first demo is a member adding an authorized target, seeing a confirmed removal and recovery, then checking the dashboard, alert preferences and history. Use simulated provider responses and a local message sink.
