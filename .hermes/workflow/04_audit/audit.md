# Audit — the merged project

One job: try to break what was built, with evidence, and fix what is inside your ownership.

## How to read the code

Not as the author. As the person who has to ship it:

- run it the way a user would (the real command, not a unit test);
- read every changed file against `.hermes/workflow/01_plan/plan.md` — behavior, not style;
- check the seams: what the units promised each other, error paths, empty input, Arabic/UTF-8,
  repeated calls, a second process;
- for a web surface, drive it (`webapp-testing`) instead of trusting a screenshot.

## Findings

One line per defect: `severity | file:line | what | evidence (command → output)`.

Blocker means: merge would break a user, the gate, or the contract.

## Fixing

- Inside your own `owns` globs: fix it, commit, add a regression test, and record the finding as fixed.
- Outside your globs: do **not** touch it. Write the finding, and the planner adds a fix unit; the
  build phase re-opens before this audit can pass again.

## Verdict

End the file with one of these, and the commands you actually ran:

```
verdict: <clean|blocked>
- npm run test:all → exit 0
```

A `blocked` verdict stops the delivery. There is no "known bugs, ship anyway" path in this workflow
unless the final reviewer writes that decision into `06_ship/ship.md`.
