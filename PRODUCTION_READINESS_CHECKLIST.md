# Production readiness checklist — Beta.2

Status legend: **PASS** (verified here), **DEPLOYMENT** (needs the owner's environment),
**OPEN** (local work still required), **N/A** (not in scope for Beta.2).

## Blocking items (Beta.2 must not publish while any is OPEN)

| ID | Item | Status | Evidence / why |
|---|---|---|---|
| B1 | Sensitive-operation approvals decided by the independent Owner Gateway, not by the backend's own owner session | **OPEN** | `ai_bridge/approvals.py` binds, expires and consumes approvals, but `POST /api/ai/approvals/{id}/decision` trusts the local owner session. The Worker has no `/v1/approvals` and no signed approval token, so a compromised backend could approve itself. This is the single remaining authorization gap. |
| B2 | Attachment transfers exercised behind a real reverse proxy | **DEPLOYMENT** | `docs/security/PRODUCTION_PROXY.md` documents the required nginx shape (Host, Origin pass-through, unbuffered streaming, body size) and the verification commands; no proxy runs in this environment. |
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
| Publication/unpublication, mass updates, attachment deletion, sensitive exports gated | **OPEN** | publication returns `integration_unavailable` (no connector) and has no approval hook yet; attachment deletion is owner/platform-authorized but not approval-gated; exports are scope+platform filtered, not approval-gated |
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
| Engineer integration package regenerated from this commit | PASS |
| Release archives generated from the verified commit and checked | **not done** — blocked by B1/B2 |

## Honest summary

Beta.2 is a **hardened prerelease candidate**, not a production deployment. The two gaps that
matter for the release gate are B1 (approvals must be decided by the independent gateway) and
the approval coverage of publication/export/deletion paths. Everything else listed as PASS has
a test in this tree that fails if the control regresses.
