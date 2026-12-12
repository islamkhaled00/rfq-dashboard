# Section 11 requirements — source status and compliance matrix

## 1. Source status (read this first)

The original **Section 11** design specification was supplied to the project as an external
brief. It is **not present in this repository**, not in any git tag, not in `docs/`, and not in
the release archives. Only two verbatim anchors survive in code comments written while reading
it:

| Anchor | Text as quoted in the code | Where |
|---|---|---|
| §11.3 | `--accent` = `#f2421b` | `src/styles/neumorphic.css` (token comment), `REMAINING_TASKS.md` §9 |
| §11.18 | “global primitive mapping” for every shadcn surface | `src/styles/neumorphic-primitives.css` header, `REMAINING_TASKS.md` §12 |

Everything else in the numbered section is unavailable. Per the beta.1.1 brief (§9), this
document **does not reconstruct it from memory** and does not substitute the later delivery
brief for it. The owner should supply the original text (or the file it came from); it can then
be committed here verbatim and this matrix completed against it.

## 2. What is traced today

The matrix below is explicitly labelled **brief-derived**, not “Section 11”. It maps the
requirements that *are* available — the beta.1.1 delivery brief §2–§12 plus the two anchors
above — to implementation files and evidence.

| Requirement (source) | Implementation | Evidence | Status |
|---|---|---|---|
| One accent, `#f2421b` (anchor §11.3) | `--nm-hot-solid` is `#e0301a` for AA (white text 4.56:1); `#f2421b` retained only as the documented reference value | `ACCESSIBILITY_REPORT.md` contrast table | **deviates deliberately** — documented AA deviation |
| Global primitive mapping, every shadcn surface (§11.18) | `src/styles/neumorphic-primitives.css` (cards, dialogs, menus, inputs, tables, tabs, switches, alerts, skeletons) | `tools/capture-auth-shell.mjs`, `tools/a11y-check.mjs` | done |
| Visual hierarchy / surface refinement (brief §2) | three neutral tiers (`--nm-bg`, `--nm-surface`, `--nm-bg-2`), shadow scale xs/sm/raise, table header hairline, field boundary | `DESIGN_SYSTEM.md` §1, `qa/beta1/beta11/*` | done |
| RFQ Desk branding, no template identity (brief §3) | `sidebar-data.ts`, `profile-dropdown.tsx`, `auth-layout.tsx`, `logo.tsx`; demo nav removed | grep for `Shadcn Admin`/`satnaing` in `src/` | done |
| Login refinement, no unconfigured social login (brief §4) | `neumorphic-login-form.{tsx,css}`, sign-in page | axe 0, keyboard flip, 448/326px measured | done |
| Dashboard without fabricated figures (brief §5) | `src/features/dashboard/index.tsx` reads local synthetic RFQ records | 4 real counts through `NeumorphicKpiCard` | done |
| Table refinement + honest email status (brief §6) | `RequestTable`, `request-row-actions.tsx` (contextual menu), `emailStates` from `/api/ai/emails` | `tools/check-table-controls.mjs`, `check-row-actions.mjs` | done |
| Seven admin screens refined (brief §7) | `src/features/rfq/admin/*`, `rfq.css` (critical-control emphasis, scope groups, scrollable tabs) | `tools/capture-admin-screens.mjs` | done |
| Mobile usability, not only 0-overflow (brief §8) | touch targets ≥40px, scrollable admin tabs, nav 44px, KPI/table reflow | 390×844 / 768×1024 captures + interactions | done |
| Arabic + English actually switch (brief §10) | `lang` persisted in `rfq-language`; admin screens re-rendered per language | English sweep: 0 Arabic strings on 7 admin screens | done |
| Visual acceptance with before/after (brief §11) | `tools/visual-matrix.mjs`, baseline `qa/baseline-beta1/` | 5 viewports × AR/EN × light/dark | done |
| Regression + accessibility (brief §12) | `tools/run-acceptance.sh`, `tools/a11y-check.mjs`, `tools/ax-tree-check.mjs` | 8/8, 0 axe violations | done |

## 3. Screenshot index

- Beta.1 baseline (previous release): `qa/baseline-beta1/*.png`
- Beta.1.1: `qa/beta1/beta11/*.png` (same viewports/configurations)
- Before/after pairs: `qa/beta1/before|after/` (auth/register/overview, 1440 + 390)
- Owner screens: `qa/beta1/beta11/admin-*`
- Visual evidence archive for delivery: built at release time.

## 4. Missing source, explicitly

If the owner supplies the original Section 11 text, this file must be replaced by (a) the
verbatim text in `docs/design/SECTION-11-ORIGINAL.md` and (b) a line-by-line matrix against it.
Until then, no claim of “full Section 11 compliance” is made anywhere in this repository.
