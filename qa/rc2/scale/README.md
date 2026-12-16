# RC.2 production-scale simulation

Synthetic production volume, driven through the *real* surfaces: two bridges in their own
processes on loopback, the real backup job API, RC.2-E's real `owner_backup.py`, the real
portable archive, and RC.2-C's real restore engine. Nothing in `ai_bridge/` is mocked, patched
on disk, or bypassed. The only synthetic thing is the business data.

The numbers and the two defects this found are written up in
[`docs/rc2/SCALE_SIMULATION.md`](../../../docs/rc2/SCALE_SIMULATION.md).

## Run it

```bash
# production scale: 10,000 requests, 1,000 suppliers, 2,000 attachments, 15 platforms
python qa/rc2/scale/run_simulation.py --rfqs 10000 --suppliers 1000 --attachments 2000 --shared 1000

# the largest archive the restore engine will accept (500 requests), end to end
python qa/rc2/scale/run_simulation.py --rfqs 508 --suppliers 120 --attachments 150 --shared 0 --label ceiling
```

Each run writes `qa/rc2/scale/evidence/scale-<label>-<stamp>.json` and leaves its data under
`<repo parent>/rfq-ai-test-scratch/rc2-scale/<label>-<stamp>/` (database, blobs, archives,
downloads, per-bridge logs). Add `--clean` to remove that directory at the end.

Exit code `0` means the run reached its stated result (`PASS` / `PASS_WITH_FINDINGS`); `1`
means it stopped (`RESTORE_BLOCKED`, `ERROR`) and the evidence file says why.

Render any evidence file as markdown tables:

```bash
python qa/rc2/scale/report.py qa/rc2/scale/evidence/scale-10000-*.json
```

## What each file is

| file | role |
|---|---|
| `run_simulation.py` | the phases: provision, register platforms, seed, back up, download, verify, change, increment, destroy A, restore onto B, compare |
| `seed.py` | the dataset (deterministic per index) and the change rounds |
| `simlib.py` | the bridge process, its sampled RSS, the owner console session, the owner CLI, and the independent digest computation |
| `bridge_runner.py` | starts one bridge in its own process, so peak memory is the bridge's own |
| `instrument.py` | installed *inside* that process: counts every SMTP/connector/outbound-connection attempt and refuses it |
| `report.py` | renders an evidence JSON as the markdown tables the document quotes |
| `repro_restore_ceiling.py` | minimal reproduction: 500 requests accepted, 501 refused |
| `repro_chain_deletion.py` | minimal reproduction: a soft deletion in an increment is not applied on restore |

## Why the data is written the way it is

The bulk of the requests are inserted through the bridge's own tables rather than through
`POST /api/ai/central/draft`, because that API refuses its 501st draft (`Local draft limit
reached`) and caps the aggregate payload at 5 MB. The run proves that refusal in phase 4 with a
real HTTP call, records it, and then writes rows that the bridge's own `validate_record`
accepted - so every row is one the engine would have stored, and the limit is documented rather
than worked around silently.
