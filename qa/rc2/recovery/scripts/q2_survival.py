"""Q2/Q3 evidence: does a multi-platform RFQ survive backup -> restore intact?

One synthetic RFQ published to three platforms (each with its own external record id,
publication URL and status: published / unpublished / failed), plus delivery and email
history. It is written to a real store, backed up by the RC.2-A producer, restored into a
clean second store by the RC.2-C engine, and every field is compared.

Run from the repository root:

    python qa/rc2/recovery/scripts/q2_survival.py --out qa/rc2/recovery/evidence/q2-<state>.json

Nothing here leaves the process: no network, no production, no Cloudflare. Every store and
archive lives under a temporary directory that is deleted at the end (the JSON evidence is
the artifact).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from ai_bridge import backup_intake  # noqa: E402
from ai_bridge.attachments import Attachments  # noqa: E402
from ai_bridge.backup import BackupService  # noqa: E402
from ai_bridge.central import Central  # noqa: E402
from ai_bridge.mailer import Mailer  # noqa: E402
from ai_bridge.platforms import Platforms  # noqa: E402
from ai_bridge.restore import Restore  # noqa: E402
from ai_bridge.store import Store  # noqa: E402

# Three platforms the registry allows, one per outcome.
PLATFORMS_SEED = [
    ('made-eg', 'Made in Egypt', 'https://api.made-eg.example.com'),
    ('tenders-sa', 'Tenders Saudi', 'https://api.tenders-sa.example.com'),
    ('made-ae', 'Made in UAE', 'https://api.made-ae.example.com'),
]

#: The deliveries of the one synthetic RFQ, exactly as the store holds them.
SOURCE_DELIVERY = [
    {'platformId': 'made-eg', 'status': 'published', 'published': True,
     'url': 'https://www.made-in-egypt.example/rfq/MP-1',
     'externalId': 'EG-EXT-9001', 'publishedAt': '2026-03-15T09:00:00Z', 'error': ''},
    {'platformId': 'tenders-sa', 'status': 'unpublished', 'published': False,
     'url': 'https://tenders.sa.example/rfq/MP-1', 'externalId': 'SA-EXT-4242',
     'publishedAt': '2026-03-16T11:30:00Z', 'error': ''},
    {'platformId': 'made-ae', 'status': 'failed', 'published': False, 'url': '',
     'externalId': '', 'error': 'platform permission not configured'},
]
SOURCE_TARGETS = ['made-eg', 'tenders-sa', 'made-ae']


def record(ident: str) -> dict:
    return {
        'id': ident,
        'title': {'ar': 'طلب متعدد المنصات', 'en': 'Multi-platform request'},
        'company': {'ar': 'شركة الاختبار', 'en': 'Test Company'},
        'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف الطلب', 'en': 'Request description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'published', 'expiry': '2027-12-31',
        'reference': 'REF-MP-1', 'collection': 'active', 'offers': [], 'activity': [],
        'reporting': {'platformId': 'made-eg', 'reference': 'EG-EXT-9001',
                      'publishedAt': '2026-03-15T09:00:00Z'},
    }


def seed(data_dir: Path) -> dict:
    store = Store(data_dir)
    platforms = Platforms(store)
    for ident, name, endpoint in PLATFORMS_SEED:
        platforms.add(ident, name, endpoint, 'oauth2', ['list', 'read'])
    central = Central(store)
    Mailer(store)  # creates the emails table the store's mailer owns
    central.save(record('MP-1'), 0, 'owner')
    with store.tx() as db:
        row = db.execute('SELECT payload FROM central_drafts WHERE id=?', ('MP-1',)).fetchone()
        item = json.loads(row[0])
        item['targets'] = list(SOURCE_TARGETS)
        item['delivery'] = [dict(entry) for entry in SOURCE_DELIVERY]
        item['approved_hash'] = item['content_hash']
        item['status'] = 'approved'
        db.execute('UPDATE central_drafts SET payload=? WHERE id=?', (json.dumps(item), 'MP-1'))
        db.execute('INSERT INTO central_events(payload) VALUES (?)',
                   (json.dumps({'id': 'MP-1', 'action': 'submitted', 'revision': 1,
                                'actor': 'owner', 'at': '2026-03-14T08:00:00Z'}),))
        db.execute('INSERT INTO emails (id, rfq_id, state, subject, body, recipients, dedupe, '
                   'created_at, updated_at, provider, provider_id, error, events, cc, bcc) '
                   'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   ('MAIL-1', 'MP-1', 'sent', 'طلب عرض سعر', 'body',
                    '["sales@example.invalid"]', 'dedupe-mp-1',
                    '2026-03-15T08:00:00Z', '2026-03-15T08:05:00Z', 'smtp', 'provider-1',
                    '', '[]', '', ''))
        db.execute('INSERT INTO emails (id, rfq_id, state, subject, body, recipients, dedupe, '
                   'created_at, updated_at, provider, provider_id, error, events, cc, bcc) '
                   'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   ('MAIL-2', 'MP-1', 'held', 'تذكير', 'body', '["buyer@example.invalid"]',
                    'dedupe-mp-2', '2026-03-16T08:00:00Z', '2026-03-16T08:05:00Z', 'smtp',
                    'provider-2', '', '[]', '', ''))
    blob = b'%PDF-1.4 synthetic attachment for the recovery drill\n'
    Attachments(store).save('MP-1', 'ar', 0, 'offer.pdf', blob, 'application/pdf')
    return {'store': store, 'platforms': platforms,
            'archive_digest': hashlib.sha256(blob).hexdigest(), 'blob': blob}


def snapshot(data_dir: Path) -> dict:
    """Every stored fact this question asks about, read straight out of SQLite."""
    store = Store(data_dir)
    with store.tx() as db:
        payloads = {row[0]: json.loads(row[1]) for row in
                    db.execute('SELECT id, payload FROM central_drafts')}
        emails = [dict(zip(('id', 'rfq_id', 'state', 'subject', 'dedupe'), row))
                  for row in db.execute('SELECT id, rfq_id, state, subject, dedupe FROM emails'
                                        ' ORDER BY id')]
        attachments = [dict(zip(('rfq_id', 'language', 'slot', 'name', 'sha256', 'size'), row))
                       for row in db.execute('SELECT rfq_id, language, slot, name, sha256, size'
                                             ' FROM attachments ORDER BY rfq_id, language, slot')]
        revisions = db.execute('SELECT COUNT(*) FROM central_versions').fetchone()[0]
    item = payloads.get('MP-1') or {}
    rec = item.get('record') or {}
    return {
        'ids': sorted(payloads),
        'revision': item.get('revision'),
        'status': item.get('status'),
        'approved_hash': item.get('approved_hash'),
        'content_hash': item.get('content_hash'),
        'targets': list(item.get('targets') or []),
        'delivery': [dict(entry) for entry in (item.get('delivery') or [])],
        'reporting': dict(rec.get('reporting') or {}),
        'record_status': rec.get('status'),
        'collection': rec.get('collection'),
        'record_body_sha256': hashlib.sha256(
            json.dumps({k: v for k, v in rec.items() if k != 'status'},
                       sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest(),
        'emails': emails,
        'attachments': attachments,
        'revisions': revisions,
    }


def delivery_view(snapshot_delivery):
    """The facts question 2 asks about, one row per platform, in a stable order."""
    rows = []
    for entry in snapshot_delivery:
        rows.append({'platformId': entry.get('platformId'),
                     'externalId': entry.get('externalId') or entry.get('external_id') or '',
                     'url': entry.get('url') or '',
                     'status': entry.get('status') or '',
                     'published': bool(entry.get('published')),
                     'publishedAt': entry.get('publishedAt') or entry.get('at') or '',
                     'error': entry.get('error') or ''})
    return sorted(rows, key=lambda row: str(row['platformId']))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    scratch = Path(tempfile.mkdtemp(prefix='q2-survival-'))
    try:
        seeded = seed(scratch / 'A' / 'data')
        service = BackupService(seeded['store'], platforms=seeded['platforms'],
                                attachments=Attachments(seeded['store']))
        backup = service.create(kind='full')
        artifact = Path(backup['path'])
        archive_sha = hashlib.sha256(artifact.read_bytes()).hexdigest()

        import zipfile
        with zipfile.ZipFile(artifact) as handle:
            publications = json.loads(handle.read('publications.json').decode('utf-8'))
            records_file = json.loads(handle.read('records/MP-1.json').decode('utf-8'))
            manifest = json.loads(handle.read('manifest.json').decode('utf-8'))

        target = scratch / 'B' / 'data'
        store_b = Store(target)
        restore = Restore(store_b)
        # The documented path: the RC.2-A portable artifact is re-shaped for the engine by the
        # intake adapter (exactly what the bridge's restore_preview/restore_apply tools do).
        with backup_intake.prepare(artifact, workdir=scratch / 'B') as prepared:
            preview = restore.preview(prepared.path)
            result = restore.execute(prepared.path, confirm=prepared.sha256)
            intake_report = prepared.report
            derived_sha = prepared.sha256
            source_sha = prepared.source_sha256

        source = snapshot(scratch / 'A' / 'data')
        restored = snapshot(target)
        journal = restore.journal(1)[0]

        source_view = delivery_view(source['delivery'])
        restored_view = delivery_view(restored['delivery'])
        survived = []
        for expected in source_view:
            found = next((row for row in restored_view
                          if row['platformId'] == expected['platformId']), None)
            survived.append({'platform': expected['platformId'], 'source': expected,
                             'restored': found, 'identical': found == expected})

        evidence = {
            'archive': {'path_name': artifact.name, 'sha256': archive_sha,
                        'bytes': artifact.stat().st_size,
                        'manifest_counts': backup['counts'],
                        'manifest_schema_version': manifest.get('schema_version'),
                        'manifest_declared_publications':
                            (manifest.get('counts') or {}).get('publications')},
            'archive_publications_json': publications,
            'archive_records_entry_delivery': records_file.get('delivery'),
            'intake': {'layout': intake_report.get('layout'),
                       'converted': intake_report.get('converted'),
                       'derived_sha256': derived_sha,
                       'source_sha256': source_sha,
                       'not_carried': intake_report.get('not_carried'),
                       'relations': intake_report.get('relations')},
            'source': source,
            'restored': restored,
            'preview': {'totals': preview['totals'], 'warnings': preview['warnings'],
                        'conflicts': preview['conflicts'],
                        'publications': preview.get('publications')},
            'restore': {'journal_id': result['journal_id'], 'counts': result['counts'],
                        'writes': result['writes']},
            'journal': {'id': journal['id'], 'archive_sha256': journal['archive_sha256'],
                        'source_sha256': journal.get('source_sha256')},
            'platforms': {'source': source['targets'], 'restored_targets': restored['targets'],
                          'source_delivery_platforms':
                              [row['platformId'] for row in source_view],
                          'restored_delivery_platforms':
                              [row['platformId'] for row in restored_view]},
            'delivery_survival': survived,
            'delivery_identical': [row['identical'] for row in survived],
            'reporting_preserved': source['reporting'] == restored['reporting'],
            'record_body_preserved':
                source['record_body_sha256'] == restored['record_body_sha256'],
            'email_ids_preserved':
                [row['id'] for row in source['emails']] == [row['id'] for row in restored['emails']],
            'email_states': {'source': [row['state'] for row in source['emails']],
                             'restored': [row['state'] for row in restored['emails']]},
            'attachments_preserved': source['attachments'] == restored['attachments'],
        }
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(evidence, indent=2, sort_keys=True, ensure_ascii=False),
                       encoding='utf-8')
        print(json.dumps({'out': str(out), 'platforms_survived':
                          [row['platform'] for row in survived if row['identical']],
                          'platforms_lost': [row['platform'] for row in survived
                                             if not row['identical']],
                          'targets_restored': restored['targets'],
                          'reporting_preserved': evidence['reporting_preserved'],
                          'record_body_preserved': evidence['record_body_preserved'],
                          'attachments_preserved': evidence['attachments_preserved']},
                         indent=2))
        return 0
    finally:
        import shutil
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
