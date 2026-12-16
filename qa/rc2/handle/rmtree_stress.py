"""Stress the exact teardown step: Store.tx close -> rmtree, with no threads, no runner, no jobs.

Each iteration creates a store in a temporary directory, writes one row, lets ``Store.tx`` close
its connection, and removes the directory immediately. A single failure here would mean Windows
refuses the unlink while nothing of ours is holding the file.

Measured on this host, 300 iterations:

    iterations=300 rmtree_failures=0 slowest_rmtree_ms=38.716
"""
import shutil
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

iterations = int(sys.argv[1]) if len(sys.argv) > 1 else 300
failures = []
slowest = 0.0

for index in range(iterations):
    folder = tempfile.mkdtemp(dir=SCRATCH)
    store = Store(folder)
    store.set_setting('csrf_secret', 'x' * 40)
    with store.tx() as db:
        db.execute("INSERT OR IGNORE INTO settings VALUES ('probe','1')")
    started = time.perf_counter()
    try:
        shutil.rmtree(folder)
    except OSError as failure:
        failures.append((index, repr(failure)))
        continue
    slowest = max(slowest, time.perf_counter() - started)

print('iterations=%d rmtree_failures=%d slowest_rmtree_ms=%.3f'
      % (iterations, len(failures), slowest * 1000))
for index, failure in failures[:10]:
    print('failure at %d: %s' % (index, failure))
