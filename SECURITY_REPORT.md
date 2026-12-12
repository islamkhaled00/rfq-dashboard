# SECURITY REPORT — RFQ Desk v19.0.0-alpha.3

**Source commit described by this report:** `071327c`.
**Added by:** a documentation-only commit after `071327c` (no source change).
**Tag:** `v19.0.0-alpha.3` → `071327c`.

> **This is not an independent security audit and not a certification.** It is a report by the
> author of the code on the controls that exist, the tests that exercise them, and the gaps that
> remain. Nothing here was assessed by a third party. Do not present it as audit evidence.

## 1. Controls and their coverage

| Control | Where | Tested by | State |
|---|---|---|---|
| Owner authentication (single-use bootstrap page, HttpOnly + SameSite=Strict + path-scoped cookie) | `store.bootstrap`, `/api/ai/bootstrap` | `test_bridge.test_streamed_body_limit_cookie_and_disabled_state` asserts the cookie flags, single-use code and `303` to the exact UI origin | working |
| Owner mutations require exact `Origin` **and** `X-RFQ-Review: 1` | `server.api` | same test (wrong Host/Origin → 403) | working |
| API key lifecycle: create, kinds, scopes, expiry, rate limit, rotate, revoke, enable/disable, last-used, usage | `gateway.py`, `/api/ai/clients*` | `test_gateway` (9/9) + api-keys screen 10/10 | working |
| Tokens stored as SHA-256 digests, plaintext shown once | `gateway.create_client` / `rotate_client` | asserted in `test_gateway` | working |
| OAuth 2.1: authorization code + PKCE **S256**, owner consent, refresh rotation (old refresh revoked), revocation, discovery | `oauth.py` | `test_oauth` 4/4 (code flow, PKCE failure, reuse, owner consent) | working |
| Scope enforcement per tool, server-side | `require()` + `TOOL_SCOPES` (55 tools) | `test_bridge` real MCP sessions; the email test proves `mail.send` cannot call `approve_email` | working |
| **Platform-specific authorization** | `ai_bridge/authz.py` (`PlatformScope`), wired into every platform-dependent tool in `server.py`; grants validated and stored canonically by `gateway.create_client` | `test_authz.py` 11/11 against a real HTTP+MCP bridge: cross-platform reads, writes, exports, archives, attachments, mail, aggregates, registry tools, revocation, audit of refusals | **FIXED in Beta.2 (P0-1)**. The stored record's own `reporting.platformId` is the tenant; a caller-supplied platform id is only a claim. Empty grants: tenant-wide for internal kinds, fail-closed for `chatgpt`/`hermes`/`platform`. Remaining: grant *issue* UI still lists registry ids (aliases resolve, unknown ids are refused 422), and supplier-directory rows stay global (documented, not tenant-scoped). |
| Credential revocation is immediate on the gateway | `worker.js` `/v1/clients/{id}/revoke`; in authoritative mode every protected call gets a fresh decision | `worker.runtime.test.mjs` 5/5 + `test_owner_gateway.test_03` (revoke → next MCP call refused) | working |
| Rate limiting (per client, fixed 60 s window, default 120) | `gateway.rate_check` | `test_gateway` (pinned window via `at=`; overflow → 429; new window resets) | working; fixed-window, not sliding, and no global cap |
| Audit logging of every allowed and refused decision, written **before** the call returns | `gateway.audit` | `test_gateway` (ok/denied ordering), runtime audit assertions, email test asserts per-tool names | working; no integrity chain, no retention policy, reads capped at 500 |
| Global kill switch | bridge `kill_switch` control + Worker kill switch | `test_gateway`, browser control-center, runtime test (503 on the data plane while `/health` and `/v1/recover` stay reachable) | working |
| Emergency recovery code: single-use, 15-minute expiry, clears the kill switch | Worker `/v1/recovery` + `/v1/recover` | runtime test: redeem once, replay → `401 invalid_recovery_code` | working |
| Fail-closed authorization | `ai_bridge/owngateway.py` + `/v1/authorize` on the Worker (authoritative mode), or `require()` in local development mode | `test_owner_gateway.py` 10/10: 8 against real `wrangler dev` + local D1 (allow/deny/revoke/kill switch/recovery/replay/outage) and 2 binding-rule suites | **FIXED in Beta.2 (P0-2)** for Worker-issued credentials: one direct decision per protected operation, no cache, no local fallback in production. OAuth-issued tokens are refused in authoritative mode and deferred to RC.1 (documented in `SECURITY_HARDENING_REPORT.md`). |
| SSRF protection | `ai_bridge/netguard.py` (`approve`/`fetch`) plus `platforms.validate_base_url` for the URL authority | `test_netguard.py` 16/16: scheme/port/authority rules, private + metadata + mixed answers, DNS rebinding (incl. numeric and IPv4-mapped forms), redirect re-validation and header stripping, hop/byte/timeout limits, isolated local fixture, `RFQ_ENV=production` killing the dev switch, `Connectors.fetch` refusing and logging | **FIXED in Beta.2 (P0-3)** for call-time enforcement: resolution happens once, the socket is dialled to the checked IP with the real SNI, and each redirect is re-validated. Residual risk (host egress control, mutually-trusted DNS, hosting admin) documented in `docs/security/SSRF_RESIDUAL_RISK.md`. |
| Attachment validation | `attachments.py`: content-addressed paths, names refused (not rewritten) on separators, `..`, control characters, reserved device names, hidden files, trailing dot/space; 1 byte…10 MiB; digest verified on write and on read | `test_verification_attachment_store_refuses_unsafe_input` (traversal, `CON.pdf`, bad slot/base64/digest, unknown RFQ, oversize) | working |
| ZIP integrity and path traversal | `export_archive`: relative `attachments/<rfq>/<lang>-<slot>-<name>` entries, name validated first, manifest with digests and `completeness.missing`, no absolute paths, no symlinks | byte-for-byte archive test (xlsx/pdf/zip/png) + packaging test CRC (`testzip()`) | working |
| Spreadsheet formula injection | `spreadsheet.safe_cell` prefixes `= + - @ \t \r`; hyperlink only from a stored published URL | `test_master_workbook_columns_and_injection_guard`, workbook integration test on a `=SUM(...)` title | working |
| Owner-only full database backups | `download_backup` refuses non-owner credential kinds (`backup_owner_only`) | `test_verification_attachment_store_refuses_unsafe_input` (engineer credential → 403) | working |
| Secret management | secrets only via `wrangler secret put` / generated `.dev.vars` (gitignored); no token in `wrangler.toml`; package builder **refuses** to ship `OWNER_TOKEN=own_`, `SIGNING_KEY=`, private-key markers; `git grep` scan for `ghp_`, `github_pat_`, `sk-`, `AKIA`, `xox*`, `BEGIN * PRIVATE KEY` over tracked files finds nothing | `PackagingTests` (secret-marker assertion) + manual `git grep` scan at `071327c` | working; the local `.dev.vars` exists untracked and holds throwaway test secrets |
| Mock connector isolation | `engineer/mock_connector` prints a banner, publishes only `https://mock.invalid/...`, stores nothing, accepts any bearer | contract suite runs against it; guide and README forbid production registration | **convention + documentation only.** No code switch stops an operator from registering it as a platform. |
| Prompt-injection resistance | tool descriptions are static; caller-provided `source_label` is treated as unverified data and never as authorization; approval/publish are separate, owner-scoped operations | reasoning-path assertions across tests (labels, approval separation) | **partial**: record text is not sanitised for model consumption, so a hostile record body could still steer a model that reads it. No test measures this. |

## 2. Known gaps, ranked

1. ~~**Platform restrictions are not enforced**~~ - **closed in Beta.2 P0-1** (`ai_bridge/authz.py`, `test_authz.py`). Scope is no longer the only boundary.
2. ~~**SSRF is host-string based.**~~ - **closed in Beta.2 P0-3** (`ai_bridge/netguard.py`): the destination is resolved once, the connection is pinned to a checked address, and every redirect hop is re-validated. Registration still validates the authority only, which is intentional (documented in `docs/security/SSRF_RESIDUAL_RISK.md`).
3. **Remote-administration limitation:** the engineer hosts the bridge. Anyone with
   administrator access to that machine can read `rfq.sqlite3`, the attachment blobs and the
   process environment. "Owner-only backup" controls the API surface, not the filesystem. The
   owner's real protection is contractual and operational: a separate host, OS-level accounts,
   disk encryption and backups the engineer cannot silently alter.
4. **Rate limiting is a fixed window** per client; burst at a window edge is possible, and there
   is no global ceiling.
5. **Audit log has no integrity chain** (no HMAC/append-only proof), no retention/rotation, and
   a small process-local SQLite store — an administrator can edit it.
6. **Data at rest is unencrypted** (SQLite + blobs in `0700` directories). OS disk encryption is
   the only protection.
7. **Prompt-injection resistance is partial** (see above) and untested.
8. **Attachment size vs transport:** the store accepts 10 MiB, but an MCP request body is capped
   at 256 KiB, so large files cannot arrive over MCP today.
9. **Worker validated locally only**: `wrangler dev` + local D1. Remote deployment, TLS, WAF and
   real secret rotation are untested. `wrangler.toml` deliberately keeps `REPLACE_WITH_D1_ID`.
10. **No independent review, no penetration test, no dependency-vulnerability scan** was run as
    part of this release.

## 3. What was *not* claimed

- No "security certification", no "audited", no "production-hardened".
- No protection against a malicious hosting administrator, and none is possible while the
  engineer keeps root-equivalent access.
- No protection against a compromised owner browser or a stolen owner credential.
- No claim that a mock connector can be safely exposed; it must never be registered as a
  production platform.

## 4. Evidence trail

```
python -m unittest discover -s ai_bridge -p "test_*.py" -t .      # 40 OK
./node_modules/.bin/vitest run --config vitest.rfq.config.ts     # 78 passed
bash tools/run-acceptance.sh                                     # 8/8 steps
bash owner-gateway/run-runtime-checks.sh                         # 5/5 on workerd + local D1
bash tools/run-admin-checks.sh                                   # 60/60 browser assertions
git grep -nI -E "(BEGIN [A-Z ]*PRIVATE KEY|ghp_|github_pat_|sk-|AKIA|xox[baprs]-)"   # no hits
```
