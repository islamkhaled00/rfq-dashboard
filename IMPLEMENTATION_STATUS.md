# IMPLEMENTATION_STATUS — RFQ Desk v19 (alpha.3 dev)

Status categories: **IT** implemented+tested · **INT** implemented, not fully tested ·
**PI** partial · **ECB** external connection blocked · **NI** not implemented.

Acceptance evidence: `FUNCTIONAL_ACCEPTANCE_REPORT.md` (functional release commit `071327c`).
Security posture and gaps: `SECURITY_REPORT.md` (same commit; not an independent audit).

Source of truth for this table is this repository only:
`E:\dvp made in egypt\rfq-dashboard-repo`, branch `v19`. An earlier revision of this file
claimed the source lived in `versions/v19-production` (no such directory exists) and still
listed the seven admin screens, the Worker and the MCP expansion as NI after they had
shipped. Both are corrected here.

| Requirement | Status | Files | Tests |
|---|---|---|---|
| OAuth 2.1 + PKCE + discovery + rotation/revocation | IT | `ai_bridge/oauth.py`, `server.py` | `test_oauth.py` (code flow, PKCE fail, reuse, owner consent) |
| Scoped client credentials, kinds, enable/disable, rate limits, usage | IT | `ai_bridge/gateway.py` | `test_gateway.py` |
| Owner controls (13 keys) + kill switch + recovery code | IT | `gateway.py`, `/api/ai/controls`, `/api/ai/recovery` | `test_bridge.py` |
| Platform registry + SSRF guard (url-level only) | IT | `ai_bridge/platforms.py` | `test_platforms.py` |
| DNS-resolution / redirect / rebinding SSRF checks | **NI** | — | URL-level validation only (`platforms.validate_base_url`); see `SECURITY_REPORT.md` gap 2 |
| Per-client platform restriction enforcement | **NI** | client `platforms` is stored/returned but never checked | scope is the enforced boundary; see `SECURITY_REPORT.md` gap 1 |
| Connector framework + `integration_unavailable` | IT | `ai_bridge/connectors.py` | `test_modules.py` |
| Email engine (10 states, test+SMTP providers, dedupe) | IT | `ai_bridge/mailer.py` | `test_modules.py` |
| MCP email tools `send_rfq_email` / `resume_email_sending` / `cancel_email` | IT | `server.py` (`_dispatch_email`) | `test_bridge.py::test_unified_email_tools_are_real` — real MCP session: draft/`pending_approval` refused, approved→sent, held→sent, cancel terminal, `mail.send` cannot approve, audit rows per tool name |
| Suppliers/contacts/dispatch/quotations + real counts | IT | `ai_bridge/directory.py` | `test_modules.py` |
| MCP tools — **55 registered** (52 at end of Task 2 + 3 email tools) | IT | `server.py` (`TOOLS`, `TOOL_SCOPES`) | real MCP client sessions in `test_bridge.py`; `/api/ai/openapi` publishes the live list |
| MCP refusal text visible to the calling model (`BridgeError` → `ToolError`) | IT | `server.py` (`tool()` guard) | asserted in `test_unified_email_tools_are_real` (e.g. `email_not_approved (refused 409)`) |
| MCP write tools publishing/unpublishing | PI | `server.py` | deliberate 503 `integration_unavailable` — no platform connector exists |
| Administrative React screens (7) + owner gate + `?view=admin&screen=` | IT | `src/features/rfq/admin/*` | `tools/check-admin-*.mjs` via `tools/run-admin-checks.sh`: 60/60 assertions across 6 scripts against live bridge 8798 + vite 8788 |
| Owner-controlled Cloudflare Worker | IT (local runtime) | `owner-gateway/` | `worker.test.mjs` 4/4 in-process + `worker.runtime.test.mjs` 5/5 against `wrangler dev` (workerd + local D1) via `run-runtime-checks.sh`; remote deploy is ECB |
| Binary attachments inside ZIP (bytes) | IT | `ai_bridge/attachments.py`, upload/download/delete/export_archive in `server.py` | `test_verification_attachment_store_roundtrips_bytes` (xlsx/pdf/zip/png compared byte-for-byte through store, download and archive) + `..._refuses_unsafe_input` |
| Excel 12 columns + hyperlinks + injection guard — **server/MCP writer** | IT | `ai_bridge/spreadsheet.py`, `export_excel` in `server.py` | `test_bridge.py::test_workbook_master_export_is_real` (reopens the real file with openpyxl) and `test_master_workbook_columns_and_injection_guard`; the browser twin `src/features/rfq/master-export.ts` stays IT (`tools/check-v18-export.mjs`, 4/4) |
| PDF export (server/MCP writer, Arabic shaping) | IT | `ai_bridge/pdf_report.py`, `export_pdf` in `server.py` | `test_verification_pdf_report_is_a_real_document` (pypdf reopens the file, embedded Amiri font, real numbers) + `test_pdf_shaping_is_applied_only_to_arabic` |
| Browser IndexedDB reader for the local export path | **NI** | — | — |
| Engineer integration package zip | IT | `engineer/`, `tools/build-engineer-package.py` | `PackagingTests` (CRC, required entries, 55-tool registry == TOOLS, SHA256SUMS, no secrets) + `engineer/tests/test_connector_contract.py` 8/8 against the packaged mock |
| Public HTTPS endpoint / ChatGPT workspace authorization | ECB | — | — |
| Production connectors / SMTP credentials | ECB | — | — |

## Acceptance gate

`tools/run-acceptance.sh` → **8/8 steps**: backend unittest (40), frontend vitest (78),
`tsc -b`, production `vite build`, engineer package build, connector contract vs the packaged
mock (8/8), Cloudflare workerd + local D1 runtime (5/5), seven admin screens in a real browser
(60/60 assertions).

## Last verified run

`python -m unittest discover -s ai_bridge -p "test_*.py" -t .` → **40 tests OK**
`./node_modules/.bin/vitest run --config vitest.rfq.config.ts` → **78 passed / 13 files**
`./node_modules/.bin/tsc -b` → clean

The Playwright admin scripts are rerun as part of the alpha.3 gate; the assertion count is
whatever that run prints. Older notes cite 52 and the brief cites 60 — neither is repeated
here as a fact, and no script asserts a hardcoded tool count (the Integrations screen compares
its rendered list against `x-mcp-tools` from `/api/ai/openapi`).

alpha.3 is published: tag `v19.0.0-alpha.3` → `071327c`, prerelease at
https://github.com/islamkhaled00/rfq-dashboard/releases/tag/v19.0.0-alpha.3 with both archives and
their SHA-256 manifest; assets were re-downloaded anonymously and matched byte for byte.
The alpha.3 development phase is closed; work continues in `v19.0.0-beta.1` per instructions.


## beta.1 — UI/UX redesign (neumorphic)

Evidence: `UI_UX_IMPLEMENTATION_REPORT.md`, `ACCESSIBILITY_REPORT.md`, commit range
`0760c11..HEAD` on branch `v19`. All numbers below come from this phase's runs.

| Requirement | Status | Files | Evidence |
|---|---|---|---|
| Token layer + global primitives, light/dark, RTL | IT | `src/styles/neumorphic.css`, `neumorphic-primitives.css` | live computed values in `tools/capture-auth-shell.mjs` (72/72) |
| Module A — floating shell | IT (visually audited) | `neumorphic-primitives.css` (Module A layer) | 8 protected routes + 7 owner screens, light/dark, 0px overflow |
| Module B — unified KPI card | IT | `src/components/neumorphic/kpi-card.{tsx,css}` | 5/5 component tests; 4 × 263×150 at 1440, 1 × 362×149 at 390 |
| Module C — RFQ table | IT | `src/features/rfq/index.tsx`, `rfq.css` | `tools/check-table-controls.mjs` 8/8 incl. 15-record paging |
| Module D — editor + preview | IT | `tools/embed-neumorphic.css`, `build-embedded-editor.py`, `public/rfq-module` | 8 config measurements, iframe load, axe 0/4 |
| Module E — seven owner screens | IT (visual review limited, see below) | `src/features/rfq/admin/*`, `rfq.css` | `tools/capture-admin-screens.mjs` 88/88 incl. a real switch toggle |
| Module F — export centre + reports | IT | `export-center.{tsx,css}`, `reports-neumorphic.css` | panel/inputs/CTA measured; four exports intact |
| Accessibility (axe WCAG 2.1 A/AA) | IT | tokens + `tools/a11y-check.mjs` | 0 violations across 13 pages + 4 embed configs |
| Keyboard + reduced motion | IT | — | 13/13 focus stops with rings, Enter flips, transitions removed |
| Semantics (AX tree) | IT | `tools/ax-tree-check.mjs`, `auth-layout.tsx` | 15/15 (main/nav/h1/names/9 column headers) |
| Visual matrix (5 viewports × light/dark × languages) | IT | `tools/visual-matrix.mjs` | 170 captures, 0 findings |
| Manual screen-reader session | **NI** | — | not run; automated AX tree only |
| Template dashboard sample KPIs unified | **NI** | — | template demo data, deliberately not disguised as RFQ metrics |
| RFQ table email column | PI | prop exists | hidden until a real email source reaches the register |

## beta.1 acceptance

`tools/run-acceptance.sh` → **8/8 steps passed** after this phase (backend unittest,
frontend vitest 78/78, `tsc -b`, production build, engineer package, connector contract vs
mock, workerd + local D1 runtime, seven admin screens in a real browser).

## beta.1.1 — premium refinement

| Requirement | Status | Files | Evidence |
|---|---|---|---|
| Surface hierarchy + shadow scale | IT | `src/styles/neumorphic.css`, `neumorphic-primitives.css` | 185 captures, muted 5.86:1 / 4.79:1 |
| RFQ Desk branding, template nav removed | IT | `sidebar-data.ts`, `profile-dropdown.tsx`, `auth-layout.tsx`, `index.html` | grep + dashboard captures |
| Login refinement, no fake socials | IT | `neumorphic-login-form.*`, sign-in page | 448/326px measured, axe 0, flip + focus ring |
| Dashboard without fabricated figures | IT | `src/features/dashboard/index.tsx` | real local counts, 0 owner data |
| Table menu + honest email column | IT | `index.tsx`, `request-row-actions.tsx` | 11/11 row actions, 8/8 table controls |
| Admin critical controls + scope groups | IT | `admin/control-center.tsx`, `admin/api-keys.tsx`, `rfq.css` | 60/60 admin browser checks |
| Mobile usability | IT | `rfq.css`, admin tabs | 5/5 mobile checks (drawer, filters, touch, tabs) |
| Language persistence + English sweep | IT | `index.tsx` (`rfq-language`) | 0 Arabic strings on 7 admin screens |
| Original Section 11 preservation | **PI** | `SECTION11_COMPLIANCE_MATRIX.md`, `docs/design/REFERENCES.md` | original text unavailable; explicitly identified, not reconstructed |
| Visual baselines | IT | `qa/baseline-beta1/`, `qa/beta1/beta11/` | 170 beta.1 + 185 beta.1.1 captures |
