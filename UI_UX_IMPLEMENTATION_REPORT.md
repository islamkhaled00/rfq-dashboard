# UI/UX IMPLEMENTATION REPORT — v19.0.0-beta.1 (neumorphic redesign)

Branch `v19`. This report describes what was built, how it was measured, and what is still
open. Every number below comes from a command run in this repository against either the Vite
dev server (8788) or the **production bundle** (`vite build` + `vite preview` on 8789); no
number is copied from an earlier phase.

## 1. Method

- Browser: Playwright 1.65 with the Playwright-managed Chromium, real `page.goto`, real
  clicks and real typing. Protected routes are reached by signing in through the rendered
  `/sign-in` form with a synthetic local QA identity (`qa.supervisor@example.invalid`,
  password generated at run time and never committed). No route guard was disabled, no
  cookie was forged and no credential of the owner was requested.
- Owner surfaces: the same browser opens the single-use `owner-access.html` link the local
  bridge writes, which issues the real `rfq_owner` cookie. The bridge therefore has to be
  restarted before each owner-session run (the code is single-use by design).
- Measurements: `getComputedStyle` for shadow/radius/colour/font, `scrollWidth` versus
  `clientWidth` for overflow, and axe-core 4.10.2 (WCAG 2.1 A/AA) for accessibility.
- Screenshots: `qa/beta1/` and `qa/beta1/matrix/` (gitignored). Before/after baselines are
  the alpha.3 captures already in `qa/redesign/` and the pre-redesign full-review captures.

## 2. Modules

### A — Floating shell (verified, not just described)

`tools/capture-auth-shell.mjs` → **72/72 checks**: sign-in issues the session cookie, then
each of `/`, `/users`, `/tasks`, `/chats`, `/apps`, `/settings`, `/settings/account`,
`/settings/appearance` in light and dark plus the seven owner screens.

Measured on every route: 0px horizontal overflow; sidebar inner panel radius **30px** with
the `--nm-raise` shadow and a 10px gap; the active nav item is recessed (`inset`); the header
is a 20px-radius raised bar. A real defect was found and fixed on the way: `AuthLayout`'s
centred grid item shrank to min-content, so the login card rendered **163px** wide instead of
384px, and the sticky header at 390px sat 8px past the viewport (`w-[inherit]` plus 8px
margins) — now `width: calc(100% - 16px)`.

### B — Unified KPI card

`src/components/neumorphic/kpi-card.{tsx,css}` is the single KPI implementation: fixed
surface, 30px radius, `--nm-raise`, 20/22px padding, a 38px recessed icon well, one type
scale (clamp 26–34px, Krona One, tabular numerals), AR-EG/en-US number formatting, an
explicit empty state (`—`, never a fabricated zero) and a loading skeleton with `aria-busy`.
A card with `onClick` is a real `<button>` with an accessible name.

The RFQ overview renders its four real counts through it; the old per-screen `.rfq-stat`
rules and the responsive overrides that fought them were deleted. Measured: 1440x900 →
4 × 263×150 with equal height; 390x844 → 1 × 362×149 per row, 0px overflow.
Component tests: 5/5 (`src/components/neumorphic/kpi-card.test.tsx`).

Not unified: the shadcn template dashboard (`/`) still shows its four sample cards with
demo figures. Converting them would mean either inventing statistics or wiring the owner-only
`/api/ai/counts` into a page that has no session — so they are left as template demo content
and flagged in `REMAINING_TASKS.md`, not silently restyled to look real.

### C — RFQ table

`RequestTable` now sorts every visible column (title, platform, status, deadline, sector,
suppliers, quotations) with `aria-sort` and a three-state cycle, hides/shows the eight data
columns from a Radix checkbox menu, and pages the real filtered set (10/25/50, range text,
Previous/Next with disabled edges, page reset on filter or size change). New columns carry
stored values only: suppliers = distinct active-offer companies, quotations = active offers,
attachments = manifest length, published link = the delivery URL the owner service returned
(an em dash otherwise); an email column is supported through a prop but stays off until a
real source exists.

Sector and deadline start hidden because both already appear inside the request/status cells;
with that default the nine columns measure **1116px inside the 1116px card** at 1440, so the
desktop register no longer scrolls sideways. 1280/768 scroll inside the card only; document
overflow is 0 at every width. `tools/check-table-controls.mjs` → **8/8**, including a
15-record clone set proving `1–10 / 15 → 11–15 / 15` and page-size changes.

### D — Rich-text editor and preview

The editor is the zip-built static module under `public/rfq-module`; it is now skinned by a
dedicated last stylesheet (`tools/embed-neumorphic.css` → `assets/neumorphic.css`, linked by
`tools/build-embedded-editor.py`). Markup, class names and behaviour are untouched.

Measured on the production bundle, editor and preview, 1440x900 and 390x844, light and dark:
body `#e1e1e1` / `#2c3230`, IBM Plex Sans Arabic everywhere, toolbar and its buttons raised
(5px/3px opposing shadows), inputs and selects recessed, **0px** overflow in all eight
configurations, and the `/rfq` workspace iframe loads `editor.html?record=…&lang=ar` with the
new surface and no page errors. axe-core: **0 violations** on both pages in both themes.

### E — Seven administrative screens

`tools/capture-admin-screens.mjs` (production bundle, real owner session) → **88/88**: for
control centre, API keys, integrations, platforms, emails, suppliers and quotations at
1440x900 and 390x844, light and dark — no gate, 0px horizontal overflow, every card raised
(shadow + radius ≥ 12, zero bordered-only cards), and a control switch toggled
`unchecked → checked` **against the server**.

Two responsive defects were found and fixed: the admin tab row kept its intrinsic width and
would not wrap at 390 (min-width:0 on the console and its flex/grid children), and nowrap
table cells holding long Arabic sentences expanded the grid by up to 165px (cells may wrap).

### F — Reports and export centre

The export centre and the reports surface moved onto the design tokens with scoped CSS
(`export-center.css`, `reports-neumorphic.css` replacing the flat `reports.css`); presentation
only, class names and `data-testid`s unchanged. Measured on the production bundle: panel
radius 30 with `--nm-raise`, three filters recessed, the master Excel CTA on the solid accent
(white 4.56:1), 0px overflow at 1440 and 390 in both themes, and all four real export
buttons (`export-xlsx`, `export-csv`, `export-json`, `export-zip`) still present. The four
downloads were also exercised end to end in the browser and produced real files:
`RFQ_Master_Report.csv` 3,971 B, `RFQ_Backup.json` 3,325 B, `RFQ_Backup.zip` 971 B,
`RFQ_Master_Report.xlsx` 7,819 B, and the reports workbook (10,657 B) — same counts
(`8 طلبًا`) before and after a filter change, no new console errors.

## 3. Tokens changed for accessibility

The reference accent `#f2421b` gives white text 3.77:1. The solid action colour is now
`#e0301a` (4.56:1), accent *text* uses `--nm-hot-ink` (#a8281a light / #ffab97 dark), and
dark-mode hot surfaces use dark ink (`--nm-on-hot: #1a1210` → 6.49:1 on `#ff6a3d`). The
destructive token moved #b3261e → #9a1f18 (4.28 → 5.30:1 on its tint) and the RFQ draft chip
#65758b → #55657a (4.18 → 5.29:1). Details and every measured pair: `ACCESSIBILITY_REPORT.md`.

## 4. Screenshot coverage

`tools/visual-matrix.mjs` captures five viewports (1920×1080, 1440×900, 1280×800, 768×1024,
390×844) × light/dark × the languages each surface really supports: six shell screens in
English (the template has no Arabic strings), the RFQ register and overview in Arabic and
English, and the seven owner screens in Arabic. Output: `qa/beta1/matrix/` plus a JSON of
every overflow/clipping finding.

## 5. Honest limits of this report

- Automated checks (axe, computed styles, overflow) are strong evidence but are **not** a
  manual screen-reader pass; none is claimed.
- Visual inspection of screenshots was performed where the image tool responded; the tool
  timed out repeatedly in this environment, so the report leans on measured geometry and
  the checks above. Any claim that "every screenshot was eyeballed" would be false.
- The shadcn template screens (`/users`, `/tasks`, `/chats`, `/apps`, `/settings`) are
  English-only demo surfaces inherited from the template; their tables now scroll inside
  their card at 390px instead of clipping.
- Publication, email sending and platform sync remain deliberately unavailable (503 /
  owner-gated); nothing in this redesign pretends otherwise.

## 6. Requirement coverage matrix (brief §3–§10)

| Brief item | Status | Evidence |
|---|---|---|
| §3 Module A visual acceptance on authenticated routes | **done** | `capture-auth-shell.mjs` 72/72; 8 routes × light/dark + 7 owner screens |
| §4 Module B unified KPI cards | **done** (RFQ overview) | component + 5/5 tests, measured 4×263×150 / 1×362×149 |
| §5 Module C RFQ table | **done** | sorting, column visibility, pagination, suppliers/quotations/attachments/published link; 8/8 checks |
| §6 Module D editor | **done** | embed skin, 8 config measurements, axe 0/4, iframe verified |
| §7 Module E seven admin screens | **done** (automated + geometry) | 88/88 checks incl. server-backed switch toggle |
| §8 Module F reports/export | **done** | panel/inputs/CTA measured, 4 real exports intact |
| §9 20-configuration visual matrix | **done as specified per surface** | 170 captures: 5 viewports × light/dark; AR/EN where the surface has both, English for template screens, Arabic for owner screens — 0 findings |
| §10 automated a11y + contrast + keyboard + reduced motion + semantics | **done** | axe 0/13 pages, 13/13 focus rings, reduced motion, AX tree 15/15 |
| §10 manual screen-reader session | **open** | not performed; documented in ACCESSIBILITY_REPORT §5 |
| §10 backend/vitest/tsc/build/Playwright/connector/workerd gate | **done** | `run-acceptance.sh` 8/8 |
| §11 documentation set | **done** | this report, ACCESSIBILITY_REPORT, DESIGN_SYSTEM, IMPLEMENTATION_STATUS, REMAINING_TASKS, FUNCTIONAL_ACCEPTANCE_REPORT |
| §11 visual regression baselines | **partial** | 170 beta.1 captures + alpha.3 `qa/redesign/`; measurements and clipping checks in `VISUAL_REGRESSION_REPORT.md`, no pixel diff |

## 7. beta.1.1 — premium refinement (owner review of the beta.1 evidence)

Beta.1.1 refines the existing system; it does not rebuild it. Branch `v19`, release commit is
recorded on the tag `v19.0.0-beta.1.1`.

### 7.1 Surface hierarchy and shadows (brief §2)

| Tier | Light | Dark | Use |
|---|---|---|---|
| page | `#d7d7d7` | `#23282a` | body |
| raised card | `#e4e4e4` | `#2f3533` | cards, panels, header |
| well | `#cfcfcf` | `#1b201f` | table headers, hover bands, recessed blocks |

Muted text moved to `#555555` (5.86:1 on a card) / `#a6afaa` (5.56:1), so the hierarchy does not
cost readability. A shadow scale replaced one depth for everything: `--nm-raise-xs` for grouped
blocks, `--nm-raise-sm` for standard cards, `--nm-raise` reserved for KPI cards, the sidebar
pillar and dialogs. Table headers get an inset hairline and stronger label weight; form fields
now carry a visible boundary (`--nm-field-line`, 3.4:1) in addition to the inset.

### 7.2 Branding (brief §3)

Removed the template identity from the product shell: “Shadcn Admin / Vite + ShadcnUI /
satnaing / Acme” and the demo navigation (Tasks, Apps, Chats, Users, Auth and Errors galleries,
Help Center, billing, team switching). The sidebar is now RFQ Desk → Overview + RFQ requests +
Settings. Profile shows the signed-in email (or “جلسة محلية”). Document title/description and
`package.json` version are RFQ Desk. The MIT attribution to shadcn-admin remains in NOTICE and
the licence copy, as required.

### 7.3 Login (brief §4)

Card 448px desktop / 326px mobile; the Uiverse input recipe now actually reaches the shadcn
inputs (`data-slot` is `form-control`, so the old `.nm-input` rules matched nothing): 45px tall,
dark inset, 280px, visible keyboard ring (`#ffb4a8`, 2px/3px). Submit is full width, 44px. The
GitHub/Facebook buttons were removed — they were never configured. The recovery face states
that activation is owner-issued and no longer links to public registration. Validation text has
a readable colour on the dark panel. Flip, `inert` hidden face, reduced motion and MIT credit
are unchanged.

### 7.4 Dashboard (brief §5)

The template's fabricated revenue/subscription cards, tabs and demo charts are gone. The landing
reads the same synthetic local RFQ records as the workspace, labels them as synthetic, shows
four real counts through `NeumorphicKpiCard`, lists the five latest requests with real statuses
and links into `/rfq`. No owner-only telemetry is fetched or shown.

### 7.5 Table (brief §6)

- Secondary row actions moved into one accessible menu (preview stays visible): fewer
  competing buttons per row, same test ids on the menu items, same authorized calls.
- Email column is always present: populated from `/api/ai/emails` when an owner session exists,
  otherwise it says “غير متاح / Unavailable” with an explanation — never a fabricated status.
- Archive view restored to navigation (it had become unreachable).
- Cell padding tightened; ten columns still fit 1116/1116 at 1440, 0 overflow at 390.
- Sorting, filters, column visibility, pagination, bulk selection and counts are unchanged.

### 7.6 Owner screens and mobile (brief §7–§8)

- Control centre: `kill_switch` and gateway rows are marked as critical (destructive inset
  outline, bold label); on/off states are colour-coded text, not just a switch.
- API keys: scopes grouped by prefix with a heading per group.
- Admin tab bar becomes a horizontal scroller at ≤640 (height 46px instead of four stacked
  lines); row actions and nav items meet 40px/44px touch targets.
- “More filters” is a real `<details>` that now opens by default and can be collapsed, so the
  status/platform filters are never hidden without a control.
- Language choice persists in `rfq-language`; the English sweep found **0 Arabic strings** on
  all seven admin screens at 1440.

### 7.7 Evidence (beta.1.1)

| Check | Result |
|---|---|
| `tools/capture-beta11.mjs` (5 viewports × light/dark × AR/EN, RFQ + 7 admin + dashboard) | **185 captures, 0 findings, 0 page errors** |
| `tools/check-mobile-beta11.mjs` | **5/5** (drawer 10 links ≥44px, filters 8→2 rows, row menu 40×40, admin tabs 360px scroller, 768 no overflow) |
| `tools/a11y-check.mjs` | **0 axe violations on 13 pages**; 12/13 focus stops with a ≥2px ring (the last is the dev-only devtools launcher) |
| `tools/a11y-beta11.mjs` | **0 violations on 12 mobile/dark surfaces** |
| `tools/check-table-controls.mjs` | 8/8 |
| `tools/check-row-actions.mjs` | 11/11 |
| `tools/check-register-filters.mjs` / `check-register-collections.mjs` | 72/72 · 12/12 |
| `tools/run-acceptance.sh` | **8/8 steps** |

### 7.8 Honest limits

- Screenshots were not all inspected by eye: the image-analysis tool timed out repeatedly in
  this environment. Geometry, axe and interaction checks are real; a human pass over the
  `qa/beta1/beta11/` set remains worthwhile.
- The original Section 11 text is not in the repository; see `SECTION11_COMPLIANCE_MATRIX.md`.
  Nothing is reconstructed from memory.
- The reports `.rp-delivery` block never renders with this dataset, so its styles are verified as
  loaded rules only.
- No manual screen-reader session.
