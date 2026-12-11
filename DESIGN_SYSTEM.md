# DESIGN SYSTEM — RFQ Desk v19.0.0-beta.1 (neumorphic)

Source of truth for the visual language: the Line Studio reference at
`E:/ux/ui/Neumorphism.html` (title: «Line — فن، أدوات، خطوط، وورش»). Values below were extracted
from its CSS, not invented. Login component reference (pending implementation): https://uiverse.io/AmIt-DasIT/stale-snail-53
(MIT; its attribution must be carried into the component file). The page currently answers with a
Cloudflare challenge, so its markup has **not** been copied — module 7 needs the owner to paste the
component source or to lift the challenge.

## 1. Surfaces

Neumorphism has **one** surface colour; depth comes from two opposing shadows, never from borders.

| Token | Light | Dark |
|---|---|---|
| `--nm-bg` / `--nm-surface` | `#e1e1e1` | `#2c3230` |
| page behind the shell | same as surface | `#3a403e` |
| `--nm-hi` (light edge) | `rgba(255,255,255,.76)` | `rgba(185,232,204,.06)` |
| `--nm-lo` (dark edge) | `rgba(158,158,158,.44)` | `rgba(0,0,0,.4)` |
| `--nm-line` (hairline, decorative) | `#bdbdbd` | `#4a504d` |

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

## 5. What is implemented today

| Layer | State |
|---|---|
| `src/styles/neumorphic.css` — token layer, light + dark, mapped onto the existing shadcn variable names so no component changes | **done**, imported after `theme.css` |
| Global shell surface: body background `rgb(225,225,225)`, ink `rgb(20,20,20)`, IBM Plex Sans Arabic active | **verified** in a live browser (`tools/audit-skin.sh`) |
| `.nm-raised` / `.nm-inset` / `.nm-btn` / `.nm-hot` / `.nm-display` / `.nm-label` primitives | **done**, available to components |
| Screenshot harness for the five reference viewports, light + dark, dashboard + control centre (`tools/shot-redesign.sh` → `qa/redesign/`) | **done**, 12 captures produced |
| RFQ feature surfaces (`rfq.css`, `central-shell.css`, admin screens, tables, editor) | **not yet** — these still paint their own hardcoded palette (`#102b4e`, `#52796b`, `rgb(244,247,250)` cards). The audit shows a white card and a navy accent button on the neumorphic body, which is the exact seam this redesign has to close. |
| Uiverse animated login (module 7) | **not started** — reference page is behind a Cloudflare challenge |
| Visual regression baselines per breakpoint | harness exists; baselines to be captured once the feature surfaces are reskinned |

## 6. Next modules (in order, each with a gate)

1. Re-skin the RFQ feature palette by *renaming* its hardcoded colours into the neumorphic tokens
   (no layout change) — this is where brand identity must be decided.
2. Application shell + navigation (rail, top bar, breadcrumb) on `.nm-raised`.
3. Unified KPI cards; table wells on `.nm-inset`; row hover/pressed states.
4. Editor + forms on recessed surfaces, keeping the rich-text behaviour untouched.
5. Admin screens (seven) — token swap plus raised/inert panels, keeping every `data-testid` intact
   so the 60 Playwright assertions keep passing.
6. Login page from the Uiverse reference (requires fetching it or the owner pasting its markup).
7. Reports/export centre, responsive pass at the five viewports, then the a11y re-measure.
