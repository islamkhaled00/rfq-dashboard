# IMPLEMENTATION_STATUS — RFQ Desk v19

**Baseline:** v18.0.0 (`59e2272`) · **This build:** v19.0.0 · Section 11 (UI/UX) excluded on request.

## v19.0.0-alpha.2 — functional wave (this build)

### Completed and tested now
- **OAuth 2.1 + PKCE**: discovery (`/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource`), dynamic registration (`/api/ai/oauth/register`, https/loopback redirect rules), authorize with owner consent, code exchange with S256 verification, access+refresh tokens (opaque, hashed), rotation, revocation, audience binding. `ai_bridge/test_oauth.py` 4/4 (full flow, PKCE failure, code reuse, redirect mismatch, owner-consent requirement).
- **MCP accepts OAuth access tokens** in addition to owner-issued client credentials; scopes enforced per tool; denials audited.
- **Connector framework**: capability routing, explicit `503 integration_unavailable` when no connector exists, per-platform operation history; never fabricates success (`test_modules.py`).
- **Email engine**: states draft→pending_approval→approved→queued→sending→sent→delivered/failed with hold/cancel; test provider and SMTP adapter; provider failures reported as `failed`; duplicate prevention via unique dedupe hash (`409 duplicate_email`) — 2 tests.
- **Suppliers / quotations**: suppliers, contacts (unique email), dispatch recipients, quotations, and counts computed **only** from stored records (no fabricated numbers) — 1 test.
- **Controls / credentials / platforms / recovery** from the previous wave remain green (11 tests).
- Regression: 25 backend tests OK; frontend 78 vitest unchanged (not rebuilt in this phase).

### Not implemented in alpha.2
- **Administrative React screens** (Control Center, API Key Center, AI Integration Center, Platform Manager, Email Center). Endpoints exist; screens are not built.
- **MCP tools for connectors/email/suppliers** (routes exist; tool wrappers not exposed).
- **Attachment binaries in ZIP** — still browser-local; no server bytes.
- **Cloudflare Workers deployment code** — docs only, not written.
- **Engineer package bundle** (`ENGINEER_INTEGRATION_GUIDE.md` exists; OpenAPI export and mock bundle not assembled).
- Public HTTPS + real ChatGPT authorization: external blockers.

## v19 additions — done and tested

| Area | Evidence |
|---|---|
| Credential kinds (owner/engineer/chatgpt/hermes/employee/reporting/platform) with per-kind gating | `ai_bridge/test_gateway.py::V19Tests` |
| Enable/disable credentials (not only revoke) + `POST /api/ai/clients/{id}/enable` | `V19Tests` |
| Per-client rate limits + request/failure counters + `/api/ai/usage` | `V19Tests.test_per_client_rate_limit_and_usage` |
| 13 owner controls incl. gateway/MCP/platforms/create switches | `gateway.CONTROLS` |
| Break-glass recovery code (hashed, 15 min, single use) clears kill switch | `V19Tests.test_recovery_code_restores_service` |
| Platform registry with SSRF guard (HTTPS 443/8443, no loopback/private/metadata/userinfo) | `ai_bridge/test_platforms.py::test_ssrf_rules` |
| Platform test endpoint that never fakes a connection (`tested:false`) | `test_platforms.py::test_registry_lifecycle_and_no_fake_connection` |
| Connector contract SDK + clearly-labelled mock (`X-RFQ-Mock: true`) | `connector_sdk/` |
| Guides: engineer, owner controls, ChatGPT, deployment | `docs/*.md` |
| v18 regression: 78 vitest, 11 gateway/platform, 6 central, 4 export, 7 real MCP | re-run in this wave |

## v19 still missing
- **OAuth 2.1 / PKCE / discovery / dynamic registration** for native ChatGPT — documented, not built.
- **Admin UI** (Control Center, API Key Center, Integrations, Platforms) — excluded with section 11.
- **Email provider** (SMTP/services) and the email state machine.
- **Supplier / customer / quotation registries** (counts remain RFQ record fields).
- **Attachment binaries** in ZIP (browser-local; server holds no bytes).
- **Publish/unpublish/sync tools** — require connectors that do not exist.
- **Cloudflare Workers deployment** — sketch only; no account, DNS, or token was used.

---

# IMPLEMENTATION_STATUS — RFQ Desk v18 (gateway wave)

**Built from:** `versions/v18-gateway` (copy of the accepted v17 build; v14/v16/v17 untouched).
**Date:** 2026-12-11 · **Version string:** `18.0.0`

## 1. Done and verified in this build

| Area | What exists | Evidence |
|---|---|---|
| Master Excel export | `RFQ_Master_Report.xlsx` with the exact 12 columns in order, clickable hyperlinks only for verified URLs, frozen header, autofilter, RTL/LTR, formula-injection guarding, “Not provided” for missing values | `qa/v18-export-checks.json` (4/4), `qa/v18-master.xlsx` reopened with ExcelJS |
| Export & backup centre | XLSX / CSV / JSON / ZIP with `manifest.json` + `manifest.sha256` + per-file SHA-256, filters (platform/sector/status) | same file; ZIP signature and manifest asserted |
| Scoped client credentials | Create / rotate / revoke, expiry, per-tool scopes, `mcp.access` requirement, SHA-256 hashed storage | `ai_bridge/test_gateway.py` 6/6; `qa/gateway-checks.json` |
| Owner gateway API | `/api/ai/clients`, `/clients/{id}/rotate`, `/clients/{id}/revoke`, `/api/ai/controls`, `/api/ai/audit`, `/api/ai/openapi` | `qa/gateway-checks.json` |
| MCP scope enforcement | 14 tools, per-tool scope map, denial audited, rate limit 120/min, kill switch blocks the surface, revoked token rejected | `qa/gateway-checks.json` 7/7 with a real MCP client |
| Owner controls | kill switch + 8 feature switches, enforced server-side before any tool runs | `qa/gateway-checks.json` |
| Audit trail | every tool call recorded with client, tool, scope, ok/fail, detail | `qa/gateway-checks.json` |
| OpenAPI | `GET /api/ai/openapi` → OpenAPI 3.1 with paths, scopes list, MCP tool map | `qa/gateway-checks.json` |
| Frontend | Export centre inside Reports; delivery outcomes strip; existing approvals/notifications unchanged | `qa/v18-export-checks.json` |
| Regressions | 78 frontend unit tests, 6 central backend tests, 6 gateway tests, backend smoke | all green |

Test commands:

```bash
python -m unittest ai_bridge.test_gateway ai_bridge.test_central -v
python -m ai_bridge.check_backend
python tools/check-gateway.py           # real MCP scopes/revocation/kill switch/audit
node tools/check-v18-export.mjs         # real XLSX/CSV/ZIP downloads
node node_modules/vitest/vitest.mjs run --config vitest.rfq.config.ts
```

## 2. Partially implemented (real, but not the full spec)

- **MCP tool surface:** 14 of the ~45 requested tools exist and are enforced. Missing handlers:
  `list_platforms`(full catalogue), `list_suppliers`, `list_customers`, `list_quotations`,
  `get_email_status`, attachment upload/download/delete, sector CRUD, every `mail.*`,
  `generate_report`, `export_pdf`, `export_archive`, `download_backup`,
  `sync_platform`, `sync_all_platforms`, `test_platform_connection`,
  `publish_rfq`, `unpublish_rfq`.
  They need data or connectors that do not exist in this repository yet.
- **Master Excel:** “Email Status”, “Suppliers Count” and “Published Link” read optional connector
  fields and print **Not provided** until a connector supplies them. The columns, order, filters and
  format are complete.
- **Export ZIP:** includes records JSON, links CSV, manifest and checksums. Binary attachments and
  product images are **not** bundled because their bytes live in the browser store, not the server;
  the manifest lists them by name/size/SHA-256 when present.
- **Frontend pages for the gateway:** the API exists and is tested; the dashboard UI for
  “AI Integrations” and “Owner Control Center” is not built yet (only the export centre was added
  in this wave). The owner still manages clients with an HTTP call until that screen lands.

## 3. Blocked — cannot be completed inside this repository

| Item | Why it is blocked |
|---|---|
| Native ChatGPT / Apps SDK connection | Requires a **public HTTPS** endpoint with OAuth 2.1; this app is loopback-only by design. No tunnel, domain, or OpenAI workspace access was provided, and creating a public endpoint needs separate approval. |
| Engineer platform connectors (14 platforms) | No endpoints, credentials, or API documentation from the platform provider. Publishing/withdrawing/sync cannot be implemented or tested, so they are **not exposed as tools** (no fake success). |
| Email hold/approve/send | No mail provider or mailbox integration exists; `Email Status` stays “Not provided”. |
| Suppliers / customers / quotations as first-class data | The current store keeps quotation counts inside RFQ records only; there is no supplier/customer registry to read. |
| Free-tier remote gateway (Cloudflare Workers) | Deployment requires an account, DNS and credentials; not performed. |
| Live platform acceptance (publish/unpublish) | Explicitly prohibited without owner authorisation and staging access. |

None of the blocked items is claimed as working anywhere in the UI or in this document.

## 4. Security posture in this build

- Client tokens are random, returned once, stored only as SHA-256; revocation is immediate.
- Every MCP request: Host check → credential check → kill switch → rate limit → per-tool scope →
  audit. Denials are audited before the error is returned.
- Owner session remains a separate httpOnly cookie; a client bearer token can never act as the owner.
- Master workbook and CSV neutralise formula injection (`= + - @`); ZIP entries carry checksums.
- No shell, SQL, filesystem or platform-admin capability is exposed through MCP.

## 5. External dependencies still required from the engineer

1. Connector contract implementation (see `docs/PLATFORM-CONTRACT.md`).
2. Read endpoints for suppliers / quotations / email status, or confirmation that they stay “Not provided”.
3. Attachment byte access (or a signed download URL) so the ZIP bundle can include binaries.
4. A public HTTPS deployment for the MCP endpoint if ChatGPT must connect directly.
