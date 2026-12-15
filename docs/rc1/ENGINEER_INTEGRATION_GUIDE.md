# RC.1 — Engineer integration guide (production, same-origin HTTPS)

Audience: the engineer who hosts the application (Python bridge + frontend) behind a reverse proxy.
The **owner** independently operates the Cloudflare Worker + D1 gateway that holds owner auth,
clients, grants, approvals and the kill switch.

This document is the RC.1 production companion to `engineer/ENGINEER_INTEGRATION_GUIDE.md`
(connector contracts, platform endpoints, tool table), `docs/security/PRODUCTION_PROXY.md` (nginx
example, proxy rules) and `docs/migration/OWNER_MIGRATION_RUNBOOK.md` §9 (the deployment sequence
that sets this environment). It does not repeat them; it records what must be true for RC.1, what
the code actually enforces, and what is still unknown.

Grounded in the code at this revision: `ai_bridge/server.py`, `ai_bridge/__main__.py`,
`ai_bridge/owngateway.py`, `ai_bridge/authz.py`, `ai_bridge/authn.py`, `ai_bridge/oauth.py`,
`ai_bridge/gateway.py`, `ai_bridge/netguard.py`, `ai_bridge/transfers.py`, `ai_bridge/approvals.py`.

Status: **preparation only.** No production hostname, certificate, account or secret exists in this
repository, and nothing here has been applied to a live host. Live OAuth/ChatGPT was never verified
(§5.6).

---

## 1. Required layout

```
                 HTTPS (TLS at the proxy)
browser / MCP client ─────────────────►  <DESK_ORIGIN>
                                          ├── /                     static UI (dist/)
                                          ├── /api/ai/*             ai_bridge 127.0.0.1:8798
                                          ├── /mcp                  ai_bridge 127.0.0.1:8798
                                          └── /.well-known/…        ai_bridge (required for OAuth discovery)

owner only:
browser ──────────────────────────────►  <WORKER_HOST>
                                          ├── /owner                owner console (never proxied to the bridge)
                                          ├── /v1/*                 owner + service API
                                          └── /health

bridge → Worker:  POST https://<WORKER_HOST>/v1/authorize   (x-service-key)
```

Hard rules:

- The UI is built **without** `VITE_BRIDGE_URL`; every call is same-origin (`/api/ai/...`) and the
  proxy decides where it goes (`docs/security/PRODUCTION_PROXY.md`).
- The bridge binds `127.0.0.1` only (`ai_bridge/__main__.py`, `uvicorn.run(host='127.0.0.1',
  proxy_headers=False)`). Never expose port 8798 directly.
- The owner console is served by the Worker origin. The proxy must not serve it, proxy it, or share a
  cookie scope with it.
- The two `/.well-known/` paths must reach the bridge if an MCP client is expected to discover it.
  They are **not** in the nginx example in `docs/security/PRODUCTION_PROXY.md`; add them.

### 1.1 REQUIRED INPUT (not determinable from this repository)

| # | Input | Why it is required | Safe default until supplied |
|---|---|---|---|
| 1 | Public hostname for the app (`<DESK_ORIGIN>`, HTTPS, no path, no trailing slash) | `--ui-origin`, `RFQ_PUBLIC_ORIGIN`, Worker `BRIDGE_ORIGIN`, cookie scope, OAuth redirects | none — do not deploy |
| 2 | TLS certificate source and renewal owner | HTTPS termination, HSTS | none |
| 3 | Reverse proxy product and version (nginx example given, not mandated) | directive syntax, buffering behaviour | nginx per PRODUCTION_PROXY.md |
| 4 | Worker origin (`<WORKER_HOST>`), `workers.dev` or custom domain | `OWNER_GATEWAY_URL` | none |
| 5 | Ports: bridge `8798`, UI served by the proxy on 443 | Host allow-list and `proxy_pass` | 8798/443 |
| 6 | `RFQ_ATTACHMENT_MAX_BYTES` and the proxy body limit agreed with the owner | 413s at the wrong layer look like data loss | 26 MiB default (`ai_bridge/transfers.py`), proxy `client_max_body_size 32m` |
| 7 | Daily attachment quota (`RFQ_ATTACHMENT_DAILY_QUOTA`) | disk exhaustion | 200 MiB default |
| 8 | Monitoring target (where alerts go) and who is paged | §8 | none — at minimum a manual daily check |
| 9 | Data directory (`--data-dir`) outside the repo, backed up | owner session, SQLite store, attachments | `/srv/rfq-data` per `docs/DEPLOYMENT_GUIDE.md` |
| 10 | Whether `/mcp` is exposed for RC.1 | §5.1; the UI does not need it | **not exposed until approved** |
| 11 | Per-client rate limit under `RATE_LIMIT_BACKEND=worker` | §7; the bridge's fallback cap is 60/min | set per client at the Worker |
| 12 | Cloudflare plan of the owner's account | Time Travel retention (7/30 days) affects restore options | none |

---

## 2. Reverse proxy

Follow `docs/security/PRODUCTION_PROXY.md` for the nginx block. The non-negotiable parts, with the
reason from code:

| Directive | Value | Why |
|---|---|---|
| `proxy_set_header Host` | `127.0.0.1:8798` **or** the `<DESK_ORIGIN>` host | the bridge accepts exactly two `Host` values, read from configuration at startup: the socket it listens on and the host of `RFQ_PUBLIC_ORIGIN` (`ai_bridge/server.py`, `allowed_hosts`). Anything else is `403 Invalid Host`. Pass the public host only if `RFQ_PUBLIC_ORIGIN` names it |
| `proxy_set_header Origin` | `$http_origin` | cookie-authenticated mutations require the exact `ui_origin` plus `X-RFQ-Review: 1` |
| `proxy_http_version` | `1.1` | streaming uploads |
| `proxy_request_buffering off` | — | attachment streams must not be spooled to disk |
| `proxy_buffering off` | — | large responses stream to the client |
| `client_max_body_size` | `32m` (≥ `RFQ_ATTACHMENT_MAX_BYTES`) | otherwise a 413 is reported to the user as "too large" |
| cache | never for `/api/ai/*` | every response carries `Cache-Control: no-store` |
| CORS | do not inject | the bridge allows exactly one origin |
| `/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource` | `proxy_pass` to the bridge | otherwise discovery returns the static UI's HTML and every MCP client rejects it |

**Correction to an older plan, now resolved:** there is still no `--public-host` flag, and there does
not need to be. `RFQ_PUBLIC_ORIGIN` is the configured public identity, and the `Host` value it names
is allowed automatically. Keep `Host: 127.0.0.1:8798` at the proxy if you prefer; that is the
supported configuration too.

Start command:

```bash
python -m ai_bridge --port 8798 --ui-origin https://<DESK_ORIGIN> --data-dir <DATA_DIR>
```

`--ui-origin https://…` is accepted only when `RFQ_ALLOW_HTTPS_ORIGIN=1`
(`ai_bridge/server.py::valid_ui_origin`); otherwise startup fails with
`ui-origin must be an exact http://127.0.0.1:PORT origin, or an explicit https origin with RFQ_ALLOW_HTTPS_ORIGIN=1`.

---

## 3. Environment (production)

Set in the service environment (systemd `EnvironmentFile`, container env), never in git, never in a
committed `.env`. Start-up refusals are the control; a bridge that starts in `local_development`
behind a public domain is the failure mode this table prevents.

| Variable | Required value | Enforced by (file) | Refusal text if wrong |
|---|---|---|---|
| `APP_ENV` | `production` | `ai_bridge/owngateway.py`, `ai_bridge/authn.py`, `ai_bridge/authz.py` | implied by the rows below |
| `RFQ_PUBLIC_ORIGIN` | `https://<DESK_ORIGIN>` (scheme + host + optional port) | `ai_bridge/oauth.py::resolve_public_origin` / `validate_public_origin` | `RFQ_PUBLIC_ORIGIN must be set outside local mode: …` / `RFQ_PUBLIC_ORIGIN=<value> is not a valid public origin: <reason>` |
| `RFQ_PUBLIC_ORIGIN_FILE` | optional: path to a one-line file holding the same value | `ai_bridge/oauth.py` | `RFQ_PUBLIC_ORIGIN_FILE=<path> could not be read: <reason>` |
| `OWNER_GATEWAY_URL` | `https://<WORKER_HOST>` (absolute; port 443/8443 outbound) | `ai_bridge/owngateway.py`, `ai_bridge/netguard.py` | `authoritative owner gateway required but OWNER_GATEWAY_URL / OWNER_GATEWAY_VERIFY_SECRET are missing: refusing to start` / `OWNER_GATEWAY_URL must be an absolute http(s) URL` |
| `OWNER_GATEWAY_VERIFY_SECRET` | the service secret only | `ai_bridge/owngateway.py` | `OWNER_GATEWAY_VERIFY_SECRET must not be the Owner Master token` |
| `OWNER_GATEWAY_REQUIRED` | `1` (implied by `APP_ENV=production`, and by `RFQ_REQUIRE_WORKER`) | `ai_bridge/authz.py::enforcement_environment` | production may not opt out |
| `RFQ_REQUIRE_WORKER` | `1` if you want the switch stated explicitly | `ai_bridge/authz.py::worker_switch` → `enforcement_environment` | `RFQ_REQUIRE_WORKER: authoritative owner gateway required but … : refusing to start` |
| `RATE_LIMIT_BACKEND` | `worker` | `ai_bridge/server.py` | `RATE_LIMIT_BACKEND=worker requires OWNER_GATEWAY_URL and OWNER_GATEWAY_VERIFY_SECRET: a shared limiter needs a shared store` |
| `RFQ_COOKIE_SECURE` | `1` | `ai_bridge/authn.py` | `APP_ENV=production requires RFQ_COOKIE_SECURE=1 for session cookies` |
| `RFQ_ALLOW_HTTPS_ORIGIN` | `1` | `ai_bridge/server.py::valid_ui_origin` | `ui-origin must be an exact http://127.0.0.1:PORT origin, or an explicit https origin with RFQ_ALLOW_HTTPS_ORIGIN=1` |
| `OWNER_GATEWAY_TIMEOUT_MS` | optional, default `1500` (clamped 200–10000) | `ai_bridge/owngateway.py` | too low turns Worker latency into `503` |
| `RFQ_ATTACHMENT_MAX_BYTES` | agreed value | `ai_bridge/transfers.py` | `413 attachment_too_large` |
| `RFQ_ATTACHMENT_DAILY_QUOTA` | agreed value | `ai_bridge/transfers.py` | quota refusal |

`RFQ_ALLOW_DEV_ACCOUNTS` must be unset in production (`ai_bridge/test_production_safety.py` covers
the refusal paths).

### 3.1 `RFQ_REQUIRE_WORKER` is a runtime switch

It is read by `ai_bridge/authz.py` — `worker_switch()`, `worker_required()`,
`enforcement_environment()` — and normalises the process into the same code path as
`OWNER_GATEWAY_REQUIRED=1` and `APP_ENV=production`. With it set, every protected operation needs an
Owner Gateway decision and every failure mode (missing configuration, connection refused, timeout,
5xx, malformed response, denied credential, dead shared limiter) refuses the call. There is no
fallback to the local SQLite credential view. Owner administration and emergency recovery keep
working, because they never ask the Worker.

The same variable is *also* read by `ai_bridge/test_owner_gateway.py` and `tools/run-acceptance.sh`
as "a missing Wrangler is a failure, not a skip". Both readings are true; they do not conflict.

### 3.2 `RFQ_PUBLIC_ORIGIN` is configuration, never a header

`resolve_public_origin()` resolves the value once — explicit argument, then `RFQ_PUBLIC_ORIGIN`,
then the file named by `RFQ_PUBLIC_ORIGIN_FILE`, then a loopback development default — and
`validate_public_origin()` refuses a path, query, fragment, embedded credentials, an empty port, a
non-`https` value outside local mode, or a loopback host in production. **The same value drives**
the issuer, both `/.well-known` documents, the advertised `authorization_endpoint`,
`token_endpoint`, `registration_endpoint` and `revocation_endpoint`, the protected-resource
`resource` (`<issuer>/mcp`) and the token `audience`. `Host` and `X-Forwarded-*` are never read for
any of it.

---

## 4. Secure cookies and the owner session

- Both cookies are `HttpOnly`, `SameSite=Strict`, `Secure` (from `RFQ_COOKIE_SECURE=1`), `Path=/api/ai`:
  the bootstrap cookie (`rfq_owner`, `max_age=43200`) and the login session cookie
  (`rfq_session`). Neither is readable by the Worker origin. The proxy must terminate TLS but must
  not re-originate or rewrite the cookie.
- `APP_ENV=production` + `RFQ_COOKIE_SECURE` unset ⇒ the process refuses to start (`ai_bridge/authn.py`).
- The owner mints the session with the single-use file written to `<DATA_DIR>/owner-access.html`.
  Open it once, over the loopback host or a trusted admin path — the bootstrap URL carries a
  one-time code and must never be logged. Uvicorn access logging is disabled on purpose
  (`ai_bridge/__main__.py`); do not re-enable it "for debugging" in production.
- Bridge accounts (`/api/ai/accounts`) are separate from the Owner Master credential at the Worker.
  Both exist; they protect different surfaces and must not be conflated in an incident.

---

## 5. MCP endpoint, OAuth discovery and consent

### 5.1 MCP

- Path: `https://<DESK_ORIGIN>/mcp` (Streamable HTTP). `POST` with `Authorization: Bearer
  <credential>`; a missing header is `401 Client credential required` (`ai_bridge/server.py`,
  `Guard`).
- In authoritative mode a locally minted token is **not** authority: the Worker decides every
  protected call and the local row is never consulted. A local SQLite row cannot grant access.
- Do not expose `/mcp` until the owner has approved RC.1 authorization for it
  (`docs/security/PRODUCTION_PROXY.md` §"Checklist before exposing", item 4).

### 5.2 Discovery documents (now public-origin based)

`ai_bridge/oauth.py` publishes, from the configured origin only:

| Document | Route | Content |
|---|---|---|
| Authorization-server metadata | `GET /.well-known/oauth-authorization-server` | `issuer`, `authorization_endpoint` `<issuer>/api/ai/oauth/authorize`, `token_endpoint` `<issuer>/api/ai/oauth/token`, `registration_endpoint` `<issuer>/api/ai/oauth/register`, `revocation_endpoint` `<issuer>/api/ai/oauth/revoke`, `response_types_supported:["code"]`, `grant_types_supported:["authorization_code","refresh_token"]`, `code_challenge_methods_supported:["S256"]`, `token_endpoint_auth_methods_supported:["none"]`, `scopes_supported` |
| Protected-resource metadata | `GET /.well-known/oauth-protected-resource` | `resource: <issuer>/mcp`, `authorization_servers:[<issuer>]`, `bearer_methods_supported:["header"]`, `scopes_supported` |

If either path is answered with HTML, the proxy is not forwarding it. If the issuer reads
`127.0.0.1`, `RFQ_PUBLIC_ORIGIN` is unset — the client will reject the metadata and the token
audience will not match.

### 5.3 Registration and activation

`POST /api/ai/oauth/register` returns `201` with a `client_id`; in authoritative mode the Worker
mirrors the row **inactive** and the response carries `owner_activation_required: true`. A token
cannot be minted before the owner enables the client and sets its platform grant at the Worker
(`owner-gateway/README.md`).

### 5.4 Redirect URIs and PKCE

Redirect URIs are exact-match against the registered list (`redirect_uri mismatch` otherwise);
plain `http` is only accepted on loopback, and fragments/credentials are refused. Only `S256` PKCE
is supported and the challenge must be at least 43 characters. Codes are single-use (`CODE_TTL`
300 s), access tokens live 3600 s, refresh tokens 30 days, and a replayed refresh token kills the
whole family at both the bridge and the Worker.

### 5.5 Consent callback

In authoritative mode the authorization request redirects to the **Worker** consent page
`<WORKER_HOST>/owner/consent?…`; the Worker redirects back to
`<BRIDGE_ORIGIN>/api/ai/oauth/consent-callback`. Therefore:

- the Worker var `BRIDGE_ORIGIN` must equal `https://<DESK_ORIGIN>` exactly (no trailing slash, no
  path). Empty ⇒ `503 bridge_not_configured`;
- that callback path must be reachable through the proxy (`/api/ai/*` already covers it);
- the bridge reads the stored transaction, not the query, so a tampered `client` parameter cannot
  convert one client's consent into another's code (`client_binding_mismatch`).

### 5.6 What is still not verified

A live end-to-end OAuth exchange with a real external MCP client (including ChatGPT) has **never**
been performed against this build. Discovery, PKCE, consent, rotation and reuse detection are proven
locally against a real `workerd` + D1 (`ai_bridge/test_owner_gateway.py`,
`owner-gateway/worker.runtime.test.mjs`). Do not report OAuth as working in production until §5.2
and the matrix's D-series have been run against the real host — see
`docs/rc1/CHATGPT_MCP_GUIDE.md`.

---

## 6. Service authentication (bridge → Worker)

- Header: `x-service-key: <OWNER_GATEWAY_VERIFY_SECRET>`; only `/v1/authorize`, `/v1/ratelimit`,
  `/v1/approvals/*` and `/v1/oauth/*` accept it. It cannot administer clients or controls.
- The Worker refuses when `VERIFY_SECRET` is unset or equals `OWNER_TOKEN` (`serviceKeyOk`,
  constant-time comparison) ⇒ `401 service_authentication_required`.
- The bridge refuses to start when the secret is missing in production, or when the secret is the
  owner token (`OwnerGateway.__init__`).
- **No decision cache.** Every protected call makes one authoritative request; an outage is a
  refusal (`503 gateway_unavailable`), never a fallback to local SQLite.
- Requests are bound to `(token, operation, scope, platform, record, audience, request_id, nonce,
  issued_at)` and the response must echo them; the Worker refuses a replayed `request_id`
  (`409 replayed_request`), a stale `issued_at` (>30 s, `401 stale_request`), and an audience or
  operation that does not match.
- Worker `401`/`403`/`422` are all mapped by the bridge to a local `403` whose text is
  `gateway_denied: <error>` (`ai_bridge/owngateway.py`). The contract table is
  `docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md` §B.0.
- Delivery of the secret: `docs/rc1/CREDENTIAL_HANDOFF.md`. Rotation is single-value, so plan a short
  fail-closed gap.

---

## 7. Rate limiting

- `RATE_LIMIT_BACKEND=worker` routes counting to `POST /v1/ratelimit`, key `client:<id>`, with
  `window=RATE_WINDOW` (60 s, imported from `ai_bridge/gateway.py`) and a `limit` argument.
- **The cap:** when `rate_check` is called without an explicit limit, the bridge asks the Worker for
  `limit = RATE_WINDOW` (60) per 60 s. The local limiter's own default is `RATE_LIMIT` (120) in the
  same window, so the shared backend is stricter unless a limit is passed. Set the intended cap per
  client at the Worker (`rate_limit` on issuance) and record it in the sign-off.
- The Worker counts one row per bucket and the previous bucket at half weight; the response is
  `{allowed, used, limit, window, retry_after}`. Over the cap the bridge raises
  `429 shared_rate_limit: <used> > <limit> in <window>s` with `Retry-After`.
- The shared limiter is the reason multiple bridge processes are safe: N instances cannot multiply a
  client's allowance.
- The limiter **fails closed**: if the Worker cannot answer, the protected call is refused
  (`gateway_unavailable`), because a limiter that silently stops counting is worse than a refused
  request.

---

## 8. Health checks and monitoring

| Probe | URL | Healthy answer | Notes |
|---|---|---|---|
| Bridge liveness + mode | `GET <DESK_ORIGIN>/api/ai/status` | `200` JSON with `authorization.mode:"authoritative"`, `cache:"none"` | unauthenticated by design; do not put it behind owner auth or the proxy check breaks |
| Public origin is real | `GET <DESK_ORIGIN>/.well-known/oauth-protected-resource` | `resource: https://<DESK_ORIGIN>/mcp` | catches an unset `RFQ_PUBLIC_ORIGIN` and a missing proxy route |
| MCP reachability | `POST <DESK_ORIGIN>/mcp` with no bearer | `401 Client credential required` | a 502/504 means the proxy lost the upstream; a 403 means the `Host` header was rewritten to a name that is not allowed |
| Worker liveness | `GET <WORKER_HOST>/health` | `200 {ok:true, service:"rfq-owner-gateway", controls:{…}}` | no auth; safe to poll |
| Gateway decision path | one synthetic authorised call, minute interval | `200` | better than `/health`: it proves D1 + signing + the decision route |
| Audit | `GET <WORKER_HOST>/v1/audit` (owner) | newest rows advancing | evidence, not a liveness probe |

Alert on: any change of `authorization.mode` away from `authoritative`; a `/.well-known` response
that is not JSON; a rising share of `503 gateway_unavailable`; `superseded_token` spikes (expected
**only** during the RC.1 rotation window); `429` above baseline; `503 schema_migration_required`
(means the Worker was deployed ahead of the schema — page immediately); Worker `/health` non-200.

Monitoring must not ingest: `owner-access.html` URLs, `Authorization` headers, `x-service-key`,
cookies, attachment bodies. Uvicorn access logging is disabled for this reason; keep it disabled and
collect counts from the proxy error log and the Worker audit instead.

---

## 9. Failure handling

| Failure | Symptom | Correct response |
|---|---|---|
| Worker unreachable | integrations `503 gateway_unavailable`; owner console unreachable | fail closed is correct; check Worker `/health`, DNS, the owner's Cloudflare status; do **not** disable `OWNER_GATEWAY_REQUIRED` or `RFQ_REQUIRE_WORKER` to "restore service" |
| Worker reachable, schema missing | `503 schema_migration_required` on `/v1/verify` and `/v1/authorize` | owner must run `d1 migrations apply`; roll back the Worker code if the window cannot be completed (runbook §7) |
| Worker slow | decision timeout at `OWNER_GATEWAY_TIMEOUT_MS` ⇒ `503` | raise the timeout only within the 10 s clamp and only if the Worker's latency justifies it; never cache the decision |
| Kill switch armed | every ordinary call `503 kill_switch_active`; owner console fine | owner decision only; the engineer does not have a bypass |
| Client revoked / disabled / expired | `401` at the Worker (`revoked_or_disabled`, `client_expired`), surfacing as `403 gateway_denied: …` in the tool | owner reissues at the Worker; the engineer cannot mint a working credential locally |
| Credential superseded | `401 superseded_token` | the client was rotated (or predates RC.1); use the newest token the owner issued |
| Proxy misconfiguration | `403 Invalid Host` / `403 Invalid Origin` / HTML instead of JSON | fix `proxy_set_header Host`/`Origin`; check the `/.well-known` routing |
| Bridge restart | brief 502 at the proxy | single process, no zero-downtime guarantee; restart inside the window, then re-run H1/H2 |
| Disk full | uploads fail, SQLite errors | quota/rotation; the attachment ceiling is not a capacity plan |

Restart order after any change: Worker first (if it changed), verify `/health` and one `/v1/verify`,
then the bridge, then H1/H2/H9, then a single end-to-end tool call. Never restart the bridge with a
stale `OWNER_GATEWAY_URL` or without `RFQ_PUBLIC_ORIGIN`.

---

## 10. Deploy and rollback (engineer side)

```bash
pnpm install --frozen-lockfile
node node_modules/vite/bin/vite.js build          # produces dist/ served by the proxy
systemctl restart rfq-bridge                      # EnvironmentFile holds the RC.1 env
curl -s https://<DESK_ORIGIN>/api/ai/status
```

- Keep the previous `dist/` and the previous EnvironmentFile so a rollback is a directory swap plus a
  restart, not a rebuild during an incident.
- A bridge rollback does **not** roll back the Worker or D1. Coordinate with
  `docs/migration/OWNER_MIGRATION_RUNBOOK.md`; the owner's rollback is code-only and the schema is
  forward-only.
- Never back up or copy `<DATA_DIR>` containing live sessions into the repository.

---

## 11. What the engineer may not do

- Hold or request `OWNER_TOKEN`, `SIGNING_KEY`, Cloudflare account access, an owner-console session
  cookie, or an owner recovery code (`docs/rc1/CREDENTIAL_HANDOFF.md`).
- Mint credentials in the bridge and present them as authoritative. In authoritative mode the Worker
  ignores them; the UI that suggests otherwise is the known P0-2 gap in `REMAINING_TASKS.md`.
- Disable `OWNER_GATEWAY_REQUIRED`, `RFQ_REQUIRE_WORKER`, `RFQ_COOKIE_SECURE` or
  `RATE_LIMIT_BACKEND` to "stabilise" production. Those refusals are the control.
- Claim independence from the owner. An engineer with root on the host can read the database and the
  process environment and therefore bypass any gateway policy (`docs/DEPLOYMENT_GUIDE.md`,
  `owner-gateway/README.md`, "Honest limits"). The gateway controls integration permissions, not
  server administration.

---

## 12. Known gaps carried into RC.1 (do not paper over)

1. **The proxy example does not forward `/.well-known/*`.** OAuth discovery needs both paths (§1,
   §5.2). Until they are added, discovery returns HTML.
2. **`enable_chatgpt` / `enable_hermes` / `enable_platforms`** are stored and audited at the Worker
   but only `kill_switch` is enforced there; revoke or disable the client to stop it (runbook §14).
3. **The owner UI's API-Key screen** still edits local SQLite clients that the Worker ignores
   (`REMAINING_TASKS.md`, P0-2 known gap).
4. **`/v1/approvals/*` answers `403 revoked_or_disabled`** where `/v1/verify` and `/v1/authorize`
   answer `401` for the same client state, and `/v1/oauth/refresh` answers `403
   token_family_revoked`. Documented in the matrix §B.0 as deliberate, surface-specific refusals.
5. **Live OAuth/ChatGPT is not verified.** §5.6.
