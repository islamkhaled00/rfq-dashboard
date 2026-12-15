# RC.1 Master Status

Updated: 2026-12-15 (session 3 — documentation reconciliation against the implementation).

## Revision under test

- Branch `rc1/session-docs-final`, HEAD **695176f** (`test(rc1-f): clean-extract evidence for the
  accepted revision fa19b59`).
- The engineer package artifact was built from **fa19b59**; `695176f` adds only the clean-extract
  evidence test and no product code.
- Nothing in this file was produced against production. No Cloudflare command was executed, and no
  account id, database id, token, secret or bookmark appears here or in any RC.1 document.
- Project-wide gate: **one** valid pass exists at the accepted revision — `qa/evidence-review.md` R9
  (`qa/integration-gate5.log`: `Ran 333 tests` · `OK` · `=== head === fa19b598…`), with the
  dirty-tree caveat recorded there. Nothing in this session re-ran it.

## Workstream table

State vocabulary: **PASS** = the suite was run in this worktree and returned green;
**PASS (local)** = green locally, but the production-side equivalent is unrun;
**NOT RUN HERE** = the suite exists but cannot execute in this worktree (needs Wrangler/workerd or
network) — nothing is claimed about it; **DOCS DONE** = documentation only, no runtime claim.

| Unit | Scope | State | Evidence file (the thing that proves it) |
|---|---|---|---|
| **RC.1-A** | Approval binding: email payload + publication intent | **PASS** | `ai_bridge/test_rc1_binding.py` — 59 tests, `OK` (run 2026-12-15 in this worktree: `python -m unittest ai_bridge.test_rc1_binding`, 1027 s) |
| **RC.1-B.1** | Harness lifecycle, migration acceptance, fixture fidelity | **STALE / NOT RUN HERE** | `qa/evidence-review.md` — audit of the B.1 evidence: the 5×/reverse/stress/gateway/binding logs were produced on `1a4ef43`, **not** on the accepted `fa19b59`, so they are STALE; the only VALID pass is the project gate R9 (`qa/integration-gate5.log`: `Ran 333 tests` · `OK` · `=== head === fa19b598…`, with a dirty-tree caveat). `qa/rc1-b1-root-cause.md` explains the old `test_09` fixture defect. `ai_bridge/test_d1_migration.py` needs `owner-gateway/node_modules/.bin/wrangler`, absent here. `qa/*.log` are git-ignored and live only in the primary worktree |
| **RC.1-B.2** | Migration compatibility + owner runbook | **DOCS DONE / TESTS NOT RUN HERE** | `docs/migration/OWNER_MIGRATION_RUNBOOK.md` (canonical, §§0–15); proof suite `ai_bridge/test_migration_compat.py` needs Wrangler + workerd |
| **RC.1-C** | Approval binding, mock SMTP, mock connector | **PASS** | `ai_bridge/test_rc1_binding.py` (email classes `test_01…test_14`, publication classes `test_01…test_15`), `ai_bridge/mailer.py`, `ai_bridge/connectors.py::PublicationExecutor` |
| **RC.1-D** | Authorization matrix, credential/OAuth lifecycle, runtime Worker switch | **PASS (local)** | `ai_bridge/test_authz.py` 17 tests `OK`; `ai_bridge/test_worker_enforcement.py` + `ai_bridge/test_production_safety.py` 42 tests `OK` (1 skip); `ai_bridge/test_oauth.py` 4 tests `OK`. The Worker-side suites ran **once** on the accepted revision inside the valid project gate (`qa/evidence-review.md` R9: 333 tests, `test_owner_gateway` at 44 tests); they are **NOT RUN HERE** (Wrangler absent), and `owner-gateway/worker.runtime.test.mjs` / `worker.test.mjs` are unrun in this worktree |
| **RC.1-E** | PDF isolation, Excel contract, CI gating | **NOT RUN HERE** | `ai_bridge/pdf_report.py`, `ai_bridge/spreadsheet.py`; in-tree proof lives in `ai_bridge/test_bridge.py` (`test_verification_pdf_report_is_a_real_document`, the `export_excel` cases) which was not run in this session; prior visual artifact `qa/platform-reports-pdf-visual.json` |
| **RC.1-F** | Engineer package (build + clean-extract install proof) | **PASS** | `docs/deployment/RC1-F-EVIDENCE.md`, `docs/deployment/evidence/RC1-F-clean-extract.json` (archive `sha256 a2f13ab8…cbd6`, `source_commit fa19b598…`), `docs/deployment/evidence/RC1-F-built-assets.json`, `engineer/INSTALL.md` |
| **RC.1-G** | Owner deployment preparation: runbook, verification matrix, engineer guide, credential handoff | **DOCS DONE** | `docs/migration/OWNER_MIGRATION_RUNBOOK.md`, `docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md`, `docs/rc1/ENGINEER_INTEGRATION_GUIDE.md`, `docs/rc1/CREDENTIAL_HANDOFF.md`, `docs/rc1/OWNER_DEPLOYMENT_RUNBOOK.md` (pointer) |
| **RC.1-H** | Direct ChatGPT → `/mcp` | **DOCS DONE — not verified live** | `docs/rc1/CHATGPT_MCP_GUIDE.md` ("LIVE OAUTH WAS **NOT** VERIFIED HERE") |

### Environment facts behind the NOT RUN HERE rows

- `owner-gateway/node_modules/.bin/wrangler` does not exist in this worktree, so every suite that
  drives a real Worker (D1 migration, migration compatibility, owner-gateway integration, worker
  runtime) cannot execute. They skip or fail by design (`RFQ_REQUIRE_WORKER=1` makes a missing
  Wrangler a failure rather than a skip).
- No test in this session touched a network, a mailbox, a platform or Cloudflare. The suites used
  loopback bridges, a recording provider and in-process mock connectors.

## Values verified in code for the RC.1-G/H documents

Every environment variable named in the RC.1 docs was read from the implementation at `695176f`:

| Variable | Where it is read | What it does |
|---|---|---|
| `RFQ_PUBLIC_ORIGIN` | `ai_bridge/oauth.py:32`, `resolve_public_origin` `:78–109` | the one public origin: issuer, both `/.well-known` docs, all advertised endpoints, `resource`, token audience, and the `Host` allow-list entry |
| `RFQ_PUBLIC_ORIGIN_FILE` | `ai_bridge/oauth.py:34`, `:90–97` | a one-line file holding the same value |
| `APP_ENV` | `ai_bridge/oauth.py:87`, `ai_bridge/owngateway.py:62`, `ai_bridge/authz.py:82`, `ai_bridge/authn.py:110` | selects production: public origin becomes mandatory, gateway becomes authoritative, secure cookies become mandatory |
| `RFQ_REQUIRE_WORKER` | `ai_bridge/authz.py:55–96` (`worker_switch`, `worker_required`, `enforcement_environment`), `ai_bridge/server.py:133` | runtime switch equal to `OWNER_GATEWAY_REQUIRED`/production; missing config is a startup refusal |
| `OWNER_GATEWAY_REQUIRED` | `ai_bridge/owngateway.py:65–68`, normalised by `ai_bridge/authz.py:95` | forces authoritative mode |
| `OWNER_GATEWAY_URL` / `OWNER_GATEWAY_VERIFY_SECRET` | `ai_bridge/owngateway.py:55–56`, `:69–81` | authoritative gateway address and the service secret (refused if missing in production, or if equal to `OWNER_TOKEN`) |
| `OWNER_GATEWAY_TIMEOUT_MS` | `ai_bridge/owngateway.py:57–61` | decision timeout, default 1500 ms, clamped 200–10000 |
| `RATE_LIMIT_BACKEND` | `ai_bridge/server.py:252–268` | `worker` moves counting to `POST /v1/ratelimit`; refuses to start without an authoritative gateway |
| `RATE_WINDOW` (imported constant) | `ai_bridge/gateway.py:72`, imported at `ai_bridge/server.py:26`, used `:258–266` | 60 s window **and** the fallback cap the bridge asks for (`RATE_LIMIT` = 120 is only the local default) |
| `RFQ_COOKIE_SECURE` | `ai_bridge/authn.py:105–111`, used `ai_bridge/server.py:1427`, `:1451` | sets `Secure` on both the bootstrap and the session cookie; mandatory under `APP_ENV=production` |
| `RFQ_ALLOW_HTTPS_ORIGIN` | `ai_bridge/server.py:107`, `valid_ui_origin` | permits an `https` `--ui-origin` |
| `OWNER_TOKEN` | `ai_bridge/owngateway.py:77–81` | only used to refuse a service secret that equals it; the bridge never needs it otherwise |

## Documentation corrections made in this session

Each of these was a statement in the RC.1 documents that the code at `695176f` contradicts:

1. **"The OAuth issuer is hardcoded to `http://127.0.0.1:<port>`; there is no environment
   variable"** — wrong. `resolve_public_origin()`/`validate_public_origin()`
   (`ai_bridge/oauth.py`) resolve `RFQ_PUBLIC_ORIGIN` (or `RFQ_PUBLIC_ORIGIN_FILE`), require
   `https` outside local mode, refuse a loopback origin in production, and never read `Host` or
   `X-Forwarded-*`. Public discovery is now a configuration + proxy-routing task, not a code change.
2. **"`RFQ_REQUIRE_WORKER=1` is only a test flag"** — wrong. `ai_bridge/authz.py` makes it a runtime
   switch that normalises into the authoritative path, and missing configuration refuses to start
   with `RFQ_REQUIRE_WORKER: … refusing to start`.
3. **"The bridge accepts only `Host: 127.0.0.1:<port>`"** — incomplete. `allowed_hosts` is
   `{127.0.0.1:<port>, <RFQ_PUBLIC_ORIGIN host>}` (`ai_bridge/server.py:126`).
4. **"A revoked or disabled client answers `403 revoked_or_disabled`"** — wrong on the two decision
   surfaces: `/v1/verify` and `/v1/authorize` answer **`401`**; `403` is reserved for policy
   denials. The matrix now carries the full contract table (`PRODUCTION_VERIFICATION_MATRIX.md` §B.0)
   including the three surfaces that intentionally differ (`/v1/approvals/*`, `/v1/oauth/refresh`).
5. **Two runbooks.** `docs/rc1/OWNER_DEPLOYMENT_RUNBOOK.md` duplicated the migration procedure and
   drifted from it. It is now a pointer; `docs/migration/OWNER_MIGRATION_RUNBOOK.md` is the single
   authoritative runbook (rationale in the pointer file).
6. **`RATE_LIMIT_BACKEND=worker` description** — the docs said "default window 60 s"; the code also
   asks for `limit = RATE_WINDOW` (60) when no per-client limit is passed, while the local default is
   `RATE_LIMIT` (120). Documented as the real behaviour, with the per-client cap as REQUIRED INPUT.
7. **`RFQ_COOKIE_SECURE=1` description** — it now sets `Secure` on *both* cookies (`rfq_owner`
   bootstrap and `rfq_session`), not only the session, and it is a hard startup requirement in
   production (`ai_bridge/authn.py`).
8. **Deployment branch/commit in the old sign-off** (`v19 @ 7673e4c`, branch
   `rc1/session-gh-prep`) — replaced with `<BRANCH> @ <COMMIT>` marked REQUIRED INPUT, because the
   deployed commit cannot be asserted from a document.
9. **`--public-host`** — still does not exist, but the gap it described is closed by
   `RFQ_PUBLIC_ORIGIN`; the docs no longer call it a blocker.

## Owner actions required

1. Supply the REQUIRED INPUT list in `docs/migration/OWNER_MIGRATION_RUNBOOK.md` §0.1 (worker URL,
   real `database_id`, account access path, `<DESK_ORIGIN>`, data dir, window, Cloudflare plan,
   per-client rate limit, whether the `enable_*` flags are safety controls) and the per-document
   lists in `PRODUCTION_VERIFICATION_MATRIX.md`, `ENGINEER_INTEGRATION_GUIDE.md` §1.1,
   `CHATGPT_MCP_GUIDE.md` §8, `CREDENTIAL_HANDOFF.md` §10.
2. Approve or refuse `/mcp` exposure for RC.1 (`docs/security/PRODUCTION_PROXY.md`, checklist item 4);
   the proxy must then forward both `/.well-known/` paths.
3. Authorize the maintenance window and run the runbook — the agent does not migrate or deploy.
4. Confirm the ChatGPT workspace capabilities on the account before any connector attempt (§3 of the
   ChatGPT guide); no live OAuth has been verified.
5. Decide the `enable_chatgpt` / `enable_hermes` / `enable_platforms` question: stored and audited at
   the Worker, not enforced there.
6. Choose whether a per-client shared rate limit is set at the Worker, since the bridge's fallback
   cap is 60/60 s.

## Open items that are not documentation

1. **Wrangler is absent from this worktree**, so RC.1-B.1/B.2/D/E production-side suites are unrun
   here (`ai_bridge/test_d1_migration.py`, `ai_bridge/test_migration_compat.py`,
   `ai_bridge/test_owner_gateway.py`, `owner-gateway/worker.runtime.test.mjs`). Install
   `owner-gateway` dependencies, then run `bash tools/run-acceptance.sh`.
2. **`qa/*.log` are git-ignored** (`.gitignore` line 7) and live only in the primary worktree
   `E:/dvp made in egypt/rfq-dashboard-repo/qa/`. The B.1 repeatability logs there are against
   `1a4ef43`; see `qa/evidence-review.md` for the minimum rerun set on `fa19b59`/`695176f`.
3. **`/v1/approvals/*` and `/v1/oauth/refresh` answer `403` for dead-credential conditions** where the
   two decision surfaces answer `401`. Recorded in the matrix as deliberate/surface-specific; if it
   is meant to be one rule, that is a code change, not a doc change.
4. **`ai_bridge/test_authz.py` is sensitive to concurrent execution.** Running two bridge-heavy
   suites at the same time made 8 cases fail with `409 Revision conflict`; standalone the suite is
   green (17/17, 160 s). Run RC.1 suites one at a time.

## Final acceptance addendum — 2026-12-15

The STALE verdict recorded above applied to the evidence produced on `1a4ef43`. The frozen matrix was
re-run on the accepted revision and every mandatory suite is green on one unchanged revision:

| suite | result | log |
|---|---|---|
| migration, 5 consecutive | 15/15 OK ×5 (674 · 532 · 882 · 653 · 701 s) | `qa/gate-rc1-final.log` |
| migration, reverse order | 15/15 OK (597 s) | same |
| rotation and replay | 2/2 OK | same |
| owner gateway | 44/44 OK | same |
| approval binding | 59/59 OK | same |
| single-RFQ PDF isolation | 6/6 OK | same |
| full discovery | **339/339 OK** (2189 s) | same |
| leftover workerd/wrangler | 0 | same |

Revision `c9b6d4c` (dirty=0 at start and at end). `v19` carries one further commit, `ed2b94d`, whose
only change is `.github/workflows/rc1-acceptance.yml`; `git diff c9b6d4c ed2b94d -- . ':!.github'`
is empty, so the tested source and the committed source are identical.

CI: runs `49534331353` and `49534403616` on `ed2b94d` are `completed / success` (2 jobs each),
verified through the public GitHub API. The earlier run `49520895043` failed with 0 jobs because
`${{ runner.temp }}` sat in workflow-level `env`; that is fixed. CI excludes only classes that need
a local workerd/D1 (named on every run) plus one built-`dist` packaging test, which stays in the
local gate.

Final package: `dist/RFQ-Desk-Engineer-RC1-v19-rc.1.zip`, 4,508,398 bytes, 525 entries,
55 tools, 107 frontend files, sha256 `ba1e4c53f81608c89d16bf1d54fc1b6c825c350e994ffbb86868c8259e2f0555`,
source commit `ed2b94d`, clean install 23/23.
### Known limitation recorded by the owner

GitHub Actions reports `ERR_PNPM_IGNORED_BUILDS` during the dependency install step. It is recorded
here as a limitation and does not block development: the frontend is built with the project's own
lockfile, the built `dist/` ships in the package, and the clean-install verification serves it
(3/3 asset requests 200). The owner approved keeping the engineer-packaging test in the mandatory
local gate rather than CI; it is not removed and not weakened.

CI log counts confirmed by the owner: backend 271/271, vitest 88/88 across 14 files, 51 JS files
syntax-checked, both jobs succeeded on `ed2b94d`.
