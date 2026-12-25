# MySocialAgent design system

One identity across three surfaces: the PIL header cards (`northstar_cards.py`),
the Telegram panels (`northstar_panels.py`, `member_panels.py`, `telegram_evidence.py`),
and the web portal (`portal.html`, served by `portal.py`). The HTML in `ui/` is a
static mock for exploration only — the Python panels, `portal.html`, routing, i18n,
and provider logic are the source of truth. Do not copy behavior from the mock.

## Identity: an evidence ledger

Ink-dark surfaces, hairline rules, mono kickers, and a single brass accent.
Calm and card-like, like a stamped ledger entry — not a neon dashboard.

| Token | Value | Used for |
|---|---|---|
| Background ink | `#0A0D11` | portal page, card base |
| Panel | `#11161C` | portal cards, PIL card panel |
| Raised panel | `#161E27` | portal card tops, login panel |
| Hairline | `#26313C` | borders, dividers |
| Hairline strong | `#32414F` | input borders |
| Text | `#EDF1F4` | primary copy |
| Muted | `#A7B4BF` | secondary copy, labels |
| Faint | `#7C8B98` | tertiary copy |
| Brass | `#C9A35C` | accent, primary actions, ticks/rules |
| Brass bright | `#DCB877` | hover/gradient top, summary links |
| Live | `#3FB96F` | OK / live states |
| Unknown | `#E8A33D` | warning / unknown states |
| Down | `#E5534B` | unavailable / error states |

Status dots 🟢 🟡 🔴 are the one place emoji carry meaning in Telegram copy;
they map to Live / Unknown / Down above.

## Typography

- **Display/serif** (portal headings, Georgia stack): plan names, page titles.
  Editorial, trustworthy, print-like.
- **Sans** (system stack): body copy, buttons.
- **Mono** (ui-monospace stack): kickers, section labels, prices, counts,
  masked IDs, commands footer. Uppercase kickers with wide letter-spacing.
- Telegram has no custom fonts: hierarchy comes from `<b>` section headings
  (`─── SECTION ───` in i18n), `<code>` for copyable values, and line grouping.

## Telegram panels

- Home caption structure: title, notice (optional), then Account / Watchlist /
  System sections. Data is never invented: counts, quota, uptime, and latency
  come from the ledger and watch tables.
- Pinned formats (asserted by tests — change only with the tests):
  `Live: n · Unknown: n · Down: n`, `DATABASE CONNECTED`, `Watch #<id>`.
- Section rows are plain labeled lines; decorative emoji prefixes were removed.
  One functional status glyph set remains (see tokens).
- `deliver()` (`northstar_panels.py`) renders HTML when the body contains
  intended formatting tags (`<b>`, `<i>`, `<code>`, …) or a card/animation is
  attached; otherwise it sends plain text. Parse failures fall back to a
  tag-stripped plain send. User-derived values must be `escape()`d before
  interpolation into HTML bodies.
- Watch detail: bold `Watch #<id>` title, platform · type, `<code>` source,
  then labeled status/result/timing rows and recent transitions.
- Buttons: existing callback codes and gates (payment, simulator, owner-only)
  are behavior, not design — never restyle by renaming callbacks.

## Header cards (PIL)

- 900px wide; 516px with stats, 228px plain. Ink gradient base, inset panel
  (`#11161C`, 22px radius, hairline outline), faint brass glow top-right,
  4px brass tick before the `MySocialAgent / SECTION` kicker.
- Badge pill top-right carries role/access state in its accent color.
- Stats: hairline dividers, FIRST SEEN / ACCESS pair, four counters
  (WATCHING / LIVE / UNKNOWN / DOWN), and a segmented bar on a visible track.
- Fonts: Segoe/Consolas on Windows, DejaVu fallback elsewhere; Devanagari
  switches to Nirmala when present. Text is measured and ellipsized to fit.

## Portal

- Same tokens as CSS custom properties under `:root`. Serif `h1`/`h2`,
  mono kickers, hairline-bordered panels with a subtle top highlight,
  brass gradient primary buttons, ghost secondary buttons.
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
  anywhere else in the file.

## Rules for new surfaces

1. Start from the token table; do not introduce new hues without a status meaning.
2. Serif for display, mono for data/labels, sans for prose/buttons.
3. Hairlines over shadows; glow allowed only as the faint brass wash.
4. No invented metrics, testimonials, or readiness claims anywhere.
5. Keep accessibility contracts: focus styles, aria-live status, reduced motion,
   tap-to-copy `<code>` for values users need (IDs, commands, codes).
6. Update this file when tokens or pinned formats change, and keep tests green.
