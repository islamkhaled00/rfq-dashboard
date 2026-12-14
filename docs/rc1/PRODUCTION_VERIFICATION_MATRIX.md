# RC.1 — Production verification matrix

Every case below is executed by the **owner** (or by an operator the owner watches) against the
owner's own Worker and the engineer-hosted bridge. None of it has been run against production by
this repository. Expected statuses and error strings are taken from
`owner-gateway/worker.js`, `ai_bridge/owngateway.py`, `ai_bridge/server.py` and the suites that
already exercise them against real `workerd` + D1: `ai_bridge/test_owner_gateway.py`,
`ai_bridge/test_d1_migration.py`, `owner-gateway/worker.runtime.test.mjs`.

Placeholders: `<WORKER_HOST>`, `<DESK_ORIGIN>`, `<D1_NAME>` (`rfq-owner-gateway` per
`owner-gateway/wrangler.toml`) — see `docs/rc1/OWNER_DEPLOYMENT_RUNBOOK.md` §0.1.
`$OWNER_TOKEN` is the Owner Master credential, held only by the owner.

---

## A. How to run this

- Run §B–§H **after** the migration and Worker deployment (`OWNER_DEPLOYMENT_RUNBOOK.md` §6) and
  **before** the maintenance window closes.
- Create every synthetic client with a recognisable name, `qa-rc1-<case>`, and record its id in the
  results table. Client tokens exist only in the operator's shell session; never paste one into a
  ticket, chat, or this file.
- Two cases are service-credential-only (`/v1/authorize`, `/v1/ratelimit`). The owner runs them from
  the owner's machine using the value the engineer already holds; the owner never hands out
  `OWNER_TOKEN` for this.
- The audit table is evidence. Do not delete audit rows after the run; the only rows that get cleaned
  up are the synthetic clients and their approvals (§I).
- Any `FAIL` blocks sign-off. A case that cannot be run because a REQUIRED INPUT is missing is
  `BLOCKED`, not `PASS`.

Legend for “Where”: **W** = Worker route, **B** = bridge through `<DESK_ORIGIN>`, **C** = owner
console page at `<WORKER_HOST>/owner`.

---

## B. Credential validation (`POST /v1/verify`)

| ID | Case | Setup | Request | Expected | Where |
|---|---|---|---|---|---|
| B1 | valid API credential | rotate `qa-rc1-valid`; keep the returned token | `{token, scope:"mcp.access"}` | `200` `{ok:true, client:{id,kind,scopes,platforms}, exp}` | W |
| B2 | malformed / unsigned token | `"not-a-token"` | `{token:"not-a-token"}` | `401` `invalid_token` | W |
| B3 | tampered signature | valid token, last 4 chars changed | `{token:<tampered>}` | `401` `invalid_token` | W |
| B4 | valid signature, wrong client id | token minted for a non-existent client id | `{token}` | `401` `revoked_or_disabled` (no row ⇒ same path) | W |
| B5 | expired token | keep a token past `TOKEN_TTL_SECONDS` (default 3600) | `{token}` | `401` `invalid_token` | W |
| B6 | missing scope | client with `mcp.access` only | `{token, scope:"rfq.read"}` | `403` `missing_scope`, `scope:"rfq.read"` | W |
| B7 | legacy / no `jti` credential | an API token issued before the migration | `{token}` | `401` `superseded_token` | W |
| B8 | superseded after rotation | token captured before `…/rotate` | `{token:old}` | `401` `superseded_token` | W |
| B9 | revoked client | `POST /v1/clients/<id>/revoke` first | `{token}` | `401` `revoked_or_disabled` | W |
| B10 | disabled client | `POST /v1/clients/<id>/enable {"enabled":false}` | `{token}` | `401` `revoked_or_disabled` | W |
| B11 | re-enabled client | `…/enable {"enabled":true}` after B10 | `{token}` | `200` (same token still valid; disabling is reversible) | W |
| B12 | unknown credential family | token whose family segment is `internal` | `{token}` | `401` `unknown_credential_family` | W |
| B13 | historical token shape (no family, no jti) | minted by the old code path | `{token}` | `401` `invalid_token` (signature layer refuses first) | W |
| B14 | unmigrated database (pre-flight only) | run **before** `d1 migrations apply` | `{token}` | `503` `schema_migration_required` | W |
| B15 | OAuth access token is not judged by the API rule | token from a live OAuth grant (`fam != api`) | `{token}` | not `superseded_token` (validity decided by family/revocation, B21–B24) | W |

`/v1/verify` records one `audit` row per call (`action='verify'`, `ok` 0/1). B14 is the only case
that should ever be seen before the window; if it appears after deployment, roll back
(`OWNER_DEPLOYMENT_RUNBOOK.md` §9).

---

## C. Authorization decisions (`POST /v1/authorize`, service credential)

Common body: `{request_id, nonce (16–64 chars each), issued_at (unix seconds), token, operation,
scope, platform, record, audience}` plus header `x-service-key: <VERIFY_SECRET>`.

| ID | Case | Setup | Expected | Where |
|---|---|---|---|---|
| C1 | allow | client `qa-rc1-authz`, scopes `mcp.access rfq.read`, mode `selected`, platform `<P1>`; operation `list_rfqs` | `200` `{ok:true, decision:{request_id, nonce, audience, operation, scope, platform, record, client_id, kind, scopes, platforms, platform_mode, issued_at, expires_at}}` — decision lives 15 s | W |
| C2 | missing service key | omit header | `401` `service_authentication_required` | W |
| C3 | wrong service key | header = `OWNER_TOKEN` | `401` `service_authentication_required` (`serviceKeyOk` refuses when `VERIFY_SECRET` is absent or equals `OWNER_TOKEN`) | W |
| C4 | invalid token | `token:"x"` | `401` `invalid_token` | W |
| C5 | missing scope | `scope:""` | `403` `scope_required` | W |
| C6 | scope does not match operation policy | `scope:"rfq.read"` for an operation whose policy scope is different | `403` `scope_mismatch`, `expected:<scope>` | W |
| C7 | unknown operation | `operation:"made_up"` | `403` `unknown_operation` | W |
| C8 | platform required but omitted | operation whose policy demands a platform | `403` `platform_required` | W |
| C9 | record required but omitted | operation whose policy demands a record | `403` `record_required` | W |
| C10 | platform not granted (`none`) | client with `platform_mode:"none"` | `403` `platform_access_denied` | W |
| C11 | platform not in the selected grant | client granted `<P1>`, request targets `<P2>` | `403` `platform_access_denied`, `platform:<P2>` | W |
| C12 | grant change applies to the next call | flip `…/platforms` to `all`, repeat C11 **without** a new token | `200` (the Worker reads the stored row every call; nothing is cached) | W/B |
| C13 | grant narrowed applies to the next call | flip back to `selected` `[<P1>]`, repeat C11 | `403` `platform_access_denied` | W |
| C14 | revoked before the call | revoke mid-session | `403` `revoked_or_disabled` | W |
| C15 | disabled before the call | `enabled:false` mid-session | `403` `revoked_or_disabled` | W |
| C16 | superseded API credential | token rotated after C1 | `401` `superseded_token` | W |
| C17 | replayed request id | send C1's exact body again | `409` `replayed_request` | W |
| C18 | stale request | `issued_at = now-120` | `401` `stale_request` | W |
| C19 | bad request identity | `request_id:"short"` | `422` `invalid_request_identity` | W |
| C20 | unknown platform string | `platform:"not-a-platform"` | `422` `invalid_platform` | W |

C1 must be repeated **through the bridge** as C12 so the "no cache" property is proven end to end,
not just at the Worker.

---

## D. OAuth grants, refresh rotation and revocation

| ID | Case | Action | Expected | Where |
|---|---|---|---|---|
| D1 | dynamic registration | `POST /api/ai/oauth/register` with one HTTPS redirect URI and scopes | `201` `{client_id, …, owner_activation_required:true}`; a matching Worker row exists but is **inactive** | B |
| D2 | registration validation | register with `redirect_uris:[]` or a fragment URI | `422` (refused, no client created) | B |
| D3 | activation gate | token request before the owner enables the client | refusal; no access token | B |
| D4 | owner activation | `POST /v1/clients/<id>/enable {"enabled":true}` and set the platform grant | `200`; client appears enabled with the grant | W |
| D5 | consent is on the Worker origin | open the authorization URL while signed in at the console | `302` to `<WORKER_HOST>/owner/consent?...` — never a redirect to the bridge | W |
| D6 | consent needs owner auth | open consent signed out | page renders the sign-in state; `POST /v1/owner/consent` without a session ⇒ `401 owner_authentication_required` | W |
| D7 | consent needs CSRF | `POST /v1/owner/consent` with a session but no `csrf` field | `403 csrf_required` | W |
| D8 | approve creates one grant | approve in the console | `303` to `<DESK_ORIGIN>/api/ai/oauth/consent-callback?tx=…&client=…&grant=…`; one `oauth_grants` row | W |
| D9 | replay of the consent transaction | approve the same `tx` again | `409 transaction_already_decided` (the `tx` column is UNIQUE) | W |
| D10 | code exchange | exchange the code with the matching PKCE verifier | `200` access + refresh token | B |
| D11 | code is single-use | exchange the same code again | refusal, no token | B |
| D12 | PKCE mismatch | wrong verifier | refusal, no token | B |
| D13 | redirect URI exactness | exchange with a redirect URI not registered for the client | refusal, no token | B |
| D14 | scope escalation | request a scope the grant does not carry | refusal (the Worker signs only for the stored row) | B |
| D15 | refresh rotation | refresh once | new access token; the previous refresh token is now dead | B |
| D16 | refresh reuse detection | replay the consumed refresh token | family revoked; the next refresh is refused | B |
| D17 | revoked family is refused at authorization | after D16, call a tool with the family's last access token | `403` `token_family_revoked` (or `token_revoked` for a single-token revoke) | W |
| D18 | single-token revocation | `POST /api/ai/oauth/revoke` for one access token | that token refused on the next call; siblings unaffected | B |
| D19 | `BRIDGE_ORIGIN` configured | approve a consent while the var is empty | `503 bridge_not_configured` | W |
| D20 | disabled OAuth client | disable the client, then call a tool | refusal (`revoked_or_disabled` path) | W |
| D21 | OAuth client never gets admin scopes | grant attempt with `clients.admin` / `controls.admin` | refused at issuance; the Worker's verify surface never exposes owner routes to a client token | W |

D17 proves the family check; `credentialProblem` deliberately exempts non-`api` families from the
`jti` rule, so an OAuth token must be killed by revocation, not by rotation.

---

## E. Replay, kill switch, outage

| ID | Case | Action | Expected | Where |
|---|---|---|---|---|
| E1 | kill switch refuses ordinary clients | `POST /v1/controls {"key":"kill_switch","value":true}` then `/v1/verify` | `503 kill_switch_active` | W |
| E2 | kill switch covers every client route | with the switch on: `/v1/authorize`, `/v1/oauth/register|issue|refresh|revoke`, `/v1/approvals/request|check|verify`, `/v1/ratelimit` | `503 kill_switch_active` (no service-key bypass) | W |
| E3 | owner stays in control | with the switch on: `GET /owner`, `/v1/owner/session`, `/v1/clients`, `/v1/controls`, `/v1/audit` with a live session | reachable (`200`), each still proving owner auth | C/W |
| E4 | anonymous admin route during kill switch | `/v1/clients` with no credential | `401 owner_authentication_required` — never access, never `503` | W |
| E5 | bridge fails closed on outage | stop the Worker (or point `OWNER_GATEWAY_URL` at a closed port), call a tool | tool error containing `gateway_unavailable`; no local fallback, no cached allow | B |
| E6 | single-use recovery | `POST /v1/recovery` ⇒ `POST /v1/recover {"code":…}` | `200 {recovered:true, controls:{kill_switch:false, enable_gateway:true, enable_mcp:true}}`; replay ⇒ `401 invalid_recovery_code` | W |
| E7 | switch back off | owner sets `kill_switch:false` with the console | `200`; ordinary calls work again | C/W |

E6 changes production state (it clears the switch and re-enables gateway/MCP). Run it **last** in
this section, and only when the window still has time to re-arm the switch if the recovery code is
mislaid.

---

## F. Owner login, console session, recovery

| ID | Case | Action | Expected | Where |
|---|---|---|---|---|
| F1 | correct Owner Master credential | `POST /v1/owner/login {"token":…}` | `200 {authenticated:true, csrf, expires_at}`; cookie `HttpOnly; SameSite=Strict; Path=/; Max-Age=900; Secure` over HTTPS | W |
| F2 | wrong credential | `POST /v1/owner/login {"token":"wrong"}` | `401 invalid_credential` | W |
| F3 | lockout after repeated failures | 5 failures from one address | `429 {"error":"locked","retry_in":<seconds>}`; subsequent attempts also `429` | W |
| F4 | successful login clears the counter | correct token after F3 window expires | `200` | W |
| F5 | session probe | `GET /v1/owner/session` with and without the cookie | `{authenticated:true,…}` / `{authenticated:false}` (both `200`) | W |
| F6 | mutation without CSRF | `POST /v1/controls` with a session but no `x-csrf` header | `403 csrf_required` | W |
| F7 | mutation with CSRF | same call with the session's `csrf` value | `200 {controls:{…}}` | W |
| F8 | logout revokes | `POST /v1/owner/logout`, then reuse the cookie | `200 {signed_out:true}`, then `401 owner_authentication_required` | W |
| F9 | expired admin session | wait past `Max-Age=900` (or revoke by logout) | `401 owner_authentication_required` | W |
| F10 | recovery code is single-use and time-boxed | `POST /v1/recovery` ⇒ `{code, expires_in_seconds:900}`; redeem twice | first `200`, second `401 invalid_recovery_code` | W |
| F11 | console page hardening | `GET /owner` | `200` with CSP, no inline secret, `cache-control: no-store` (`owner-gateway/owner-console.js`) | C |
| F12 | temporary bridge account lifecycle | `POST /api/ai/accounts` (owner session) ⇒ activate ⇒ login ⇒ disable ⇒ login | creation `200`; login before activation refused; after activation `200`; after `…/disable` refused immediately | B |

F12 creates a **temporary account**; §I removes it. Use a name that cannot be mistaken for a person
(`qa-rc1-temp-account`).

---

## G. Service key, rate limiting, audit

| ID | Case | Action | Expected | Where |
|---|---|---|---|---|
| G1 | service key required on every service route | call `/v1/authorize`, `/v1/ratelimit`, `/v1/approvals/request`, `/v1/approvals/check`, `/v1/approvals/verify`, `/v1/oauth/*` with no key | `401 service_authentication_required` | W |
| G2 | service key cannot administer | use the service key on `/v1/clients`, `/v1/controls`, `/v1/audit` | `401 owner_authentication_required` (the key is accepted only where it is documented) | W |
| G3 | shared limiter allows under the cap | `POST /v1/ratelimit {key:"qa-rc1", limit:5, window:60}` | `200 {allowed:true, used, limit:5, window:60, retry_after}` | W |
| G4 | shared limiter refuses over the cap | repeat | `200 {allowed:false, used>5, …}` — the Worker reports; the **bridge** turns it into `429 shared_rate_limit` with `Retry-After` | W/B |
| G5 | counter is shared across bridge processes | issue the same key from two bridge instances | the count is cumulative; per-process allowances cannot multiply | B |
| G6 | rate limiter fails closed | point the bridge at an unreachable Worker | protected call refuses (`gateway_unavailable`), it does not silently stop counting | B |
| G7 | audit trail records allows and denials | after §B–§F, `GET /v1/audit` | ≥200 newest rows with `client, action, scope, ok, detail`; denials present (`missing scope`, `platform_access_denied`, `kill_switch_active`, `superseded_token`) | W |
| G8 | no credential material in audit | search the audit payload for the token string used in B1 | absent (only ids, operations, scopes, detail) | W |

Audit is bounded to the newest 200 rows per call, so capture the export before creating hundreds of
extra rows.

---

## H. Bridge, proxy and same-origin checks

| ID | Case | Action | Expected | Where |
|---|---|---|---|---|
| H1 | status reports authoritative mode | `GET /api/ai/status` | `authorization.mode:"authoritative"`, `cache:"none"`, `url_configured:true`, `secret_configured:true` | B |
| H2 | MCP requires a bearer | `POST /mcp` without `Authorization` | `401` `Client credential required` | B |
| H3 | host guard | send `Host: <other>` at the bridge (bypassing the proxy) | `403 Invalid Host` (the bridge accepts only `127.0.0.1:<port>`) | B |
| H4 | origin guard | browser mutation with a foreign `Origin` | `403` (exact UI origin required) | B |
| H5 | secure session cookie | log in to the owner UI over HTTPS and inspect `Set-Cookie` | `Secure; HttpOnly; SameSite=Strict; Path=/api/ai` (`RFQ_COOKIE_SECURE=1`) | B |
| H6 | streaming upload ceiling | upload one file just under and one over `RFQ_ATTACHMENT_MAX_BYTES` | under: streamed; over: `413 attachment_too_large: <size> > <ceiling>` (proxy `client_max_body_size` must be ≥ the ceiling) | B |
| H7 | no caching of API responses | `curl -sI <DESK_ORIGIN>/api/ai/status` | `Cache-Control: no-store` | B |
| H8 | owner console is **not** proxied | `GET <DESK_ORIGIN>/owner` | not the owner console (the console lives on the Worker origin only) | B |

H1–H8 are the cases that catch the two most common production mistakes: a proxy that rewrites `Host`
and a bridge started without the authoritative gateway.

---

## I. Cleanup of temporary objects

Run at the end of the window, owner-side, and record completion in the results table.

```bash
# 1. revoke every synthetic client (there is no delete; revoke is the supported terminal state)
curl -s -H "authorization: Bearer $OWNER_TOKEN" <WORKER_HOST>/v1/clients
curl -s -X POST -H "authorization: Bearer $OWNER_TOKEN" <WORKER_HOST>/v1/clients/<QA_CLIENT_ID>/revoke

# 2. remove synthetic approvals only — match on the QA reason prefix, never on a client wildcard
npx wrangler d1 execute <D1_NAME> --remote --command \
  "DELETE FROM approvals WHERE reason LIKE 'qa-rc1-%'"
```

- OAuth clients registered during D1 cannot be deleted through the Worker; revoke them and leave a
  note in the results table (`revoked, retained as audit evidence`).
- The temporary bridge account from F12: `…/disable`, then confirm a login attempt is refused.
- Temporary tokens: destroy the shell history/file they were written to. Do not “clean up” by
  deleting audit rows — they are the evidence that the cases ran.
- Re-arm the kill switch if the window ends without sign-off.

---

## J. Results table (copy per run)

| ID | Result (PASS/FAIL/BLOCKED) | Observed status + error | Evidence (file / screenshot name) | Notes |
|---|---|---|---|---|
| B1 | | | | |
| … | | | | |
| J-total | PASS: __ / FAIL: __ / BLOCKED: __ | | | |

Sign-off requires: **no FAIL**, and every BLOCKED case named with the REQUIRED INPUT it waits on.
A BLOCKED OAuth case (D1–D21) must be reported as “OAuth not verified live”, never as “OAuth works”
— see `docs/rc1/CHATGPT_MCP_GUIDE.md`.
