# CHECKPOINT — resume here

Verified state: branch `v19`, commit `79743b0` + this commit (Task 1 complete).
**Task 1 (seven admin screens) is DONE and browser-tested** against a live bridge
(8798) and vite (8788); 52 Playwright assertions across 6 files.
Backend green: 31/31 unittest, 78/78 vitest, tsc -b clean.
Next unfinished task **Task 2: MCP tool coverage** (see below). Nothing else in
Task 1 remains.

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

## 2. MCP tool coverage — 34 tools registered; still missing
- [x] create_rfq, update_rfq, delete_rfq (soft), restore_rfq, add_supplier, add_quotation,
      approve_email, send_email, publish_rfq (503), sync_platform (503)
- [ ] approve_rfq UI-level approval tool, unpublish_rfq, sector tools, attachments (upload/download/delete),
      export_* (excel/csv/json/pdf/archive), download_backup, generate_report, get_dashboard_stats,
      search_suppliers, get_quotation, get_email_delivery_report, sync_all_platforms
- create_rfq, update_rfq, approve_rfq, unpublish_rfq, delete_rfq, restore_rfq
- sync_all_platforms, export_*, generate_report, download_backup
- get_attachments, upload_attachment, download_attachment, delete_attachment
- send_rfq_email, approve_email, resume_email_sending, cancel_email, get_email_delivery_report
- search_suppliers (search variant), get_quotation, get_dashboard_stats
(Existing: 25 tools registered; new ones need handlers over the same services.)

## 3. Owner-controlled Cloudflare Worker — DONE (local)
- [x] worker.js, schema.sql, wrangler.toml, README, worker.test.mjs (4/4 via `node --test`)
- [ ] `wrangler dev` run and remote deployment (needs Cloudflare account)

## 4. Binary attachment export
- IndexedDB reader in the browser export path (blobs → ZIP with relative paths + SHA-256)
- server endpoint for connector-hosted bytes
- byte-for-byte verification test (create binary → export → reopen ZIP → compare)

## 5. Engineer package
- `RFQ-Desk-Engineer-Integration-v19.zip` (OpenAPI json, connector_sdk, mock server,
  contracts, examples, tests, ENGINEER_INTEGRATION_GUIDE.md)

## 6. Docs to update after the above
IMPLEMENTATION_STATUS (per-requirement matrix with the five status categories),
SECURITY_REPORT.md, FUNCTIONAL_ACCEPTANCE_REPORT.md, CHATGPT_CONNECTION_GUIDE,
OWNER_CONTROL_GUIDE, DEPLOYMENT_GUIDE.

## 7. Release (only after the gate passes)
`v19.0.0-alpha.3` + `RFQ-Desk-v19-alpha.3-functional.zip` + engineer zip, SHA256 + CRC verified.

## Genuine external blockers (unchanged)
public HTTPS endpoint, ChatGPT workspace eligibility, production platform connectors and
credentials, production SMTP credentials, Cloudflare account authorization.
