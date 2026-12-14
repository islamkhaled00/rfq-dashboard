# 3. build — phase contract

Role: implementer + reviewer

One job: finish this phase and leave the artifact that proves it.

## Load

`multi-session-delivery`, `unit-review-agent`, `open-code-review`

Optional: `security-review`

Load only those. Another phase's references, another project's plan, and the previous session's
reasoning are out of scope — if you need them, the artifact is missing something, so fix the artifact.

## Produce

.hermes/plan/STATUS.json (all merged) · .hermes/plan/reviews/<id>-verdict.json

Write these as files in this folder (or the path named), with a first heading that names the file and
its job. Anything left in the conversation is lost when the session ends.

## Check

every unit merged, every verdict approve, no open blocker finding

Run it:

```bash
node <skill>/scripts/workflow.mjs check --phase <n>
```

The script writes `check.md` here, starting with `pass` or `fail: <why>`. A `fail` stops the run: fix
the artifact, do not edit `WORKFLOW.json`.

## Do not

- advance by hand, or by asking nicely;
- summarise instead of writing the artifact;
- load or edit the other phases' folders;
- make a decision in chat and leave it there.
