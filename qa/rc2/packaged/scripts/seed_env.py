#!/usr/bin/env python3
"""Seed a synthetic RFQ Desk store for the RC.2 packaged disaster-recovery drill.

Runs *inside* an extracted engineer package: it imports the packaged bridge modules
(``ai_bridge``) rather than re-implementing their tables, so every row it writes is a row the
bridge itself would write (same validation, same payload shape, same blob layout).

    python seed_env.py --data-dir <dir> --rfqs 50 --platforms made-eg,tenders-eg,...

Everything is deterministic: same seed, same records, same attachment bytes. Nothing here
touches the network, a mail provider or a platform connector.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

# The extracted package's app/backend directory (set by --backend or PYTHONPATH).
from ai_bridge.store import Store  # noqa: E402
from ai_bridge.central import Central, PLATFORMS as REGISTRY  # noqa: E402
from ai_bridge.directory import Directory  # noqa: E402
from ai_bridge.attachments import Attachments  # noqa: E402

ENUMS = ('supply', 'build', 'industry')
STATUSES = ('pending', 'approved', 'published', 'closed', 'draft')


def bilingual(text):
    return {'ar': text + ' (ع)', 'en': text}


def record(index: int, platform: str) -> dict:
    ident = f'RFQ-{index:04d}'
    return {
        'id': ident,
        'title': bilingual(f'Synthetic tender {index}'),
        'company': bilingual(f'Buyer {index % 7}'),
        'sector': bilingual(('Construction', 'Energy', 'Water', 'Transport')[index % 4]),
        'description': bilingual('Synthetic description for the packaged restore drill.'),
        'location': bilingual('Cairo'),
        'platform': ENUMS[index % 3],
        'status': STATUSES[index % 5],
        'expiry': f'2027-{(index % 12) + 1:02d}-15',
        'reference': f'REF-{index:04d}',
        'collection': 'active',
        'documents': {},
        'offers': [{'id': f'OFF-{ident}-{n}', 'company': bilingual(f'Offeror {n}'),
                    'note': bilingual('synthetic'), 'collection': 'active'} for n in range(index % 3)],
        'activity': [],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--rfqs', type=int, default=50)
    parser.add_argument('--suppliers', type=int, default=20)
    parser.add_argument('--platforms', default='')
    parser.add_argument('--report', default='')
    args = parser.parse_args()

    platforms = [p for p in args.platforms.split(',') if p]
    unknown = [p for p in platforms if p not in REGISTRY]
    if unknown:
        parser.error(f'platforms not in the packaged registry {REGISTRY}: {unknown}')

    rng = random.Random(20261217)
    store = Store(Path(args.data_dir))
    central = Central(store)
    directory = Directory(store)
    attachments = Attachments(store)

    # ---- suppliers, split across the granted platforms plus a shared directory tuple
    supplier_ids = []
    for n in range(args.suppliers):
        ident = f'SUP-{n:04d}'
        if n % 5 == 4:
            directory.add_supplier(ident, f'Shared Supplier {n}', country='EG',
                                   sectors=('Construction',), categories=('pipes',),
                                   platform=None, visibility='shared')
        else:
            directory.add_supplier(ident, f'Supplier {n}', country=('EG', 'SA', 'AE')[n % 3],
                                   sectors=('Construction', 'Energy'), categories=('steel',),
                                   platform=platforms[n % len(platforms)] if platforms else None,
                                   visibility='private')
        supplier_ids.append(ident)
        if n % 3 == 0:
            directory.add_contact(ident, f'contact{n}@example.invalid', f'Contact {n}',
                                  f'+202{10000000 + n}')

    # ---- records. Every one goes through Central.save, so the payload is the bridge's own.
    ids = []
    for index in range(1, args.rfqs + 1):
        item = central.save(record(index, platforms[index % len(platforms)] if platforms else ''),
                            revision=0, actor='owner')
        ids.append(item['id'])

    # ---- relations + mixed states, written in one transaction over the stored payloads
    attachment_bytes = {}
    with store.tx() as db:
        for index, ident in enumerate(ids, start=1):
            row = db.execute('SELECT payload FROM central_drafts WHERE id=?', (ident,)).fetchone()
            item = json.loads(row[0])
            rec = item['record']
            platform_id = platforms[index % len(platforms)] if platforms else 'made-eg'
            rec['reporting'] = {'platformId': platform_id, 'reference': f'EXT-{index:04d}'}

            # dispatches: 2..4 suppliers per record
            chosen = [supplier_ids[(index + k) % len(supplier_ids)]
                      for k in range(2 + index % 3)]
            for supplier in dict.fromkeys(chosen):
                db.execute('INSERT OR IGNORE INTO dispatches VALUES (?,?,?,?,?)',
                           (f'{ident}:{supplier}', ident, supplier, 'platform',
                            f'2026-12-{10 + index % 18:02d}T09:00:00Z'))

            # quotations: 0..3 per record
            for k, supplier in enumerate(chosen[:index % 4]):
                db.execute('INSERT INTO quotations VALUES (?,?,?,?,?,?,?,?)',
                           (f'QUO-{index:04d}-{k}', ident, supplier,
                            ('received', 'accepted', 'rejected')[k % 3],
                            f'{10000 + index * 37 + k}', 'EGP',
                            f'2026-12-{11 + index % 17:02d}T12:00:00Z', '[]'))

            # email rows: a draft or held or (deliberately) a sent state, never transmitted here
            if index % 4 == 0:
                state = ('draft', 'held', 'sent')[index % 3]
                db.execute(
                    'INSERT INTO emails (id,rfq_id,state,subject,body,recipients,dedupe,created_at,'
                    'updated_at,provider,provider_id,error,events,cc,bcc) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (f'MAIL-{index:04d}', ident, state, f'Tender {index} invitation',
                     'Synthetic body, never sent.', json.dumps(['a@example.invalid']),
                     hashlib.sha256(f'mail-{index}'.encode()).hexdigest(),
                     f'2026-12-12T10:00:00Z', f'2026-12-12T10:00:00Z',
                     'synthetic', None, None, json.dumps([{'at': '2026-12-12T10:00:00Z',
                                                           'event': 'created'}]), '[]', '[]'))

            # soft-deleted record: one, and only one, moves out of the active collection
            if index == 7:
                rec['collection'] = 'deleted'
                rec['status'] = 'draft'
            elif index % 9 == 0:
                # a published record carries its delivery record (external id + timestamp)
                rec['status'] = 'published'
                item['delivery'] = [{'platformId': platform_id,
                                     'externalId': f'PUB-{index:04d}',
                                     'url': f'https://{platform_id}.example.invalid/t/{index}',
                                     'status': 'published', 'published': True,
                                     'publishedAt': f'2026-12-{5 + index % 20:02d}T08:00:00Z'}]
                item['targets'] = [platform_id]
                item['status'] = 'approved'
            elif index % 5 == 0:
                rec['status'] = 'approved'
                item['status'] = 'approved'
                item['targets'] = [platform_id]
                item['approved_hash'] = item['content_hash']
            db.execute('UPDATE central_drafts SET payload=? WHERE id=?', (json.dumps(
                item, ensure_ascii=False, sort_keys=True, separators=(',', ':')), ident))

    # ---- attachment bytes, content-addressed, through the packaged store
    for index, ident in enumerate(ids, start=1):
        if index % 4:
            continue
        for slot, language in ((0, 'ar'), (1, 'en')):
            blob = (f'RFQ {ident} {language} sealed document\n'.encode() * (120 + index))
            stored = attachments.save(ident, language, slot, f'{ident}-{language}.pdf', blob,
                                      'application/pdf')
            attachment_bytes[f'{ident}:{language}:{slot}'] = {
                'sha256': stored['sha256'], 'size': stored['size'],
                'path': str(attachments.path_for(stored['sha256']))}

    counts = {}
    with store.tx() as db:
        for table in ('central_drafts', 'central_versions', 'central_events', 'suppliers',
                      'supplier_contacts', 'dispatches', 'quotations', 'emails', 'attachments',
                      'audit', 'platforms', 'settings'):
            counts[table] = db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
        counts['soft_deleted'] = db.execute(
            "SELECT COUNT(*) FROM central_drafts WHERE payload LIKE '%\"collection\":\"deleted\"%'"
        ).fetchone()[0]
        counts['emails_by_state'] = dict(db.execute(
            'SELECT state, COUNT(*) FROM emails GROUP BY state').fetchall())

    report = {'data_dir': str(Path(args.data_dir).resolve()), 'rfqs': len(ids),
              'suppliers': len(supplier_ids), 'platforms': platforms,
              'attachment_bytes': attachment_bytes, 'counts': counts}
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
