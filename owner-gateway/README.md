# Owner-controlled gateway (Cloudflare Worker)

Control plane only: credentials, scopes, activation, kill switch, audit.
No RFQ, customer, supplier or attachment data is stored here.

## Files
- `worker.js` — ESM Worker: `create/verify` client tokens (HMAC-SHA256), D1-backed clients,
  controls, audit, recovery. Exports `signToken`/`verifyToken` for tests.
- `owner-console.js` — the self-contained console page (`STYLE`, inline `SCRIPT`, CSP headers,
  consent page). RC.2-D adds the Backup & recovery and Server management panels here.
- `console-api.js` — RC.2-D server side: origin/SSRF validation, the owner-service bridge client,
  the backup proxy, the server registry, configuration history and credential revocations.
- `schema.sql` — D1 tables (`settings`, `clients`, `audit`, `recovery`).
- `wrangler.toml` — binding + vars; secrets are **not** in the file.
- `worker.test.mjs` — `node --test` suite against an in-memory SQLite shim (4/4 passing).
- `test_console_modules.mjs` — `node --test` for the console modules against a real local HTTP
  bridge (32 checks: origin rules, Cairo ranges, platform registry, backups, confirmations,
  registry/switch, RFQ administration, approvals, kill switch, credential grants, page shape).
- `test_remote_admin_bridge.mjs` — starts the real `python -m ai_bridge` on loopback with synthetic
  data and prints the measured owner-session / service-credential status of every operation in
  `docs/rc2/REMOTE_ADMIN_MATRIX.md`.
- `console-browser-check.mjs` / `console-modules-browser-check.mjs` — real Chromium checks
  (Playwright for the original page; the module check needs only an installed Chrome/Edge and
  drives it over CDP). `REAL_BRIDGE=1` points the module check at the real `ai_bridge`.

## Local run
```bash
cd owner-gateway
node --test worker.test.mjs          # no Cloudflare account needed
npx wrangler d1 execute rfq-owner-gateway --local --file=./schema.sql
npx wrangler dev                      # local Worker with D1 binding
```
`wrangler dev` requires installing Wrangler (a dev dependency) — not installed in this repo.

## Deploy (needs the owner's Cloudflare account)
```bash
npx wrangler d1 create rfq-owner-gateway     # put the id in wrangler.toml
npx wrangler d1 execute rfq-owner-gateway --remote --file=./schema.sql
npx wrangler secret put OWNER_TOKEN
npx wrangler secret put SIGNING_KEY
npx wrangler deploy
```

## API notes

`GET /v1/clients` returns each row as `clientSummary()`: `scopes` and `platforms` are always
arrays, canonicalised, with no credential material. D1 stores both columns as TEXT, so the route
normalises at the boundary (`readList` / `readPlatforms`); a NULL, truncated or non-JSON value is
returned as `[]`, which is what stops a damaged row from being read as a grant. The same helpers
back `/v1/verify` and the OAuth transaction, and the owner console renders an empty grant rather
than failing.

- `GET /health`
- `POST /v1/clients` (owner) → returns the token **once**
- `GET /v1/clients`, `POST /v1/clients/{id}/revoke`, `POST /v1/clients/{id}/enable`
- `GET|POST /v1/controls` (`kill_switch`, `enable_gateway`, `enable_mcp`, `enable_chatgpt`, `enable_hermes`, `enable_platforms`)
- `POST /v1/verify` (engineer backend) → `{ok, client, exp}`; 503 when the kill switch is on
- `GET /v1/audit`, `POST /v1/recovery` (owner) → single-use code, `POST /v1/recover` (code only)

## Kill switch

With `kill_switch` on, ordinary client operations are refused with `503 kill_switch_active`:
`/v1/verify`, `/v1/authorize`, `/v1/oauth/*`, `/v1/approvals/*`, `/v1/ratelimit`. A service
credential does not change that.

The owner keeps control of his own gateway. Reachable while the switch is on: the console page,
`/v1/owner/login`, `/v1/owner/session`, `/owner/consent`, `/v1/recovery` and `/v1/recover`, plus
the administration routes `/v1/clients*`, `/v1/controls`, `/v1/audit`. Path alone is never the
authorization: those administration routes still require the Owner Master credential or a live
admin session cookie (and CSRF for mutations), so an unauthenticated caller gets
`401 owner_authentication_required`, not access. Recovery uses the owner's own single-use recovery
code and never touches the engineer backend.

## RC.2-D console modules

Two panels in the same independent page. Both are control plane; the Worker still stores **no**
RFQ, customer, supplier or attachment content. Every backup operation happens at the engineer
bridge, which the Worker calls over HTTPS with its own owner-service credential.

### Environment

| Variable | Meaning |
|---|---|
| `OWNER_SERVICE_KEY` | Secret the Worker presents to the bridge as `x-owner-service-key`. Must be ≥24 chars and different from `OWNER_TOKEN` and `VERIFY_SECRET`, or every module route answers `503 owner_service_credential_missing` / `..._must_be_distinct`. The engineer bridge must hold the same value in its own `OWNER_SERVICE_KEY`; that is what makes the routes answer, and a bridge without it answers `503 owner_service_unconfigured`. |
| `BRIDGE_ORIGIN` | The deployed bridge origin. A confirmed server switch writes `settings.bridge_origin`, which overrides this variable from then on (the consent callback reads the same resolved origin). |
| `ALLOW_DEVELOPMENT_ORIGINS` | `1` allows `http://127.0.0.1:<port>` as a registered origin so a local harness can exercise activation. Never set it in production; without it loopback is refused. |

### Bridge contract (all server-to-server, `x-owner-service-key`, `redirect: 'manual'`)

| Method + path | Purpose |
|---|---|
| `GET /api/ai/platforms` | Platform registry. The console picker is filled from this answer — there is no platform list in the page. |
| `GET /api/ai/backups` | Backup list (state, kind, platforms, range, size, sha256, expiry). |
| `POST /api/ai/backups` | Create. Body carries `kind`, `platforms` and a range with `preset`, `start_date`, `end_date`, `timezone: "Africa/Cairo"`, `utc_from`, `utc_to`. |
| `GET /api/ai/backups/{id}` | Live status/progress. |
| `POST /api/ai/backups/{id}/cancel` | Cancel (typed confirmation required). |
| `POST /api/ai/backups/{id}/verify` | Re-check the archive against its SHA-256. |
| `POST /api/ai/backups/{id}/download` | `{url, expires_at}`; the Worker refuses the link unless it stays on the active bridge origin (`/api/ai/...`), so a signed link cannot redirect the browser off-origin. |
| `POST /api/ai/backups/{id}/restore/preview` | Dry run; the preview is rendered before any restore control exists. |
| `POST /api/ai/backups/{id}/restore` | Restore (typed `RESTORE <id>` required). |
| `GET /api/ai/status` | Connectivity probe: TLS, `service`, `central_api_version`. |

### Server management

- **Origin validation is server-side** (`validateOrigin` + `resolvesToPrivate` in `console-api.js`).
  Refused: anything not `https` (except the explicit loopback harness), embedded credentials,
  a path/query/fragment, ports other than 443/8443, `localhost`/`.local`/`.internal`/`.invalid`
  names, every private, loopback, link-local, CGNAT, multicast and metadata range, and a name
  whose DNS-over-HTTPS answers land in those ranges. The page mirrors some of this for instant
  feedback; the Worker is the authority and re-validates on every registration and activation.
- Registering a candidate **sends nothing to it** — no credential, no probe.
- `probe` and `switch-preview` are unauthenticated GETs to `/api/ai/status`; the service
  credential is still never sent to a candidate before activation.
- Activation re-probes, requires a reachable bridge with `service === 'rfq-ai-bridge'` and a
  version that is not older/unsupported, then needs the typed phrase `SWITCH TO <host>`.
- The old origin is retired and its credential fingerprint is recorded as revoked **before** the
  new origin becomes active. D1 keeps `bridge_servers`, `bridge_config_history` and
  `bridge_credentials` (fingerprints only, never the secret), created lazily with
  `CREATE TABLE IF NOT EXISTS` so both fresh and migrated databases work.
- Revoking the active credential from the console is refused (`cannot_revoke_active_credential`).

### Africa/Cairo dates

Presets (`today`, `7d`, `30d`, `current_month`, `previous_month`, `current_year`, `custom`)
resolve in `Africa/Cairo` on the Worker (`rangeBounds`), and the request carries explicit UTC
instants so the browser and the bridge cannot disagree across a DST boundary. The page shows both
the Cairo range and a UTC note.

### Verification (this repository)

```bash
cd owner-gateway
node --test worker.test.mjs                    # 4/4 — in-memory D1 (schema + migrations)
node --test test_console_modules.mjs           # 32/32 — real local bridge over HTTP
node --test test-normalisation.mjs             # 1/1
node test_remote_admin_bridge.mjs              # 21 measured operations against the real ai_bridge
node console-modules-browser-check.mjs         # real Chrome/Edge over CDP, no Playwright
REAL_BRIDGE=1 node console-modules-browser-check.mjs   # same page, real python bridge
```

`test_remote_admin_bridge.mjs` and `REAL_BRIDGE=1` need a Python interpreter with the bridge's
dependencies (`python -c "import fastapi, uvicorn"`): they start `python -m ai_bridge` on loopback
with a throw-away data directory. Nothing is sent to a production bridge, Cloudflare, real email or
a real publication connector.

## RC.2-D completion — remote administration

`docs/rc2/REMOTE_ADMIN_MATRIX.md` is the endpoint-by-endpoint matrix: operation, route with
`file:line`, method, scope, console status, and the status codes measured on a real bridge. Read it
before adding a control here.

### Wired in this unit

| Console route | Relays to | Notes |
|---|---|---|
| `GET /v1/owner/rfq` | `GET /api/ai/central/requests` | Search and filters (`q`, `status`, `target`, `sector`, `from`, `to`, `limit`) are applied **in the Worker** because the bridge route takes no query parameters; the answer says `filtered_by: "worker"`. |
| `POST /v1/owner/rfq` | `POST /api/ai/central/draft` | `201` create (revision 0) / `200` edit. The Worker builds exactly the fields `central.validate_record` accepts and refuses unknown platforms, missing fields, over-long fields and active HTML before calling the bridge. |
| `DELETE /v1/owner/rfq/{id}` | — | `501 bridge_endpoint_missing`: the bridge has no delete route, so the page disables the button. |
| `GET /v1/owner/approvals`, `POST /v1/owner/approvals/decide` | Worker D1 `approvals` | Approve or reject a sensitive operation once; a replay answers `409 approval_already_decided`. |
| `GET /v1/owner/platforms` | `GET /api/ai/platforms` | One registry fills the backup picker, the credential grant picker and the RFQ target picker. |
| `GET|POST /v1/controls` | Worker D1 `settings` | Kill switch (typed `ARM KILL SWITCH`), ChatGPT, Hermes, MCP, gateway and platform-connector access. |
| `GET|POST /v1/clients`, `…/{id}/{revoke,enable,platforms,rotate}` | Worker D1 `clients` | Credential create (secret shown once), grant edit, rotate, revoke. |

### Honest refusal, never a false success

The bridge's service-credential surface is nine routes (`/api/ai/platforms` and `/api/ai/backups*`).
Every CRM route it publishes is owner-session only, so a service call answers
`404 not_found: no owner service route for <path>` (`ai_bridge/server.py:1765-1769`). The console
relays that text and shows it; it never turns a 4xx/5xx into a success notice. The operations that
need a bridge-side route (RFQ listing/creation/editing reachability, deletion, publishing, Excel
export, suppliers, quotations, sector resource, email controls, attachments, bridge activity) are
listed verbatim with the route and scope they need in section 3 of the matrix.

### Kill switch and the owner's own console

While the switch is armed every client operation answers `503 kill_switch_active`
(`killSwitchVerdict`), and the console, owner sign-in, recovery and the administrative routes stay
reachable — always behind owner authentication, never behind the path alone.

### Verification (this repository)

`worker.runtime.test.mjs` and `ai_bridge/test_owner_gateway.py` (44 tests) need a real
`wrangler dev` + local D1:

```bash
bash owner-gateway/run-runtime-checks.sh       # 5/5 against workerd
python -m unittest ai_bridge.test_owner_gateway  # 44 tests, needs wrangler installed
```

Wrangler is declared as a dev dependency but is **not** vendored in this repo; install it in
`owner-gateway/` before the two runtime legs. The browser check can also target a running Worker:
`GATEWAY_BASE=http://127.0.0.1:8799 GATEWAY_OWNER_TOKEN=... node console-modules-browser-check.mjs`.

## Engineer backend contract
The engineer server calls `POST /v1/verify` with `{token, scope}` before **every** privileged
operation and **fails closed** if the gateway is unreachable. There is no decision cache: the
approved architecture requires a direct authoritative check per protected request, so a revocation
or kill switch applies to the very next call. Tokens are short-lived (`TOKEN_TTL_SECONDS`) and
carry `clientId.exp.jti.fam.sig`, which is what makes individual, family and client-wide
revocation immediate.

## Honest limits
- An engineer with root on the hosting server can bypass any remote check by editing code or the DB.
  This gateway controls integration permissions, not server administration.
- Deployment to the owner's account requires account authorization and was **not** performed.
