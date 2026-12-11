# Authentication and authorization contract

Three independent layers. None of them trusts the others for data.

## 1. Owner gateway (Cloudflare Worker + D1) — control plane

Base URL: the gateway host the owner deploys (workers.dev or a custom domain).

| Endpoint | Method | Who | Body / notes |
|---|---|---|---|
| `/health` | GET | anyone | `{ok, service, controls}` — stays reachable during a kill switch |
| `/v1/verify` | POST | the bridge | `{token, scope?}` → `200 {ok:true, client:{id,kind,scopes,platforms}, exp}` |
| `/v1/clients` | GET/POST | owner only | issue a client (`name`, `kind`, `scopes`, `platforms`, `expires_in_hours`, `rate_limit`) |
| `/v1/clients/{id}/revoke` | POST | owner only | `{id, revoked:true}` — immediate |
| `/v1/clients/{id}/enable` | POST | owner only | `{enabled: boolean}` |
| `/v1/controls` | GET/POST | owner only | keys: `kill_switch`, `enable_gateway`, `enable_mcp`, `enable_chatgpt`, `enable_hermes`, `enable_platforms` |
| `/v1/audit` | GET | owner only | last 200 decisions, including refusals |
| `/v1/recovery` | POST | owner only | creates a single-use recovery code, valid 15 minutes |
| `/v1/recover` | POST | anyone with the code | `{code}` → clears `kill_switch`, re-enables the gateway and MCP; the code cannot be replayed |

Owner authentication is `Authorization: Bearer <OWNER_TOKEN>`, a Worker secret set with
`wrangler secret put OWNER_TOKEN`. It is never shipped to a client and never appears in a package.

Failure modes you must handle: `401 owner_authentication_required`, `401 invalid_token`,
`401 revoked_or_disabled`, `403 missing_scope`, `503 kill_switch_active`.

## 2. Owner bridge (MCP + owner REST) — data plane

- MCP transport: `POST /mcp` (streamable HTTP), bearer token in `Authorization`.
- Owner REST: `/api/ai/*`, cookie-scoped to `/api/ai`, requires `Origin: <exact ui origin>` and
  `X-RFQ-Review: 1` on every mutation.
- OAuth 2.1: authorization code + **PKCE S256**, discovery at
  `/.well-known/oauth-authorization-server` and `/.well-known/oauth-protected-resource`,
  owner consent required (`owner_consent_required` if the owner is not signed in),
  refresh-token rotation and `POST /revoke`.

A tool call is refused unless all of these hold, server-side:

1. the gateway is enabled and the global kill switch is off,
2. the token is unrevoked, unexpired and the client is enabled,
3. the client holds `mcp.access`,
4. the client holds the tool's own scope,
5. the client is under its rate limit,
6. the tool's control key (e.g. `enable_email`, `enable_publish`) is on.

Every decision, allowed or refused, is written to the bridge audit log **before** the call returns.

## 3. Credential kinds

`owner`, `engineer`, `chatgpt`, `hermes`, `employee`, `reporting`, `platform`.
Kinds gate cross-cutting switches (`enable_chatgpt`, `enable_hermes`) and sensitive operations:
a full database backup (`download_backup`) is refused with `backup_owner_only` unless the kind is
`owner` (or the legacy owner-issued agent key).

## 4. Scope catalogue

| Scope | Grants |
|---|---|
| `dashboard.read` | dashboard counters, published links |
| `rfq.read` / `rfq.create` / `rfq.update` / `rfq.approve` | drafts: read, create, edit, approve a revision |
| `rfq.publish` / `rfq.unpublish` | publish / withdraw (requires a configured connector) |
| `rfq.delete` / `rfq.restore` | soft delete / restore |
| `sectors.read` / `sectors.write` | sector listing and management |
| `attachments.read` / `attachments.write` / `attachments.delete` | attachment bytes |
| `suppliers.read` / `customers.read` | supplier and buyer directories |
| `quotations.read` | quotations received |
| `mail.read` / `mail.approve` / `mail.send` / `mail.hold` | email lifecycle |
| `reports.read` / `reports.export` / `data.export` | reports, CSV/JSON/ZIP/XLSX/PDF export |
| `backup.download` | full SQLite backup (owner kind only) |
| `platforms.read` / `platforms.sync` | platform registry and synchronisation |
| `audit.read` | audit log |
| `mcp.access` | mandatory for every MCP client |

`./generated/tools.json` is the authoritative mapping tool → scope for this build.

## 5. Token handling rules for engineers

- Store the token in the OS credential store or an environment variable the process owner controls.
- Never log it, never put it in a URL, never commit it, never send it to the platform.
- Treat `401` as "stop", not as "retry with the same token".
- Rotate by asking the owner; there is no self-service rotation.
