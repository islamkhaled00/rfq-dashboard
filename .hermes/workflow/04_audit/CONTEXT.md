# 4. audit — phase contract

Role: auditor

One job: finish this phase and leave the artifact that proves it.

## Load

`multi-session-delivery`, `unit-review-agent`, `webapp-testing`

Optional: `open-code-review`

Load only those. Another phase's references, another project's plan, and the previous session's
reasoning are out of scope — if you need them, the artifact is missing something, so fix the artifact.

## Produce

audit.md (verdict, findings, the commands that were run)

Write these as files in this folder (or the path named), with a first heading that names the file and
its job. Anything left in the conversation is lost when the session ends.

## Check

verdict: clean, at least one recorded exit 0, and no blocked verdict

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
