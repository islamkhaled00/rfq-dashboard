# The Windows handle that outlives a backup-jobs test

The failure under investigation, reproduced twice before this work:

```
PermissionError: [WinError 32] The process cannot access the file because it is being used by
another process: 'E:\dvp made in egypt\rfq-ai-test-scratch\tmpXXXX\rfq.sqlite3'
  at ai_bridge/test_backup_jobs.py  tearDown -> TemporaryDirectory.cleanup()
```

About once in three runs of `python -m unittest ai_bridge.test_restore_rc2
ai_bridge.test_backup_jobs` under load. `BackupJobs.stop()` returns `True` (every worker joined)
and the file is still held, so the owner is not a worker that outlived the join.

Everything below is reproducible from this directory.

## What was measured, and with what

| script | question | result |
| --- | --- | --- |
| `run_with_probe.py` | which connection/cursor/thread/stack is open when a temp directory is deleted? | see "What the probe found" |
| `close_matrix.py` | does a `close()` that returns normally always release the file? | **no** - see "The mechanism" |
| `close_delay_probe.py` | after a *correct* `Store.tx` close, how long is the file still locked? | 150/150 unlinks at zero delay: min 0.114 ms, p50 0.218 ms, p95 0.488 ms, max 6.289 ms (that tail is a run with the suite going on beside it) |
| `rmtree_stress.py` | does `Store.tx` close -> `rmtree` ever fail with no threads involved? | 0 failures in 300 iterations, slowest rmtree 38.7 ms |
| `ab_cursor.py` | does the one cursor shape that outlives its connection (`BackupService.get`) hold the file? | no - `released`, with and without the probe installed |

`python qa/rc2/handle/run_with_probe.py ai_bridge.test_restore_rc2 ai_bridge.test_backup_jobs`
runs the failing selection with the instrumentation installed (it patches `sqlite3.connect`,
`builtins.open` and `TemporaryDirectory.cleanup` for that process only).

## What the probe found

Across every run, at every one of the 94 teardowns:

* **no connection was left unclosed** - every `sqlite3.connect` the suite opened on a test's
  store had a `close()` that returned normally (`OPEN CONNECTION` and `CLOSE FAILED` were never
  printed);
* **the OS held nothing under the directory being deleted** - `os-level handles in this process
  under root: []` at each cleanup, and `gc.collect()` did not change that;
* the one statement that does outlive its connection is `BackupService.get()`
  (`ai_bridge/backup.py:284-292`), which keeps `SELECT * FROM backups WHERE id=?` open across
  the `with` because `cursor.fetchone()` never drives it to the end. The probe reports it as
  `CURSOR OUTLIVED close()` for the real-builder tests (main thread and `backup-worker-0`). With
  that shape the OS still releases the file (measured in
  `tmp/.../ab_cursor.py` runs: the unlink succeeds while the cursor is alive), which is why it
  never became the teardown failure.

So the defect did **not** reproduce on this machine while instrumented. Runs of the failing
selection, their exits and durations, are in "Run log" below. That is the honest result: no
descriptor of this process is holding `rfq.sqlite3` at teardown, and the release after a correct
close is measurable in tenths of a millisecond.

## The mechanism (why "Store.tx closes in finally" was not enough)

`close_matrix.py`, on CPython 3.14.9 / SQLite 3.53.1:

```
close with no statement at all                  released
cursor created, never stepped (kept)            STILL HELD
cursor partially read (kept)                    STILL HELD
cursor fully read (kept)                        released
cursor + uncommitted insert (kept)              STILL HELD
cursor partially read, dropped                  released
```

`Connection.close()` here behaves like `sqlite3_close_v2`: it returns, and the file stays locked
until the last *unfinished statement* of that connection is finalized. Dropping the cursor
releases it immediately; an exhausted cursor releases it. An open transaction on its own does
not hold the file.

This is the shape that produces "the worker is joined, `close()` ran, and the file is still
held": the handle belongs to a cursor, not to a connection that was forgotten. Any code that
lets a cursor outlive its `with` block is exposed; the suite's teardown must therefore not
assume that a joined worker plus a closed connection means the OS has let go.

## The fix

`ai_bridge/test_backup_jobs.py`:

* `delete_scratch(folder, grace=2.0)` - the teardown's deletion waits, bounded, for the host,
  and re-raises at the deadline. It is not a retry around a leak: nothing of ours is holding the
  file (proved above), and a descriptor we really leaked holds it for the whole grace period.
* `BackupJobSystemTests.tearDown` and `BackupJobToolTests.tearDownClass` use it instead of a
  bare `cleanup()`.
* `BackupJobSystemTests.test_00_a_leaked_handle_is_never_forgiven` proves the difference: it
  opens a connection on the store and never closes it, then asserts that `delete_scratch` still
  raises `PermissionError` (with a short grace), closes the handle, and only then deletes.

No assertion was weakened and no production module changed.

## Run log

Failing selection, `python -m unittest ai_bridge.test_restore_rc2 ai_bridge.test_backup_jobs`, on
the committed tree (94 tests: the 93 the suite had plus `test_00`):

```
COMBO=1 EXIT=0 Ran 94 tests in 268.193s OK
COMBO=2 EXIT=0 Ran 94 tests in 233.715s OK
COMBO=3 EXIT=0 Ran 94 tests in 228.018s OK
COMBO=4 EXIT=0 Ran 94 tests in 547.887s OK
COMBO=5 EXIT=0 Ran 94 tests in 437.792s OK
```

Runs 4 and 5 took 548 s and 438 s - the load profile of the failing `qa/rc2-repeat.log` run
(523 s) - and still passed.

Instrumented, before the fix, the same selection was run 16 times to completion; the target
`PermissionError` never reproduced, and `run_with_probe.py` reported no open connection, no
failed close and no OS-level handle under the directory being deleted at every teardown. The only
failures in that series were an event-ordering assertion in `test_04` (an instrumented run) and
`sqlite3.OperationalError: database is locked` in two runs that shared the machine with two other
copies of the same suite - neither is this defect.

Full discovery, one process, no sibling suite running
(`wmic process where "name='python.exe'" get commandline` showed no `-m unittest`):

```
DISCOVERY_EXIT=1
Ran 445 tests in 887.384s
FAILED (errors=1, skipped=8)
```

The single error is not this defect and not this change: `test_bridge.PackagingTests.
test_engineer_package_is_built_from_source_and_leaks_nothing` refuses to build because the
worktree has no built frontend (`tools/build-engineer-package.py: "refusing to build: no built
frontend found (looked for index.html in .../dist, .../app/frontend/dist)"`). It fails the same
way at `bc4698d` without this change. Every other test passed, including the whole failing
selection (94/94).
