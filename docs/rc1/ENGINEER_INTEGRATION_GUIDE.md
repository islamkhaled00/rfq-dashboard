# RC.1 — Engineer integration guide (production, same-origin HTTPS)

Audience: the engineer who hosts the application (Python bridge + frontend) behind a reverse proxy.
The **owner** independently operates the Cloudflare Worker + D1 gateway that holds owner auth,
clients, grants, approvals and the kill switch.

This document is the RC.1 production companion to `docs/ENGINEER_INTEGRATION_GUIDE.md` (connector
contracts, platform endpoints, tool table) and `docs/security/PRODUCTION_PROXY.md` (nginx example,
proxy rules). It does not repeat them; it records what must be true for RC.1, what the code actually
enforces, and what is still unknown.

Grounded in: `ai_bridge/server.py`, `ai_bridge/__main__.py`, `ai_bridge/owngateway.py`,
`ai_bridge/authn.py`, `ai_bridge/oauth.py`, `ai_bridge/netguard.py`, `ai_bridge/transfers.py`,
`docs/security/PRODUCTION_PROXY.md`, `docs/DEPLOYMENT_GUIDE.md`, `owner-gateway/README.md`,
`docs/CHATGPT_CONNECTION_GUIDE.md`.

Status: **preparation only.** No production hostname, certificate, account or secret exists in this
repository, and nothing here has been applied to a live host.

---

## 1. Required layout

```
                 HTTPS (TLS at the proxy)
browser / MCP client ─────────────────►  <DESK_ORIGIN>
                                          ├── /                static UI (dist/)
                                          ├── /api/ai/*        ai_bridge 127.0.0.1:8798
                                          ├── /mcp             ai_bridge 127.0.0.1:8798
                                          └── /.well-known/…   ai_bridge (only if OAuth exposure is approved)

owner only:
browser ──────────────────────────────►  <WORKER_HOST>
                                          ├── /owner           owner console (never proxied to the bridge)
                                          ├── /v1/*            owner + service API
                                          └── /health

bridge → Worker:  POST https://<WORKER_HOST>/v1/authorize   (x-service-key)
```

Hard rules:

- The UI is built **without** `VITE_BRIDGE_URL`; every call is same-origin (`/api/ai/...`) and the
  proxy decides where it goes (`docs/security/PRODUCTION_PROXY.md`).
- The bridge binds `127.0.0.1` only (`ai_bridge/__main__.py`, `uvicorn.run(host='127.0.0.1')`).
  Never expose port 8798 directly.
- The owner console is served by the Worker origin. The proxy must not serve it, proxy it, or share a
  cookie scope with it.

### 1.1 REQUIRED INPUT (not determinable from this repository)

| # | Input | Why it is required | Safe default until supplied |
|---|---|---|---|
| 1 | Public hostname for the app (`<DESK_ORIGIN>`, HTTPS, no path) | `--ui-origin`, `BRIDGE_ORIGIN`, cookie scope, OAuth redirects | none — do not deploy |
| 2 | TLS certificate source and renewal owner | HTTPS termination, HSTS | none |
| 3 | Reverse proxy product and version (nginx example given, not mandated) | directive syntax, buffering behaviour | nginx per PRODUCTION_PROXY.md |
| 4 | Worker origin (`<WORKER_HOST>`), `workers.dev` or custom domain | `OWNER_GATEWAY_URL` | none |
| 5 | Ports: bridge `8798`, UI build served by proxy on 443 | Host guard and proxy `proxy_pass` | 8798/443 |
| 6 | `RFQ_ATTACHMENT_MAX_BYTES` and the proxy body limit agreed with the owner | 413s at the wrong layer look like data loss | 26 MiB default (`ai_bridge/transfers.py`, `DEFAULT_MAX`), proxy `client_max_body_size 32m` |
| 7 | Daily attachment quota (`RFQ_ATTACHMENT_DAILY_QUOTA`) | disk exhaustion | 200 MiB default |
| 8 | Monitoring target (where alerts go) and who is paged | §8 | none — at minimum a manual daily check |
| 9 | Data directory (`--data-dir`) outside the repo, backed up | owner session, SQLite store, attachments | `/srv/rfq-data` per `docs/DEPLOYMENT_GUIDE.md` |
| 10 | Whether public OAuth is in scope for RC.1 | §5.3 blocker; changes proxy routes and code | **not in scope until decided** |
| 11 | Cloudflare plan of the owner's account | Time Travel retention (7/30 days) affects restore options | none |

---

## 2. Reverse proxy

Follow `docs/security/PRODUCTION_PROXY.md` for the nginx block. The non-negotiable parts, with the
reason from code:

| Directive | Value | Why |
|---|---|---|
| `proxy_set_header Host` | `127.0.0.1:8798` | the bridge compares `Host` to `127.0.0.1:<port>` exactly and returns `403 Invalid Host` otherwise (`ai_bridge/server.py`, Guard) |
| `proxy_set_header Origin` | `$http_origin` | cookie-authenticated mutations require the exact `ui_origin` plus `X-RFQ-Review: 1` |
| `proxy_http_version` | `1.1` | streaming uploads |
| `proxy_request_buffering off` | — | attachment streams must not be spooled to disk |
| `proxy_buffering off` | — | 25 MiB responses stream to the client |
| `client_max_body_size` | `32m` (≥ `RFQ_ATTACHMENT_MAX_BYTES`) | otherwise a 413 is reported to the user as "too large" |
| cache | never for `/api/ai/*` | every response carries `Cache-Control: no-store` |
| CORS | do not inject | the bridge allows exactly one origin |

**Correction to an existing document:** `docs/security/PRODUCTION_PROXY.md` says that if the proxy
rewrites `Host` to the public name you can "start the bridge with `--public-host desk.example.com`".
No such flag or environment variable exists in `ai_bridge/__main__.py` or `ai_bridge/server.py`. Keep
`Host: 127.0.0.1:8798` at the proxy; that is the supported configuration in this build. Do not plan
around `--public-host`.

Start command:

```bash
python -m ai_bridge --port 8798 --ui-origin https://<DESK_ORIGIN> --data-dir <DATA_DIR>
```

`--ui-origin https://…` is accepted only when `RFQ_ALLOW_HTTPS_ORIGIN=1`
(`ai_bridge/server.py::valid_ui_origin`); otherwise startup fails with a `ValueError`.

---

## 3. Environment (production)

Set in the service environment (systemd `EnvironmentFile`, container env), never in git, never in a
committed `.env`.

| Variable | Required value | Enforced by |
|---|---|---|
| `APP_ENV` | `production` | switches the gateway to mandatory authoritative mode (`ai_bridge/owngateway.py`) |
| `OWNER_GATEWAY_URL` | `https://<WORKER_HOST>` (absolute, port 443 or 8443) | scheme check in `OwnerGateway`; outbound port allow-list in netguard |
| `OWNER_GATEWAY_VERIFY_SECRET` | the service secret only (never `OWNER_TOKEN`) | startup refuses if missing/equal to the owner token |
| `OWNER_GATEWAY_REQUIRED` | `1` (implied by `APP_ENV=production`) | production may not opt out |
| `RATE_LIMIT_BACKEND` | `worker` | startup refuses unless the gateway is authoritative |
| `RFQ_COOKIE_SECURE` | `1` | `Authn` refuses to start in production otherwise |
| `RFQ_ALLOW_HTTPS_ORIGIN` | `1` | permits the HTTPS `--ui-origin` |
| `RFQ_ATTACHMENT_MAX_BYTES` | agreed value ≤ 200 MiB | `transfers.max_bytes()` |
| `RFQ_ATTACHMENT_DAILY_QUOTA` | agreed value | `transfers.daily_quota()` |
| `OWNER_GATEWAY_TIMEOUT_MS` | optional, default `1500` (clamped 200–10000) | decision timeout; too low turns Worker latency into `503` |

`RFQ_REQUIRE_WORKER=1` **is not a runtime variable.** It is read only by
`ai_bridge/test_owner_gateway.py` (a missing Wrangler fails instead of skipping) and by
`tools/run-acceptance.sh`. Set it on the pre-deploy verification run, not on the service.

`RFQ_ALLOW_DEV_ACCOUNTS` must be unset in production (see `ai_bridge/test_production_safety.py` for
the refusal paths that guard production startup).

Startup must fail loudly if any of the above is wrong — that is intended. A bridge that starts in
`local_development` behind a public domain is the failure mode this section exists to prevent.

---

## 4. Secure cookies and the owner session

- Session cookie: `HttpOnly`, `SameSite=Strict`, `Secure`, `Path=/api/ai`, and it is **not** readable
  by the Worker origin. The proxy must terminate TLS but must not re-originate or rewrite the cookie.
- `APP_ENV=production` + `RFQ_COOKIE_SECURE` unset ⇒ the process refuses to start (`ai_bridge/authn.py`).
- The owner mints the session with the single-use file written to `<DATA_DIR>/owner-access.html`
  (`docs/DEPLOYMENT_GUIDE.md`). Open it once, over the loopback host or a trusted admin path — the
  bootstrap URL carries a one-time code and must never be logged. Uvicorn access logging is disabled
  on purpose (`ai_bridge/__main__.py`); do not re-enable it "for debugging" in production.
- Bridge accounts (`/api/ai/accounts`) are separate from the Owner Master credential at the Worker.
  Both exist; they protect different surfaces and must not be conflated in an incident.

---

## 5. MCP endpoint and OAuth

### 5.1 MCP

- Path: `https://<DESK_ORIGIN>/mcp` (Streamable HTTP). `POST` with `Authorization: Bearer <client
  credential>`; a missing header is `401 Client credential required` (`ai_bridge/server.py`, Guard).
- In authoritative mode a locally minted token is **not** authority; the Worker decides every
  protected call. A local SQLite row cannot grant access.
- Do not expose `/mcp` until the owner has approved RC.1 authorization for it:
  `docs/security/PRODUCTION_PROXY.md` (§"Checklist before exposing", item 4) is explicit that
  `/mcp` "is not needed for the browser UI".

### 5.2 Discovery routes

The bridge serves `GET /.well-known/oauth-authorization-server` and
`GET /.well-known/oauth-protected-resource` (`ai_bridge/server.py` route table). The nginx example in
`docs/security/PRODUCTION_PROXY.md` proxies only `/api/ai/` and `/mcp`; if OAuth is exposed, the proxy
must also forward those two `/.well-known/` paths to `127.0.0.1:8798`. Otherwise discovery falls
through to the static UI and returns HTML, which every MCP client will reject.

### 5.3 OAuth issuer blocker (must be decided before claiming OAuth works)

`ai_bridge/server.py` builds `issuer = f'http://127.0.0.1:{port}'` and
`ai_bridge/oauth.py::authorization_server_metadata` publishes that issuer, plus authorization/token/
registration/revocation endpoints derived from it, and
`protected_resource_metadata` publishes `resource: <issuer>/mcp`.

A public ChatGPT/MCP client performs discovery at `<DESK_ORIGIN>/mcp` and requires the issuer to
match the resource origin. With this build it will see `http://127.0.0.1:8798` and fail. There is no
environment override.

**REQUIRED INPUT / RC.1 decision:** add a public issuer (code change: pass the public origin into
`create_app`/`OAuth`, keep the loopback issuer for local development), or state that public OAuth is
out of scope for RC.1 and ChatGPT uses a bearer credential. Until one is chosen and re-verified, every
document must say "OAuth not verified live" (`docs/rc1/CHATGPT_MCP_GUIDE.md`).

### 5.4 Consent callback

In authoritative mode the authorization request is redirected to the **Worker** consent page:
`<WORKER_HOST>/owner/consent?…` (`ai_bridge/oauth.py`). The Worker redirects back to
`<BRIDGE_ORIGIN>/api/ai/oauth/consent-callback`. Therefore:

- the Worker var `BRIDGE_ORIGIN` must equal `https://<DESK_ORIGIN>` exactly (no trailing slash, no
  path). Empty ⇒ `503 bridge_not_configured`;
- that callback path must be reachable through the proxy (`/api/ai/*` already covers it);
- the bridge checks the transaction it recorded, so a tampered `client` parameter cannot convert one
  client's consent into another's code.

OAuth clients are registered **inactive** and must be enabled plus granted at the Worker
(`owner-gateway/README.md`, "Beta.2 checkpoint" in `REMAINING_TASKS.md`). A token cannot be minted
before activation.

---

## 6. Service authentication (bridge → Worker)

- Header: `x-service-key: <OWNER_GATEWAY_VERIFY_SECRET>`; only `/v1/authorize`, `/v1/ratelimit`,
  `/v1/approvals/*` and `/v1/oauth/*` accept it. It cannot administer clients or controls.
- The Worker refuses when `VERIFY_SECRET` is unset or equals `OWNER_TOKEN` (`serviceKeyOk`).
- The bridge refuses to start when the secret is missing in production, or when the secret is the
  owner token (`OwnerGateway.__init__`).
- **No decision cache.** Every protected call makes one authoritative request; an outage is a refusal
  (`503 gateway_unavailable`), never a fallback to local SQLite. Confirmed by
  `test_98_worker_outage_fails_closed`.
- Requests are bound to `(token, operation, scope, platform, record, audience, request_id, nonce,
  issued_at)` and the response must echo them; the Worker refuses a replayed `request_id`
  (`409 replayed_request`) and a stale `issued_at` (>30 s, `401 stale_request`).
- Delivery of the secret: `docs/rc1/CREDENTIAL_HANDOFF.md`. Rotation is single-value, so plan a short
  fail-closed gap.

---

## 7. Rate limiting

- `RATE_LIMIT_BACKEND=worker` routes counting to `POST /v1/ratelimit`, key `client:<id>`, default
  window 60 s (`ai_bridge/gateway.py`, `RATE_WINDOW`; `ai_bridge/server.py`).
- The Worker counts one row per bucket and counts the previous bucket at half weight; the response is
  `{allowed, used, limit, window, retry_after}`. Over the cap the bridge raises `429
  shared_rate_limit: <used> > <limit> in <window>s` with `Retry-After`.
- The shared limiter is the reason multiple bridge processes are safe: N instances cannot multiply a
  client's allowance.
- The limiter **fails closed**: if the Worker cannot answer, the protected call is refused
  (`OwnerGateway.rate` → `503`), because a limiter that silently stops counting is worse than a
  refused request.
- Tune limits per client at the Worker (`rate_limit` on issuance); do not tune them in the bridge.

---

## 8. Health checks and monitoring

| Probe | URL | Healthy answer | Notes |
|---|---|---|---|
| Bridge liveness + mode | `GET <DESK_ORIGIN>/api/ai/status` | `200` JSON with `authorization.mode:"authoritative"`, `cache:"none"` | unauthenticated by design; do not put it behind owner auth or the proxy check breaks |
| MCP reachability | `POST <DESK_ORIGIN>/mcp` with no bearer | `401 Client credential required` | a 502/504 means the proxy lost the upstream; a 403 means the Host header was rewritten |
| Worker liveness | `GET <WORKER_HOST>/health` | `200 {ok:true, service:"rfq-owner-gateway", controls:{…}}` | no auth; safe to poll |
| Gateway decision path | one synthetic authorised call, minute interval | `200` | better than `/health`: it proves D1 + signing + the decision route |
| Audit | `GET <WORKER_HOST>/v1/audit` (owner) | newest rows advancing | evidence, not a liveness probe |

Alert on: any change of `authorization.mode` away from `authoritative`; a rising share of `503
gateway_unavailable`; `superseded_token` spikes (expected **only** during the RC.1 rotation window);
`429` above baseline; `503 schema_migration_required` (means Worker deployed ahead of schema — page
immediately); Worker `/health` non-200.

Monitoring must not ingest: `owner-access.html` URLs, `Authorization` headers, `x-service-key`,
cookies, attachment bodies. Uvicorn access logging is disabled for this reason; keep it disabled and
collect counts from the proxy error log and the Worker audit instead.

---

## 9. Failure handling

| Failure | Symptom | Correct response |
|---|---|---|
| Worker unreachable | integrations `503 gateway_unavailable`; owner console unreachable | fail closed is correct; check Worker `/health`, DNS, the owner's Cloudflare status; do **not** disable `OWNER_GATEWAY_REQUIRED` to "restore service" |
| Worker reachable, schema missing | `503 schema_migration_required` on `/v1/verify` and `/v1/authorize` | owner must run `d1 migrations apply`; roll back the Worker code if the window cannot be completed (`OWNER_DEPLOYMENT_RUNBOOK.md` §9) |
| Worker slow | decision timeout at `OWNER_GATEWAY_TIMEOUT_MS` ⇒ `503` | raise the timeout only within the 10 s clamp and only if the Worker's own latency justifies it; never cache the decision |
| Kill switch armed | every ordinary call `503 kill_switch_active`; owner console fine | owner decision only; the engineer does not have a bypass |
| Client revoked/disabled | `superseded_token` / `revoked_or_disabled` | owner reissues at the Worker; the engineer cannot mint a working credential locally |
| Proxy misconfiguration | `403 Invalid Host` / `403 Invalid Origin` / HTML instead of JSON | fix `proxy_set_header Host` and `Origin`; check `/.well-known` routing |
| Bridge restart | brief 502 at the proxy | single process, no zero-downtime guarantee; restart inside the window, then re-run H1/H2 |
| Disk full | uploads fail, SQLite errors | quota/rotation; attachment ceiling is not a capacity plan |

Restart order after any change: Worker first (if it changed), verify `/health` and one `/v1/verify`,
then the bridge, then H1/H2, then a single end-to-end tool call. Never restart the bridge with a stale
`OWNER_GATEWAY_URL`.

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
  `docs/rc1/OWNER_DEPLOYMENT_RUNBOOK.md`; the owner's rollback is code-only and the schema is
  forward-only.
- Never back up or copy `<DATA_DIR>` containing live sessions into the repository.

---

## 11. What the engineer may not do

- Hold or request `OWNER_TOKEN`, `SIGNING_KEY`, Cloudflare account access, an owner-console session
  cookie, or an owner recovery code (`docs/rc1/CREDENTIAL_HANDOFF.md`).
- Mint credentials in the bridge and present them as authoritative. In authoritative mode the Worker
  ignores them; the UI that suggests otherwise is the known P0-2 gap in `REMAINING_TASKS.md`.
- Disable `OWNER_GATEWAY_REQUIRED`, `RFQ_COOKIE_SECURE` or `RATE_LIMIT_BACKEND` to "stabilise"
  production. Those refusals are the control.
- Claim independence from the owner. An engineer with root on the host can read the database and the
  process environment and therefore bypass any gateway policy (`docs/DEPLOYMENT_GUIDE.md`,
  `owner-gateway/README.md`, "Honest limits"). The gateway controls integration permissions, not
  server administration.

---

## 12. Known gaps carried into RC.1 (do not paper over)

1. `--public-host` does not exist; the proxy must preserve `Host: 127.0.0.1:8798` (§2).
2. OAuth metadata issuer is hardcoded to loopback; public discovery cannot work until that changes
   (§5.3).
3. `/.well-known/*` is not in the documented proxy block; OAuth exposure needs it (§5.2).
4. `enable_chatgpt` / `enable_hermes` / `enable_platforms` are stored and audited at the Worker but
   only `kill_switch` is enforced there; revoke or disable the client to stop it
   (`docs/rc1/OWNER_DEPLOYMENT_RUNBOOK.md` §8.2).
5. The owner UI's API-Key screen still edits local SQLite clients that the Worker ignores
   (`REMAINING_TASKS.md`, P0-2 known gap).
