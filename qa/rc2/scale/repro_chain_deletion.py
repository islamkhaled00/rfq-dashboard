#!/usr/bin/env python3
"""Proof of D2 (fixed): a chain restore applies the increments' soft deletions, in order.

Two real stores, the real RC.2-A builder and the real RC.2-C engine - no HTTP, five records.

    A: R-1..R-4 live                       -> full backup
    A: R-2 and R-3 soft-deleted            -> increment 1 (records both ids as deletions)
    A: R-2 re-added, R-4 soft-deleted      -> increment 2 (no deletions; R-2 is an addition)
    B: full restore, then increment 1, then increment 2 - the chain order the guide names

What the last line has to say:

    A live ['R-1','R-2'] / soft-deleted ['R-3','R-4']  ==  B live [...] / soft-deleted [...]
    A == B: True

Two things are asserted beyond the sets: the deletions are *soft* (the rows still exist on B with
their history appended, never a DELETE), and a record an earlier link deleted and a later link
re-added is live, because the last state in the chain wins.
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


def record(index, collection='active'):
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
            'collection': collection, 'offers': [], 'activity': []}


def draft(store, index, collection='active'):
    item = {'id': f'R-{index}', 'revision': 1, 'status': 'pending_review',
            'record': record(index, collection),
            'content_hash': hashlib.sha256(encode(record(index, collection)).encode()).hexdigest(),
            'targets': [], 'approved_hash': None,
            'updated_at': '2026-01-01T00:00:00Z', 'actor': 'owner', 'delivery': []}
    with store.tx() as db:
        db.execute('INSERT INTO central_drafts (id, payload) VALUES (?,?)',
                   (item['id'], encode(item)))
        db.execute('INSERT INTO central_versions (id, revision, payload) VALUES (?,?,?)',
                   (item['id'], 1, encode(item)))
    return item


def mark(store, index, collection):
    """Soft-delete (or re-add) one record exactly as the application does: no DELETE."""
    with store.tx() as db:
        row = db.execute('SELECT payload FROM central_drafts WHERE id=?',
                         (f'R-{index}',)).fetchone()
        item = json.loads(row[0])
        fresh_record = dict(record(index, collection))
        revision = int(item.get('revision') or 1) + 1
        fresh = {'id': f'R-{index}', 'revision': revision, 'status': 'pending_review',
                 'record': fresh_record,
                 'content_hash': hashlib.sha256(encode(fresh_record).encode()).hexdigest(),
                 'targets': [], 'approved_hash': None,
                 'updated_at': '2026-01-02T00:00:00Z', 'actor': 'owner', 'delivery': []}
        db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                   (encode(fresh), f'R-{index}'))
        db.execute('INSERT INTO central_versions (id, revision, payload) VALUES (?,?,?)',
                   (f'R-{index}', revision, encode(fresh)))
        db.execute('INSERT INTO central_events (payload) VALUES (?)',
                   (encode({'id': f'R-{index}', 'action': collection, 'revision': revision,
                            'actor': 'owner', 'at': '2026-01-02T00:00:00Z'}),))


def state(store):
    """Live ids + their content digests, and the ids the installation holds as deleted."""
    with store.tx() as db:
        rows = db.execute('SELECT payload FROM central_drafts ORDER BY id').fetchall()
    live, deleted = {}, []
    for (payload,) in rows:
        item = json.loads(payload)
        doc = item.get('record') or {}
        if doc.get('collection') == 'deleted':
            deleted.append(item['id'])
        else:
            live[item['id']] = hashlib.sha256(encode(doc).encode()).hexdigest()
    return {'live': live, 'deleted': sorted(deleted)}


def digest_of(view):
    lines = [f"{ident}:{view['live'][ident]}" for ident in sorted(view['live'])]
    return hashlib.sha256('\n'.join(lines).encode()).hexdigest()


def history(store, ident):
    with store.tx() as db:
        versions = db.execute('SELECT COUNT(*) FROM central_versions WHERE id=?',
                              (ident,)).fetchone()[0]
        events = [json.loads(row[0]).get('action') for row in
                  db.execute('SELECT payload FROM central_events').fetchall()
                  if json.loads(row[0]).get('id') == ident]
    return {'versions': versions, 'events': events}


def main():
    work = Path(tempfile.mkdtemp(prefix='repro-chain-delete-'))
    source = Store(work / 'a')
    Central(source)
    Attachments(source)
    Directory(source)
    Platforms(source).add(TENANT, 'Made in Egypt', 'https://made.example.com')
    for index in (1, 2, 3, 4):
        draft(source, index)
    builder = BackupService(source)

    full = builder.create(kind='full')
    print(f'full backup: {full["id"]} carries {full["counts"]["requests"]} requests')

    mark(source, 2, 'deleted')
    mark(source, 3, 'deleted')
    first = builder.create(kind='incremental', parent_id=full['id'])
    print(f'increment 1 {first["id"]} records deletions: {first["deletions"]}')

    mark(source, 2, 'active')          # re-added after the deletion: the later link must win
    mark(source, 4, 'deleted')
    second = builder.create(kind='incremental', parent_id=first['id'])
    print(f'increment 2 {second["id"]} records deletions: {second["deletions"]}')
    before = state(source)
    print(f'A live {sorted(before["live"])} / soft-deleted {before["deleted"]}')

    target = Store(work / 'b')
    Central(target)
    Attachments(target)
    Directory(target)
    Platforms(target)
    engine = Restore(target)
    for row, update in ((full, False), (first, True), (second, True)):
        with backup_intake.prepare(row['path'], workdir=target.directory) as prepared:
            plan = engine.preview(prepared.path, mode='full', update_existing=update)
            result = engine.execute(prepared.path, confirm=prepared.sha256, mode='full',
                                    update_existing=update)
        deletions = result.get('deletions') or {}
        print(f'restored {row["kind"]:<11} journal {result["journal_id"]} '
              f'writes={result["writes"]} deletions applied={deletions.get("applied")} '
              f'skipped={(deletions.get("skipped") or [])[:2]}')
        if plan['deletions']['requested'] != deletions.get('requested', 0):
            print('preview and execute disagree about the deletion list')
            return 1

    after = state(target)
    print(f'B live {sorted(after["live"])} / soft-deleted {after["deleted"]}')
    same = (before['live'] == after['live'] and before['deleted'] == after['deleted'])
    print()
    print(f'live content digests equal: {digest_of(before) == digest_of(after)}')
    # A soft deletion, not a DELETE: the row is still there, with its history appended.
    kept = history(target, 'R-3')
    print(f'R-3 on B after the chain: row present, {kept["versions"]} version(s), '
          f'events {kept["events"]}')
    print(f'the re-added record R-2 is live on B: {"R-2" in after["live"]}')
    print(f'the later deletion R-4 is deleted on B: {"R-4" in after["deleted"]}')
    print(f'A == B: {same and digest_of(before) == digest_of(after)}')
    return 0 if same and digest_of(before) == digest_of(after) else 1


if __name__ == '__main__':
    raise SystemExit(main())
