# CHECKPOINT — resume here

Verified state: branch `v19`, local commit `5236c71` (34 MCP tools, central archive/restore),
backend 31/31 OK, vitest 78/78, tsc clean, owner-gateway 4/4 local.
Next unfinished task **Task 1: the seven admin screens** — nothing has been written for them yet.

Resume instructions:
1. Read `src/features/rfq/index.tsx` for routing/nav patterns and `central-shell.css` for tokens.
2. Build screens in `src/features/rfq/admin/`, one file each, calling the endpoints listed below.
3. After each screen: `node tools/check-admin-<name>.mjs` (Playwright) → then commit.
4. Do not start Task 2 until all seven screens pass their browser tests.

Owner endpoints already implemented and unit-tested:
`GET/POST /api/ai/controls`, `GET/POST /api/ai/clients`, `/api/ai/clients/{id}/rotate|revoke|enable`,
`GET /api/ai/usage`, `GET /api/ai/audit`, `GET /api/ai/openapi`, `POST /api/ai/recovery[?redeem=1]`,
`GET/POST /api/ai/platforms`, `/api/ai/platforms/{id}|enable|test`,
`GET/POST /api/ai/emails`, `/api/ai/emails/{id}|{action}`, `/api/ai/connectors/{id}[|{op}]`,
`GET/POST /api/ai/suppliers`, `/api/ai/suppliers/{id}/contacts`, `POST /api/ai/dispatches`,
`GET/POST /api/ai/quotations`, `GET /api/ai/counts`.

# REMAINING TASKS — alpha.3 (exact checklist, saved on interruption)

State at save time: backend green (31 unittest + 78 vitest + tsc). No admin screens yet.
Nothing below is claimed as done.

## 1. Administrative screens (React, existing design system, no neumorphic redesign)
- [ ] `src/features/rfq/admin/control-center.tsx` — read `GET /api/ai/controls`, toggle each key,
      re-fetch after every write, show real errors. Keys: kill_switch, enable_crm, enable_gateway,
      enable_mcp, enable_publish, enable_create, enable_edit, enable_delete, enable_email,
      enable_sync, enable_platforms, enable_chatgpt, enable_hermes.
- [ ] `admin/api-keys.tsx` — list/create/rotate/revoke/disable; kind selector (7 kinds);
      scope multi-select from `GET /api/ai/clients`; platforms; expiry; rate limit;
      usage from `GET /api/ai/usage`; one-time secret display.
- [ ] `admin/integrations.tsx` — ChatGPT vs Hermes vs generic client; OAuth metadata links;
      tool registry from `/api/ai/openapi`; last requests from `/api/ai/audit`;
      state machine: configured / authorization_required / disconnected / connected (only after a real OAuth token).
- [ ] `admin/platforms.tsx` — CRUD against `/api/ai/platforms`, capabilities multi-select,
      enable/disable, test (`tested:false` must render as "not tested"), sync history.
- [ ] `admin/emails.tsx` — list, create, approve/hold/queue/send/cancel, states + events from the engine.
- [ ] `admin/suppliers.tsx`, `admin/quotations.tsx` — directory, contacts, dispatch, quotations, comparison, counts.
- [ ] Navigation entries + routes behind the owner session.
- [ ] Playwright tests per screen against the real local server (`tools/check-admin-*.mjs`).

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
