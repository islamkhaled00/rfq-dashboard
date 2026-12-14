# RC.1-B.1 — final root cause of the intermittent test_09 failure

## Evidence (run 4 of the frozen gate, `qa/gate-final4.log`)

```
=== consecutive 4 ===
ERROR: test_09_api_rotation_supersedes_and_authorize_agrees
    self.assertIn(status, (200, 409), self.rotation_state(body))
  File "...ai_bridge/test_d1_migration.py", line 567, in rotation_state
```

The failure is *inside the diagnostic helper*, called only when the assertion already failed — and it
raised, turning the failure into an error. `rotation_state()` queries the database through
`wrangler d1 execute --local` **while a `wrangler dev`/workerd instance is holding the same
SQLite file**. Under contention that CLI call fails, and `sql()` returns `[]` instead of raising,
so `[0]['n']` raises `IndexError`.

## Root cause

`sql()` swallows every CLI failure:

```python
result = cls.wrangler(*args, check=False)
if json_out and result.returncode == 0: ...
return []
```

So two distinct defects hid behind one symptom:

1. **Silent fixture failure.** `UPDATE clients SET token_jti=...` executed from the CLI while the
   Worker is running can fail with a busy/locked database. `sql()` returned an empty list, the
   test continued, and the Worker legitimately answered `superseded_token` for a row whose
   generation was never written. That is the intermittent `test_09` failure — a *fixture* defect,
   not an application defect.
2. **Silent diagnostic failure.** The same swallowing made the diagnostic helper crash, hiding
   the first defect behind an `IndexError`.

Neither behaviour is acceptable in a security test: a fixture write that did not happen must fail
the test, loudly, at the point of the write.

## Correction (test-only)

- `sql()` raises `AssertionError` with the CLI output when a statement fails, instead of returning
  `[]`. Silent no-ops are no longer possible.
- `test_09` performs its state mutation **before** the Worker starts (no concurrent writer), then
  asserts the lifecycle directly — no CLI reads while workerd holds the database.
- `rotation_state()` degrades to `{'cli': 'unavailable'}` instead of raising, so a diagnostics
  problem can never mask the actual assertion.
- Rotation stress: a fresh `authorize` must return **200**; **409** is only accepted in an
  explicit replay test that deliberately reuses one request identity.
