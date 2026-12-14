# RFQ Desk v19 RC.1 — delivery workflow

Where am I? Run `node <skill>/scripts/workflow.mjs next`.

## Where everything lives

| what | path |
|---|---|
| phase state (machine) | `.hermes/workflow/WORKFLOW.json` |
| phase contracts | `.hermes/workflow/0X_*/CONTEXT.md` |
| unit state (multi-session) | `.hermes/plan/STATUS.json` |
| unit contracts | `.hermes/plan/units/<id>.json` |
| review verdicts | `.hermes/plan/reviews/<id>-verdict.json` |

## Phases

1. `01_plan/` — plan (planner): a real plan, a valid unit list with an auditor, and one decision per grilled concern
2. `02_approve/` — approve (approver (the human)): a named approval whose hash still matches the plan, and every declared skill/tool resolves
3. `03_build/` — build (implementer + reviewer): every unit merged, every verdict approve, no open blocker finding
4. `04_audit/` — audit (auditor): verdict: clean, at least one recorded exit 0, and no blocked verdict
5. `05_verify/` — verify (verifier): at least one exit 0 recorded and no unexplained non-zero exit
6. `06_ship/` — ship (final reviewer): a decision line, a final signature, and a fresh gate exit recorded

## Go here for…

- writing/refreshing the plan → `01_plan/`
- starting or resuming a unit → `02_build/` (then `multi-session-delivery`)
- reviewing a unit → `03_review/` (then `unit-review-agent`)
- proving it runs → `04_verify/`
- deciding merge/release → `05_ship/`

## Rules

- One phase per session. Read your phase `CONTEXT.md`, not the others.
- `advance` runs the check; a fail means the artifact is not there yet.
- Never edit `WORKFLOW.json` by hand.
