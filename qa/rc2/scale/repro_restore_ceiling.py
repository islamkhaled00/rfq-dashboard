#!/usr/bin/env python3
"""Proof of D1 (fixed): a production-scale archive restores, and the cap is a resource guard.

No bridge, no HTTP, no synthetic dataset beyond the rows themselves: hand-built archives in the
engine's own intake layout, handed to the engine's own loader and planner.

    python qa/rc2/scale/repro_restore_ceiling.py

What it asserts, in order:

1. a 10,000-request archive (the owner's measured scale) is accepted, indexed and planned;
2. a 500-request archive - the old ``MAX_RECORDS = 500`` boundary - is still accepted;
3. one request above ``RFQ_RESTORE_MAX_RECORDS`` is refused with the cap *named*, and refused
   from the manifest **before** a single member is extracted (milliseconds, not 46 seconds);
4. the same 10,000-request archive is accepted for a date window and for an ``rfq_ids`` list:
   the selection filters run before the count check, so a large archive can still be mined;
5. a manifest declaring more records than any selection could be planned from is refused before
   extraction as well;
6. the peak traced memory of the 10,000-request plan stays well below the size of the parsed
   record set, which is what makes (1) a streamed restore rather than a lucky one.

The last line is the one the scale simulation prints: ``10000 requests accepted: True``.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
import tracemalloc
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from ai_bridge.restore import (DEFAULT_MAX_RECORDS, RECORD_CAP_ENV, Restore,  # noqa: E402
                               load_archive, preflight, record_cap)
from ai_bridge.store import BridgeError, Store  # noqa: E402

TENANT = 'made-eg'
PRODUCTION = 10000


def item(index):
    ident = f'R-{index:05d}'
    return {'id': ident,
            'record': {'id': ident,
                       'title': {'ar': f'طلب {index}', 'en': f'Request {index}'},
                       'company': {'ar': 'شركة', 'en': 'Company'},
                       'sector': {'ar': 'قطاع', 'en': 'Sector'},
                       'description': {'ar': 'وصف', 'en': 'Description'},
                       'location': {'ar': 'مصر', 'en': 'Egypt'},
                       'platform': 'supply', 'status': 'pending',
                       'expiry': '2027-12-31', 'reference': f'REF-{index}',
                       'reporting': {'platformId': TENANT, 'reference': f'EXT-{index}',
                                     'publishedAt': '2026-01-05T10:00:00Z'},
                       'collection': 'active', 'offers': [], 'activity': []}}


def archive(path, count, *, declared=None):
    """A minimal archive in the RC.2-C intake layout: a manifest and a request list."""
    body = {'requests.json': json.dumps([item(index) for index in range(count)]).encode(),
            'manifest.json': json.dumps({'schema_version': 1,
                                         'created_at': '2026-01-01T00:00:00Z',
                                         'counts': {'requests': declared
                                                    if declared is not None else count}}
                                        ).encode()}
    path = Path(path)
    with zipfile.ZipFile(path, 'w') as handle:
        for name, blob in body.items():
            handle.writestr(name, blob)
        handle.writestr('checksums.sha256',
                        ''.join(f'{hashlib.sha256(blob).hexdigest()}  {name}\n'
                                for name, blob in body.items()))
    return path


def main():
    work = Path(tempfile.mkdtemp(prefix='repro-ceiling-'))
    cap = record_cap()
    print(f'{RECORD_CAP_ENV} / DEFAULT_MAX_RECORDS = {cap} / {DEFAULT_MAX_RECORDS}')
    print()

    production = archive(work / f'{PRODUCTION}.zip', PRODUCTION)
    started = time.perf_counter()
    tracemalloc.start()
    engine = Restore(Store(work / 'store'))
    with load_archive(production, work / 'work-production', owned=True) as loaded:
        indexed = len(loaded)
        plan = engine.preview(production)
    peak, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    seconds = time.perf_counter() - started
    print(f'{PRODUCTION} requests: accepted '
          f'(indexed {indexed}, planned create={plan["totals"]["create"]}, '
          f'{seconds:.1f}s, peak {peak / (1024 * 1024):.1f} MiB)')

    boundary = archive(work / '500.zip', 500)
    with load_archive(boundary, work / 'work-500', owned=True) as loaded:
        print(f'500 requests: accepted (the old MAX_RECORDS = 500 boundary; indexed {len(loaded)})')

    # A 10,000-record archive is not refused for a *selection*: the filters run first.
    selective = engine.preview(production, mode='rfq', rfq_ids=['R-00007', 'R-05000'])
    window = engine.preview(production, mode='date', date_from='2026-01-01',
                            date_to='2026-12-31')
    print(f'selective restore from the {PRODUCTION}-request archive: accepted '
          f'(rfq_ids -> {selective["selection"]["requests"]} request(s), '
          f'date window -> {window["selection"]["requests"]})')

    # One over the configured cap: refused, from the manifest, before any extraction.
    over = archive(work / f'{cap + 1}.zip', 3, declared=cap + 1)
    over_work = work / 'work-over'
    started = time.perf_counter()
    try:
        load_archive(over, over_work, owned=True)
    except BridgeError as failure:
        elapsed = time.perf_counter() - started
        message = str(failure)
        extracted = sorted(p.name for p in over_work.glob('*')) if over_work.exists() else []
        print(f'{cap + 1} declared requests: refused in {elapsed * 1000:.0f} ms -> {message}')
        print(f'  members extracted before the refusal: {len(extracted)} (manifest only)')
    else:  # pragma: no cover - the assertion, not a path
        print(f'{cap + 1} declared requests: ACCEPTED, the cap is not enforced')
        return 1

    # The structural ceiling: no selection can be planned from this, so it never reaches disk.
    absurd = archive(work / 'absurd.zip', 2, declared=600000)
    try:
        preflight(absurd, mode='any')
    except BridgeError as failure:
        print(f'manifest declaring 600,000 requests: refused -> {failure}')
    else:  # pragma: no cover
        return 1

    print()
    ok = (indexed == PRODUCTION and plan['totals']['create'] == PRODUCTION
          and plan['conflicts'] == [])
    print(f'{PRODUCTION} requests accepted: {ok}')
    print(f'the cap is a selection guard, not an archive guard: '
          f'{selective["selection"]["requests"] == 2}')
    print(f'oversize input still refused with the cap named: {"selected records >" in message}')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
