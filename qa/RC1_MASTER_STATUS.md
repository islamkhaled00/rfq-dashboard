# RC.1 Master Status

Updated: 2026-12-14 (orchestrator)

## Integrated revision

- Branch `v19`, HEAD `6b5c22e` **plus uncommitted RC.1-B.1 harness corrections** (10 files).
- Checkpoint of that work: `refs/checkpoints/rc1-b1-harness` = `2363e6a`.
- Approved release preserved untouched: `v19.0.0-beta.2.1` and every earlier tag/asset.

## Workflow

`.hermes/workflow/` — plan approved by the owner (hash `8837ef43…`), 7 units, 1 auditor.
Phase 1 (plan) ✓, phase 2 (approve) ✓, phase 3 (build) not started in `multi-session-delivery`.

## Workstreams

| stage | session scope | state | evidence |
|---|---|---|---|
| RC.1-A | binding suite | PASS | `ai_bridge/test_rc1_binding.py` 5/5 |
| RC.1-B.1 | harness lifecycle, migration acceptance | VERIFYING | `qa/lifecycle-check*.log`, `qa/gate-final*.log`, `qa/rc1-b1-root-cause.md` |
| RC.1-B.2 | migration compatibility + owner runbook | NOT STARTED | unit u1 |
| RC.1-C | approval binding, mock SMTP/connector | NOT STARTED | unit u2 |
| RC.1-D | authorization matrix, credential/OAuth lifecycle | NOT STARTED | unit u3 |
| RC.1-E | PDF isolation, Excel contract, CI | NOT STARTED | unit u4 |
| RC.1-F | engineer package | NOT STARTED | unit u5 |
| RC.1-G/H | owner deployment prep, ChatGPT MCP | DOCS READY FOR REVIEW | `docs/rc1/` (5 docs), unit u6 |
| audit | adversarial review of the integrated result | NOT STARTED | unit aud |

## Known blockers

1. RC.1-B.1: the API-rotation rewrite of tests 05/07/08/10 lost shared helpers; restored
   (`ensure_migrated`, `force_legacy_schema`, `reset_credential_state`, `wait_for_acceptance`,
   `sql_retry`, `verify`, `authorize`). Re-verification in progress — no PASS claimed.
2. Historical failures are preserved verbatim; nothing was rewritten to look green.

## Owner actions required

- Approve integration of each workstream into `v19` when it reports READY FOR INTEGRATION.
- Authorize production migration/deployment separately (never done by the agent).
- Provide the missing production inputs listed per document in `docs/rc1/`.

## RC.1-G/H deliverables (documentation only)

| Document | Covers |
|---|---|
| `docs/rc1/OWNER_DEPLOYMENT_RUNBOOK.md` | preflight, deployed-version identification, D1 schema/migration inspection, backup + Time Travel bookmark, maintenance window, migrate→deploy→rotate→restart order, secret preservation, post-deploy checks, rollback, restore, credential reissuance, OAuth checks, restore-revival warning + reconciliation |
| `docs/rc1/PRODUCTION_VERIFICATION_MATRIX.md` | 91 post-deploy cases (credentials, grants, OAuth, replay, kill switch, owner login/recovery, service key, audit, proxy) with expected status/error and temp-object cleanup |
| `docs/rc1/ENGINEER_INTEGRATION_GUIDE.md` | same-origin HTTPS layout, proxy directives, secure cookies, MCP endpoint, OAuth discovery/callback, service auth, shared rate limiting, health/monitoring, failure handling, REQUIRED INPUT list |
| `docs/rc1/CHATGPT_MCP_GUIDE.md` | direct ChatGPT→`/mcp` connection, owner-account confirmations, OAuth vs bearer, evidence of a real connection, explicit "not verified live" |
| `docs/rc1/CREDENTIAL_HANDOFF.md` | service secret only, never-list, secure delivery/storage, rotation, exposure playbook, offboarding |

Nothing was executed against Cloudflare; no account id, token or secret appears in these files.

### Gaps recorded while writing them (need a decision, not a doc edit)

1. `docs/security/PRODUCTION_PROXY.md` cites a bridge flag `--public-host` that does not exist in
   `ai_bridge/__main__.py` / `ai_bridge/server.py`; the bridge hardcodes the `Host` check to
   `127.0.0.1:<port>`.
2. Public OAuth discovery cannot work: the issuer is hardcoded to `http://127.0.0.1:<port>`
   (`ai_bridge/server.py`, `ai_bridge/oauth.py`). ChatGPT OAuth is therefore **not** deployable
   without a code change; the ChatGPT guide says so explicitly.
3. The OAuth well-known paths are missing from the proxy example, which routes only `/api/ai/` and
   `/mcp`.
4. `enable_chatgpt` / `enable_hermes` / `enable_platforms` are stored and audited at the Worker but
   only `kill_switch` is enforced there; stopping a client requires revoke/disable.
5. `RFQ_REQUIRE_WORKER=1` is an acceptance-gate/test variable (`ai_bridge/test_owner_gateway.py`,
   `tools/run-acceptance.sh`), not a runtime production setting; the runbook records it as such.

