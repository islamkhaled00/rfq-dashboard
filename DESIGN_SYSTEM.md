# DESIGN SYSTEM — RFQ Desk v19.0.0-beta.1 (neumorphic)

Source of truth for the visual language: the Line Studio reference at
`E:/ux/ui/Neumorphism.html` (title: «Line — فن، أدوات، خطوط، وورش»). Values below were extracted
from its CSS, not invented. Login component reference (pending implementation): https://uiverse.io/AmIt-DasIT/stale-snail-53
(MIT; its attribution must be carried into the component file). The page currently answers with a
Cloudflare challenge, so its markup has **not** been copied — module 7 needs the owner to paste the
component source or to lift the challenge.

## 1. Surfaces

Neumorphism uses one neutral hue; depth comes from two opposing shadows, never from borders.
beta.1.1 added **three lightness tiers** on that hue (the owner review asked for hierarchy, not
one flat gray) and a shadow scale so not every card carries the same depth.

| Token | Light | Dark | Use |
|---|---|---|---|
| `--nm-bg` | `#d7d7d7` | `#23282a` | page |
| `--nm-surface` | `#e4e4e4` | `#2f3533` | raised cards, panels, header |
| `--nm-bg-2` | `#cfcfcf` | `#1b201f` | wells, table header, hover band |
| `--nm-bg-3` | `#c4c4c4` | `#171b1a` | pressed / deepest inset |
| `--nm-ink` | `#141414` | `#f4f5f5` | body text |
| `--nm-muted` | `#555555` (5.86:1 on a card) | `#a6afaa` (5.56:1) | secondary text |
| `--nm-field-line` | `#808080` (3.4:1) | `rgba(255,255,255,.34)` | form boundary |
| `--nm-line` (hairline) | `#b6b6b6` | `#454c49` | decorative rules |
| `--nm-hi` (light edge) | `rgba(255,255,255,.76)` | `rgba(185,232,204,.06)` | shadow edge |
| `--nm-lo` (dark edge) | `rgba(158,158,158,.44)` | `rgba(0,0,0,.4)` | shadow edge |

Shadow scale: `--nm-raise-xs` (grouped/secondary blocks), `--nm-raise-sm` (standard cards, the
default), `--nm-raise` (hero surfaces only: KPI cards, sidebar pillar, dialogs), `--nm-flat`
(header bar, chips), `--nm-inset-sm` / `--nm-inset` (fields, wells, pressed states).

Shadow recipes (verbatim shape from the reference):

```css
/* light */ --nm-raise: 1px 1px 2px lo1, 5px 5px 10px lo2, 13px 13px 28px lo3, -1px -1px 1px hi, -8px -8px 18px hi;
/* dark  */ --nm-raise: 9px 9px 20px lo, -9px -9px 20px hi;
/* light */ --nm-inset: inset 2px 2px 3px lo2, inset 6px 6px 14px lo3, inset -6px -6px 14px hi;
/* dark  */ --nm-inset: inset 6px 6px 12px lo, inset -6px -6px 12px hi;
```

Rule: a component is **either** raised (cards, panels, primary buttons at rest) **or** recessed
(inputs, search, table wells, pressed state). Nothing is both, and no component uses a 1px border
as its only boundary.

## 2. Radii and type

| Token | Value | Use |
|---|---|---|
| `--nm-r-xl` | 46px | hero / feature blocks |
| `--nm-r-lg` | 30px | cards, panels, modals |
| `--nm-r-md` | 20px | inputs, buttons, chips (this is also `--radius`) |
| `--nm-r-sm` | 12px | focus ring, small tags |

- Body: `--nm-font` = **IBM Plex Sans Arabic** (300/400/500/700), fallback `system-ui`.
- Display: `--nm-wide` = **Krona One** for section titles and large numerals only.
- Arabic and Latin share the same stack so mixed AR/EN records do not shift baseline.
- Measure: body 15–16px, secondary 13px, labels 11px uppercase with `.nm-label`, tracking .14em.

## 3. Accent

Exactly one hot accent, `--nm-hot: linear-gradient(135deg,#ff6a3d,#e0301a)`; solid fallback
`--nm-hot-solid: #e0301a` for text and borders. Everything else is neutral. Charts
(`--chart-1..5`) re-derive from the accent plus four muted companions so tables and graphs stay
in one family.

**Brand decision required:** the existing RFQ feature CSS (`rfq.css`, `central-shell.css`) hardcodes
the current navy/teal brand (`#102b4e`, `#52796b`, …). Mapping navy → hot orange changes brand
identity, which is the owner's call — see §5.

## 4. Accessibility adjustments (deliberate deviations from the reference)

The reference palette fails WCAG AA for muted text and for form boundaries, so three values differ.
Measured with the WCAG relative-luminance formula:

| Pair | Reference | Adopted | Ratio | Requirement |
|---|---|---|---|---|
| light muted text on surface | `#8b8b8b` | `#5f5f5f` | **4.88:1** | 4.5:1 (AA) |
| dark muted text on surface | `#8e9490` | `#9aa39e` | **5.05:1** | 4.5:1 |
| light form boundary | shadow only | `#7d7d7d` | **3.15:1** | 3:1 (1.4.11) |
| dark form boundary | alpha .16 | alpha .40 | **3.45:1** | 3:1 |
| light body text | `#141414` | unchanged | 14.09:1 | 4.5:1 |
| dark body text | `#f4f5f5` | unchanged | 11.97:1 | 4.5:1 |
| accent button label | `#fff` on `#e0301a` | unchanged | 4.56:1 | 4.5:1 |

Other rules kept from the reference: `:focus-visible` ring 2px offset 4px (the reference's
`outline:none` variant is **not** adopted), and `prefers-reduced-motion` removes the
press/raise transitions.

## 5. What is implemented today (beta.1)

| Layer | State |
|---|---|
| `src/styles/neumorphic.css` — tokens, light + dark, mapped onto the shadcn names | **done**; solid action `#e0301a` (white 4.56:1), accent text `--nm-hot-ink`, dark ink `--nm-on-hot` |
| `src/styles/neumorphic-primitives.css` — global shadcn mapping + Module A shell layer | **done**; sidebar pillar (30px radius, raise, 10px gap), 20px header bar with `width: calc(100% - 16px)`, active nav inset, `text-primary` → ink |
| `src/components/neumorphic/kpi-card.{tsx,css}` — the single KPI card | **done**; used by the RFQ overview with real counts, empty + loading states |
| RFQ register table — sorting, column menu, pagination, data columns | **done**; `tools/check-table-controls.mjs` 8/8 |
| `src/components/neumorphic/neumorphic-login-form.*` (Uiverse, MIT) | **done**; 384px card, keyboard flip, reduced motion |
| `tools/embed-neumorphic.css` — editor + preview skin (zip-built module) | **done**; linked last by `tools/build-embedded-editor.py`, axe 0/4 |
| Seven owner screens | **done**; `tools/capture-admin-screens.mjs` 88/88 |
| Export centre + reports (`export-center.css`, `reports-neumorphic.css`) | **done**; all four real exports intact |
| Visual matrix (5 viewports × light/dark × real languages) | **done**; 170 captures, 0 findings in `tools/visual-matrix.mjs` |
| Manual screen-reader pass | **open** — automated AX-tree check 15/15, no NVDA/JAWS/VoiceOver session |
| beta.1.1 surface tiers, shadow scale, branding, login, dashboard, table menu, mobile | **done** | see `UI_UX_IMPLEMENTATION_REPORT.md` §7 |

### Known seams

- The shadcn template dashboard (`/`) still shows its four sample KPI cards. They are
  template demo content, not RFQ statistics; unifying them would either invent numbers or
  wire an owner-only endpoint into a session-less page. Flagged, not disguised.
- The shadcn template screens are English-only; their tables scroll inside their card at
  390px instead of clipping.
- The RFQ table's email column has a real prop (`emailStates`) but no data source on this
  screen, so it stays hidden rather than showing a fabricated status.

## 6. Gates used for this phase

1. `tools/a11y-check.mjs` — axe WCAG 2.1 A/AA (0 violations on 13 pages + 4 embed configs).
2. `tools/ax-tree-check.mjs` — landmarks, headings, names, table headers (15/15).
3. `tools/check-table-controls.mjs` — sorting/columns/pagination (8/8).
4. `tools/capture-admin-screens.mjs` — seven owner screens, 1440/390, light/dark (88/88).
5. `tools/visual-matrix.mjs` — 5 viewports × light/dark × real languages (170 captures, 0 findings).
6. `tools/run-acceptance.sh` — backend, vitest, tsc, build, engineer package, connector
   contract, workerd + D1, admin browser suite (8/8 steps).
