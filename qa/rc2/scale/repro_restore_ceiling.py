#!/usr/bin/env python3
"""Defect reproduction: the restore engine refuses any archive above 500 requests.

No bridge, no HTTP, no synthetic dataset: two hand-built archives that differ only in how many
request rows they carry, handed to the engine's own loader.

    python qa/rc2/scale/repro_restore_ceiling.py

Expected output today (RC.2 @ the run recorded in docs/rc2/SCALE_SIMULATION.md):

    500 requests: accepted
    501 requests: refused -> restore_too_many_records: 501 > 500
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from ai_bridge.restore import MAX_RECORDS, load_archive  # noqa: E402


def archive(path, count):
    """A minimal archive in the RC.2-C intake layout: a manifest and a request list."""
    requests = [{'id': f'R-{index:04d}',
                 'record': {'id': f'R-{index:04d}',
                            'title': {'ar': 'طلب', 'en': 'Request'},
                            'platform': 'supply', 'status': 'pending',
                            'reporting': {'platformId': 'made-eg'}}}
                for index in range(count)]
    body = {'requests.json': json.dumps(requests, sort_keys=True).encode('utf-8'),
            'manifest.json': json.dumps({'schema_version': 1,
                                         'created_at': '2026-01-01T00:00:00Z',
                                         'counts': {'requests': count}}).encode('utf-8')}
    with zipfile.ZipFile(path, 'w') as handle:
        for name, blob in body.items():
            handle.writestr(name, blob)
        handle.writestr('checksums.sha256',
                        ''.join(f'{hashlib.sha256(blob).hexdigest()}  {name}\n'
                                for name, blob in body.items()))
    return Path(path)


def main():
    print(f'ai_bridge.restore.MAX_RECORDS = {MAX_RECORDS}')
    work = Path(tempfile.mkdtemp(prefix='repro-ceiling-'))
    outcomes = {}
    for count in (MAX_RECORDS, MAX_RECORDS + 1):
        path = archive(work / f'{count}.zip', count)
        try:
            load_archive(path, work / f'work-{count}', owned=True)
        except Exception as failure:
            outcomes[count] = f'refused -> {failure}'
        else:
            outcomes[count] = 'accepted'
        print(f'{count} requests: {outcomes[count]}')
    boundary_ok = outcomes[MAX_RECORDS] == 'accepted'
    reproduced = outcomes[MAX_RECORDS + 1].startswith('refused')
    print()
    print(f'boundary holds at {MAX_RECORDS}: {boundary_ok}')
    print(f'one row above the boundary is refused: {reproduced}')
    return 0 if boundary_ok and reproduced else 1


if __name__ == '__main__':
    raise SystemExit(main())
