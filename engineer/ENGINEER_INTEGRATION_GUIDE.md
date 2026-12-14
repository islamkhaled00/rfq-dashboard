# RFQ Desk v19 — Engineer Integration Guide

This package is everything an engineer needs to implement **one authorized initial platform
connection** against the RFQ Desk owner bridge. It contains no credentials, no private RFQ data
and no owner signing material.

> **The engineer-hosted server is the authoritative store.** Commercial records, attachments and
> backups stay on the engineer's machine. The owner bridge and the owner gateway only decide
> *who may do what*; they never hold the platform's commercial data.

## 1. What you are building

A **connector**: a small HTTPS service that speaks the platform's own API and exposes the RFQ Desk
connector contract in front of it. The bridge calls your connector; your connector calls the
platform. Capabilities you may implement (a platform that cannot support one simply omits it):

| Capability | Meaning |
|---|---|
| `list` | list requests visible to the authorized credential |
| `read` | read one request by id |
| `create` | create a request on the platform |
| `update` | edit a request (the platform may reject; that is a normal answer) |
| `approve` | record an approval decision (never publishes) |
| `publish` | publish an approved request and return its public URL |
| `unpublish` | withdraw a published request |
| `soft_delete` / `restore` | reversible deletion, never a hard delete |
| `sectors` | list platform sectors |
| `attachments` | upload/download binary attachments |
| `suppliers` / `customers` | supplier and buyer records |
| `quotations` | quotations received on a request |
| `email` | deliver RFQ emails through the platform |
| `sync` | reconcile local and platform state |
| `export` | platform-side export of the authorized data |

## 2. The three surfaces you will meet

1. **Owner bridge (MCP + owner REST)** — runs on the engineer machine, port 8791 by default.
   MCP endpoint `POST /mcp`, owner REST under `/api/ai/*`. This is where RFQ records live.
2. **Owner gateway (Cloudflare Worker + D1)** — the *control plane only*: issues and revokes
   client credentials, enforces scopes and the kill switch, and audits every decision.
   It never stores commercial data.
3. **Your connector** — HTTPS, reachable by the bridge, authenticated with a scope you are given.

```
owner UI ──► owner bridge (records, attachments, exports)
                 │  verify token
                 ▼
           owner gateway (/v1/verify)  ← credentials, scopes, kill switch, audit
                 ▲
                 │ issue/revoke
              owner (only)
```

## 3. Credentials you will be given

The owner creates, per client, in the Administrative Console → **API Keys**:

- a **one-time token** (shown once, never retrievable again),
- a **kind** (one of `owner`, `engineer`, `chatgpt`, `hermes`, `employee`, `reporting`, `platform`),
- an explicit **scope list**, optional platform restrictions, an expiry and a rate limit.

There is no self-service registration. If you lose the token, the owner rotates it; the old value
stops working immediately.

### Scope rules

- `mcp.access` is mandatory for any MCP client.
- Every MCP tool declares exactly one scope (see `generated/tools.json`); a call without that scope
  is refused with `403` and audited.
- Least privilege wins: request `rfq.read` before `rfq.update`, and never ask for `backup.download`
  or `rfq.publish` unless the task truly needs them. `backup.download` is owner-only in practice:
  the bridge refuses a full database copy for any non-owner credential kind.

## 4. Authentication contract

1. The owner gateway issues a bearer token bound to a client id, with an expiry claim.
2. The bridge verifies **every** request against the gateway (`POST /v1/verify` with
   `{token, scope}`); a gateway `401`/`403`/`503` fails the bridge call closed.
3. The gateway kill switch makes the data plane answer `503 kill_switch_active` while `/health`
   and owner recovery stay reachable. Your connector must treat any non-2xx as "do nothing".
4. Revocation is immediate: the same token then returns `revoked_or_disabled`.

OAuth 2.1 (authorization code + PKCE S256, owner consent required, refresh rotation, revocation)
is documented in `contracts/auth-and-scopes.md`.

## 5. Connector call contract

The bridge calls your connector over HTTPS only, on port 443 or 8443, with a public hostname
(loopback, private ranges and metadata IPs are rejected before any request is made). Each call
carries the request payload described in `contracts/core-contracts.md` and must answer JSON.

Every response must be one of:

- `2xx` with the documented body,
- `4xx` with `{"error": "<code>", "detail": "..."}` for a decision you made,
- `5xx` only for a genuine failure on your side.

Never answer `2xx` for work you did not do. A "published" response without a real, public,
reachable URL is treated as a failed publish.

## 6. Published URL requirements

A `publish` response must contain `url` when — and only when — the platform really published the
request. Requirements: `https`, public host, no credentials in the URL, stable across refreshes,
and it must render the request for an anonymous visitor. If the platform publishes asynchronously,
answer `202` with a `pending` status and let `sync` discover the URL later; do not invent one.

## 7. Attachments

Bytes are moved as base64 in the contract. Constraints: slots `0..2`, languages `ar|en`,
Two paths. The MCP tool `upload_attachment` takes base64 inside a JSON body and is bounded by
the bridge's 256 KiB request limit (roughly 190 KiB of attachment) — use it for small files only.
Larger files use the dedicated transfer routes: a single-use ticket
(`POST /api/ai/attachments/tickets`), a streamed `application/octet-stream` upload
(`POST /api/ai/attachments/upload`) and an authorized download
(`GET /api/ai/attachments/blob/{rfq}/{lang}/{slot}`). The ceiling is `RFQ_ATTACHMENT_MAX_BYTES`,
26 MiB by default and configurable per deployment, with a per-client daily quota of
`RFQ_ATTACHMENT_DAILY_QUOTA` (200 MiB by default). SHA-256 is computed over the streamed bytes
and re-checked before the file is stored. Filenames are validated — the
bridge refuses separators, `..`, control characters, reserved device names and hidden files
instead of silently renaming them. Your connector must reject the same shapes.

## 8. Errors

Structured codes and the correct status mapping are in `contracts/errors-and-webhooks.md`.
The most important: `integration_unavailable` (no connector configured for that capability),
`email_not_approved` (an email cannot be sent before owner approval), `backup_owner_only`,
`unsafe_attachment_name`, `sha256_mismatch`, `kill_switch_active`.

## 9. Mock connector (development only)

`mock_connector/server.py` implements the whole contract in memory and prints a loud banner.
It is **never** to be registered as a production platform: it accepts any bearer token, stores
nothing durably and is not authorized to publish anything real.

```bash
python mock_connector/server.py --port 8899          # dev only
MOCK_BASE=http://127.0.0.1:8899 python tests/test_connector_contract.py
```

## 10. Integration test you must keep green

`tests/test_connector_contract.py` exercises: create → read → update → approve → publish (URL
checked as public https) → unpublish → soft delete → restore → sync → export, plus the refusal
paths (missing token, unknown id, publish without approval, unsafe attachment name).

Run it against your connector by pointing `MOCK_BASE` at your own service once your endpoints
match the contract. Your connector is acceptable only when that suite passes unmodified.

## 11. Deployment checklist

- [ ] Connector served over public HTTPS (443/8443), no credentials in the URL.
- [ ] Bearer token verification implemented; unknown/expired token → `401`.
- [ ] Every capability you do not support answered with `501`/`503 integration_unavailable`.
- [ ] Published URLs are real and public; unpublish actually withdraws them.
- [ ] Attachments validated as described in §7; digests recomputed on read.
- [ ] Structured errors only; no stack traces in responses.
- [ ] No owner credential, signing key or bridge token stored in your repository.
- [ ] `tests/test_connector_contract.py` passes unmodified.

## 12. Package contents

This RC.1 archive is the engineer-hosted half, and it is installable on its own. Start with
`INSTALL.md`; the contracts below describe what you implement.

```
INSTALL.md                          install, run, health-check, uninstall
manifest.json / VERSION.json        every file with size + SHA-256, plus the source commit
SHA256SUMS-engineer.txt             `sha256sum -c` compatible list

app/backend/ai_bridge/              the bridge: MCP + owner REST + SQLite store (source)
app/requirements.txt                Python dependency inventory (pinned)
app/frontend/                       frontend source, public build assets, lockfile, build config
db/schema.sql, db/init-db.py        schema snapshot; offline init and `--check`
scripts/                            install, start, health-check, smoke-test, build, backup,
                                    restore, verify-package
env/bridge.env.example              environment template, placeholders only
deploy/systemd/, deploy/nginx/      supervision units and the reverse-proxy example
docs/                               operations, troubleshooting, backup/restore, integration
                                    boundary, production proxy, security test report

ENGINEER_INTEGRATION_GUIDE.md       this guide
contracts/auth-and-scopes.md        OAuth 2.1, credential kinds, scope table, gateway /v1/verify
contracts/core-contracts.md         per-capability request/response bodies
contracts/errors-and-webhooks.md    error codes, statuses, webhook and sync contracts
generated/openapi.json              owner bridge API surface (paths + security)
generated/tools.json                every MCP tool with its scope (authoritative registry)
generated/scopes.json               scope list and platform capability list
generated/dependencies.json         Python pins + frontend dependency inventory
mock_connector/                     clearly labelled, non-production mock + README
tests/test_connector_contract.py    the acceptance suite for a connector
examples/platform-config.json       registration example (placeholders only)
examples/env.example                connector environment template (placeholders only)
connector_sdk/                      minimal SDK used by the mock and the contract test
```

Deliberately **not** in this archive: the owner gateway (`owner-gateway/worker.js`,
`schema.sql`, `migrations/`, `wrangler.toml`), owner credentials (`OWNER_TOKEN`,
`SIGNING_KEY`), any `.dev.vars`, any database, and any private RFQ data. The build refuses to
produce an archive that contains credential-shaped material; see
`docs/INTEGRATION-BOUNDARY.md` for what crosses between the two halves and what never does.

