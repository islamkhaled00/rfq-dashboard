# IMPLEMENTATION_STATUS — RFQ Desk v19 (alpha.3 dev)

Status categories: **IT** implemented+tested · **INT** implemented, not fully tested ·
**PI** partial · **ECB** external connection blocked · **NI** not implemented.
This file reflects the actual source in `versions/v19-production`.

| Requirement | Status | Files | Tests |
|---|---|---|---|
| OAuth 2.1 + PKCE + discovery + rotation/revocation | IT | `ai_bridge/oauth.py`, `server.py` | `test_oauth.py` 4/4 (code flow, PKCE fail, reuse, owner consent) |
| Scoped client credentials, kinds, enable/disable, rate limits, usage | IT | `ai_bridge/gateway.py` | `test_gateway.py` 8/8 |
| Owner controls (13 keys) + kill switch + recovery code | IT | `gateway.py`, `/api/ai/controls`, `/api/ai/recovery` | `V19Tests` |
| Platform registry + SSRF guard (url-level) | IT | `ai_bridge/platforms.py` | `test_platforms.py` 2/2 |
| DNS-resolution / redirect / rebinding SSRF checks | **NI** | — | — |
| Connector framework + `integration_unavailable` | IT | `ai_bridge/connectors.py` | `test_modules.py` |
| Email engine (10 states, test+SMTP providers, dedupe) | IT | `ai_bridge/mailer.py` | `test_modules.py` 2/2 |
| Suppliers/contacts/dispatch/quotations + real counts | IT | `ai_bridge/directory.py` | `test_modules.py` |
| MCP tools (25 registered incl. 11 new) | INT | `server.py` | real MCP client in `test_bridge.py` |
| MCP write tools (create/update/approve/publish/delete/restore) | PI | `publish_rfq` returns 503 | — |
| Administrative React screens | **NI** | — | — |
| Owner-controlled Cloudflare Worker | **NI** | — | — |
| Binary attachments inside ZIP | **NI** | — | — |
| Engineer integration package zip | **NI** | — | — |
| Excel 12 columns + hyperlinks + injection guard | IT | `master-export.ts` | `check-v18-export.mjs` 4/4 |
| PDF export | PI | existing report path | — |
| Public HTTPS / ChatGPT authorization | ECB | — | — |
| Production connectors / SMTP | ECB | — | — |

Tests actually run in this wave: `python -m unittest ai_bridge.test_gateway test_modules test_oauth
test_platforms test_central test_bridge` → **31 OK**; `vitest` → **78 passed / 13 files**; `tsc -b` clean.

Exact remaining work is enumerated in `REMAINING_TASKS.md`. No alpha.3 archive was produced because
the functional gate (screens, Worker, attachments) is not satisfied.

