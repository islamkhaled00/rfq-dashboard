"""A/B: does the cursor shape of ``BackupService.get`` keep ``rfq.sqlite3`` locked?

``BackupService.get`` (backup.py:284-292) keeps a cursor local across its ``with`` and fetches a
single row from it, so the statement outlives the connection. On this Python that is the shape
that *can* keep a file locked after ``close()`` (see ``close_matrix.py``) - but for this query
the OS releases the file anyway, which is why it never turned into the teardown failure.

    python qa/rc2/handle/ab_cursor.py plain
    python qa/rc2/handle/ab_cursor.py probe     # same, with handle_probe installed

Both print ``released``.
"""
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

if len(sys.argv) > 1 and sys.argv[1] == 'probe':
    import handle_probe
    handle_probe.install()

from ai_bridge.store import Store  # noqa: E402
from ai_bridge.backup import BackupService  # noqa: E402

SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
mode = sys.argv[1] if len(sys.argv) > 1 else 'plain'

folder = tempfile.TemporaryDirectory(dir=SCRATCH)
store = Store(Path(folder.name))
store.set_setting('csrf_secret', 'x' * 40)
row = BackupService(store).create(kind='full')
kept = []

with store.tx() as db:
    cursor = db.execute('SELECT * FROM backups WHERE id=?', (row['id'],))
    names = [column[0] for column in cursor.description]
    one = cursor.fetchone()
kept.append(cursor)                       # exactly what BackupService.get keeps alive
try:
    os.unlink(store.path)
    result = 'released'
except PermissionError:
    result = 'HELD'

print('mode=%s -> %s (row=%r)' % (mode, result, bool(one)))
kept.clear()
