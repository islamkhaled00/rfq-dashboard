## Beta.2.1 corrections

The independent review of the Beta.2 archives found four P0 defects; all are fixed and
covered by `ai_bridge/test_review_corrections.py` (9 tests):

1. the MCP `delete_attachment` tool did not require the approval the REST route required;
2. deletion approvals were bound to the RFQ only, not to the language, slot and digest;
3. sensitive exports used non-consuming checks and three formats had none, so exports
   could be repeated and CSV/ZIP approvals were reusable;
4. PDF statistics aggregated every email and quotation in the database instead of the
   caller's authorized RFQs.

Documentation drift (10 MiB limits, 60 s caching advice, `launch_local.py`, "OAuth not
implemented", stale test counts) is corrected in the same commit. Detail:
`INDEPENDENT_REVIEW_CORRECTIONS.md`.

# SECURITY HARDENING REPORT — RFQ Desk v19.0.0-beta.2 (in progress)

**Status: partial.** Only the modules marked *done* below are implemented and tested. This
file is updated at each verified module; anything not listed is not claimed.

Author: the author of the code. **Not an independent audit, not a certification.**

## 1. P0-1 — Platform authorization (done, two commits)

`dcfd0f9` introduced `ai_bridge/authz.py` and wired it into every platform-dependent path.
`ea3464b` replaced the beta.1.1 "empty grant means unrestricted" guess with the approved
explicit modes.

| Requirement | State | Evidence |
|---|---|---|
| Record's stored platform is the tenant | done | `test_authz.py` (cross-platform reads, writes, exports, attachments) |
| Caller-supplied platform ids are claims only | done | `list_rfqs(platform='tenders-sa')` on a made-eg client → 403 |
| `none` / `selected` / `all` modes | done | `clients.platform_mode`, `PLATFORM_MODES` |
| Empty grant never means unrestricted | done | default-deny test across engineer/chatgpt/hermes/employee/reporting/platform/legacy agent key |
| Kind is not authority | done | `PlatformScope.for_client` ignores `kind` entirely |
| `all` is an explicit owner grant, still scope-limited | done | all-platform client with `rfq.read` cannot create |
| Grants independent of scopes | done | same test |
| Safe migration of beta.1.1 rows | done | narrows only (`none`/`selected`), one audit row per credential, idempotent |
| Owner-only grant modification | done | `POST /api/ai/clients/{id}/platforms`; client credential → 401 |
| UI exposes the modes | done | `api-keys.tsx` create form + per-row editor; live browser check 12/12 |
| Cross-platform attachments / mail / aggregates | done | `test_authz.py` |

Known limits: the supplier directory (`directory.py`) is a global table with no tenant key,
so it is not filtered; it holds supplier names/contacts, not RFQ or quotation content.
Quotations are scoped through their RFQ.

## 2. P0-2 — Authoritative owner gateway (done for Worker-issued credentials)

`/v1/authorize` on the Worker + `ai_bridge/owngateway.py` on the bridge.

| Requirement | State | Evidence |
|---|---|---|
| Worker is the authorization service for protected calls | done | `test_owner_gateway.py` against real `wrangler dev` + local D1 |
| Direct verification, no cache | done | one decision request per protected operation; `describe()['cache'] == 'none'` |
| Sensitive/targeted operations revalidate immediately before execution | done | `PlatformScope._revalidate` → fresh Worker decision bound to platform+record |
| Decision bound to client/operation/scope/platform/record/audience/request id | done | `OwnerGateway._validate` + `DecisionBindingTests` |
| Replay rejected | done | Worker `authorizations` table; second use → 409 `replayed_request` |
| Freshness | done | `issued_at` ±30 s; decision lifetime 15 s |
| Revocation immediate | done | revoke → next call `revoked_or_disabled` |
| Kill switch fails closed, recovery stays reachable | done | `test_04`; recovery is single-use and re-replay → 401 |
| Worker outage fails closed | done | `test_07` |
| Invalid/mismatched response rejected | done | `DecisionBindingTests` (7 mismatch cases + expiry) |
| Service credential distinct from Owner Master | done | `test_05`; constructor refuses identical values |
| Service credential cannot administer | done | `/v1/controls` with the service key → 401 |
| Production refuses local authorization | done | `OwnerGateway` raises when `APP_ENV=production` without URL/secret |
| Local development mode is explicit | done | `authorization.mode = local_development` in `/api/ai/status` + startup audit row |
| Queued/background reauthorization | **not applicable yet** — no background job queue exists in this build; when P1 synchronization jobs are added they must call `authorize` at execution time, not enqueue time | — |

### Symmetric service credential — documented limits

`OWNER_GATEWAY_VERIFY_SECRET` is a shared secret between the bridge and the Worker. It is
not the Owner Master token and not the token-signing key, and the Worker accepts it on
`/v1/authorize` only. Consequences, stated plainly:

* anyone who can read the bridge's environment can request decisions *for a token they
  already hold* — they cannot mint tokens (no signing key) and cannot administrate.
* it does not protect against an administrator of the engineer-hosted machine, who can also
  edit the bridge to skip verification entirely. The gateway constrains *legitimate*
  operations; it cannot constrain a hostile host. See `docs/security/SSRF_RESIDUAL_RISK.md`
  for the same limitation in the outbound path.
* rotation requires updating both secrets; there is no dual-key window in Beta.2.

### OAuth in authoritative mode (implemented, not deferred)

The local OAuth server keeps its protocol work (registration policy, exact redirect URI,
PKCE S256, single-use codes, refresh rotation) and delegates *issuance* to the Worker:

* `POST /v1/oauth/register` (service-authenticated) creates the authoritative client row
  **inactive** with the registered scopes and `platform_mode=none`. No token can be issued
  until the owner enables it (`/v1/clients/{id}/enable`) and optionally sets a platform
  grant (`/v1/clients/{id}/platforms`). That is owner-authorized activation.
* `POST /v1/oauth/issue` signs the access token with the Worker key, for that row only, and
  clamps the lifetime to `TOKEN_TTL_SECONDS`. A request for any scope the row does not hold
  is refused as `scope_escalation`, so the backend cannot hand out wider credentials than
  the owner granted.
* Access tokens are therefore exactly the credentials the Owner Gateway authorizes on every
  protected call: revocation, kill switch and platform grants apply to OAuth clients too.
* Refresh tokens stay local (opaque, rotating). Presenting an already-rotated refresh token
  is treated as reuse: the whole family is revoked in its own committed transaction and the
  request is refused (`refresh_token_reuse`). The family revocation is deliberately not part
  of the failing transaction, or a rollback could leave the family alive.
* A client registered without scopes can no longer inherit whatever it asks for: authorize()
  refuses a client with no registered scope (this was an escalation path in beta.1.1).
* `/api/ai/oauth/*` no longer requires the UI Origin header, because its callers are MCP
  clients rather than this UI; those endpoints carry no ambient cookie authority and are
  protected by PKCE, single-use codes and the owner-consent step.

Measured limits: token-level revocation of a single OAuth access token is not implemented -
revocation is at the client level in the Worker, which is immediate and applies to every
token that client holds. `/api/ai/oauth/revoke` in authoritative mode therefore reports
`revoked: 0` and the owner revokes the client instead. Documented, not hidden.

## 2b. OAuth revocation and delegated issuance (done)

Tokens now carry a token id (`jti`) and a family id (`fam`): `clientId.exp.jti.fam.sig`.

| Requirement | State | Evidence |
|---|---|---|
| Individual access-token revocation | done | `/api/ai/oauth/revoke` → Worker; next call `token_revoked` |
| Refresh-token revocation (family) | done | `token_type_hint=refresh_token` revokes the family |
| Token-family revocation after reuse | done | reuse → family revoked at the Worker, live access tokens die (`token_family_revoked`) |
| Client-wide revocation / deactivation | done | existing `/v1/clients/{id}/revoke|enable`, checked on every decision |
| Worker rejects revoked tokens on every protected request | done | `tokenDead()` lookup in `/v1/authorize` before any decision |
| Bounded revocation storage | done | rows carry the token's expiry and are deleted when expired |
| Non-disclosing revoke responses | done | unknown/already-revoked → 200 `{revoked:false}`, never an oracle |
| No false success when the gateway is down | done | bridge returns 503 instead of `revoked:true` |
| Issuance bound to an authorization transaction | done | one-shot grant created at consent; issue requires it |
| Service credential alone cannot mint | done | no grant → `grant_required`; fabricated → `unknown_grant`; cross-client → 403; spent → `grant_already_used` |
| Scope escalation from the backend | done | grant scopes ⊆ owner row; requested ⊆ grant |
| Refresh rotation still works | done | spent family + hard mint budget (500), no time-based 429 |

Trust boundaries, stated exactly: the service credential can *ask* for a decision and can
redeem a grant that the bridge created after owner consent + PKCE verification. It cannot
create a grant without an owner-driven authorization, cannot widen scopes, cannot sign a
token, cannot revive a revoked family, and cannot reach owner administration. A compromised
bridge can therefore issue tokens only for clients the owner enabled, inside the family that
the bridge itself created for a real consent step, and every one of them can be revoked at
the Worker.

## 2c. Authentication hardening found while testing

* Login throttling was keyed on the client address, and uvicorn's proxy-header middleware
  trusts `X-Forwarded-For` from loopback, so a caller could rotate buckets. Buckets are now
  the account only, with a global failure ceiling; the address is recorded for audit only and
  is never used for a security decision.
* A production process refuses to start without `RFQ_COOKIE_SECURE=1` (session cookies must
  be Secure). TLS may terminate at a proxy the app cannot detect; nothing here reads
  forwarded headers to guess it.

## 2d. Independent owner console (done)

The Owner Master credential is now entered **only** on the Worker's own origin, in a page the
Worker serves. The engineer-hosted application cannot read the field, the response or the
session cookie.

| Requirement | State | Evidence |
|---|---|---|
| Owner authentication on the independent origin | done | `GET /owner`; `POST /v1/owner/login` |
| Short-lived admin session (15 min) | done | `admin_sessions.expires_at`, cookie `Max-Age=900` |
| Session revocation / logout | done | `POST /v1/owner/logout` revokes the row; test asserts 401 after |
| CSRF protection | done | token derived from the session (`hmac(SIGNING_KEY,'csrf:'+token)`), required on every mutation as `x-csrf`; missing → 403 `csrf_required` |
| Strict origin / framing / CSP | done | `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `default-src 'none'` with per-response nonce, `referrer-policy: no-referrer`, `cache-control: no-store`, HSTS on https |
| No third-party scripts | done | test asserts no `src="http`, nonce-scoped inline script only |
| Rate limiting | done | 5 failures per `CF-Connecting-IP` → 15 min lock (429 `retry_in`) |
| No credential logging | done | audit records the outcome and the fact of a session, never the credential or the cookie |
| No Owner Master on the bridge / in the frontend | done | bridge has no route that accepts it; the RFQ screen links to the console instead of collecting it |
| Works when the engineer backend is down | done | the console only talks to the Worker; no bridge request |
| Sensitive operations (all-platform grants, controls, recovery, rotation) | done | performed in the console, each audited |
| Secrets disclosed only at issuance | done | list responses carry no token; `rotate`/`create` return the new secret once, in the console |

Trust boundaries stated plainly: the console is only as trustworthy as the Worker origin. It
cannot protect the owner from someone who controls the Cloudflare account or DNS for that
origin, and it cannot protect the engineer-hosted data from the hosting administrator. It does
prevent the *engineer-hosted frontend* from ever seeing the Owner Master, which is the
previous design's fatal flaw. `CF-Connecting-IP` is trusted because Cloudflare sets it and
strips client-supplied values; if this Worker were ever served off Cloudflare, that assumption
must be re-checked before relying on the login lock.

## 2e. Unified RFQ Desk credential screen

One screen, two explicit modes (no second administrative screen):

* **authoritative** - shows the authoritative-source panel and a link to the owner console at
  the configured gateway origin. It deliberately does **not** render local SQLite clients as
  usable credentials, and it offers no local create/rotate path in this mode.
* **local_development** - the existing screen, now behind a persistent
  `LOCAL DEVELOPMENT — NOT PRODUCTION CREDENTIALS` banner, with the full local table.

There is no silent fallback: the mode comes from `/api/ai/status.authorization.mode`, and a
local owner session means nothing to the Worker (asserted in the runtime suite).

## 2f. Independent OAuth consent (FIXED - finding closed)

The previous design let the bridge create a grant after checking its own owner cookie, so the
Worker trusted a backend assertion that an owner had approved. That path is removed.

How it works now:

1. `GET /api/ai/oauth/authorize` on the bridge validates the client, the exact redirect URI,
   the PKCE S256 challenge and the requested scopes, records a **pending transaction** locally
   (`oauth_tx`, 5 minutes) and redirects the browser to
   `<OWNER_GATEWAY_URL>/owner/consent?...`.
2. The consent page is served by the **Worker origin**. It re-validates every field against its
   own registry (`clients`, `oauth_redirects`, scopes, activation) and shows: client name /
   id / type, activation, exact registered redirect, audience, platform mode and grants,
   requested scopes, offline access, and which scopes are sensitive. Nothing is approved by
   the page load.
3. Approval requires an owner session **on that origin** plus the session-derived CSRF token,
   as a `POST /v1/owner/consent`. The Worker re-validates the form fields it just rendered
   (they are not trusted), then creates the grant itself, bound to client, redirect, challenge,
   transaction and scope set. `tx` is UNIQUE, so one transaction yields at most one grant.
4. The Worker redirects to `<BRIDGE_ORIGIN>/api/ai/oauth/consent-callback?tx&grant&client&state`.
   The bridge spends the transaction atomically, refuses a `client` that does not match the
   transaction it recorded (`client_binding_mismatch`), and only then issues its own single-use,
   PKCE-bound authorization code to the registered redirect URI.
5. `POST /v1/oauth/grant` no longer exists: the service credential cannot reach it (it falls
   through to the owner gate), and issuance refuses anything without a grant created by step 3.

| Requirement | State | Evidence |
|---|---|---|
| Independent owner authentication for consent | done | `test_07`: anonymous consent page has no approve button, POST → 401 |
| Backend cannot fabricate consent | done | `test_07`: service key POST → 401; `/v1/oauth/grant` not routable |
| Local owner session cannot approve | done | Worker requires its own origin session; a bridge cookie is meaningless there (`test_02`, `test_21`) |
| Explicit reject path | done | `test_08`: `error=access_denied`, no code |
| Scope / client / challenge tampering | done | `test_09`: `scope_escalation`, `client_binding_mismatch`, invalid challenge, `csrf_required` |
| Transaction replay | done | `test_09`: second decision → 409 `transaction_already_decided`; callback replay → 409 |
| Code replay / PKCE | done | `test_09`: second exchange 400, wrong verifier 400 |
| Expired transaction | done | `test_10` |
| Concurrent redemption is exactly-once | done | `test_14`: two exchanges → `[200, 400]`; two approvals → `[303, 409]` |
| Issuance bound to a real approval | done | `test_13`: `grant_required`, `unknown_grant`, cross-client refused, `grant_already_used` |
| Refresh rotation / family revocation | done | `test_11`: reuse → family dead at the Worker |
| Inactive / revoked client | done | `test_07` (activation), `test_13` (revoked) |
| Kill switch / outage | done | `test_04`, `test_98` |

Residual notes: the bridge still *relays* consent (it holds the transaction and issues its own
code), so a compromised bridge can refuse to complete a flow, but it cannot create, widen or
replay an approval - the grant's existence, client, redirect, challenge and scopes are the
Worker's. The Worker trusts `BRIDGE_ORIGIN` from its own configuration for the return hop, so
the return destination is operator-controlled, not attacker-controlled.

## 2g. Protected-path matrix and production build safety (done)

* `docs/security/PROTECTED_PATHS.md` is generated from `ai_bridge/server.py` by
  `tools/protected-paths.py` (55 tools, scope, platform enforcement, revalidation, audit) plus
  the REST surface and an explicit statement of the three gaps. It is a derived artifact, so a
  tool that loses its platform check appears as `global` the next time the generator runs.
* There is **no durable job queue** in this build: email is synchronous and approval-gated,
  publication/unpublication return `integration_unavailable`, synchronization has no transport.
  No queued action can execute later with stale authority; the prerequisite for future jobs is
  recorded, not claimed as done.
* Production safety is now enforced and tested (`ai_bridge/test_production_safety.py`, 8 tests):
  the built bundle contains no TanStack/React Query devtools, no source maps and none of the old
  mock-auth markers; no tracked file carries credential-shaped material (packaging guards that
  contain the marker literals are exempted); a production process refuses to start without the
  owner gateway or without `RFQ_COOKIE_SECURE=1`; the mock connector cannot be registered in
  production; `src/stores/auth-store.ts` no longer keeps a fake access token in a JS cookie.

## 3. P0-3 — Outbound/SSRF policy (done)

`ai_bridge/netguard.py`; 16 tests; residual risk documented separately. Unchanged by the
Owner Gateway work except that the bridge's own service call goes through it
(`OwnerGateway.authorize` → `netguard.fetch`, redirects disabled, 64 KiB cap).

## 4. Not started

* P0-5 OAuth/credential hardening beyond what P0-2/P0-4 touched: access-token denylisting,
  dual-key rotation window, per-IP registration throttling.
* Unified Worker-backed credential management screen (one screen that talks to the
  authoritative source in production and clearly labels local development credentials).
* P1 attachment transfer ≥25 MiB, data protection/backups, prompt-injection approvals,
  rate limiting, production build safety.
* P2 UI refinements, engineer package, the remaining required documents, Beta.2 release.

## 4b. P0-4 — production authentication (done)

`ai_bridge/authn.py` replaces the browser-only `mockUser` path. Accounts are owner-provisioned
with a one-time activation code (no public registration), passwords use scrypt, sessions are
opaque SHA-256 digests in HttpOnly+SameSite=Strict cookies scoped to `/api/ai` with 12 h
absolute / 30 min idle expiry, CSRF tokens are derived from the session, logins are throttled
per (email, address) with exponential lockout, disabled accounts are refused on every request,
and password change/disable revokes sessions. Owner authority accepts the bootstrap cookie or
an active owner-role session; a client-supplied role is never trusted. Development identities
come from `tools/create-account.py`, which refuses to run when `APP_ENV=production`.
Evidence: `test_authn.py` 13/13 over a real bridge, plus a source-scan test that fails if
`mockUser`, `mock-access-token` or `setAccessToken(` reappear in the sign-in path.

## 5. Test evidence (this working tree)

```
python -m unittest discover -s ai_bridge -p "test_*.py" -t .     # 109 OK
  ai_bridge/test_authz.py            17   platform authorization + modes + migration
  ai_bridge/test_owner_gateway.py    21   19 against real workerd+D1 (authz, consent, OAuth, revocation, console), 2 binding
  ai_bridge/test_authn.py            15   accounts, sessions, CSRF, lockout, forwarded headers, admin routes
  ai_bridge/test_netguard.py         16   outbound policy
  pre-existing                       40
./node_modules/.bin/vitest run --config vitest.rfq.config.ts     # 78 passed
./node_modules/.bin/tsc -b                                       # clean
node tools/check-admin-api-keys.mjs (live 8798 + 8788)           # 12/12
```

Not run for this module: `tools/run-acceptance.sh` end to end (it now includes the Worker
integration step), Playwright checks for the other six admin screens, and any deployment to
Cloudflare. No production platform, email or MCP exposure was touched.
