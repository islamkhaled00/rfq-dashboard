#!/usr/bin/env python3
"""Measured proof that Africa/Cairo day buckets survive a DST transition.

Runs against an *installed* bridge (``--backend <package>/app/backend``) with the package's own
interpreter, in a throwaway store outside the package tree, and uses the bridge's real code:
``backup.cairo_midnight`` / ``cairo_day`` and ``BackupService.create`` (which turns the Cairo
day an owner picked into the UTC instants that bound it and filters the rows by them).

For every case it stores one draft whose canonical UTC instant is the Cairo wall-clock time
named, then:

* builds a real selective archive for the Cairo day that time claims to belong to and asserts the
  record is in it (``requests.csv`` + manifest count);
* builds one archive for each neighbouring day and asserts the record is not in it;
* re-reads the stored payload and asserts the canonical UTC string is byte-identical - a date
  filter may never rewrite a stored timestamp.

The day lengths printed for the transition days (23 h and 25 h) are what a fixed +02:00 offset
cannot produce, so they are the evidence that an IANA database is actually in play.

    <package>/.venv/Scripts/python.exe qa/rc21/s4/tz-dst-boundary.py \
        --backend <package>/app/backend --work E:/tmp/d2/tzstore --json <out>.json

Exit 0 only when every assertion holds.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import shutil
import sys
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

#: (label, Cairo wall-clock time, fold, expectation note). ``fold`` picks the first or second
#: pass of a wall-clock time that occurs twice, which is what the October transition creates.
CASES = [
    ('spring-eve', '2026-04-23 23:30', 0, 'last ordinary day before the spring jump'),
    ('spring-day', '2026-04-24 23:30', 0, 'DST-start day itself (23-hour day)'),
    ('spring-next-midnight', '2026-04-25 00:30', 0,
     'a fixed +02:00 implementation would file this under 2026-04-24'),
    ('autumn-day-first-pass', '2026-10-29 23:30', 0,
     'DST-end day, first pass of the repeated hour (25-hour day)'),
    ('autumn-day-second-pass', '2026-10-29 23:30', 1,
     'DST-end day, second pass of the repeated hour'),
    ('autumn-next-midnight', '2026-10-30 00:30', 0, 'first hour of the day after the jump back'),
]


def load_bridge(backend):
    backend = str(Path(backend).resolve())
    sys.path.insert(0, backend)
    from ai_bridge import backup as backup_module                     # noqa: PLC0415
    from ai_bridge.central import Central                             # noqa: PLC0415
    from ai_bridge.store import Store, encode                         # noqa: PLC0415
    return backup_module, Central, Store, encode


def transitions(zone, year):
    """Every offset change inside ``year`` as ``(instant_utc, offset_before, offset_after)``."""
    found = []
    moment = datetime(year, 1, 1, tzinfo=timezone.utc)
    end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    previous = moment.astimezone(zone).utcoffset()
    step = timedelta(minutes=15)
    while moment < end:
        nxt = moment + step
        offset = nxt.astimezone(zone).utcoffset()
        if offset != previous:
            found.append((nxt.isoformat(), str(previous), str(offset)))
            previous = offset
        moment = nxt
    return found


def seed_draft(central, encode, ident, canonical, record_id):
    """One stored draft of the shape ``Central.save`` writes, with the instant under test."""
    item = {
        'id': record_id, 'revision': 1, 'status': 'pending_review',
        'record': {'id': record_id, 'collection': 'active', 'status': 'pending',
                   'title': {'ar': 'طلب عرض سعر', 'en': 'RFQ ' + ident},
                   'company': {'ar': 'شركة', 'en': 'Company ' + ident},
                   'sector': {'ar': 'قطاع', 'en': 'Sector'},
                   'description': {'ar': 'وصف', 'en': 'Description for ' + ident},
                   'location': {'ar': 'القاهرة', 'en': 'Cairo'},
                   'expiry': '2026-12-31', 'revision': 1},
        'targets': [], 'delivery': [], 'approved_hash': None, 'content_hash': 'seed',
        'actor': 'owner', 'updated_at': canonical,
    }
    with central.store.tx() as db:
        db.execute('INSERT INTO central_drafts VALUES (?,?) ON CONFLICT(id) DO UPDATE '
                   'SET payload=excluded.payload', (record_id, encode(item)))
    return item


def archive_ids(service, job):
    """The request ids inside a built archive, read from the artifact itself."""
    with zipfile.ZipFile(job['path']) as archive:
        text = archive.read('requests.csv').decode('utf-8')
        records = sorted(name for name in archive.namelist() if name.startswith('records/'))
        stored = {}
        for name in records:
            payload = json.loads(archive.read(name).decode('utf-8'))
            stored[Path(name).stem] = payload
    rows = list(csv.DictReader(io.StringIO(text)))
    return {row['id'] for row in rows}, stored


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--backend', required=True)
    parser.add_argument('--work', required=True)
    parser.add_argument('--json', default='')
    args = parser.parse_args()

    backup_module, Central, Store, encode = load_bridge(args.backend)
    zone = backup_module.CAIRO
    print(f'zone            : {zone} (key {backup_module.TZ_NAME})')
    print('zone source     : ' + zone_source())

    changes = transitions(zone, 2026)
    print(f'2026 transitions: {len(changes)} found')
    for instant, before, after in changes:
        print(f'  {instant}  {before} -> {after}')

    work = Path(args.work).resolve()
    if work.is_dir():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    try:
        store = Store(work / 'store')
        central = Central(store)
        service = backup_module.BackupService(store, directory=work / 'backups')

        for day in (date(2026, 4, 24), date(2026, 10, 29), date(2026, 4, 23), date(2026, 10, 30)):
            hours = (backup_module.cairo_midnight(day + timedelta(days=1)) -
                     backup_module.cairo_midnight(day)) / 3600
            print(f'cairo day       : {day} is {hours:g} hours long')

        cases, failures, seeded = [], [], []
        for index, (label, wall, fold, note) in enumerate(CASES, start=1):
            local = datetime.fromisoformat(wall).replace(tzinfo=zone, fold=fold)
            canonical = local.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S+00:00')
            expected = local.date()
            record_id = f'RFQ-2026-{index:06d}'
            item = seed_draft(central, encode, label, canonical, record_id)

            seeded.append(expected)

            def build(day):
                return service.create(kind='selective', date_field='modified', preset='custom',
                                      date_from=day.isoformat(), date_to=day.isoformat(),
                                      now=int(local.timestamp()) + 3600)

            # Every record seeded so far whose Cairo day is this one: the archive must carry
            # exactly those, no more (no leakage across a 23- or 25-hour day) and no fewer.
            expected_count = seeded.count(expected)
            same = build(expected)
            same_ids, same_records = archive_ids(service, same)
            neighbours = {}
            for delta in (-1, 1):
                other = expected + timedelta(days=delta)
                other_job = build(other)
                ids, _ = archive_ids(service, other_job)
                neighbours[other.isoformat()] = record_id in ids

            stored_after = None
            with store.tx() as db:
                row = db.execute('SELECT payload FROM central_drafts WHERE id=?',
                                 (record_id,)).fetchone()
                stored_after = json.loads(row[0])['updated_at']

            record = same_records.get(record_id) or {}
            checks = {
                'local_offset': str(local.utcoffset()),
                'canonical_utc': canonical,
                'expected_day': expected.isoformat(),
                'day_from_canonical': backup_module.cairo_day(int(local.timestamp())).isoformat(),
                'in_expected_day': record_id in same_ids,
                'manifest_requests': (same.get('counts') or {}).get('requests'),
                'expected_requests': expected_count,
                'neighbour_days': neighbours,
                'stored_utc_before': item['updated_at'],
                'stored_utc_after': stored_after,
                'archive_updated_at': (record.get('updated_at') or ''),
            }
            ok = (checks['in_expected_day']
                  and checks['day_from_canonical'] == checks['expected_day']
                  and not any(neighbours.values())
                  and checks['stored_utc_after'] == item['updated_at']
                  and checks['archive_updated_at'] == item['updated_at']
                  and checks['manifest_requests'] == expected_count
                  and len(same_ids) == expected_count)
            if not ok:
                failures.append(checks)
            checks.update({'case': label, 'wall_clock': wall, 'fold': fold, 'note': note,
                           'passed': ok})
            cases.append(checks)
            mark = 'PASS' if ok else 'FAIL'
            print(f'[{mark}] {label:<22} {wall} (fold {fold}) -> {canonical} '
                  f'-> {checks["expected_day"]} '
                  f'in={checks["in_expected_day"]} neighbours={neighbours}')
    finally:
        shutil.rmtree(work, ignore_errors=True)

    payload = {'zone': backup_module.TZ_NAME, 'transitions': changes, 'cases': cases,
               'passed': not failures, 'failures': failures}
    if args.json:
        target = Path(args.json)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(f'\n{len(cases) - len(failures)}/{len(cases)} cases passed')
    return 1 if failures else 0


def zone_source():
    """Where the IANA database came from: the ``tzdata`` wheel, an OS tz database, or both."""
    from importlib import metadata
    from zoneinfo import _tzpath  # noqa: PLC0415 - private, read only to report the source
    directories = [str(path) for path in _tzpath.TZPATH if Path(path).is_dir()]
    try:
        wheel = metadata.version('tzdata')
    except metadata.PackageNotFoundError:
        wheel = 'not installed'
    os_database = ', '.join(directories) if directories else 'none'
    return f'tzdata wheel {wheel}; operating-system tz path {os_database}'


if __name__ == '__main__':
    raise SystemExit(main())
