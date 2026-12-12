# ACCESSIBILITY REPORT — v19.0.0-beta.1

Scope: the beta.1 neumorphic surfaces (public pages, the shadcn shell, the RFQ app, the seven
owner screens, the embedded editor and preview). Every result below was produced in this run;
the commands are in `tools/`. This is **not** a formal WCAG audit and no third-party
certification is claimed.

## 1. Automated checks — axe-core 4.10.2 (WCAG 2.1 A/AA)

`tools/a11y-check.mjs` injects the vendored axe build into a real Playwright session, on the
production bundle (`vite build` + `vite preview`, origin 8789), with a signed-in session and a
real owner bootstrap cookie for the admin screens.

| Surface | Configurations | Violation types |
|---|---|---|
| `/sign-in` (flip card, both faces) | light | 0 |
| `/` dashboard | light | 0 |
| `/users` | light | 0 |
| `/settings` | light | 0 |
| `/rfq` register | light | 0 |
| `/rfq` overview | light | 0 |
| owner: control centre, API keys, integrations, platforms, emails, suppliers, quotations | light, owner session | 0 each |
| `rfq-module/editor.html`, `rfq-module/preview.html` | light + dark | 0 each |

**13 application pages + 4 embedded configurations: 0 axe violations.**

Findings that this pass produced and that were fixed (all re-measured):

| Finding | Before | After |
|---|---|---|
| primary button label on the accent | 3.77:1 (white on `#f2421b`) | 4.56:1 (`#e0301a`) |
| dark-mode primary label on `#ff6a3d` | 2.85:1 | 6.49:1 (dark ink, `--nm-on-hot`) |
| destructive badge on its 10% tint | 4.28:1 (`#b3261e`) | 5.30:1 (`#9a1f18`) |
| RFQ draft/closed chip | 4.18:1 (`#65758b`) | 5.29:1 (`#55657a`) |
| emerald brand mark | 4.41:1 (`#1f7355`) | 5.49:1 (`#1a6349`) |
| accent links (`text-primary`) | 3.48:1 (`#e0301a` as text) | 5.38:1 (`--nm-hot-ink`) |
| "rows per page" select | no accessible name | `aria-label` |
| login page landmark | no `main` | `<main>` |
| mobile footer text | 9px at 390 | 10px |

Core pairs on the neumorphic surface (`#e1e1e1` light / `#2c3230` dark), measured with the
WCAG relative-luminance formula: body ink 14.09:1 / 11.97:1, muted text 4.88:1 / 5.05:1,
active nav label 14.09:1, KPI value 14.09:1, KPI label 4.88:1.

## 2. Keyboard

`tools/a11y-check.mjs` tabs through the sign-in card: **13 focusable stops, all 13 with a
≥2px `:focus-visible` outline at a 4px offset** (the reference's `outline:none` is not
adopted). The flip control is a real `<button>` and responds to `Enter`; focus returns to
"Back to sign in" on the back face. The RFQ register is fully keyboard operable: sortable
headers are buttons with `aria-sort`, the column menu is a Radix menu with checkbox items,
pagination exposes Previous/Next with disabled edges, and the skip link ("تجاوز إلى المحتوى")
is the first stop.

## 3. Reduced motion

With `prefers-reduced-motion: reduce` emulated: the login card transition computes to
`none`, the submit transition duration to `0s`, and the press/raise transitions on cards and
buttons are removed. The flip still changes state (without animation), so the recovery face
stays reachable.

## 4. Semantics (Chromium accessibility tree)

`tools/ax-tree-check.mjs` reads the live AX tree (not a screen-reader session):
**15/15** — every audited surface has a `main` landmark, the app surfaces have `navigation`,
each has exactly one level-1 heading, every button and every textbox/combobox/checkbox has an
accessible name, and the RFQ table exposes **9 column headers**.

## 5. Honest limits

- No manual screen-reader session (NVDA/JAWS/VoiceOver) was run; the AX-tree check verifies
  semantics, not the spoken experience. A screen-reader pass remains a manual-review item.
- Automated contrast checks cover rendered text, not charts or non-text contrast beyond the
  form-boundary ratios documented in `DESIGN_SYSTEM.md` §4.
- The seven admin screens were audited at 1440×900 only; their 390px behaviour is covered by
  geometry checks in `tools/capture-admin-screens.mjs` (0px overflow) but not by axe.

## 6. beta.1.1 extension — mobile and dark owner screens

`tools/a11y-beta11.mjs` runs the same axe build at 390×844 (the beta.1 pass was desktop-light
only) and on the seven owner screens in **dark** mode:

| Surface | Configuration | Violations |
|---|---|---|
| `/sign-in` | 390 light, 390 dark | 0 |
| `/` dashboard (new RFQ landing) | 390 light | 0 |
| `/rfq` register | 390 Arabic light, 390 English dark | 0 |
| seven owner screens | 390 dark each | 0 |

**12 surfaces, 0 axe violations.** The surface tiers introduced in beta.1.1 were chosen against
measured ratios: muted `#555555` on a card is 5.86:1 and on a well 4.79:1 (dark `#a6afaa` is
5.56:1 / 6.37:1), so the new page/card/well hierarchy does not trade readability for depth.

Keyboard and reduced-motion behaviour were re-checked in the beta.1.1 browser pass (13 focus
stops with ≥2px rings on the login card, Enter flips the card, transitions removed under
`prefers-reduced-motion`); the manual screen-reader limitation from §5 still applies.
