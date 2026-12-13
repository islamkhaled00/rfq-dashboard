# Security test report — Beta.2.1 (local evidence)

Every number below came from a command run in this working tree. Nothing is a projection, and
"not run" is written as "not run".

## Commands

```bash
python -m unittest discover -s ai_bridge -p "test_*.py" -t .     # backend, 197 tests
python -m unittest ai_bridge.test_owner_gateway                   # 22, real workerd + local D1
./node_modules/.bin/vitest run --config vitest.rfq.config.ts      # 88
./node_modules/.bin/tsc -b                                        # clean
./node_modules/.bin/vite build                                    # production bundle
bash tools/run-attachment-idb-check.sh                            # 11 Playwright checks
```

## Backend suites (197 tests, all passing)

| Area | File | Tests | What is actually asserted |
|---|---|---|---|
| Platform authorization | `test_authz.py` | 18 | cross-platform reads/writes/exports/archives/attachments over real HTTP + MCP; default deny |
| Authentication | `test_authn.py` | 15 | scrypt, activation, sessions, CSRF, lockout, revocation |
| Outbound policy | `test_netguard.py` | 16 | rebinding, mixed DNS answers, redirects, port allow-list, dev switch |
| Owner gateway | `test_owner_gateway.py` | 28 | real workerd + D1: issuance, scope/platform denial, revocation, kill switch, replay, shared rate limiter |
| Attachments | `test_transfers.py` | 29 | 4 KiB–25 MiB roundtrip, oversize, single-use, expiry, quota race, revocation mid-stream, delete, ZIP integrity |
| Production safety | `test_production_safety.py` | 8 | no devtools/mock markers in `dist`, no credentials in tracked files, production refuses unsafe starts |
| Backup / restore | `test_backup_restore.py` | 5 | owner-only backup, blob-carrying archive, restore into a fresh store, credential-free exports, tamper |
| Approvals | `test_approvals.py` | 10 | refusal, embedded-instruction attack, owner exemption, single use, target binding, expiry |
| Suppliers | `test_suppliers.py` | 12 | shared vs platform-private, probing, contacts, legacy rows, reclassification, aggregates/exports |
| Rate limits | `test_rate_limits.py` | 5 | sliding boundary, structured 429 + Retry-After, 8-way concurrency, stored buckets |
| Review corrections | `test_review_corrections.py` | 9 | MCP deletion gate, attachment digest binding, export policy for all five formats, replay refusal, PDF statistics scope |
| Bridge protocol | `test_bridge.py` | remainder | tool surface, idempotency, Excel 12 columns, email state machine, PDF/CSV/JSON/ZIP |

## Browser evidence

Real Chromium via Playwright against vite (8788) and the bridge (8798), owner session cookie:

- uploads: 4 KiB `f181bcaa…`, 1 MiB `115c601a…`, 5 MiB `74eeb277…`, 10 MiB `ba28645f…`,
  25 MiB `af7a0918…` — each stored with the digest the file actually has;
- downloads: all five sizes re-hashed in the browser to the same digest;
- cancel mid-flight then retry: `إلغاء` with no stored state, retry stored `af7a0918…`;
- deletion through the visible control, then `404` on that slot;
- IndexedDB migration (`tools/run-attachment-idb-check.sh`): 11/11 — ar/en rows, digests,
  duplicate skip, originals preserved, failed-item recovery, unauthorized refusal.

## Defects this phase found (all fixed and covered by the tests above)

Interpreter-level and browser-level, not documentation issues:

1. CORS preflight rejected `X-RFQ-Ticket`, `X-RFQ-SHA256` and `DELETE`, blocking every browser
   upload and delete before it reached the bridge.
2. `upload_url` was resolved against the UI origin instead of the bridge, so uploads 404'd.
3. The ticket body read `size` off a wrapper instead of the `File`, so every ticket was refused.
4. `X-RFQ-SHA256` was not exposed via `Access-Control-Expose-Headers`, so no browser client
   could verify a download; `HEAD` was not allowed, so the duplicate check could not read it.
5. `delete_rfq` could never succeed: `central.archive` wrote an undeclared `deleted` field that
   `validate_record` rejects, and the agent actor is barred from archiving.
6. The attachment manifest bound was still 10 MiB, then a hardcoded 26 MiB; it now reads
   `RFQ_ATTACHMENT_MAX_BYTES` through `transfers.max_bytes()`.
7. `download_backup` did not carry attachment bytes, so an "owner backup" could not restore a
   single attachment.
8. The email approval gate ran before the state machine and masked real refusals.

## Not tested / not claimed

- No independent third-party security audit, no certification.
- ChatGPT binary transfer: not tested against a real ChatGPT account (RC.1).
- Distributed rate limiting is tested against real workerd + D1 locally, not in a deployed
  Cloudflare account.
- The production reverse proxy is documented (`docs/security/PRODUCTION_PROXY.md`) but not
  exercised behind a real nginx in this environment.
- Approvals are still decided by the backend's own owner session. Worker-signed approvals are
  **not implemented** — see `PRODUCTION_READINESS_CHECKLIST.md`, release blocker B1.
