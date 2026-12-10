# ENGINEER_INTEGRATION_GUIDE — RFQ Desk v19

## 1. Architecture
```
Owner browser ──httpOnly cookie──► RFQ Desk (engineer server, 127.0.0.1:8797/8798)
                                        │  store: SQLite (RFQs, clients, audit, controls, platforms)
                                        ├── MCP bridge  /mcp        (Bearer client token, scoped)
                                        └── Owner API   /api/ai/*   (owner cookie only)
Connector (engineer hosted, HTTPS) ◄──► platforms registry (id, api_base, auth, capabilities)
ChatGPT / Hermes ──HTTPS+MCP──► /mcp  (public deployment required; see DEPLOYMENT_GUIDE)
```

## 2. Master API authentication
- Owner UI: httpOnly session cookie minted by a single-use `owner-access.html` link.
- Integrations: `Authorization: Bearer <token>`; tokens are returned once and stored as SHA-256.
- Credential kinds: `owner`, `engineer`, `chatgpt`, `hermes`, `employee`, `reporting`, `platform`.
- Every request: Host check → token → `enabled` → expiry → kill switch → kind switch → rate limit →
  per-tool scope → audit. Denials are audited.
- The Owner Master credential must never be issued to an external client.

## 3. Permission mapping (14 MCP tools)
| Tool | Scope | Write |
|---|---|---|
| get_dashboard, get_published_links | dashboard.read | no |
| list_rfqs, get_rfq, search_rfqs | rfq.read | no |
| get_audit_logs | audit.read | no |
| get_platform_status | platforms.read | no |
| rfq_list_requests, rfq_list_drafts, rfq_get_draft | rfq.read | no |
| rfq_submit_request | rfq.create | yes |
| rfq_update_request, rfq_update_draft | rfq.update | yes |
| (not implemented) publish/unpublish/sync/attachments/email | — | — |

## 4. Platform endpoints the connector must expose
`GET /rfqs?cursor&limit`, `GET /rfqs/{id}`, `POST /rfqs`, `PATCH /rfqs/{id}` (with `revision`),
`POST /rfqs/{id}/approve`, `POST /rfqs/{id}/publish`, `POST /rfqs/{id}/unpublish`,
`DELETE /rfqs/{id}` (soft), `POST /rfqs/{id}/restore`, `GET /sectors`, `POST /attachments`,
`GET /attachments/{id}`, `GET /suppliers`, `GET /customers`, `GET /quotations`,
`POST /email/{id}/hold|approve|resume`, `GET /email/{id}/status`, `GET /rfqs/{id}/links`,
`GET /stats`, `POST /sync`, `GET /export`.

Rules: cursor pagination (`next_cursor`), idempotency via `Idempotency-Key` on POST,
`409 conflict` when `revision` is stale, error body `{error, code, request_id}`,
`Retry-After` on 429, signed webhooks (`X-RFQ-Signature: sha256=…` over raw body),
publication must return the **actual** `url` or `published:false` — never a guessed URL.

## 5. Publication URLs
`POST /rfqs/{id}/publish` → `{community_url, remote_id, published_at}`.
If the platform cannot return a URL, it must say so; the dashboard prints “Not provided”.

## 6. Email contract
`POST /email/{rfq}/hold|approve|resume|cancel`, `GET /email/{rfq}/status` →
`{state: draft|pending|approved|queued|sending|sent|failed|delivered|held|cancelled,
recipients:[{supplier_id,email}], events:[{at,event,detail}]}`.
No state may be reported without a provider event.

## 7. Staging checklist
1. Register the platform: `POST /api/ai/platforms` (HTTPS 443/8443 only; private IPs rejected).
2. Issue an `engineer` credential with only the scopes needed.
3. Point the connector at staging, run `POST /api/ai/platforms/{id}/test` (returns
   `tested:false` until a connector implementation exists).
4. Verify: list → read → create → publish → unpublish → soft delete → restore → sync.
5. Production: repeat with the production base URL, then enable only publish scopes.
