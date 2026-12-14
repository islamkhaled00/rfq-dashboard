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
| RC.1-G/H | owner deployment prep, ChatGPT MCP | NOT STARTED | unit u6 |
| audit | adversarial review of the integrated result | NOT STARTED | unit aud |

## Known blockers

1. RC.1-B.1: the API-rotation rewrite of tests 05/07/08/10 lost shared helpers; restored
   (`ensure_migrated`, `force_legacy_schema`, `reset_credential_state`, `wait_for_acceptance`,
   `sql_retry`, `verify`, `authorize`). Re-verification in progress — no PASS claimed.
2. Historical failures are preserved verbatim; nothing was rewritten to look green.

## Owner actions required

- Approve integration of each workstream into `v19` when it reports READY FOR INTEGRATION.
- Authorize production migration/deployment separately (never done by the agent).
- Provide the missing production inputs listed in `docs/rc1/` once unit u6 lands.
