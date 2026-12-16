#!/usr/bin/env python3
"""Defect reproduction: a soft deletion in an increment is not applied by a chain restore.

Two real stores, the real RC.2-A builder and the real RC.2-C engine - no HTTP, four records.

    A: R-1, R-2, R-3 live            -> full backup
    A: R-3 soft-deleted              -> incremental (the archive *does* record the deletion)
    B: full restore, then the increment, exactly as the archive's own RESTORE_GUIDE says

Expected output today (RC.2 @ the run recorded in docs/rc2/SCALE_SIMULATION.md):

    the increment records deletions: ['R-3']
    B holds live requests: ['R-1', 'R-2', 'R-3']   <- R-3 is still there
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from ai_bridge import backup_intake  # noqa: E402
from ai_bridge.attachments import Attachments  # noqa: E402
from ai_bridge.backup import BackupService  # noqa: E402
from ai_bridge.central import Central  # noqa: E402
from ai_bridge.directory import Directory  # noqa: E402
from ai_bridge.platforms import Platforms  # noqa: E402
from ai_bridge.restore import Restore  # noqa: E402
from ai_bridge.store import Store, encode  # noqa: E402

TENANT = 'made-eg'


def record(index):
    ident = f'R-{index}'
    return {'id': ident,
            'title': {'ar': f'طلب {index}', 'en': f'Request {index}'},
            'company': {'ar': 'شركة', 'en': 'Company'},
            'sector': {'ar': 'قطاع', 'en': 'Sector'},
            'description': {'ar': 'وصف', 'en': 'Description'},
            'location': {'ar': 'مصر', 'en': 'Egypt'},
            'platform': 'supply', 'status': 'pending',
            'expiry': '2027-12-31', 'reference': f'REF-{index}',
            'reporting': {'platformId': TENANT, 'reference': f'EXT-{index}'},
            'collection': 'active', 'offers': [], 'activity': []}


def draft(store, index, collection='active'):
    item = {'id': f'R-{index}', 'revision': 1, 'status': 'pending_review',
            'record': dict(record(index), collection=collection),
            'content_hash': '', 'targets': [], 'approved_hash': None,
            'updated_at': '2026-01-01T00:00:00Z', 'actor': 'owner', 'delivery': []}
    item['content_hash'] = hashlib.sha256(encode(item['record']).encode()).hexdigest()
    with store.tx() as db:
        db.execute('INSERT INTO central_drafts (id, payload) VALUES (?,?)',
                   (item['id'], encode(item)))
    return item


def live(store):
    with store.tx() as db:
        rows = db.execute('SELECT payload FROM central_drafts ORDER BY id').fetchall()
    found = []
    for (payload,) in rows:
        item = json.loads(payload)
        if (item.get('record') or {}).get('collection') != 'deleted':
            found.append(item['id'])
    return found


def main():
    work = Path(tempfile.mkdtemp(prefix='repro-chain-delete-'))
    source = Store(work / 'a')
    Central(source)
    Attachments(source)
    Directory(source)
    Platforms(source).add(TENANT, 'Made in Egypt', 'https://made.example.com')
    drafts = [draft(source, index) for index in (1, 2, 3)]
    builder = BackupService(source)

    full = builder.create(kind='full')
    print(f'full backup: {full["id"]} carries {full["counts"]["requests"]} requests')

    with source.tx() as db:
        row = db.execute('SELECT payload FROM central_drafts WHERE id=?', ('R-3',)).fetchone()
        item = json.loads(row[0])
        item['record']['collection'] = 'deleted'
        item['revision'] = int(item.get('revision') or 1) + 1
        item['content_hash'] = hashlib.sha256(encode(item['record']).encode()).hexdigest()
        db.execute('UPDATE central_drafts SET payload=? WHERE id=?', (encode(item), 'R-3'))
    print(f'soft-deleted {drafts[2]["id"]} on A (the row stays, its collection becomes deleted)')

    increment = builder.create(kind='incremental', parent_id=full['id'])
    print(f'the increment {increment["id"]} records deletions: {increment["deletions"]}')
    print(f'A holds live requests: {live(source)}')

    target = Store(work / 'b')
    Central(target)
    Attachments(target)
    Directory(target)
    Platforms(target)
    engine = Restore(target)
    for row, update in ((full, False), (increment, True)):
        with backup_intake.prepare(row['path'], workdir=target.directory) as prepared:
            engine.preview(prepared.path, mode='full', update_existing=update)
            engine.execute(prepared.path, confirm=prepared.sha256, mode='full',
                           update_existing=update)
        print(f'restored {row["kind"]} archive')

    restored = live(target)
    print(f'B holds live requests: {restored}')
    print()
    reproduced = 'R-3' in restored
    print(f'the soft deletion was NOT applied: {reproduced}')
    return 0 if reproduced else 1


if __name__ == '__main__':
    raise SystemExit(main())
