# BETA.2 CHECKPOINT — platform authorization (P0-1)

**Done and verified in this working tree (not yet pushed):**

- `ai_bridge/authz.py` — one authorization module. The *stored* record's
  `reporting.platformId` is the tenant; a caller-supplied platform id is a claim that is
  validated, never an authority. Grant vocabulary is the publication-target namespace
  (`made-eg`, `tenders-sa`, ...); registry slugs such as `made-in-egypt` are resolved by
  `canonical_target`, anything unresolvable is `None` (denied), never a wildcard.
- `gateway.create_client` now validates grants (`assert_grants`) and stores canonical ids,
  so an unenforceable grant cannot be saved.
- `server.py` enforces the intersection on every platform-dependent path: record reads
  (`list_rfqs`, `get_rfq`, `search_rfqs`, `rfq_*` drafts), writes (`create_rfq`,
  `update_rfq`, `rfq_update_draft`, delete/restore, `approve_rfq` targets, publish
  attempts), attachments (list/upload/download/delete), mail (status/hold/approve/send/
  cancel/delivery report), quotations and recipients, exports (`export_json/csv/excel/pdf/
  archive`), reports and dashboard aggregates, sectors, published links, connector
  registry tools and `sync_all_platforms`, and the legacy proposal API.
  Cross-tenant edits report `platform_change_denied`; tenant-less rows are
  `platform_unresolved`; a new record must name a granted tenant (`platform_required`).
- Refusals are audited (`gateway.audit`, scope `platform`, detail `platform_denied: ...`).
- Empty-grant semantics are now explicit: internal kinds (`owner`, `engineer`, `employee`,
  `reporting`, and the legacy owner-issued agent key) are tenant-wide; external kinds
  (`chatgpt`, `hermes`, `platform`) are fail-closed. This is a behaviour change from
  beta.1.1 and needs the owner's written confirmation before release.
- Evidence: `python -m unittest discover -s ai_bridge -p "test_*.py" -t .` -> **51 tests OK**
  (40 pre-existing + 11 in `ai_bridge/test_authz.py`), all over a real HTTP+MCP bridge.

- `ai_bridge/netguard.py` (P0-3, SSRF/outbound policy): one approved destination model.
  Scheme/authority/port validation, reserved names, every IPv4+IPv6 answer checked against
  the non-public ranges (mixed answers refused), single resolution pinned into the socket
  with the real SNI, redirect re-validation with `Authorization`/`Cookie` dropped on host
  change, hop/byte/timeout caps, and `RFQ_ENV=production` force-disabling the loopback-only
  development switch. `Connectors.fetch` is the only sanctioned outbound entry point and
  logs every attempt (including refusals) to `connector_ops`.
  Residual risk and the egress controls the deployment still needs are written down in
  `docs/security/SSRF_RESIDUAL_RISK.md`. Evidence: `test_netguard.py` 16/16; full backend
  suite **67 tests OK** (40 pre-existing + 11 authz + 16 netguard).

## BETA.2 CHECKPOINT — owner gateway (P0-2)

**Done and verified (commit pending):**

- Worker `POST /v1/authorize`: service-authenticated (`x-service-key`, distinct from the Owner
  token and the signing key), binds one decision to (token → client, operation, scope, canonical
  platform, record, audience, request id, nonce, issued_at), refuses stale requests and a
  replayed request id (D1 `authorizations`), derives `none|selected|all` from the stored row,
  audits every allow and deny, returns a 15-second decision. `issue()` canonicalises grants and
  stores `platform_mode`.
- `ai_bridge/owngateway.py`: three explicit configurations (authoritative / local_development /
  refuses to start), one direct decision per protected operation, no cache, response-binding
  checks, fail-closed on transport/shape/freshness; its own outbound call goes through netguard.
- `server.py`: in authoritative mode local SQLite rows are not authority (a locally minted token
  is refused by the Worker), `PlatformScope` revalidates every targeted operation immediately
  before execution, `/api/ai/status` reports `authorization.mode`, and the local OAuth AS refuses
  to mint tokens the Worker cannot verify.
- Evidence: `ai_bridge/test_owner_gateway.py` 10/10 — 8 run against real `wrangler dev` (workerd
  + local D1): allow, scope denial, platform denial, local-row bypass, revocation, kill switch +
  single-use recovery, replay, stale request, service-key limits, outage fail-closed. Full
  backend suite **83 tests OK**.
- `tools/run-acceptance.sh` gained a mandatory step: `owner gateway integration` with
  `RFQ_REQUIRE_WORKER=1` (a missing wrangler fails the gate instead of skipping).

**Known gap introduced by P0-2 (must be closed before release):** in authoritative mode the
owner API-Key screen still lists/edits *local* SQLite clients, which the Worker ignores. The
owner needs the Worker credentials surface (the Worker already exposes `GET/POST /v1/clients`,
`/revoke`, `/enable` behind the Owner token). Until that screen exists, authoritative
deployments must manage credentials through the Worker API directly, and the UI must say so
instead of implying the local list is effective.

## BETA.2 CHECKPOINT — authentication and authoritative OAuth

**Done and verified (commit 94c8866 + this one):**

- P0-4: `ai_bridge/authn.py` — owner-provisioned accounts with one-time activation, scrypt
  passwords, opaque sessions (HttpOnly/SameSite=Strict, `/api/ai`, 12h/30min), session
  revocation, CSRF derived from the session, per-(email,address) lockout, disabled accounts
  refused immediately. `/api/ai/auth/*` + owner-only `/api/ai/accounts`. Frontend posts to the
  real endpoint; `mockUser`/`mock-access-token` are gone and a test fails if they return. The
  `_authenticated` layout asks the server before rendering; sign-out revokes the session.
- Authoritative OAuth: bridge registers the Worker client **inactive** (`/v1/oauth/register`),
  the owner enables it and sets its platform grant (`/v1/clients/{id}/enable|platforms`), and
  `/v1/oauth/issue` signs the access token for that row only, refusing scope escalation. So
  OAuth access tokens are exactly what the gateway authorizes on every call. Refresh tokens
  rotate locally and reuse revokes the family.
- Evidence: `test_owner_gateway.py` 13/13 (11 against real `wrangler dev` + D1, incl. four
  OAuth tests: activation gate, platform-bound access, refresh rotation + reuse, escalation /
  replay / redirect / expiry, immediate revocation), `test_authn.py` 13/13, full backend suite
  **99 tests OK**, vitest 78/78, tsc clean.
- Fixed while here: `/api/ai/oauth/*` no longer needs the UI Origin header (its callers are
  MCP clients, not this UI); a client registered without scopes can no longer inherit any
  scope it asks for; refresh-token family revocation commits before the refusal is raised.

## BETA.2 CHECKPOINT — token revocation + grant-bound issuance (8ba84a7)

- OAuth tokens carry `jti` + `fam`; the Worker refuses a revoked token or family on every
  authorization decision, and revocation rows are pruned by token expiry.
- Individual, family, and client-wide revocation work end to end; refresh reuse kills the
  family at the Worker so access tokens already minted stop authorizing immediately.
- Delegated issuance requires a one-shot grant created after owner consent + PKCE; no grant,
  a fabricated grant, a cross-client grant or a spent grant are all refused.
- Login throttling no longer keys on the client address (uvicorn trusts X-Forwarded-For from
  loopback); production refuses insecure session cookies.
- Evidence: 16/16 gateway tests (14 on real workerd + D1), 15/15 auth tests, 104 backend
  tests OK.

## BETA.2 CHECKPOINT — independent owner console + unified screen

- The Owner Master is now entered only on the Worker origin (`GET /owner`), in a page the
  Worker serves: CSP with a per-response nonce, `frame-ancestors 'none'`, `X-Frame-Options:
  DENY`, no third-party scripts, HttpOnly+SameSite=Strict admin cookie, 15-minute expiry,
  derived CSRF on every mutation, login lock after five failures, and single-use recovery.
- The console covers clients (list/create/rotate/enable/disable/revoke), scopes, platform
  mode + targets, controls (kill switch), recovery, and audit. Secrets are shown once at
  issuance and never in a listing.
- The RFQ Desk API-key screen has one implementation and two explicit modes: authoritative
  shows the console link and refuses to present local rows as usable credentials; local mode
  keeps the full screen behind a `LOCAL DEVELOPMENT — NOT PRODUCTION CREDENTIALS` banner.
- A bridge owner session cookie means nothing to the Worker (asserted), and the service
  credential cannot mint an admin session (asserted).
- Evidence: `test_owner_gateway.py` 20/20 (18 on real workerd + D1), full backend suite
  108 OK, vitest 78/78, tsc clean, all seven admin Playwright checks **62/62**.

**Next unfinished task (exact):** move OAuth consent to the Worker origin (open finding 2f in
`SECURITY_HARDENING_REPORT.md`): `/owner/consent` authenticated by the admin session, exact
return-URI allow-list, state + single-use code, scopes shown verbatim, grant created by the
Worker itself, so no backend assertion of owner approval is trusted. Then the protected-path
review: walk every
REST, MCP and background path and prove authoritative authorization covers it, then the P1
modules (attachments >= 25 MiB, data protection/backups, approvals, rate limits, production
build safety). — one screen
that reads/writes the authoritative Worker (`/v1/clients`, `/enable`, `/platforms`, `/revoke`)
when `authorization.mode == authoritative`, and clearly labels local development credentials
otherwise (spec §2, decision: one screen, correct source per environment).

**Known gap still open:** in authoritative mode the current API-key screen shows local rows;
that screen is being replaced by the unified one above, so it must not be presented as
production credentials in the meantime.
(src/features/auth/sign-in/components/user-auth-form.tsx still sets `mockUser` and
`mock-access-token` with no server call) with a server-verified session. — make the Cloudflare owner gateway an authoritative
dependency for protected operations. Today `gateway.py` verifies credentials from the local
SQLite `clients` table and never calls `owner-gateway/worker.js`; there is no `/v1/authorize`
call, no revocation-propagation delay measurement, and no fail-closed behaviour when the
Worker is unreachable. P0-3 (SSRF: resolve → connect to the resolved IP, revalidate every
redirect, ports/encoded hosts/metadata endpoints, timeouts and response caps, with isolated
local fixtures) follows.

---

# CHECKPOINT — resume here

Verified state: branch `v19`, commit range `6a72238..HEAD` (this commit adds the engineer
integration package). `HEAD` was pushed to `origin/v19` after a full green run.
**Task 1 (seven admin screens) is DONE and browser-tested** against a live bridge
(8798) and vite (8788). The rerun after the tool-registry change reports **60/60 assertions
across 6 scripts** (`tools/run-admin-checks.sh`, one bridge restart per script); the older
note claiming 52 was stale and is corrected here. The Integrations screen is asserted against
`x-mcp-tools` from `/api/ai/openapi`, so it shows the live count (55) with no hardcoded number.
**Task 2 (MCP coverage) is DONE**: 55 tools registered, exercised over a real MCP
session in `test_task2_tool_coverage_is_real` (one pre-existing broken tool fixed:
`create_rfq` always failed because it passed `revision=None`).
**Email MCP tools are DONE**: `send_rfq_email`, `resume_email_sending` and
`cancel_email` run over the existing `Mailer` engine — no simulation, no new state machine.
Refusals used to reach MCP clients as the useless
`Error executing tool <name>` because MCPServer hides any non-`ToolError` exception; every
tool is now registered through a small `tool()` guard that re-raises `BridgeError` as
`ToolError`, so a client sees `email_not_approved (refused 409)` and friends.
Evidence: `test_bridge.py::test_unified_email_tools_are_real` (real MCP session).
**Excel master report is DONE**: `export_excel(language)` writes a real openpyxl workbook
(`ai_bridge/spreadsheet.py`) with the twelve columns, clickable links, frozen header,
auto-filter, RTL for Arabic, live `directory.counts` numbers and the v18 injection guard.
Evidence: `test_workbook_master_export_is_real` reopens the produced file;
`test_master_workbook_columns_and_injection_guard` covers the hyperlink and `safe_cell` cases.
Backend green: 40/40 unittest, 78/78 vitest, tsc -b clean.
Next unfinished: alpha.3 release gate (functional zip + tag + GitHub release; push needs owner
authentication).
`IMPLEMENTATION_STATUS.md` was reconciled with this file and the actual source (it pointed at
a non-existent `versions/v19-production` and still called the screens/Worker NI).

Evidence: `qa/admin-*-screen.png` (gitignored), `tools/check-admin-*.mjs`.

Backend notes from Task 1 (deliberate, tested):
- `gateway.clients()` now also returns `kind`, `enabled`, `rate_limit`.
- email action mapping gained `submit → pending_approval`; without it a draft
  could never reach approval (no other action produced that state).

Resume instructions:
1. Read `src/features/rfq/admin/{api,index}.tsx` for the owner gate, the screen
   registry and `adminApi`. Each screen is one file in that folder.
2. Run `python -m ai_bridge --port 8798 --ui-origin http://127.0.0.1:8788
   --data-dir E:/ux/ui/rfq-admin-test-data` plus `vite --port 8788 --host
   127.0.0.1`; a fresh bridge restart is required before each check script
   because the owner bootstrap code is single-use.
3. Do not start Task 2 until 2 below is re-read; Task 1 needs no more work.

Owner endpoints already implemented and unit-tested:
`GET/POST /api/ai/controls`, `GET/POST /api/ai/clients`, `/api/ai/clients/{id}/rotate|revoke|enable`,
`GET /api/ai/usage`, `GET /api/ai/audit`, `GET /api/ai/openapi`, `POST /api/ai/recovery[?redeem=1]`,
`GET/POST /api/ai/platforms`, `/api/ai/platforms/{id}|enable|test`,
`GET/POST /api/ai/emails`, `/api/ai/emails/{id}|{action}`, `/api/ai/connectors/{id}[|{op}]`,
`GET/POST /api/ai/suppliers`, `/api/ai/suppliers/{id}/contacts`, `POST /api/ai/dispatches`,
`GET/POST /api/ai/quotations`, `GET /api/ai/counts`.

# REMAINING TASKS — alpha.3 (exact checklist, saved on interruption)

State at save time: backend green (31 unittest + 78 vitest + tsc) and all seven
admin screens built, browser-tested and committed. Nothing below is claimed as done
without a passing check.

## 1. Administrative screens (React, existing design system, no neumorphic redesign) — DONE
- [x] `src/features/rfq/admin/control-center.tsx` — 13 real keys, GET after every POST,
      real errors surfaced verbatim (`tools/check-admin-control-center.mjs`, 12/12).
- [x] `admin/api-keys.tsx` — list/create/rotate/revoke/disable, 7 kinds, scopes from
      `GET /clients`, platforms, expiry, rate limit, usage, one-time secret (10/10).
- [x] `admin/integrations.tsx` — state machine from evidence only; connected requires a
      successful audit row (8/8).
- [x] `admin/platforms.tsx` — CRUD, capabilities, enable/disable, `tested:false` rendered
      as "not tested", attempt history (10/10).
- [x] `admin/emails.tsx` — draft → pending_approval → approved → queued → sent, events
      from the engine (8/8).
- [x] `admin/suppliers.tsx`, `admin/quotations.tsx` — directory, contacts, dispatch,
      counts, per-RFQ comparison (12/12, one script for both).
- [x] Navigation entry + `?view=admin&screen=…` routes behind a verified owner session;
      the gate explains the owner-access.html step and offers no demo mode.
- [x] Playwright per screen against the real local server (`tools/check-admin-*.mjs`).

Known gaps in these screens (not bugs, missing server support):
- no `GET` for supplier contacts, so contacts are only shown for the current session;
- `GET /quotations` needs an RFQ id (the screen asks for one instead of faking "all");
- `GET /clients` does not return per-client OAuth token state, so `connected` relies on
  audit evidence rather than a token endpoint.

## 2. MCP tool coverage — 55 tools registered (was 33, then 52)
- [x] create_rfq (**was broken**: it passed `revision=None` to `central.save`, which
      only accepts ints — the tool always returned 422; now passes 0), update_rfq,
      delete_rfq (soft), restore_rfq, add_supplier, add_quotation, approve_email,
      send_email, publish_rfq (503), sync_platform (503)
- [x] approve_rfq, unpublish_rfq (503), list_sectors, get_attachments,
      upload/download/delete_attachment (503: no byte store), export_json, export_csv,
      export_archive (real ZIP + SHA-256), export_excel (real openpyxl workbook, see below),
      export_pdf (real shaped PDF, see 3c),
      download_backup (SQLite backup API → ZIP + manifest + SHA-256), generate_report,
      get_dashboard_stats, search_suppliers, get_quotation, get_email_delivery_report,
      sync_all_platforms (real attempt per platform, all report integration_unavailable)
- [x] send_rfq_email / resume_email_sending / cancel_email — one `_dispatch_email`
      helper over the existing engine: draft → `email_not_submitted`, pending_approval →
      `email_not_approved`, sending → `email_in_flight` (never resent blindly),
      sent/delivered → `email_already_sent`, cancelled → `email_cancelled`;
      approved/held/failed queue then send and report whatever the provider returned.
      `cancel_email` is a terminal `mailer.transition`, refused from sent/in-flight.
      Permitted **and** rejected paths are exercised over a real MCP session in
      `test_unified_email_tools_are_real`, including that a `mail.send` client cannot approve.
- Verified by `HTTPTests.test_task2_tool_coverage_is_real` (MCP session, real rows):
  32/32 unittest, 78/78 vitest, tsc clean.
- Still open by design: binary attachment bytes and Excel/PDF writers (see Task 4/5).

## 3. Owner-controlled Cloudflare Worker — DONE locally (workerd + local D1)
- [x] worker.js, schema.sql, wrangler.toml, README, worker.test.mjs (4/4 in-process `node --test`)
- [x] **real runtime**: `wrangler 4.173.1` installed (`owner-gateway/package.json`),
      `schema.sql` applied to local D1, `wrangler dev` (workerd) driven by
      `owner-gateway/run-runtime-checks.sh`, which generates throwaway `.dev.vars`
      secrets (gitignored) and tears the worker down afterwards.
- [x] `worker.runtime.test.mjs` → **5/5 over HTTP**: health/controls from D1; owner auth fails
      closed (no token, wrong token, `X-RFQ` style header without `Bearer`); issue → verify →
      scope refusal (`rfq.delete` not granted) → forged signature refused → revoke stops
      verification; kill switch returns 503 for the data plane while `/health` stays up and
      `/v1/recover` still works; recovery code redeems once and re-enables the gateway;
      every decision (including the refused scope) is written to the audit table.
- [ ] Remote deployment to a Cloudflare account — ECB: needs account authorization and a real
      D1 id in `wrangler.toml` (`REPLACE_WITH_D1_ID` is intentionally not a fake id).

## 3b. Server-side Excel writer — DONE
- [x] `ai_bridge/spreadsheet.py` — openpyxl workbook, the same twelve columns and the same
      order as `src/features/rfq/master-export.ts`, header frozen at `A2`, auto-filter over
      `A1:L{n}`, RTL sheet view for `language='ar'`, wrapped Description column, clickable
      `Link` cells with the v18 blue/underline style, widths 12..60.
- [x] `safe_cell` keeps the v18 formula-injection guard (`= + - @ \t \r` → prefixed `'`);
      counters are written as **numbers** so the owner can sort/filter them, not strings.
- [x] Values come only from stored rows: `central.list()` payloads, `directory.counts()`,
      the latest `emails.state` per RFQ, and `documents[lang].attachmentManifest` names.
      First `submitted` audit event is the Received Date; absent values are `Not provided`,
      an RFQ with no email row is `No email`, and `Link` stays `Not provided` until a real
      connector returns a published URL (publishing is still 503).
- [x] `export_excel(language)` writes `<data-dir>/exports/RFQ_Master_Report.xlsx` and returns
      path, byte size and SHA-256; the test reopens the file with openpyxl and checks every
      cell, plus `get_rfq_recipients` parity for the counts.
- Dependency declared in the new `requirements.txt` (openpyxl 3.1.5).

## 3c. Server-side PDF writer — DONE
- [x] `ai_bridge/pdf_report.py` — reportlab document with the Amiri (SIL OFL) font embedded
      from `assets/fonts`, so Arabic renders on a machine with no Arabic system font.
      Every Arabic cell goes through `arabic_reshaper.reshape` + `bidi.get_display`; Latin
      cells are untouched. RTL mirrors column order and right-aligns text.
- [x] Sections: dashboard statistics (requests, suppliers, quotations, email states),
      stored-request table, per-RFQ analysis (counts, priced/lowest/highest quotation),
      technical specification table from the stored record, publication links.
- [x] `export_pdf(language, rfq_id=None)` writes `<data-dir>/exports/RFQ_Analysis_Report.pdf`
      (per-RFQ variant appends the id), returns path/size/SHA-256, and refuses a report whose
      bytes do not start with `%PDF`. No published URL is ever invented: the links section
      states plainly that publishing is unavailable.
- [x] Test reopens the file with pypdf, counts pages, checks the embedded font name and the
      real stored reference, and asserts the Arabic shaping only touches Arabic strings.

## 4. Binary attachment store — DONE (server side); two client-side items still open
- [x] `ai_bridge/attachments.py` — content-addressed blobs under `<data-dir>/blobs/<2 hex>/<sha256>`;
      the digest is the only path component, so a filename can never escape the directory.
      Names are **refused** (never rewritten) when they contain separators, `..`, control or
      reserved characters, a leading dot, a trailing dot/space, or a Windows device name.
      Slots `0..2`, languages `ar|en`, payload 1 byte .. 10 MiB; digest recomputed on every
      read, mismatch → 410/500 instead of silent corruption.
- [x] `upload_attachment(rfq_id, language, slot, name, content_base64, content_type?, sha256?)`
      and `download_attachment(...)` (base64 out) and `delete_attachment(...)` (blob removed
      only when no row references it). `get_attachments` now reports `bytes_stored` per
      manifest slot plus rows that have bytes but no manifest entry.
- [x] `export_archive` writes records, `links.json`, `manifest.json` (path/size/type/sha256
      per attachment) and the **actual bytes** at relative paths
      `attachments/<rfq>/<lang>-<slot>-<name>`, with `completeness.{attachments,stored,missing,complete}`.
      A manifest entry without bytes is listed in `missing` — never replaced by an empty file.
- [x] `download_backup` (full SQLite copy) is refused with `backup_owner_only` unless the
      credential kind is `owner` (or the legacy owner-issued agent key).
- [x] Byte-for-byte tests for four real payloads — an openpyxl workbook, a reportlab PDF, a
      nested ZIP and a PNG — comparing stored, downloaded and archived bytes and digests;
      plus refusal tests for traversal names, `CON.pdf`, bad slots, bad base64, wrong digests,
      unknown RFQs, oversize payloads and non-owner backups.
- [ ] Browser IndexedDB reader so the **frontend** export path can pack locally held blobs
      (server-side packing is done; `src/features/rfq/embedded-workspace.tsx` still builds an
      empty manifest).
- [ ] Connector-hosted bytes (external fetch) — ECB: no platform connector is configured, so
      bytes can only live in the bridge store today.
- Note: the MCP transport caps a request body at 256 KiB, so a single base64 upload is limited
  to roughly 190 KiB even though the store itself accepts 10 MiB.

## 4b. Browser regression rerun — DONE
- [x] `tools/run-admin-checks.sh` — starts vite once, restarts the bridge before each script
  (the owner bootstrap code is single-use), prints pass/fail per script and a total.
- [x] Result after the registry change (`52 -> 55` tools): api-keys 10, control-center 12,
  emails 8, integrations 8, platforms 10, suppliers-quotations 12 → **60 passed, 0 failed**.

## 5. Engineer package — DONE
- [x] `engineer/` — `ENGINEER_INTEGRATION_GUIDE.md`, `contracts/auth-and-scopes.md`
      (OAuth 2.1 + PKCE, kinds, full scope table, gateway `/v1/verify`),
      `contracts/core-contracts.md` (list/read/create/update/approve/publish/unpublish/
      soft-delete/restore/sectors/attachments/suppliers/quotations/email/export/sync,
      published-URL requirements), `contracts/errors-and-webhooks.md` (every structured
      error code, webhook signature contract, sync semantics).
- [x] `engineer/mock_connector/server.py` — stdlib mock implementing the contract in memory,
      banner-marked development-only, publishes `https://mock.invalid/...` (no fake success),
      validates attachment names/digests exactly like the bridge.
- [x] `engineer/tests/test_connector_contract.py` — 8 contract tests (auth fails closed,
      create/read/update/revision-conflict, publish requires approval, real https URL shape,
      unpublish, soft delete + restore, attachment refusals, sync, export) → **8/8 against the
      mock**; the engineer must keep them green unmodified against their own connector.
- [x] `tools/build-engineer-package.py` — builds `dist/RFQ-Desk-Engineer-Integration-v19.zip`
      from the live source: `generated/tools.json` (55 tools, name + scope + docstring, in
      `TOOLS` order), `generated/openapi.json`, `generated/scopes.json`,
      `generated/REGISTRY.md`, `SHA256SUMS.txt`. It refuses to package anything containing
      owner tokens, signing keys, bootstrap files or databases.
- [x] `PackagingTests` verifies the archive: CRC, required entries, registry == `TOOLS`,
      every tool has a scope + docstring, SHA256SUMS covers every file, no secret markers,
      no `owner-access.html` / DB / `.env` / nested `dist`.

## 5b. Full acceptance gate — GREEN
`tools/run-acceptance.sh` runs eight steps and fails loudly if any of them is missing:
backend unittest · frontend vitest · `tsc -b` · `vite build` · engineer package build ·
connector contract vs the packaged mock · Cloudflare workerd + local D1 runtime ·
seven admin screens in a real browser. Last run: **8/8 steps passed**.
One flake was fixed properly on the way: `rate_check` read the wall clock, so the "61st call is
refused" assertion could straddle a window boundary. It now takes an optional `at=` timestamp and
the test pins it; production behaviour is unchanged, and a new window is asserted to reset.

## 6. Docs to update after the above
IMPLEMENTATION_STATUS (per-requirement matrix with the five status categories),
SECURITY_REPORT.md, FUNCTIONAL_ACCEPTANCE_REPORT.md, CHATGPT_CONNECTION_GUIDE,
OWNER_CONTROL_GUIDE, DEPLOYMENT_GUIDE.

## 7. Release — assets buildable locally; publishing blocked on GitHub auth
`v19.0.0-alpha.3` + `RFQ-Desk-v19-alpha.3-functional.zip` (built with `git archive` from the
verified commit) + the engineer zip, SHA256 + CRC verified. Pushing the tag and creating the
GitHub release needs owner GitHub authentication; local `git push` currently asks for a username.

## 8. alpha.3 closure state
- [x] tag `v19.0.0-alpha.3` → `071327c` (annotated `a32027a`), pushed; `v19.0.0-alpha.2` untouched.
- [x] archives built from `071327c` and CRC/ SHA-256 verified locally:
      `RFQ-Desk-v19-alpha.3-functional.zip` 6,419,168 bytes
      `24a2c77366561a170cac58a830628e6820757b635564370cabd987b666822e87`;
      `RFQ-Desk-Engineer-Integration-v19.zip` 26,228 bytes
      `2d4c5834f2442be2e9dce877ebc69bcbe6d5dc4183f89bcf12fe4a37ae184202`.
- [x] `FUNCTIONAL_ACCEPTANCE_REPORT.md` and `SECURITY_REPORT.md` describe `071327c` and are
      committed separately (documentation-only commit).
- [x] GitHub prerelease published: https://github.com/islamkhaled00/rfq-dashboard/releases/tag/v19.0.0-alpha.3
      (via an authenticated `gh` 2.107.0 CLI session; no token was read, printed or copied).
      Assets uploaded: functional zip, engineer zip, `SHA256SUMS-release.txt`, release notes and
      both reports. Verified by **anonymous** download (HTTP 200, no credentials): functional
      6,419,168 bytes / `24a2c773…22e87`, engineer 26,228 bytes / `2d4c5834…184202`, both equal to
      the local digests; `zipfile.testzip()` ok on both; the functional archive contains no
      `node_modules/`, `dist/` or `qa/`. GitHub's own asset digests match as well.
- [x] Previous releases untouched: `v19.0.0-alpha.2` still resolves and was never rewritten.
- Closed: alpha.3 development phase. Next phase is `v19.0.0-beta.1` (UI/UX redesign), not started.
- Next phase after closure: `v19.0.0-beta.1` (UI/UX redesign), not started, per instructions.

## 9. v19.0.0-beta.1 neumorphic redesign — checkpoint 1
- [x] `src/styles/neumorphic.css`: token layer extracted from the Line Studio reference
      (`E:/ux/ui/Neumorphism.html`), light + dark, mapped onto the existing shadcn variable
      names so no component or business logic changed. Primitives `.nm-raised`, `.nm-inset`,
      `.nm-btn`, `.nm-hot`, `.nm-display`, `.nm-label`.
- [x] `DESIGN_SYSTEM.md`: every token, radius, shadow recipe, type stack, the accent, and the
      three accessibility deviations with measured contrast ratios.
- [x] `tools/audit-skin.sh` + `tools/audit-skin.mjs`: reads the live computed values. Confirmed
      body `rgb(225,225,225)` / ink `rgb(20,20,20)` / IBM Plex Sans Arabic in a real browser.
- [x] `tools/shot-redesign.sh`: 12 captures (five viewports × light/dark + control centre) into
      `qa/redesign/` (gitignored).
- [ ] **Seam that this audit exposed**: RFQ feature CSS still paints its own hardcoded palette
      (`rfq.css`, `central-shell.css`, admin screens), so cards are white and the accent button is
      navy `rgb(16,43,78)` on the neumorphic body. Re-skinning those surfaces is module 2 of the
      redesign and requires the owner's brand decision (navy → hot orange changes identity).
- [ ] Uiverse login (module 7): the reference page is behind a Cloudflare challenge; the markup
      has not been copied and the component is not implemented.
- Unchanged and still green: 40 backend tests, 78 vitest, `tsc -b`, `vite build`.

## 10. beta.1 redesign — checkpoint 2 (RFQ surfaces re-skinned)
- [x] `src/features/rfq/rfq.css` + `central-shell.css`: the local palette (`--rfq-navy`,
      `--rfq-canvas`, `--rfq-surface`, `--rfq-text`, `--rfq-muted`, `--rfq-line`, `--rfq-soft`,
      `--primary`) is now an alias layer over the shared tokens — names kept, so no component,
      route or `data-testid` changed. Hardcoded navy/teal literals replaced by tokens in the
      primary button (hot gradient), active nav item, focus rings, undo bar, breadcrumb, footer,
      prototype banner and the two KPI rails.
- [x] Single-surface depth: `.rfq-local-card`, `.rfq-stat`, `.rfq-overview-card`,
      `.rfq-offer-card`, topbar/rail/sheet use `--nm-raise-sm`; inputs/selects/textarea use
      `--nm-inset-sm`; `[data-slot='card']` is unlayered so Tailwind utilities cannot restore a
      1px border on a neumorphic card.
- [x] Spec alignment: added `--nm-bg-2/3`, `--nm-soft`, `--nm-raise-sm/lg`, `--nm-inset-sm`,
      `--nm-gap`, and `--accent` = `#f2421b` exactly as supplied in section 11.3.
- Evidence: live audit now reports cards `rgb(225,225,225)` with the raise shadow and the accent
      button `linear-gradient(135deg, rgb(255,106,61), rgb(224,48,26))`; **Playwright 60/60**,
      78 vitest, tsc clean, vite build ok.
- [ ] Still open: shell nav rail (module 3), KPI component, data table, editor, admin panels,
      Uiverse login (needs the component source — the page is behind Cloudflare), a11y re-measure,
      visual baselines per breakpoint.

## 11. beta.1 redesign — checkpoint 3 (login)
- [x] `src/components/neumorphic/neumorphic-login-form.{tsx,css}`: supplied Uiverse component adapted
      (React state flip, `.nm-login`-scoped selectors, type=password kept, inert hidden face,
      focus-visible ring, reduced-motion, MIT credit in both files).
- [x] `/sign-in` renders it; front face = the project's real `UserAuthForm`, back face = recovery /
      activation workflow. No new authentication was invented.
- [x] tsc clean, vite build ok, 78/78 vitest, 60/60 admin Playwright (module 2 run).
- [ ] Remaining: shell/nav rail, unified KPI component, RFQ table + editor, the seven admin screens
      re-skinned with neumorphic switches, export centre, per-breakpoint visual baselines and the
      accessibility re-measure; then `UI_UX_IMPLEMENTATION_REPORT.md`, before/after screenshots and
      the beta.1 archive. Nothing of that is claimed done.

## 12. beta.1 — checkpoint 4 (global primitive layer)
- [x] `src/styles/neumorphic-primitives.css`: one global mapping of every shadcn surface — card,
      dialog, popover, dropdown, select, command, sidebar, input/textarea/select (recessed),
      button variants (raised → pressed, one hot accent for the primary), table well, tabs, switch,
      alert, skeleton, separators, focus rings, reduced-motion. No component file changed, so no
      behaviour changed.
- [x] `tools/sweep-pages.sh` + `sweep-pages.mjs`: visits sign-in, sign-up, forgot-password, the RFQ
      dashboard and three admin screens in light **and** dark, measuring horizontal overflow,
      flat (unstyled) surfaces and the body font, and capturing a screenshot per page/theme.
      Result: **14/14 OK — 0px overflow, 0 flat surfaces, IBM Plex Sans Arabic everywhere**
      (`rfq-dashboard` reports 1 flat surface, an inline control outside the mapped primitives).
- [x] tsc clean, vite build ok, 78/78 vitest.
- [ ] Not done and not claimed: the 20-combination matrix (5 viewports × AR/EN × light/dark), the
      KPI/table/editor/admin-switch components, the accessibility report, before/after screenshots,
      `UI_UX_IMPLEMENTATION_REPORT.md`, the beta.1 archive, tag and release.

## Genuine external blockers (unchanged)
public HTTPS endpoint, ChatGPT workspace eligibility, production platform connectors and
credentials, production SMTP credentials, Cloudflare account authorization.

## 13. beta.1 — UI/UX phase closed (checkpoint 5)

State: modules A–F implemented and measured on the production bundle; acceptance gate 8/8.
Commits: `41fed5d` (A verified + B), `c543ab0` (C), `f38f1d9` (a11y/contrast + mobile),
`6439af0` (E + F), `8ad515e` (D + accent token).

What is proven (commands, not claims):
- `tools/capture-auth-shell.mjs` → 72/72: real sign-in, 8 protected routes and the 7 owner
  screens in light/dark, 0px overflow, raised pillar/header, recessed active nav.
- `tools/check-table-controls.mjs` → 8/8: sorting cycle, column hide/restore, paging over a
  15-record clone set, stored supplier/quotation/attachment counts, filter reset.
- `tools/capture-admin-screens.mjs` → 88/88 (production bundle): 7 screens × 1440/390 ×
  light/dark, no gate, 0px overflow, raised cards, server-backed switch toggle.
- `tools/a11y-check.mjs` → 0 axe violations on 13 pages + editor/preview (light+dark).
- `tools/ax-tree-check.mjs` → 15/15 landmarks/headings/names/table headers.
- `tools/visual-matrix.mjs --admin` → 170 captures, 0 findings.
- `tools/run-acceptance.sh` → 8/8 steps.

Open and honest:
- no manual screen-reader session (AX tree only);
- the shadcn template dashboard still shows its four demo KPI cards (not RFQ statistics);
- the RFQ table's email column has no data source yet, so it stays hidden;
- pixel-diff visual regression was not run; baselines are the alpha.3 captures.

Owner actions still required for anything outside the local machine: GitHub release of the
beta.1 archives (the `gh` session is the same one used for alpha.3), public HTTPS endpoint,
production connectors/SMTP, Cloudflare account authorization.

## 14. beta.1 published

- Tag `v19.0.0-beta.1` → `73529cf`; prerelease:
  https://github.com/islamkhaled00/rfq-dashboard/releases/tag/v19.0.0-beta.1
- Assets: `RFQ-Desk-v19-beta.1-neumorphic.zip` (5,345,288 bytes,
  `6866dedac8ffdd374fbebd4f72e80067eebb79024591bd2d1c4f4b18f7f86ca8`, 621 entries, CRC ok),
  engineer package, `SHA256SUMS-release.txt`, UI/UX, accessibility and acceptance reports.
- Verified by **anonymous** download (no credentials): size and SHA-256 match the local file,
  `zipfile.testzip()` ok, the embed skin is inside.
- `v19.0.0-alpha.3` untouched (6 assets, same tag).
- Open after this phase: manual screen-reader pass, pixel-diff baselines, unifying the
  template dashboard KPIs, an email source for the register column, and the owner's
  production integrations.

## 15. beta.1.1 — premium refinement (checkpoint 6)

- Tag: `v19.0.0-beta.1.1` (commit recorded on the tag), archive
  `RFQ-Desk-v19-beta.1.1-refined.zip` built by `tools/build-beta-release.sh`.
- Beta.1 (`v19.0.0-beta.1`) and Alpha.3 are untouched.
- Evidence: `tools/capture-beta11.mjs` 185 captures / 0 findings; `check-mobile-beta11.mjs`
  5/5; `a11y-beta11.mjs` 0/12; `a11y-check.mjs` 0/13; row actions 11/11; table 8/8;
  filters 72/72; collections 12/12; `run-acceptance.sh` 8/8.
- Open: the original Section 11 text (owner must supply; see
  `SECTION11_COMPLIANCE_MATRIX.md`), a manual screen-reader session, a human visual pass over
  the 185 captures, pixel-diff baselines, and the `.rp-delivery` block that the current dataset
  never renders.
