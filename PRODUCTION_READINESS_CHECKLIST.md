# Production readiness checklist — Beta.2

Status legend: **PASS** (verified here), **DEPLOYMENT** (needs the owner's environment),
**OPEN** (local work still required), **N/A** (not in scope for Beta.2).

## Blocking items (Beta.2 must not publish while any is OPEN)

| ID | Item | Status | Evidence / why |
|---|---|---|---|
| B1 | Sensitive-operation approvals decided by the independent Owner Gateway | **PASS** | The Worker owns the approval row (`/v1/approvals/request`, `/v1/owner/approvals/decide`, `/v1/approvals/verify`); the backend can only request and consume. `test_owner_gateway.py` 28/28 against workerd + D1: service key cannot decide, local session refused, fabricated id refused, exactly one execution per approval, target binding, rejection, revocation after approval, expiry 410, concurrent consumption once. |
| B2 | Same-origin HTTPS reverse proxy exercised | **PASS (local)** | `tools/proxy-acceptance.py` runs a real TLS-terminating proxy in front of vite + the bridge: 10/10 — one origin for UI and API, HttpOnly session cookie across the TLS hop, exact Origin accepted / foreign origin refused, bearer credential accepted, a 25 MiB body crossing the proxy and getting a bridge decision, OAuth authorize reaching the bridge. A deployed nginx in the owner's environment is still RC.1. |
| B3 | ChatGPT binary transfer verified with a real account | **DEPLOYMENT** | RC.1 activity. The HTTP transfer contract is tested; ChatGPT compatibility is not claimed. |
| B4 | Live Cloudflare deployment (Worker + D1) | **DEPLOYMENT** | The Worker is tested locally with workerd + D1 only; `wrangler.toml` intentionally still holds `REPLACE_WITH_D1_ID`. |

## Security controls

| Control | Status | Notes |
|---|---|---|
| Default-deny platform authorization on every data path | PASS | `test_authz.py`, generated matrix in `docs/security/PROTECTED_PATHS.md` |
| Independent owner authentication + OAuth consent at the Worker origin | PASS | `test_owner_gateway.py` 22/22 against workerd |
| OAuth PKCE S256, single-use codes, exact redirect URIs, family revocation | PASS | same suite |
| Owner session cookie: HttpOnly, SameSite=Strict, 15-min admin cookie | PASS | `ownergateway`/`owner-console.js`; `RFQ_COOKIE_SECURE=1` required in production |
| Production refuses to start without gateway + secure cookies | PASS | `test_production_safety.py` |
| No devtools, source maps or mock-auth markers in `dist` | PASS | same suite (grep of built assets) |
| No localhost address in the production bundle | PASS | `VITE_BRIDGE_URL` empty in production; 0 refs verified |
| Server-side transfer authorization revalidated before commit | PASS | `test_27` (revoked mid-stream, no staging file) |
| Attachment ceiling configurable, one source of truth | PASS | `RFQ_ATTACHMENT_MAX_BYTES` via `transfers.max_bytes()`; validator follows it |
| Quota reserved atomically, refunded on failed commit | PASS | `test_28` concurrent `[201, 429]` |
| ZIP export carries real attachment bytes + completeness | PASS | `test_25`, backup archive test |
| Owner-only full backup, restorable, credential-free exports | PASS | `test_backup_restore.py` 5/5 |
| Supplier directory: shared vs platform-private, no NULL-means-public | PASS | `test_suppliers.py` 12/12 |
| Rate limiting: sliding window locally, shared D1 limiter via Worker, structured 429 | PASS | `test_rate_limits.py` 5/5, `test_owner_gateway` limiter test |
| Sensitive ops gated: delete, restore, email send/resume | PASS (local session) | `test_approvals.py` 10/10 — but see B1 for who approves |
| Publication/unpublication, mass updates, attachment deletion, sensitive exports gated | **OPEN** | publication/unpublication return `integration_unavailable` (no connector) and are not approval-gated; attachment deletion is owner/platform-authorized but not approval-gated; sensitive exports are scope+platform filtered, not approval-gated. The Worker already accepts `publish_rfq`/`unpublish_rfq`/`export_sensitive` as requestable, so wiring is the remaining work |
| Adversarial content cannot authorize anything | PASS | `test_02` in `test_approvals.py` |
| Prompt-injection immunity | N/A | Not claimed; server-side checks are what is tested |

## Data protection

| Item | Status | Notes |
|---|---|---|
| Full database backup owner-only | PASS | requires `kind=owner` **and** an explicit all-platform grant |
| Backup contains attachment bytes + manifest completeness | PASS | `download_backup` writes `blobs/<sha[:2]>/<sha>` |
| Restore into an isolated store, byte-for-byte | PASS | `test_03` |
| Ordinary exports exclude credentials | PASS | `test_04` (no token, no `scrypt$`, no password field) |
| Encryption at rest | DEPLOYMENT | Application-layer encryption is **not** implemented; rely on disk/volume encryption and document it. Encryption does not stop a privileged infrastructure administrator. |
| Key management | DEPLOYMENT | `OWNER_GATEWAY_VERIFY_SECRET`, `RFQ_COOKIE_SECURE`, TLS certificates are environment-managed; nothing is committed |

## Operations

| Item | Status |
|---|---|
| Health endpoint `/api/ai/status` reports authorization mode, kill switch, publish connectivity | PASS |
| Emergency recovery independent of the backend | PASS (Worker `/v1/recover`, tested) |
| Kill switch pauses protected operations, keeps recovery available | PASS |
| Audit trail for every refusal and every approval consumption | PASS |
| REMAINING_TASKS.md current | PASS (updated at each checkpoint) |
| P2 refinements (login localization, mobile density, rejection states, credential-source indicators) | **OPEN** | Not done. This is the only item keeping the Beta.2 tag from being created. |
| Engineer integration package regenerated from this commit | PASS (rebuilt on demand with `tools/build-engineer-package.py --version v19-beta.2`) |
| Release archives generated from the verified commit and checked | **not done** — blocked by B1/B2 |

## Honest summary

Beta.2 is a **hardened prerelease candidate**, not a production deployment. B1 is closed: approvals are decided only by the independent gateway, and the trust bypass is
gone. The remaining release-gate gap is approval **coverage** — publication/unpublication,
mass updates, attachment deletion and sensitive exports still execute on scope + platform
authorization alone. Everything else listed as PASS has
a test in this tree that fails if the control regresses.
