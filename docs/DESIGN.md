# MySocialAgent design system

Direction: a **quiet intelligence desk** — precise, calm, discreet, high-trust.
Monitoring and evidence work is annotation-heavy and long-lived; the interface
should feel like a well-kept ledger desk, not a neon ops wall. Same identity
across three surfaces: the PIL header cards (`northstar_cards.py`), the
Telegram panels (`northstar_panels.py`, `member_panels.py`,
`telegram_evidence.py`), and the web portal (`portal.html`, served by
`portal.py`). The Python panels, `portal.html`, routing, i18n, and provider
logic are the source of truth.

The HTML in `ui/` is an isolated, clearly labelled design preview with sample
data. It is not connected to the live bot. Never copy behavior, metrics,
identities, or branding from it into production; the real product is named
**MySocialAgent** everywhere user-facing (`northstar_*` module filenames are
internal legacy and must never surface in copy).

## Tokens

| Token | Value | Used for |
|---|---|---|
| Background ink | `#0A0D11` | portal page, card base |
| Panel | `#11161C` | portal cards, PIL card panel |
| Hairline | `#26313C` | borders, dividers |
| Hairline strong | `#32414F` | input borders |
| Text | `#EDF1F4` | primary copy |
| Muted | `#A7B4BF` | secondary copy, labels |
| Faint | `#7C8B98` | tertiary copy |
| Brass | `#C9A35C` | the one accent: ticks, primary actions |
| On brass | `#171207` | text on brass buttons |
| Live | `#3FB96F` | confirmed live |
| Unknown | `#E8A33D` | not confirmed / waiting |
| Down | `#E5534B` | confirmed unavailable |

Surfaces are **flat**: solid ink panels, hairline borders, no decorative
gradients, glows, or shadows-as-decoration. Status dots 🟢 🟡 🔴 are the one
place emoji carry meaning in Telegram copy; they map to the status colors.

## Typography

- **Serif display** (portal headings, Georgia stack): plan names, page titles.
- **Sans** (system stack): body copy, buttons.
- **Mono** (ui-monospace stack): kickers, section labels, prices, counts,
  masked IDs. Uppercase kickers with wide letter-spacing.
- Telegram has no custom fonts: hierarchy comes from `<b>` section headings
  (`─── SECTION ───` in i18n), `<code>` for copyable values, and line grouping.

## Status language (never conflate)

Confirmed watch states and their plain-language glosses, used identically in
lists and watch detail:

| State | Meaning | Gloss |
|---|---|---|
| `ACTIVE` | Provider confirms the target is live | "confirmed live" |
| `UNAVAILABLE` | Provider confirms it is gone (state confirmed by the two-observation rule, or a definitive response) | "confirmed unavailable" |
| `UNKNOWN` | Last check inconclusive or failed (network, HTTP error, timeout) — **not** evidence of removal | "not confirmed at last check" |
| `PENDING` | No check has completed yet | "waiting for first check" |
| `UNSUPPORTED` | This source type cannot be auto-checked | "automatic checks not supported for this source" |

Schedule states (paused, paused-expired, removed) are shown separately from
the confirmed state. The home rollup buckets (`Live` / `Unknown` / `Down`)
are summaries only; the watch list and detail panel always show the exact
state. Errors during a check land in `UNKNOWN` with the reason in the latest
result — they are never displayed as removals.

## Telegram panels

- Home caption structure: title, notice (optional), then Account / Watchlist /
  System sections. Data is never invented: counts, quota, uptime, and latency
  come from the ledger and watch tables.
- Pinned formats (asserted by tests — change only with the tests):
  `Live: n · Unknown: n · Down: n`, `DATABASE CONNECTED`, `Watch #<id>`.
- Section rows are plain labeled lines; decorative emoji prefixes were
  removed. One functional status glyph set remains (see tokens). The home
  launcher grid keeps its single leading glyph per button in localized
  strings; hardcoded English content buttons are text-only.
- `deliver()` (`northstar_panels.py`) renders HTML when the body contains
  intended formatting tags (`<b>`, `<i>`, `<code>`, …) or a card/animation is
  attached; otherwise it sends plain text. Parse failures fall back to a
  tag-stripped plain send. User-derived values must be `escape()`d before
  interpolation into HTML bodies.
- Watch detail: bold `Watch #<id>` title, platform · type, `<code>` source,
  then `Status <STATE> — <gloss> · <schedule>` and labeled result/timing rows.
- Slow operations (check now, export, backup) show Telegram typing/progress
  feedback via `Interface.typing`. Callback queries are answered through the
  existing stamp/stale-button mechanism; keep `callback_data` short.
- Buttons: existing callback codes and gates (payment, simulator, owner-only)
  are behavior, not design — never restyle by renaming callbacks.
- Verbs are consistent: Add, Remove, Pause/Resume, Check now, Back, Home,
  Cancel, Confirm, Save. Confirmations name what happened and what to do next.

## Header cards (PIL)

- 900px wide; 516px with stats, 228px plain. Flat ink base, inset panel
  (`#11161C`, 22px radius, hairline outline), 4px brass tick before the
  `MySocialAgent / SECTION` kicker. No gradients or glows.
- Badge pill top-right carries role/access state in its accent color.
- Stats: hairline dividers, FIRST SEEN / ACCESS pair, four counters
  (WATCHING / LIVE / UNKNOWN / DOWN), and a segmented bar on a visible track.
- Fonts: Segoe/Consolas on Windows, DejaVu fallback elsewhere; Devanagari
  switches to Nirmala when present. Text is measured and ellipsized to fit.

## Portal

- Same tokens as CSS custom properties under `:root`. Serif `h1`/`h2`,
  mono kickers, flat hairline panels, flat brass primary buttons, ghost
  secondary buttons.
- Visible `:focus-visible` brass outlines; `color-scheme: dark`.
- Motion is restrained: hover/press transitions and one fade-up on the
  workspace. Everything collapses under `prefers-reduced-motion` (pinned by
  test — keep the media query, `#loading`, `aria-live="polite"`, `.spinner`).
- The inline script is payment logic: ids (`code`, `agree`, `plans`,
  `orders`, `status-text`, …), the `nonce="NONCE"` placeholder, the
  `POLICIES` placeholder, and the literal `ENVIRONMENT` word in the header
  kicker (replaced with the payment mode, e.g. `TEST`/`LIVE`) are contracts
  with `portal.py`. Restyle markup and CSS; do not restructure the script.
  Note `portal.py` uses plain `str.replace`, so these tokens must not appear
  anywhere else in the file. CSP (`default-src 'none'`, nonce scripts,
  Razorpay frame/connect allowances) is unchanged by design work.

## Preview (`ui/`)

- Every preview page carries a visible "Design preview — sample data only.
  Not connected to the live bot" banner (index via its header copy).
- Preview branding is MySocialAgent; sample accounts/metrics stay sample.
  Nothing in `ui/` may be treated as implemented behavior.

## Rules for new surfaces

1. Start from the token table; flat surfaces, hairlines over shadows.
2. Serif for display, mono for data/labels, sans for prose/buttons.
3. Status words use the glossary exactly; never merge unknown/waiting/error
   into "down" outside the home rollup.
4. No invented metrics, testimonials, or readiness claims anywhere.
5. Accessibility contracts: focus styles, aria-live status, reduced motion,
   tap-to-copy `<code>` for values users need (IDs, commands, codes).
6. Update this file when tokens, glossary, or pinned formats change, and
   keep tests green.
