"""How long does Windows keep ``rfq.sqlite3`` locked after a *correct* close?

Each iteration builds a real store, writes through ``Store.tx`` (which closes its connection in
``finally``) and unlinks the file at zero delay. If a correct close released the handle, every
iteration succeeds with no wait at all; the gap between the close and the unlink is what a
teardown would have to wait for.

Measured on this host, 150 iterations (the tail below was a run with the suite active beside it):

    iterations=150 failures=0
    release delay ms: min=0.114 p50=0.218 p95=0.488 max=6.289

i.e. a closed handle is released in well under a millisecond at the median, and the few-millisecond
tail is exactly what the teardown's bounded wait absorbs - which is why the wait exists and why it
does not have to be a retry around a leak: the release is the OS's, not ours.
"""
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from ai_bridge.store import Store  # noqa: E402

SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
SCRATCH.mkdir(exist_ok=True)

iterations = int(sys.argv[1]) if len(sys.argv) > 1 else 200
delays = []
failures = 0

for _ in range(iterations):
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        store = Store(folder)
        store.set_setting('csrf_secret', 'x' * 40)
        with store.tx() as db:
            db.execute("INSERT OR IGNORE INTO settings VALUES ('probe','1')")
        path = Path(folder) / 'rfq.sqlite3'
        started = time.perf_counter()
        try:
            os.unlink(path)
            delays.append(time.perf_counter() - started)
            continue
        except PermissionError:
            pass
        deadline = started + 5
        while time.perf_counter() < deadline:
            try:
                os.unlink(path)
                break
            except PermissionError:
                time.sleep(0.001)
        else:
            failures += 1
            continue
        delays.append(time.perf_counter() - started)

print('iterations=%d failures=%d (never released)' % (iterations, failures))
if delays:
    delays.sort()
    print('release delay ms: min=%.3f p50=%.3f p95=%.3f max=%.3f'
          % (delays[0] * 1000, statistics.median(delays) * 1000,
             delays[int(len(delays) * 0.95) - 1] * 1000, delays[-1] * 1000))
