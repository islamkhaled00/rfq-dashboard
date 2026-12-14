# Ship — the decision

One job: decide what happens to this work, and what is deferred. Load
`finishing-a-developing-branch` for the mechanics of merging/releasing/cleaning up.

## State of the work

- every unit merged, every verdict `approve` (see `.hermes/plan/STATUS.json`)
- audit: `verdict: clean` (`04_audit/audit.md`)
- verification: the recorded exits (`05_verify/verify.md`)

## The decision

Replace the line below. It is the only thing the ship check reads.

decision: TODO — merge / release / park, and what is deferred

## Then sign

```
node scripts/workflow.mjs finalize --by "<your name>" --decision "<same decision, one line>"
```

`finalize` re-runs the project gate **now**, refuses on any open blocker, and writes `FINAL.md` beside
this file. A ship without a fresh exit code is a wish, not a delivery.
