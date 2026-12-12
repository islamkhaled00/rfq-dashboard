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

### OAuth in authoritative mode

The local OAuth 2.1 server mints opaque tokens stored in local SQLite, which the Worker
cannot verify. Minting them in authoritative mode would be a false claim of authorization,
so `/api/ai/oauth/authorize` and `/api/ai/oauth/token` refuse with
`oauth_unavailable: authoritative owner gateway mode issues credentials through the Worker`
(asserted in `test_08`). Local development keeps the existing OAuth flow and its PKCE tests.
**Disposition: deferred to RC.1** together with the Worker-side OAuth exchange; it is not
marked fixed.

## 3. P0-3 — Outbound/SSRF policy (done)

`ai_bridge/netguard.py`; 16 tests; residual risk documented separately. Unchanged by the
Owner Gateway work except that the bridge's own service call goes through it
(`OwnerGateway.authorize` → `netguard.fetch`, redirects disabled, 64 KiB cap).

## 4. Not started

* P0-4 production authentication (the `mockUser` / `mock-access-token` path in
  `src/features/auth/sign-in/components/user-auth-form.tsx` is still present and is still
  client-side only — it grants no API access, because every protected call now needs a
  Worker decision, but it must not ship).
* P0-5 OAuth/API-key hardening beyond what P0-2 touched.
* P1 attachment transfer ≥25 MiB, data protection/backups, prompt-injection approvals,
  rate limiting, production build safety.
* P2 UI refinements, engineer package, the remaining required documents, Beta.2 release.

## 5. Test evidence (this working tree)

```
python -m unittest discover -s ai_bridge -p "test_*.py" -t .     # 83 OK
  ai_bridge/test_authz.py            17   platform authorization + modes + migration
  ai_bridge/test_owner_gateway.py    10   8 against real workerd+D1, 2 binding rules
  ai_bridge/test_netguard.py         16   outbound policy
  pre-existing                       40
./node_modules/.bin/vitest run --config vitest.rfq.config.ts     # 78 passed
./node_modules/.bin/tsc -b                                       # clean
node tools/check-admin-api-keys.mjs (live 8798 + 8788)           # 12/12
```

Not run for this module: `tools/run-acceptance.sh` end to end (it now includes the Worker
integration step), Playwright checks for the other six admin screens, and any deployment to
Cloudflare. No production platform, email or MCP exposure was touched.
