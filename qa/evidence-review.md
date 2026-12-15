# RC.1-B.1 — evidence review for the accepted revision `fa19b59`

Audit only. **No test was executed to produce this document**; every statement below is read from a
file already on disk. Where a log does not pin a revision, that is said explicitly instead of being
assumed.

- Accepted code: `fa19b59` (branch `rc1/integration`, merged fast-forward into `v19`), evidence
  commit `695176f`.
- Frozen B.1 revision: `1a4ef43` (branch `rc1/b1-frozen`, commit time 2026-12-14 22:38:46 +0200).
  `git merge-base --is-ancestor 1a4ef43 fa19b59` → true, i.e. it is an ancestor, not the same commit.
- The logs live in the **primary** worktree `E:/dvp made in egypt/rfq-dashboard-repo/qa/`. They are
  **not committed anywhere**: `.gitignore` line 7 is `*.log`. So a log is trustworthy only through
  the revision/fingerprint lines it prints itself — that is precisely the weakness this review maps.

## Verdict table

| # | requirement | evidence (file:line) | revision the log ran on | verdict | what to rerun |
|---|---|---|---|---|---|
| R1 | Migration suite 15/15 in normal order | `qa/gate-final10.log:10-24` (`=== consecutive 1..5 ===`) | `1a4ef43` (`:1`, re-checked `:42`) | **STALE** | `python -m unittest ai_bridge.test_d1_migration` on `fa19b59` |
| R2 | Five consecutive migration runs, all OK | `qa/gate-final10.log:10-24` | `1a4ef43` | **STALE** | 5× loop, `fa19b59` |
| R3 | Reverse-order migration run 15/15 | `qa/gate-final10.log:25-27`; `qa/lifecycle-check4.log:4-6` | `1a4ef43`; the second log pins **no** revision | **STALE** | reverse run on `fa19b59` |
| R4 | Rotation stress 2/2 | `qa/gate-final10.log:28-30` | `1a4ef43` | **STALE** | `python -m unittest ai_bridge.test_rotation_stress` on `fa19b59` |
| R5 | Owner gateway 34/34 | `qa/gate-final10.log:31-33`; `qa/lifecycle-check4.log:7-9` | `1a4ef43`; second log unpinned | **STALE** — the suite is **44** tests at `fa19b59`, the 34-test artifact describes a suite that no longer exists | `python -m unittest ai_bridge.test_owner_gateway` on `fa19b59` |
| R6 | RC.1 binding 5/5 | `qa/gate-final10.log:34-36` | `1a4ef43` | **STALE** — suite is **59** tests at `fa19b59` | `python -m unittest ai_bridge.test_rc1_binding` on `fa19b59` |
| R7 | Backend run green (225 tests) | `qa/gate-final10.log:37-40` | `1a4ef43` | **MISSING** — recorded `FAILED (errors=1)` | full discovery on `fa19b59` (see R9) |
| R8 | Second full lifecycle pass (15 + 15 + 34) | `qa/lifecycle-check4.log:1-9` | **not stamped**; mtime 22:35, earlier than the `1a4ef43` commit at 22:38:46 | **STALE** | whole B.1 matrix on `fa19b59` |
| R9 | Project gate green on the accepted revision | `qa/integration-gate5.log:92-99` (`Ran 333 tests`, `OK`, `=== head === fa19b598…`) | `fa19b59` (+ dirty-tree warning at `:8`) | **VALID** — one full pass; see caveat C2 | keep; re-run once on a clean checkout to remove C2 |
| R10 | Migration suite green **at `fa19b59`** | `qa/integration-gate5.log:92-95` | `fa19b59` | **VALID as a single discovery pass only** — no reverse order, no 5× | R1–R3 loop |
| R11 | No leftover processes after a run | `qa/gate-final10.log:43-44`; `qa/integration-gate5.log:97-98` | `1a4ef43` and `fa19b59` | **VALID** for `fa19b59` | — |
| R12 | The intermittent `test_05_service_credential_is_not_the_owner_token` error is explained | `qa/gate-final10.log:38` (no traceback recorded); `qa/rc1-b1-root-cause.md:1-50` (about `test_09`, not `test_05`) | `1a4ef43` | **MISSING** — never root-caused, never deliberately reproduced | targeted 5× rerun + capture traceback |
| R13 | `test_09` intermittent failure root-caused and fixed | `qa/rc1-b1-root-cause.md:1-50`; fix present in `ai_bridge/test_d1_migration.py` (identical bytes at both revisions) | analysis of `qa/gate-final4.log` at `6b5c22e` | **VALID for code state, STALE for runtime proof** | covered by R1–R3 |

## 1. The five consecutive runs and the reverse run (Q1)

`qa/gate-final10.log` opens with the pin `revision 1a4ef4377165101a6ab83c29e2e7825ccdfbd3c5 branch
rc1/b1-frozen dirty=2` (line 1) and repeats the pin after the matrix (line 42), so the file was
produced in one frozen session.

| section | line | elapsed | result |
|---|---|---|---|
| consecutive 1 | `:10-12` | 798.874 s | `Ran 15 tests` · OK |
| consecutive 2 | `:13-15` | 777.586 s | `Ran 15 tests` · OK |
| consecutive 3 | `:16-18` | 742.430 s | `Ran 15 tests` · OK |
| consecutive 4 | `:19-21` | 569.491 s | `Ran 15 tests` · OK |
| consecutive 5 | `:22-24` | 830.207 s | `Ran 15 tests` · OK |
| reverse | `:25-27` | 688.374 s | `Ran 15 tests` · OK |
| rotation stress | `:28-30` | 42.612 s | `Ran 2 tests` · OK |
| owner gateway | `:31-33` | 94.937 s | `Ran 34 tests` · OK |
| rc1 binding | `:34-36` | 20.164 s | `Ran 5 tests` · OK |
| backend | `:37-40` | 1945.287 s | `Ran 225 tests` · **FAILED (errors=1)** |

Yes: five consecutive runs **and** the reverse run completed, all 15/15 OK, on **`1a4ef43`**. The
`dirty=2` in the header is unexplained by the log (see caveat C1).

`qa/lifecycle-check4.log` adds a second pass — full 15 OK in 531.915 s, reverse 15 OK in 600.989 s,
gateway 34 OK in 90.867 s — but **the file contains no revision line at all** and its mtime
(2026-12-14 22:35) precedes the `1a4ef43` commit (22:38:46). It is consistent with the frozen tree
and proves nothing about which tree it ran on.

## 2. Is `1a4ef43` the accepted revision? (Q2)

No. `git diff --name-only 1a4ef43 fa19b59` → **55 files**. The non-documentation ones:

```
ai_bridge/attachments.py        ai_bridge/test_bridge.py
ai_bridge/authz.py              ai_bridge/test_migration_compat.py
ai_bridge/connectors.py         ai_bridge/test_owner_gateway.py
ai_bridge/mailer.py             ai_bridge/test_production_safety.py
ai_bridge/oauth.py              ai_bridge/test_rc1_binding.py
ai_bridge/server.py             ai_bridge/test_worker_enforcement.py
owner-gateway/worker.js         tools/build-engineer-package.py
qa/RC1_MASTER_STATUS.md         tools/verify-built-dist.mjs
                                tools/verify-engineer-package.py
```

(remainder: 13 files under `docs/`, 25 under `engineer/`.)

**Yes — two of them change the behaviour the migration tests assert.**

- `owner-gateway/worker.js` (+48/−…): `credentialProblem()` was rewritten so a non-`api` family is
  only honoured when it is a live grant id matching `^g_[A-Za-z0-9_-]{8,64}$`, and a client past its
  `expires_at` now answers **401 `client_expired` on `/v1/authorize`** where it used to answer 403 on
  `/v1/oauth/issue`. `test_d1_migration.test_05_legacy_credentials_are_rejected_and_reissued_ones_work`
  and `test_07_credential_policy_matrix` assert exactly those families and status codes — and
  `qa/lifecycle-check3.log:2-3` shows the pre-fix contract answering `403 != 401`.
- `ai_bridge/server.py` (152 lines changed): OAuth issuer/Host allow-list via
  `resolve_public_origin()`, `enforcement_environment()`/`worker_switch()` gate, and a real
  publication executor replacing the hardcoded `503 integration_unavailable`. The migration tests
  drive `/v1/verify` and `/v1/authorize` through this process.
- `ai_bridge/authz.py` (+53) and `ai_bridge/oauth.py` (+91) feed the same credential/OAuth paths;
  `attachments.py`, `connectors.py`, `mailer.py` do not touch migration.

The frozen fingerprint block (`gate-final10.log:2-9`) pins eight files. Compared against both
revisions (`sha256sum` of `git show <rev>:<file>`):

| pinned file | `1a4ef43` | `fa19b59` |
|---|---|---|
| `ai_bridge/test_d1_migration.py` | `f9d80a7…` = pinned | `f9d80a7…` **same** |
| `ai_bridge/test_rotation_stress.py` | `2498a81…` = pinned | `2498a81…` **same** |
| `owner-gateway/operation-policy.js` | `0a42071…` = pinned | `0a42071…` **same** |
| `ai_bridge/approvals.py` | `5209c81…` = pinned | `5209c81…` **same** |
| `ai_bridge/test_owner_gateway.py` | `f482b0e…` = pinned | `2bf7f30…` changed |
| `ai_bridge/test_rc1_binding.py` | `ae57ae6…` = pinned | `def9672…` changed |
| `owner-gateway/worker.js` | `09686de…` = pinned | `5eaf7a9…` changed |
| `ai_bridge/server.py` | `d865a35…` = pinned | `8519be9…` changed |

So the test code for B.1 is byte-identical, but **half the pinned surface — including the Worker and
the bridge server it drives — is not**. The suite counts moved with it: `test_owner_gateway.py`
34 → 44 tests, `test_rc1_binding.py` 5 → 59 tests.

## 3. Did `fa19b59` re-run the migration suite? (Q3)

Yes, once, inside the full discovery run — not as the B.1 matrix.

- `qa/integration-gate5.log:92-95` — `Ran 333 tests in 1405.530s` · `OK`.
- `qa/integration-gate5.log:99` — `=== head === fa19b5984254f626e1568c2f8479b7c9c10fa3bd`.
- `:97-98` — `=== leftover === 0`.

The discovery command in `units.json` is `python -m unittest discover -s ai_bridge -p "test_*.py"
-t .`, and the run is a superset: `qa/integration-gate3.log:46-58` shows `test_owner_gateway` and
`test_production_safety` failures occurring **inside** the 333-test section, and the statically
counted `def test_` total for `ai_bridge/test_*.py` at `fa19b59` is 332 (one test is generated at
runtime) versus the reported 333. `test_d1_migration.py` matches the discovery pattern, so its
**15/15 ran and passed** in that pass.

It was **full (15 tests), not partial** — but it was a *single, normal-order* execution. The
requirement that B.1 actually claims (5×15 + reverse 15 + stress 2, `plan.md:48`) was **not**
re-executed on `fa19b59`.

`qa/integration-gate3.log:31-33` also records `d1_migration Ran 15 tests in 459.147s · OK`, but that
file pins no revision and its 333-test section ends `FAILED (failures=2, errors=1)` (`:71-73`), so it
cannot be attributed to `fa19b59`.

## 4. The intermittent `test_05_service_credential_is_not_the_owner_token` (Q4)

What the logs show, without interpretation:

- `qa/gate-final10.log:38` — `ERROR: test_05_service_credential_is_not_the_owner_token
  (ai_bridge.test_owner_gateway.WorkerIntegrationTests.test_05_service_credential_is_not_the_owner_token)`
  in the 225-test backend section, followed by `FAILED (errors=1)` (`:40`). **No traceback was
  captured** — the log records only the summary line, so the failure cannot be diagnosed from it.
- `qa/rc1-b1-root-cause.md` does **not** cover this test. It analyses `test_09_api_rotation_supersedes_and_authorize_agrees`
  from `qa/gate-final4.log` (`:3-16`) and the `sql()` swallowing bug.
- The earlier `qa/gate-final.log:27` mention is a different event: that run failed 21 of 34 owner
  gateway tests (`Ran 34 tests in 40.077s`, `FAILED (failures=20, errors=1)`, `:43-44`, with the
  failures listed from `:22`), i.e. a systemic breakage, not an isolated intermittent error.
- The test body is **byte-identical** at `1a4ef43` and `fa19b59` (`diff` of the extracted method:
  no differences). It still exists at `fa19b59` (`ai_bridge/test_owner_gateway.py:371`).
- After that, the only recorded execution of it is inside `qa/integration-gate5.log:92-95`, which is
  `OK` at `fa19b59`. That is **one passing run**, not a resolution: the cause was never recorded,
  never reproduced, and no log shows it being bisected. The plausible candidate — `d23d55e` "one
  status for a dead credential", which changed exactly the 403→401 handling that `test_36`/`test_07`
  also caught — is an inference, not evidence.

Verdict: **not reproduced, not resolved, not explained.** It is currently "did not recur in one
merged run".

## 5. What is valid, and what must be rerun (Q5)

Valid for `fa19b59` today: the project gate (R9) and leftover-processes (R11), both from
`integration-gate5.log`. Everything that makes up the B.1 *repeatability* claim — 5 consecutive runs,
reverse order, rotation stress, the 34-test gateway and 5-test binding artifacts — was produced
against `1a4ef43`, a revision whose `worker.js`, `server.py`, `authz.py` and `oauth.py` were all
subsequently changed. They are **STALE**, not wrong: nobody has shown they fail on `fa19b59`, and
nobody has shown they pass either.

Minimum rerun set before a DEVELOPMENT READY declaration (from `E:/dvp made in egypt/rfq-dashboard-repo`):

```bash
git switch --detach fa19b59
git status --porcelain            # must print nothing before any run is counted
git rev-parse HEAD                # paste into the log header
sha256sum ai_bridge/test_d1_migration.py ai_bridge/test_rotation_stress.py \
          ai_bridge/test_owner_gateway.py owner-gateway/worker.js ai_bridge/server.py
```

1. Five consecutive migration runs + reverse + rotation stress (≈ 1 h):

```bash
for i in 1 2 3 4 5; do echo "=== consecutive $i ==="; python -m unittest ai_bridge.test_d1_migration 2>&1 | tail -6; done
python -m unittest $(python -c "import unittest,ai_bridge.test_d1_migration as m;f=lambda s:[x for t in s for x in (f(t) if isinstance(t,unittest.TestSuite) else [t])];print(' '.join(reversed([t.id() for t in f(unittest.defaultTestLoader.loadTestsFromModule(m))])))")
python -m unittest ai_bridge.test_rotation_stress
```

2. The two suites whose size changed (≈ 3 min each, once): 

```bash
python -m unittest ai_bridge.test_owner_gateway        # expect 44 tests
python -m unittest ai_bridge.test_rc1_binding          # expect 59 tests
```

3. The unexplained error, deliberately (≈ 2 min × 5):

```bash
for i in 1 2 3 4 5; do echo "=== t05 $i ==="; python -m unittest ai_bridge.test_owner_gateway.WorkerIntegrationTests.test_05_service_credential_is_not_the_owner_token 2>&1 | tail -20; done
```

4. The project gate on a clean checkout (≈ 25 min), so that caveat C2 disappears:

```bash
python -m unittest discover -s ai_bridge -p "test_*.py" -t . 2>&1 | tee qa/gate-fa19b59.log
```

Capture stderr and the full traceback in every case: `gate-final10.log` lost the `test_05` traceback
because the harness kept only `tail`-style summary lines, which is why Q4 cannot be answered from the
existing evidence at all.

## Caveats found while auditing

- **C1 — `dirty=2` at `1a4ef43`.** `gate-final10.log:1` and `:42` report two uncommitted files but
  never name them. All eight pinned fingerprints equal the committed `1a4ef43` bytes, so no
  migration-relevant file was among them; the two files are nonetheless unidentified.
- **C2 — the accepted-revision gate ran on a tree its own test called dirty.**
  `integration-gate5.log:8`: `warning: the worktree has uncommitted changes; the archive is stamped
  with HEAD, so its per-file hashes are the provenance, not the commit alone`. The `=== head ===`
  line still pins `fa19b59`, but a clean-checkout rerun (step 4) is the only way to remove the doubt.
- **C3 — logs are uncommitted.** `*.log` is gitignored, so every artifact cited here exists only in
  one working copy. If that copy dies, the evidence is gone; the fingerprint headers are the only
  durable provenance.
- **C4 — no log stamps a run with both its revision and its per-file hashes except
  `gate-final10.log`.** That is why sections 1–4 cannot be answered for `lifecycle-check4.log`,
  `integration-gate3.log` or `integration-gate4.log` with certainty.
