# RC.2 production-scale simulation — backup, download, restore

A synthetic production volume driven through the real RC.2 surfaces: two isolated bridges in
their own processes, the real backup job API, RC.2-E's real `owner_backup.py`, the real portable
archive, and RC.2-C's real restore engine. Nothing in `ai_bridge/` is mocked, patched on disk or
bypassed; the only synthetic thing is the business data.

Everything below is produced by `qa/rc2/scale/run_simulation.py` and recorded in
`qa/rc2/scale/evidence/`. The tables are rendered from those evidence files by
`qa/rc2/scale/report.py`, so any number here can be traced back to the artifact it came from.

---

## 1. Result

| question | answer |
|---|---|
| 15 platforms registered through the API? | yes — `POST /api/ai/platforms`, 15/15 read back from `GET /api/ai/platforms` |
| 10,000 requests seeded with relations? | yes — 11,000 draft rows (10,000 requests + 1,000 shared copies), 1,000 suppliers, 2,000 attachments (126.1 MiB), 12 months of timestamps, every state |
| full backup built and downloaded by the owner's CLI? | yes — 86.5 MiB, verified against the bridge's SHA-256 **and** its own `checksums.sha256` |
| incremental chain? | yes — two increments (10.1 MiB, 12.0 MiB) continuing the full archive, each re-verified, each reproducing A's state digest |
| A destroyed before the restore? | yes — process stopped, port closed, data directory renamed away |
| restored onto a clean B? | **no at 10,000 requests — refused by the engine**, see §9 D1. Proven end-to-end at 500 requests (the engine's own ceiling), where 506 records, 147 attachments and all relations land |
| canonical content digests match? | yes — at 10,000: full and both increments equal A before and after each change; at 500: restored B equals A on every one of the 506 shared records |
| zero email sends / zero publish calls? | yes — zero attempts counted inside both bridge processes, and zero publish/send rows in B's audit log |

---

## 2. Why there are two runs

`ai_bridge/restore.py` refuses any archive holding more than `MAX_RECORDS = 500` requests
(`_cross_check_counts`). That ceiling is hit before any row is planned, so a 9,865-request
archive cannot be restored **at all** — the refusal is not a warning or a partial import.

The instruction was to reduce sizes only if a run genuinely fails, and then to document the
actual sizes, the failure evidence and the extrapolation. So:

* **Run `10000`** — the requested scale. Everything up to and including the downloaded, verified
  chain is proven; the restore is attempted and its refusal is recorded verbatim.
* **Run `ceiling`** — the largest dataset the restore engine accepts (508 rows seeded → exactly
  500 exportable requests). Same pipeline, same code, end to end onto a clean B.

The ceiling run is not a smaller version of the same proof: it is the boundary test. 500 requests
is accepted, 501 is refused (`qa/rc2/scale/repro_restore_ceiling.py`).

---

## 3. How it was driven

| what | how |
|---|---|
| server A and server B | two `uvicorn` bridges, each in its own process (`bridge_runner.py`), separate data directories, separate ports, loopback only |
| owner session | the real bootstrap: read `owner-access.html`, `GET /api/ai/bootstrap?code=…`, `POST /api/ai/config` — the same path a browser takes |
| 15 platforms | `POST /api/ai/platforms` with generated slugs (`scale-north-00` … `scale-oasis-14`), then `GET /api/ai/platforms` to prove 15 |
| credentials | `POST /api/ai/clients` (`kind=owner`, `platform_mode=all`, explicit scopes) |
| full/incremental jobs | `POST /api/ai/approvals` filed by the credential, approved through the console session — then `owner_backup.py run --mode <full or incremental>` queues, waits, downloads and verifies as the owner would |
| archive download | RC.2-E's own CLI over `GET /backup/download` with a single-use signed link |
| independent verification | the CLI's `verify` subcommand, plus the bridge's own `backup_verify` MCP tool, plus a digest recomputed by the harness from A's live rows |
| restore | `restore_preview` then `restore_execute` MCP tools with the downloaded file and its SHA-256 as `confirm` |
| zero-side-effect proof | `instrument.py` installed **inside** each bridge process before `ai_bridge` is imported: it counts `smtplib.SMTP/SMTP_SSL/LMTP`, `Mailer.send`, `Connectors.fetch`, `PublicationTransport.post/send`, `socket.create_connection` and `http.client.*Connection.connect`, and refuses them |
| memory | peak working set sampled every 150 ms **inside** the bridge process (the harness's `Popen` pid is only a launcher stub on this host, so an external sample would be meaningless), with the process-tree figure kept alongside |

The sequence is enforced, not merely described: B is not started until A's process has stopped,
its port is closed and its data directory has been renamed; B's data tables are asserted empty
before the first restore call.

---

## 4. The dataset (run `10000`)

| item | requested | observed |
|---|---|---|
| requests seeded (rows) | 10,000 | 10,000 |
| rows duplicating a request on a second platform | 1,000 | 1,000 |
| suppliers | 1,000 | 1,000 |
| attachments | 2,000 | 2,000 |
| attachment bytes | — | 126.1 MiB |
| platforms registered | 15 | 15 |
| months of timestamps | 12 | 12 |

| table | rows |
|---|---|
| `central_drafts` | 11,000 |
| `central_versions` | 10,000 |
| `central_events` | 16,000 |
| `suppliers` / `supplier_contacts` | 1,000 / 1,000 |
| `dispatches` / `quotations` / `emails` | 4,000 / 1,429 / 770 |
| `attachments` | 2,000 |
| `platforms` | 15 |
| `audit` | 1,201 |

Spread of states in the seeded set: request statuses `pending`/`draft`/`approved`/`published`/
`closed`, collections `active`/`archived`/`deleted`, review states
`pending_review`/`approved`/`rejected`, and delivery rows that are published, withdrawn
(`published: false`, the "unpublished" state), or absent.

985 requests are visible on two platforms and are deduplicated by the backup into one
record carrying both tenants (`RC2S-000001` → `["made-sa","tenders-sa"]`, source ids
`["RC2S-000001","RC2S-000001-S"]`). Attachment types: `pdf`, `csv`, `xlsx`, `docx`, `png`,
`jpg`, `zip`, `dwg`, `mp4`, from 2 KiB to ~1.1 MiB.

---

## 5. Numbers — run `10000`

Result **RESTORE_BLOCKED** (the restore is refused, by design of the engine, see §9 D1) · total
wall clock 597.7 s · evidence `scale-10000-20261216T120949Z.json`.

### Per-phase wall clock

| phase | seconds |
|---|---|
| 1. provision server A (owner bootstrap, credential) | 4.633 |
| 2. register 15 platforms through the registry API | 1.432 |
| 3. seed A (requests, suppliers, attachments, relations) | 376.066 |
| 4. probe the draft write API beyond its own limit | 0.036 |
| 5. full backup through the job API, download and verify | 56.809 |
| 6.1 synthetic changes (edit/create/soft-delete) | 22.192 |
| 7.1 incremental backup 1, download and verify | 31.242 |
| 6.2 synthetic changes (edit/create/soft-delete) | 16.795 |
| 7.2 incremental backup 2, download and verify | 29.792 |
| 8. destroy server A and disconnect it from the downloads | 3.815 |
| 9. start clean server B and create its restore credential | 8.153 |
| 10. restore_preview on the downloaded full archive (refused) | 46.729 |

Seeding dominates because every attachment is written with an `fsync` through
`Attachments.save` (2,000 files, 126 MiB) and every row passes `validate_record`. On a warm page
cache the same phase takes 364–424 s across the three runs of this pipeline on this host.

### Archives: built, downloaded by the owner CLI, verified

| class | size | download+verify | requests | attachments | attachment bytes | sha256 |
|---|---|---|---|---|---|---|
| full | 86.5 MiB | 50.193 s | 9,865 | 1,970 | 124.7 MiB | `880d4d67e51d16a4…` |
| incremental 1 | 10.1 MiB | 28.412 s | 1,393 | 246 | 14.6 MiB | `a702de39c5a8be88…` |
| incremental 2 | 12.0 MiB | 26.375 s | 1,394 | 246 | 16.8 MiB | `470f95e917f254da…` |

The full archive holds 11,853 members (9,865 `records/*.json`, 1,970 attachment files, the
relation files, the workbook, the manifest and `checksums.sha256`) — 59 % of the restore engine's
20,000-member ceiling at this size.

Each increment carries only what changed (1,393 / 1,394 records, 246 attachments each) but also
re-carries the whole supplier directory (1,000 rows, 1,000 contacts) and the audit slice
(1,205–1,250 rows), because a relation is attached to the request set rather than diffed. That
fixed overhead is small (~0.3 MiB); the increments are dominated by the attachments of the
changed requests.

### Resources

| measure | value |
|---|---|
| bridge A peak RSS (archive build, 9,865 records + 1,970 attachment files) | 524.3 MiB |
| bridge B peak RSS (intake conversion + plan of the 86.5 MiB archive) | 320.9 MiB |
| harness peak RSS | 187.5 MiB |
| database after seeding | 51.3 MiB |
| attachment bytes on disk | 126.1 MiB |

Memory is the RC.2-A writer's shape: `_payload` assembles every attachment blob into a list
before `_write` zips them, so peak memory tracks **total attachment bytes**, not the record
count. 126 MiB of attachments → ~524 MiB peak. It extrapolates linearly: an archive with 1 GiB
of attachments needs ~1 GiB of headroom in the bridge process (and would then exceed the
512 MiB `RFQ_BACKUP_MAX_ARCHIVE_MB` refusal anyway).

---

## 6. Numbers — run `ceiling` (the largest restorable size)

Result **PASS_WITH_FINDINGS** · 105.9 s total · 508 rows seeded → **exactly 500 exportable
requests**, the engine's boundary · evidence `scale-ceiling-20261216T123011Z.json`.

| phase | seconds |
|---|---|
| provision server A | 7.712 |
| register 15 platforms | 1.503 |
| seed A (508 requests, 120 suppliers, 150 attachments) | 28.350 |
| full backup, download and verify | 8.835 |
| incremental 1, download and verify | 12.874 |
| incremental 2, download and verify | 7.971 |
| destroy A | 2.724 |
| start clean B | 5.382 |
| restore_preview (accepted) | 9.230 |
| restore_execute: full archive, then each increment | 20.248 |
| verify B: counts, digests, attachment bytes, silence | 0.248 |
| zero-side-effect check | 0.002 |

| archive | size | requests | attachments |
|---|---|---|---|
| full | 7.7 MiB | 500 | 147 |
| incremental 1 | 439.9 KiB | 70 | 18 |
| incremental 2 | 1.7 MiB | 70 | 19 |

Restore onto the clean B:

| archive | journal | status | writes | rows |
|---|---|---|---|---|
| full | `24c8183ce28a7a22` | complete | 1,197 | 500 requests, 120 suppliers, 120 contacts, 200 dispatches, 71 quotations, 39 emails, 147 attachments |
| incremental 1 | `a25bb770d8f03978` | complete | 70 | 70 requests |
| incremental 2 | `a77a93fc9b4cfcee` | complete | 70 | 70 requests |

| measure | value |
|---|---|
| bridge A peak RSS | 121.8 MiB |
| bridge B peak RSS | 115.3 MiB |
| harness peak RSS | 67.7 MiB |

---

## 7. Digest comparison

The harness computes the canonical digest itself, from the live rows, with the producer's own
identity rule (dedup by reference, lowest id wins, soft-deleted rows excluded):
`sha256` over sorted `"<id>:<sha256(record)>"` lines.

| check | run `10000` | run `ceiling` |
|---|---|---|
| full archive manifest `state_sha256` == A before any change | `8f3474c1…` = `8f3474c1…` ✅ | `5cb3d4dc…` = `5cb3d4dc…` ✅ |
| increment 1 manifest digest == A after change round 1 | ✅ | ✅ |
| increment 2 manifest digest == A after change round 2 | ✅ (`88f25bcb…`) | ✅ (`8d0e04ac…`) |
| increment `added`/`modified`/`deletions` id lists == the change log | ✅ (200 added, 1,193 modified, 139 deleted per round) | ✅ (10 added, 70 modified, 7 deleted per round) |
| restored B == A on every shared request | not reached | ✅ **506 / 506**, digest `ae5a2351…` = `ae5a2351…` |
| attachment rows restored == the rows the chain declares | not reached | ✅ **147 / 147**, index digest equal |
| attachment bytes re-hashed on B | not reached | ✅ **147 / 147**, 10.7 MiB, 0 mismatches |
| records on B that should be gone | not reached | ❌ **14 extra** — the deleted ids, §9 D2 |

220 of the 506 restored records differ from A in exactly one field: `status` is rewritten to
`pending`. That is the engine's documented prohibition (`restored records are stored pending
review`), not a data loss, so the comparison covers business content and reports the rewrite
separately.

---

## 8. Zero side effects

Both bridge processes carried the instrumentation. After the whole run — seeding, three backup
jobs, two change rounds, the destroy, the intake conversion, the plan and the restore — the
counters were:

```
A instrumentation counts: {}
B instrumentation counts: {}
B audit rows about publishing or sending: 0
```

An empty map means no attempt of any instrumented kind was made (SMTP construction,
`Mailer.send`, `Connectors.fetch`, `PublicationTransport.post/send`, `socket.create_connection`,
`http.client` connect). The counters are only meaningful because `installed: true` is asserted:
a patch that silently failed would otherwise look identical to a silent process. Restored email
rows are additionally forced into `held`/`draft`/`cancelled` by the engine, and the restore
result carries the engine's own `prohibitions` block (`mailer`/`connectors` never imported).

---

## 9. Defects and limits

### D1 — a production-scale archive cannot be restored at all

```
tool_failed: Error executing tool restore_preview: restore_too_many_records: 9865 > 500 (refused 413)
```

* Where: `ai_bridge/restore.py:60` (`MAX_RECORDS = 500`) enforced by `_cross_check_counts`
  (`restore.py:522`), reached from `load_archive`, i.e. **before** any mode, date range or
  `rfq_ids` selection is applied.
* Effect: a full backup of a real database (9,865 requests) is refused. There is no partial
  restore, no sharded path and no override: selecting a date range or individual ids does not
  help, because the ceiling is checked on the whole archive.
* Cost of the refusal: 46.7 s — the refusal arrives **after** `backup_intake.prepare` has
  extracted and re-zipped the entire 86.5 MiB archive.
* Minimal reproduction: `python qa/rc2/scale/repro_restore_ceiling.py` → `500 requests:
  accepted` / `501 requests: refused -> restore_too_many_records: 501 > 500`.
* The 500 figure is not arbitrary — it is the same ceiling the draft API uses (`central.py:118`),
  i.e. the engine was sized to the local draft workspace, not to a backed-up production
  database.

### D2 — a soft deletion made between backups is not applied by a chain restore

```
extra 14 ['RC2S-000003', 'RC2S-000006', 'RC2S-000070', 'RC2S-000131', …]
```

* Where: `ai_bridge/backup_intake.py:65` — `deleted.json` is listed in `NOT_CARRIED`
  ("soft-deleted requests are not restored as live rows"), and the engine has no deletion list
  of its own: the increment's `manifest.incremental.deletions` and its `changes.json` are both
  ignored by the restore path.
* Effect: restore the full archive, then the increments, and the records deleted after the full
  archive are still live on B. Here 14 of them; in the 10,000 run the same mechanism would leave
  139 records per change round (`changes.json` records 139 deletions, and nothing applies them).
  Everything else about those records is correct, so the damage is exactly "resurrections".
* Minimal reproduction: `python qa/rc2/scale/repro_chain_deletion.py` → A holds
  `['R-1','R-2']` after deleting `R-3`; the increment records `deletions: ['R-3']`; after
  restoring full + increment, B holds `['R-1','R-2','R-3']`.

### L1 — the draft API caps the dataset at 500 drafts / 5 MB

With 10,000 drafts stored, a real `POST /api/ai/central/draft` answers
`422 {"error":"Local draft limit reached"}`. `central.py:118-122` refuses the 501st row and any
write that would push the aggregate payload over 5,000,000 bytes. Consequence for this run: the
bulk cannot be created through the only write API, so the dataset is written through the same
tables with the bridge's own `validate_record` applied to every row (phase 4 records the
refusal as evidence rather than working around it silently). Any deployment expecting
production volume needs an ingestion path that is not the local draft workspace.

### L2 — the backup and restore size ceilings disagree

`backup_jobs.DEFAULT_MAX_ARCHIVE_BYTES` = 512 MiB; `restore.MAX_ARCHIVE_BYTES` = 256 MiB. A
backup the job API is happy to build can therefore be one the restore engine refuses
(`restore_archive_too_large`). Not reached here (86.5 MiB), recorded so the pair is fixed
together rather than one at a time.

### L3 — an encrypted owner archive cannot be handed to the restore engine

The owner's tool defaults to `encrypt: true` and writes a framed AES-256-GCM container
(`RFQBK01`), not a ZIP. `backup_intake.layout_of` opens the file with `zipfile`, so a
default-configured owner backup would fail with `restore_invalid_archive` before the ceiling is
even considered (read from the code path; this run used `encrypt: false` deliberately). The chain
is therefore plaintext ZIP here, with every byte still covered by `checksums.sha256`. Restoring
from an encrypted archive would need a decryption step the bridge does not have.

### L4 — one backup worker

`RFQ_BACKUP_MAX_CONCURRENT` defaults to 1 and `RFQ_BACKUP_MAX_QUEUE` to 4. The three jobs in this
run serialised (no contention was observed), but two operators cannot run a full and an
incremental copy at the same time, and a fifth queued request is refused. The full job occupied
that single worker for most of the 50 s the owner's CLI spent downloading and verifying it.

### Not a defect: increments are not tiny

An `incremental` archive at 10,000 requests is 10.1–12.0 MiB, not a delta of kilobytes: the
supplier directory and the audit slice are re-carried whole, and the attachments of every
changed request travel with it. That is the documented format (a chain is replayed from
verified links, not from a journal), but it means "incremental" saves ~85 % of the full archive
here, not ~99 %.

---

## 10. What this does not prove

* **A real platform.** No connector is installed in this build, so "nothing was published" is
  proven by instrumentation and the engine's own prohibitions, not by a remote platform's
  silence.
* **Restore above 500 requests.** It is refused, so correctness at 10,000 is unproven by
  construction. The 500-record run is the honest maximum.
* **Network conditions.** Everything is loopback HTTP on one host: no TLS termination, no
  latency, no dropped connections, no concurrent client.
* **Disk failure or power loss** during a build or a restore. The journal and the atomic renames
  are exercised only in their happy path here.
* **Data realism.** Sizes, types, timestamps, states and cross-platform duplication are
  realistic; the content is generated text.
* **Another platform.** Windows 10, one 20 GB host, Python 3.14.9, `E:` volume. Peak memory and
  the seeding cost are properties of this machine as much as of the code.

---

## 11. How to re-run

```bash
# 1. production scale (expects exit 1: the restore is refused -> RESTORE_BLOCKED)
python qa/rc2/scale/run_simulation.py --rfqs 10000 --suppliers 1000 --attachments 2000 --shared 1000

# 2. the largest restorable dataset (expects exit 0: PASS_WITH_FINDINGS)
python qa/rc2/scale/run_simulation.py --rfqs 508 --suppliers 120 --attachments 150 --shared 0 --label ceiling

# 3. the two defects on their own, no bridge needed
python qa/rc2/scale/repro_restore_ceiling.py
python qa/rc2/scale/repro_chain_deletion.py

# 4. render any evidence file as the tables above
python qa/rc2/scale/report.py qa/rc2/scale/evidence/scale-10000-*.json
```

Exit code 0 means the run reached `PASS`/`PASS_WITH_FINDINGS`; 1 means it stopped
(`RESTORE_BLOCKED`/`ERROR`) and the evidence file says where. A run leaves its database, blobs,
archives and downloads under `<repo parent>/rfq-ai-test-scratch/rc2-scale/<label>-<stamp>/`
(~410 MiB for the 10,000 run) and its JSON evidence in `qa/rc2/scale/evidence/`. Add `--clean`
to delete the work directory; add `--skip-restore` to stop after A is destroyed.

Wall clock on this host: ~10 min for the 10,000 run (6-7 min of it seeding), ~105 s for the
ceiling run.

---

## 12. Files

| path | role |
|---|---|
| `qa/rc2/scale/run_simulation.py` | the phases and the assertions |
| `qa/rc2/scale/seed.py` | the dataset generator and the change rounds |
| `qa/rc2/scale/simlib.py` | bridge process + RSS, owner session, owner CLI, independent digests |
| `qa/rc2/scale/bridge_runner.py` | one bridge per process |
| `qa/rc2/scale/instrument.py` | side-effect counters installed inside that process |
| `qa/rc2/scale/report.py` | evidence JSON → the tables in this document |
| `qa/rc2/scale/repro_restore_ceiling.py` | D1, minimal |
| `qa/rc2/scale/repro_chain_deletion.py` | D2, minimal |
| `qa/rc2/scale/evidence/scale-10000-*.json` | run 1 evidence |
| `qa/rc2/scale/evidence/scale-ceiling-*.json` | run 2 evidence |
| `qa/rc2/scale/README.md` | the short version for whoever runs it next |
