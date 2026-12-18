# Session 4 — D2 (tzdata / offline install) and the transient `backup_status` 500

Branch `rc21/s4`. Everything below was measured on this machine (Windows 10, Python 3.14.9, git-bash)
against a package built from this commit's tree, in throwaway directories under `E:\tmp\d2`.
Nothing was installed into a system interpreter and no production system was touched.

## 1. The defect, as it was found

`qa/rc21/final/evidence/03-tzdata-defect.json` (commit `9737bfb`, the 18-step packaged acceptance)
recorded it:

```
requirements_lists_tzdata : false
as_shipped_exit           : 1
as_shipped_error          : RuntimeError: backup date filtering needs the Africa/Cairo zone:
                            install the `tzdata` package (or the OS tz database) before enabling
                            the backup foundation
bare_interpreter_probe    : ZoneInfoNotFoundError: No time zone found with key Africa/Cairo
```

Two manifests travel with the engineer package and they disagreed: `ai_bridge/requirements.txt`
mentioned `tzdata` (unpinned) while `app/requirements.txt` — the one `scripts/install.sh` actually
installs — did not mention it at all. On Windows, which ships no IANA database, the installed bridge
therefore died at import: the whole process, exit 1, before any route existed.

## 2. What changed

| File | Change |
|---|---|
| `requirements.txt` (→ `app/requirements.txt`) | `tzdata==2026.6` declared and pinned in the runtime section, with the reason next to it |
| `ai_bridge/requirements.txt` (→ `app/backend/ai_bridge/requirements.txt`) | the same pin, so the two inventories cannot drift apart again |
| `engineer/scripts/install.sh` | one manifest, one verification pass for **every** mode (pip, `--offline`, `--skip-deps`); `PIP_ARGS` is a bash array so a wheelhouse path with spaces works; pip failure exits 3 with the fix, a declared dependency that never arrived exits 4 with the name and the fix |
| `engineer/scripts/health-check.py` | a declared distribution that is absent is now a **failure** (it used to be silently skipped); test-only packages are reported as notes; a new `timezone` check resolves `Africa/Cairo` and prints the January/July offsets |
| `engineer/INSTALL.md` | the wheelhouse recipe (`pip download -r app/requirements.txt -d <dir>`), the exit-code table (3 vs 4), and a `zone data` row in the verify table |
| `tools/build-rc2-packages.py` | the build now refuses to package a tree whose manifests dropped `tzdata` or disagree on its pin, and records `zone_dependency` in the package's checks |

The mechanism is the package's own: a pinned requirement plus the wheelhouse it already documents
(`--offline --wheelhouse`). No new installer, no vendored wheel inside the archive, no download at
install time.

`tzdata` is also *not* importable-through-use the way a code dependency is — nothing imports it, so
an import scan could never have caught its absence. That is why the guard is at the manifest and
health-check level, not in an import list.

## 3. Install evidence (Windows, clean directories, no host site-packages)

`install-offline.txt` — a fresh extraction of the package built from this commit, a wheelhouse built
once on a connected host from the same manifest (38 wheels, including
`tzdata-2026.6-py2.py3-none-any.whl`), then the install entirely offline:

```
$ bash scripts/install.sh --offline --wheelhouse E:/tmp/d2/wheels --data-dir E:/tmp/d2/final-data
package root : E:/tmp/d2/final
python       : .../tools/python-3.14.9.../python3 (3.14.9)
creating virtual environment: .venv
dependencies : offline install from E:/tmp/d2/wheels
Successfully installed ... tzdata-2026.6 uvicorn-0.54.0
dependencies : 10 declared, all present; Africa/Cairo resolves and the bridge package imports
environment  : wrote E:/tmp/d2/final/env/bridge.env (mode 600) from the template
data dir     : E:/tmp/d2/final-data
verifying install
RFQ Desk engineer package — health check (ok)
  [ ok ] dependencies         10 pinned packages match
  [ ok ] timezone             Africa/Cairo resolves: 2:00:00 in January, 3:00:00 in July (Egypt observes DST)
INSTALL_EXIT=0
```

Isolation, measured rather than assumed:

* `.venv/pyvenv.cfg` → `include-system-site-packages = false`
* inside the venv `tzdata` lives at `.venv\Lib\site-packages\tzdata\__init__.py`
* the host interpreter (`.../python-3.14.9+.../python.exe`, the one the venv was built from) cannot
  resolve the zone: `ZoneInfoNotFoundError: No time zone found with key Africa/Cairo`, and has no
  `tzdata` module.

Negative cases, so the new failure is proven and not just described:

| Case | Evidence | Result |
|---|---|---|
| wheelhouse missing `tzdata` | `install-offline-missing-tzdata-exit3.txt` | `exit 3`, pip names `tzdata==2026.6`, the script names the wheelhouse command |
| `--skip-deps` on an interpreter without the manifest's packages | `install-skipdeps-exit4.txt` | `exit 4`, names every missing pin **including `tzdata==2026.6`**, plus "the Africa/Cairo zone does not resolve … the bridge will not start" |
| the same venv with `tzdata` removed, running the bridge | `bridge-without-tzdata-exit1.txt` | `exit 1` with the original `RuntimeError` — the D2 symptom, reproduced on demand |

`python -m venv` is slow on this host (~4 minutes, antivirus); the full offline install took 4m55s
end to end, almost all of it venv + pip.

## 4. Timezone evidence: DST day buckets and an unchanged UTC value

`tz-dst-boundary.py` (this directory) runs against the **installed** package's interpreter and
imports the **installed** `ai_bridge`: it seeds a draft per case, then builds a real selective
archive for the Cairo day it claims and one for each neighbouring day.

```
zone source     : tzdata wheel 2026.6; operating-system tz path none
2026 transitions: 2 found
  2026-04-23T22:00:00+00:00  2:00:00 -> 3:00:00
  2026-10-29T21:00:00+00:00  3:00:00 -> 2:00:00
cairo day       : 2026-04-24 is 23 hours long
cairo day       : 2026-10-29 is 25 hours long
[PASS] spring-eve             2026-04-23 23:30 (fold 0) -> 2026-04-23T21:30:00+00:00 -> 2026-04-23 in=True neighbours={'2026-04-22': False, '2026-04-24': False}
[PASS] spring-day             2026-04-24 23:30 (fold 0) -> 2026-04-24T20:30:00+00:00 -> 2026-04-24 in=True neighbours={'2026-04-23': False, '2026-04-25': False}
[PASS] spring-next-midnight   2026-04-25 00:30 (fold 0) -> 2026-04-24T21:30:00+00:00 -> 2026-04-25 in=True neighbours={'2026-04-24': False, '2026-04-26': False}
[PASS] autumn-day-first-pass  2026-10-29 23:30 (fold 0) -> 2026-10-29T20:30:00+00:00 -> 2026-10-29 in=True neighbours={'2026-10-28': False, '2026-10-30': False}
[PASS] autumn-day-second-pass 2026-10-29 23:30 (fold 1) -> 2026-10-29T21:30:00+00:00 -> 2026-10-29 in=True neighbours={'2026-10-28': False, '2026-10-30': False}
[PASS] autumn-next-midnight   2026-10-30 00:30 (fold 0) -> 2026-10-29T22:30:00+00:00 -> 2026-10-30 in=True neighbours={'2026-10-29': False, '2026-10-31': False}

6/6 cases passed
```

What that pins down, case by case:

* **23:30 on a DST transition day lands in the right day bucket.** `2026-04-24 23:30` (a 23-hour
  day, +03:00) → `2026-04-24T20:30:00+00:00`, present in the 2026-04-24 archive, absent from
  2026-04-23 and 2026-04-25. `2026-10-29 23:30` (a 25-hour day) lands in 2026-10-29 for **both**
  passes of the repeated hour (`20:30Z` at +03:00 and `21:30Z` at +02:00), the only correct answer.
* **A fixed +02:00 implementation would fail these two.** `2026-04-25 00:30` is `2026-04-24T21:30Z`
  and belongs to 2026-04-25 because the day boundary moved to 21:00Z after the spring jump; a
  hardcoded +02:00 would file it under 2026-04-24. The 23-hour and 25-hour day lengths are the same
  proof from the other side.
* **The canonical UTC value is unchanged.** Every case asserts `updated_at` in the store is
  byte-identical before and after the archive build, and that the value inside
  `records/<id>.json` in the archive is the same string. The filter converts the Cairo day to UTC
  instants and compares epochs; it never rewrites a stored timestamp.

The running bridge, in the same venv, resolves the zone and serves it (the module that refuses to
load without the zone is imported at startup, so a serving process is proof of the resolution):

```
$ bash scripts/start-bridge.sh --port 18797 --data-dir E:/tmp/d2/final-data
{"service":"rfq-ai-bridge","enabled":false,...,"central_api_version":19,...}   # bridge-status.json

$ POST /api/ai/backups  {"kind":"selective","platforms":["made-eg"],
                         "range":{"preset":"custom","start_date":"2026-04-24","end_date":"2026-04-24"}}
{"id":"bj-6f96ca6701fc7d7c","state":"queued",...,"timezone":"Africa/Cairo"}      # job-status-final.json
→ completed, 10884 bytes, sha256 28319a6b…, progress 100%
```

`smoke-test.json`: the package's own runtime contract test exits 0 (status shape, Host validation,
404, store with 33 tables, intake disabled, bootstrap never logged).

## 5. The transient `backup_status` 500

**There is no evidence file for it in this worktree.** `qa/rc21/final/evidence/` is not in `HEAD`; it
exists in commit `9737bfb`, and nothing in that commit records a 500 (`bridgeA.log` is empty, the
step-18 evidence reports every variant succeeded, and no JSON carries a `500`). So the original
observation could not be read back — only its shape, which was reported as a single transient
`bridge_http_500` while polling `backup_status`.

### What was measured

1. **Load alone does not produce it.** 20 poller threads against `GET /api/ai/backups/<id>` for ten
   jobs on a 500-draft store: 119 polls, **119 × 200**, p50 10.8 s, max 17.0 s
   (`poll-storm-load-500-drafts.json`). 24 threads on a 300-draft store: 174 × 200, 35 × 429
   (the documented 120-polls/60s rate limit, a different body), max 10.06 s.
2. **The read path takes the write lock.** Every `Store.tx()` opens `BEGIN IMMEDIATE`, so a status
   poll is a writer for locking purposes — that is the convoy the latencies above show, and it also
   stretched a 300-record archive build from 3 s to 36 s under polling.
3. **The lock wait has a 10 s ceiling and nothing catches it.** `sqlite3.connect(path, timeout=10)`,
   and no handler maps `sqlite3.OperationalError` to a refusal. Holding the write lock from a second
   connection for 13 s:

   ```
   read raised sqlite3.OperationalError: database is locked after 11.0s      # lock-timeout-probe.txt
   ```
4. **That exact exception becomes the observed 500.** With the same 14 s lock hold in place, four
   threads polling `GET /api/ai/backups/<id>`:

   ```
   "polls": 30, "codes": {"500": 1, "200": 29}, "max": 14292.7 ms
   500 17:01:13 11114.0ms bj-78dd9c0799183ccc: Internal Server Error    # poll-storm-lock-hold.json
   ```

   One transient 500, an empty `Internal Server Error` body, and nothing at all in the bridge log —
   the same shape, and the same silence, as the original observation. It reproduced on the first
   lock-hold attempt, twice (once on the pre-final build, once on the final artifact).

### Conclusion

* **Confirmed:** `backup_status` (and every other read route) can answer HTTP 500 when a
  `BEGIN IMMEDIATE` cannot get the write lock within `timeout=10`. The exception is
  `sqlite3.OperationalError: database is locked`, it is unhandled, and Starlette turns it into a bare
  500 with no detail — which is exactly why the original observation could not be attributed from
  its body.
* **Unconfirmed:** what held the lock in the original run. Candidates that fit a single transient
  event with no log line are a slow writer on the same store (a long archive pass, a store snapshot,
  a Windows antivirus scan holding the file) or a moment of scheduler starvation on a loaded
  machine. None of that is in evidence, so it stays unconfirmed rather than asserted.
* **Ruled out** as the *cause of that 500*: the rate limiter (it answers 429 with
  `{"error":"Rate limit exceeded…","retry_after":2}`), the worker-pool lazy start (idempotent under
  the runner lock), unknown-job/ownership refusals (404/403 with bodies), JSON encoding of the status
  payload (identical payloads answer 200 in the same run), and archive cleanup/expiry (the route
  reads no files).

**No retry was added anywhere.** A 500 on a status poll is still a 500: the poll returns it, the
harness records it, and nothing loops silently over it.

**For the owner of `src/` (not this session's scope):** the defect is that read-only routes open
`BEGIN IMMEDIATE` transactions, so readers take the write lock they do not need. `store.tx()` could
take a `write=False` mode using a deferred/`BEGIN` transaction plus `PRAGMA query_only` for the read
paths, and `sqlite3.OperationalError` should map to `503` with `Retry-After` rather than escaping to
a 500. Both are behaviour changes in files this session does not own, so they are recorded here.

## 6. Re-running this evidence

```bash
# wheelhouse (once, on a connected host — the package's documented online path)
python -m pip download -r app/requirements.txt -d <wheelhouse>

# install (fresh extraction of the built package, no host site-packages)
bash scripts/install.sh --offline --wheelhouse <wheelhouse> --data-dir <data-outside-tree>
.venv/Scripts/python.exe scripts/health-check.py --json          # expect "timezone": ok
.venv/Scripts/python.exe scripts/smoke-test.py                   # expect exit 0

# DST day buckets against the installed bridge
.venv/Scripts/python.exe qa/rc21/s4/tz-dst-boundary.py \
    --backend <pkg>/app/backend --work <tmp-store> --json qa/rc21/s4/evidence/tz-dst-boundary.json

# the 500: hold the write lock, poll the status route, expect one 500
.venv/Scripts/python.exe qa/rc21/s4/lock-holder.py --db <data>/rfq.sqlite3 --seconds 14 &
.venv/Scripts/python.exe qa/rc21/s4/poll-storm.py --base http://127.0.0.1:8798 --key <service-key> \
    --reuse-id <job-id> --threads 4 --seconds 25 --json <out>.json
```

## 7. Blocker

None. The only network use was one `pip download -r app/requirements.txt` to build the wheelhouse —
the package's own documented path for a host that is online, and the thing the offline install then
never needs. If an operator has no connected host at all, the wheelhouse has to come from one that
does; that is a property of `--offline`, not of this change.
