## Beta.2.1 corrections

The independent review of the Beta.2 archives found four P0 defects; all are fixed and
covered by `ai_bridge/test_review_corrections.py` (9 tests):

1. the MCP `delete_attachment` tool did not require the approval the REST route required;
2. deletion approvals were bound to the RFQ only, not to the language, slot and digest;
3. sensitive exports used non-consuming checks and three formats had none, so exports
   could be repeated and CSV/ZIP approvals were reusable;
4. PDF statistics aggregated every email and quotation in the database instead of the
   caller's authorized RFQs.

Documentation drift (10 MiB limits, 60 s caching advice, `launch_local.py`, "OAuth not
implemented", stale test counts) is corrected in the same commit. Detail:
`INDEPENDENT_REVIEW_CORRECTIONS.md`.

# FUNCTIONAL ACCEPTANCE REPORT — RFQ Desk v19.0.0-alpha.3

**Source commit described by this report:** `071327c` (functional release commit).
**Release tag:** `v19.0.0-alpha.3` → `071327c` (annotated tag object `a32027a`), pushed to
`origin/v19`.
**This report** is added by a documentation-only commit immediately after `071327c`; it changes
no source file, no test and no release archive.

Repository: https://github.com/islamkhaled00/rfq-dashboard · Branch: `v19`

> **Scope statement.** Everything below was executed locally on
> `E:\dvp made in egypt\rfq-dashboard-repo` against the real bridge, the real SQLite store, the
> real Cloudflare `workerd` runtime with a local D1 and a real Chromium browser. **No production
> platform, mailbox or Cloudflare account is connected.** There is no independent security audit
> and no certification of any kind.

## 1. Test matrix — commands and actual outcomes

| Suite | Command | Result |
|---|---|---|
| Backend | `python -m unittest discover -s ai_bridge -p "test_*.py" -t .` | **40 tests OK** |
| Frontend | `./node_modules/.bin/vitest run --config vitest.rfq.config.ts` | **78 passed / 13 files** |
| Types | `./node_modules/.bin/tsc -b` | clean, exit 0 |
| Production bundle | `./node_modules/.bin/vite build` | built |
| Admin screens (browser) | `bash tools/run-admin-checks.sh` | **60/60 assertions** across 6 scripts |
| Connector contract | `MOCK_BASE=http://127.0.0.1:8899 python engineer/tests/test_connector_contract.py` | **8/8** |
| Cloudflare runtime | `bash owner-gateway/run-runtime-checks.sh` (`wrangler dev` + local D1) | **5/5**, plus in-process `node --test worker.test.mjs` 4/4 |
| Engineer package | `python tools/build-engineer-package.py` | built, CRC ok, registry = 55 tools |
| **Whole gate** | `bash tools/run-acceptance.sh` | **8/8 steps passed** |

Per-script browser detail: api-keys 10, control-center 12, emails 8, integrations 8,
platforms 10, suppliers-quotations 12.

**MCP tool registry: 55 tools** (52 after Task 2 + `send_rfq_email`, `resume_email_sending`,
`cancel_email`). The Integrations screen renders the count taken from `x-mcp-tools` in
`GET /api/ai/openapi`; no screen or script hardcodes a number.

## 2. Verified functionality

| Area | State | Evidence |
|---|---|---|
| 7 administrative screens + owner gate + `?view=admin&screen=` | working | 60/60 browser assertions |
| Owner controls (13 keys), kill switch, recovery code | working | `V19Tests`, browser checks |
| API key lifecycle (create/rotate/revoke/disable/expiry/rate limit/usage) | working | `test_gateway` (9/9), api-keys screen 10/10 |
| OAuth 2.1 + PKCE S256 + refresh rotation + revocation | working | `test_oauth` 4/4 |
| Scoped MCP authorization, per-tool scope, audit of refusals | working | `test_bridge` real MCP sessions |
| **Email tools** `send_rfq_email` / `resume_email_sending` / `cancel_email` | working over the existing engine | `test_unified_email_tools_are_real`: draft → `email_not_submitted`, pending → `email_not_approved`, approved/held/failed → sent, `sending` → `email_in_flight`, sent → `email_already_sent`, cancel terminal; a `mail.send` client cannot approve |
| MCP refusal text reaches the client | working | `BridgeError` → `ToolError` guard on all 55 tools (was `Error executing tool <name>` with no reason) |
| **Excel** `export_excel(language)` | working | real `RFQ_Master_Report.xlsx`, 12 columns in the frozen order, clickable `Link`, numbers from `directory.counts`, wrapped Description, RTL sheet for `ar`, frozen header, auto-filter, `safe_cell` injection guard; reopened with openpyxl and asserted cell by cell |
| **PDF** `export_pdf(language, rfq_id?)` | working | reportlab + embedded Amiri (OFL), arabic-reshaper + bidi, RTL tables, stats, per-RFQ analysis, spec table, links section that states plainly when nothing is published; reopened with pypdf |
| **Attachments** upload/download/delete/get | working | content-addressed blobs, digest re-verified on read, unsafe names refused |
| **Archive** `export_archive` | working | records + `links.json` + `manifest.json` + real bytes at relative paths + `completeness`; xlsx/pdf/zip/png compared **byte-for-byte** |
| **Backups** `download_backup` | working, owner-only | `backup_owner_only` (403) for a non-owner credential |
| **Worker** kill switch, revocation, recovery, audit | working on `workerd` + local D1 | 5/5 HTTP tests + 4/4 in-process |
| Engineer package | built from source | 14 entries, `SHA256SUMS.txt`, 55-tool registry, mock connector, 8 contract tests |

## 3. Known limitations (local, deliberate)

1. **No connector is configured.** `publish_rfq`, `unpublish_rfq`, `sync_platform`,
   `sync_all_platforms` and connector operations answer `503 integration_unavailable`. That is a
   truthful state, not a defect; the receipt path (`connector_ops`) records each attempt.
2. **Email uses the deterministic test provider.** SMTP is implemented (`SMTPProvider`) but no
   production credentials exist; `sent` is only recorded from the provider's own answer.
3. **Full database backup** is refused for non-owner credential kinds.
4. **Browser IndexedDB attachment packing** is not implemented; attachments live server-side.
5. **MCP transport cap**: a request body is limited to 256 KiB, so a single base64 upload is
   ~190 KiB even though the store accepts 10 MiB per file.
6. **Publication links in exports** stay `Not provided` until a real connector returns a URL; no
   URL is ever synthesised.
7. The Worker is validated on the local runtime only; `wrangler.toml` keeps
   `REPLACE_WITH_D1_ID` instead of a fake id, so remote deployment is intentionally absent.

## 4. Genuine external dependencies (not local work)

| Dependency | Why it blocks |
|---|---|
| Public HTTPS endpoint | ChatGPT and remote connectors cannot reach `127.0.0.1` |
| ChatGPT workspace eligibility + owner authorization | required to add the MCP server as a connector |
| Production platform credentials and a real connector service | publishing/unpublishing/sync cannot be executed without them |
| Production SMTP credentials | real delivery cannot be tested without a mailbox |
| Cloudflare account + real D1 id | remote Worker deployment |
| GitHub API token | creating the Release object and uploading assets (`git push` works; Releases need an API credential the owner holds) |

## 5. Release artefacts

Built from `071327c` (archives themselves are **not** modified by this documentation commit):

| File | Bytes | SHA256 | CRC |
|---|---|---|---|
| `RFQ-Desk-v19-alpha.3-functional.zip` (`git archive` of the commit) | 6,419,168 | `24a2c77366561a170cac58a830628e6820757b635564370cabd987b666822e87` | ok |
| `RFQ-Desk-Engineer-Integration-v19.zip` | 26,228 | `2d4c5834f2442be2e9dce877ebc69bcbe6d5dc4183f89bcf12fe4a37ae184202` | ok |

Previous releases are untouched: `v19.0.0-alpha.2` (`dc847ce…`) and older assets remain as they
were.

## 6. beta.1 run (neumorphic UI/UX phase)

`tools/run-acceptance.sh` on the beta.1 tree → **8/8 steps passed**:

| Step | Result |
|---|---|
| backend unittest (`python -m unittest discover -s ai_bridge`) | pass |
| frontend vitest (`vitest run --config vitest.rfq.config.ts`) | 78/78 |
| `tsc -b` | clean |
| production `vite build` | ok |
| engineer package build | ok |
| connector contract vs the packaged mock | 8/8 |
| Cloudflare workerd + local D1 runtime | 5/5 |
| seven admin screens in a real browser (`run-admin-checks.sh`) | 60/60 assertions |

UI-phase evidence (separate from this gate): `UI_UX_IMPLEMENTATION_REPORT.md` and
`ACCESSIBILITY_REPORT.md` — authenticated shell 72/72, table 8/8, admin screens 88/88,
visual matrix 170 captures / 0 findings, axe 0 violations on 13 pages + 4 embedded
configurations, AX tree 15/15.

beta.1 archive: `RFQ-Desk-v19-beta.1-neumorphic.zip`, built from the tagged commit with
`tools/build-beta-release.sh` (which verifies CRC, required entries, forbidden paths and
secret markers). The size and SHA-256 are published next to the asset in
`SHA256SUMS-release.txt`, because a hash written inside the archive would change the
archive it describes.

## 7. beta.1.1 run (premium refinement)

`tools/run-acceptance.sh` on the beta.1.1 tree → **8/8 steps passed** (backend unittest,
frontend vitest 78/78, `tsc -b`, production build, engineer package, connector contract 8/8,
workerd + local D1 5/5, seven admin screens 60/60).

Browser evidence for this phase (real sessions, production or dev bundle):
`tools/check-table-controls.mjs` 8/8, `tools/check-row-actions.mjs` 11/11 (row menu),
`tools/check-register-filters.mjs` 72/72, `tools/check-register-collections.mjs` 12/12,
`tools/check-mobile-beta11.mjs` 5/5, `tools/capture-beta11.mjs` 185 captures / 0 findings,
`tools/a11y-check.mjs` 0 axe violations on 13 pages, `tools/a11y-beta11.mjs` 0 on 12
mobile/dark surfaces.

55 MCP tools remain registered (live `/api/ai/openapi` with an owner session). No business
logic, permission or export behaviour was changed; row actions and admin toggles still call the
same authorized endpoints.
