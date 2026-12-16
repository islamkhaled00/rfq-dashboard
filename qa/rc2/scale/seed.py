"""Synthetic production-shaped data for the RC.2 scale simulation.

The size is the point: ten thousand requests, a thousand suppliers, two thousand attachments of
mixed type and size, twelve months of timestamps, requests visible on more than one platform, and
the whole spread of states (edited, owner-approved, published, unpublished, archived, soft
deleted).

Everything is generated from its index, so a record can be rebuilt exactly when the change phase
modifies it. Rows are written in batches inside one transaction per batch, and attachment bytes
are written one at a time, so seeding ten thousand records never holds ten thousand records in
memory.

The draft **write API** is deliberately not used for the bulk: the bridge's own
``central.save`` refuses the 501st draft (``Local draft limit reached``) and caps the aggregate
payload at 5 MB. ``run_simulation.py`` probes that refusal explicitly and records it as a
scalability finding, then loads the dataset through the same tables the API writes, using the
bridge's own ``validate_record`` so every row is one the engine would have accepted.
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_bridge.attachments import Attachments  # noqa: E402
from ai_bridge.central import Central, PLATFORMS, validate_record  # noqa: E402
from ai_bridge.directory import Directory  # noqa: E402
from ai_bridge.gateway import Gateway  # noqa: E402
from ai_bridge.mailer import Mailer  # noqa: E402
from ai_bridge.platforms import CAPABILITIES, Platforms  # noqa: E402
from ai_bridge.store import Store, encode  # noqa: E402

#: Content vocabulary. These are generator words, not identifiers of anything real.
SECTORS = [('المقاولات', 'Contracting'), ('التوريدات', 'Supplies'),
           ('الصيانة', 'Maintenance'), ('تقنية المعلومات', 'Information Technology'),
           ('الخدمات اللوجستية', 'Logistics'), ('التصنيع', 'Manufacturing'),
           ('الطاقة', 'Energy'), ('النقل', 'Transport')]
CITIES = [('القاهرة', 'Cairo'), ('الرياض', 'Riyadh'), ('دبي', 'Dubai'), ('الدوحة', 'Doha'),
          ('المنامة', 'Manama'), ('الكويت', 'Kuwait City'), ('مسقط', 'Muscat'),
          ('الإسكندرية', 'Alexandria')]
REGIONS = ['north', 'south', 'east', 'west', 'central', 'delta', 'coastal', 'inland',
           'highland', 'lowland', 'lakeside', 'valley', 'harbour', 'desert', 'oasis']

#: Attachment profiles: (extension, content type, typical size band, weight).
MEDIA = [
    ('pdf', 'application/pdf', (6_000, 18_000), 30),
    ('csv', 'text/csv', (2_000, 9_000), 12),
    ('xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
     (12_000, 40_000), 16),
    ('docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
     (15_000, 60_000), 16),
    ('png', 'image/png', (20_000, 90_000), 10),
    ('jpg', 'image/jpeg', (40_000, 120_000), 8),
    ('zip', 'application/zip', (120_000, 400_000), 5),
    ('dwg', 'application/acad', (400_000, 900_000), 2),
    ('mp4', 'video/mp4', (700_000, 1_100_000), 1),
]

STATUS_CYCLE = ['pending_review', 'pending_review', 'pending_review', 'approved', 'approved',
                'rejected', 'pending_review', 'approved', 'pending_review', 'approved']

RECORD_STATUS = ['pending', 'pending', 'draft', 'approved', 'published', 'closed', 'pending',
                 'unpublished', 'approved', 'published']


def iso(moment):
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def platform_specs(count):
    """The platforms this run registers, generated (never a literal list of ids)."""
    specs = []
    vocabulary = CAPABILITIES
    for index in range(count):
        region = REGIONS[index % len(REGIONS)]
        slug = f'scale-{region}-{index:02d}'
        capabilities = [vocabulary[(index + step) % len(vocabulary)] for step in (0, 3, 7, 11)]
        capabilities = sorted(set(capabilities))
        specs.append({'id': slug,
                      'name': f'Scale {region.title()} Supplier Exchange {index:02d}',
                      'api_base': f'https://{slug}.scale.example.com',
                      'auth_method': ('oauth2', 'api_key', 'hmac', 'mtls')[index % 4],
                      'capabilities': capabilities,
                      'site_url': f'https://{slug}.scale.example.com/portal'})
    return specs


class Records:
    """Deterministic record generator: ``build(i)`` always returns the same record."""

    def __init__(self, months=12, now=None):
        self.now = now or datetime.now(timezone.utc)
        self.start = self.now - timedelta(days=30 * months)

    def stamp(self, index, span_days=360):
        """A UTC instant spread over the window, stable per index."""
        offset = (index * 7919) % (span_days * 24 * 60)
        return iso(self.start + timedelta(minutes=offset))

    def tenant(self, index):
        return PLATFORMS[index % len(PLATFORMS)]

    def build(self, index, *, variant=0, tenant=None, status=None, collection='active',
              updated_at=None, created_at=None, manifest=(), external_reference=None):
        tenant = tenant or self.tenant(index)
        sector_ar, sector_en = SECTORS[index % len(SECTORS)]
        city_ar, city_en = CITIES[index % len(CITIES)]
        status = status or RECORD_STATUS[index % len(RECORD_STATUS)]
        company_ar = f'شركة {city_en} للتوريدات {index // 97:03d}'
        company_en = f'{city_en} Supply Company {index // 97:03d}'
        suffix = f' (rev {variant})' if variant else ''
        title_ar = f'طلب توريد قطاعات {index:06d}{suffix}'
        title_en = f'Supply request {index:06d}{suffix}'
        description_ar = (
            f'مطلوب توريد أصناف القطاع {sector_ar} لموقع {city_ar} وفق الجدول الزمني المرفق. '
            f'المرجع الداخلي {index:06d}{suffix}. ') * 2
        description_en = (
            f'Supply of {sector_en} categories for the {city_en} site, per the attached '
            f'schedule. Internal reference {index:06d}{suffix}. ') * 2
        record = {
            'id': f'RC2S-{index:06d}',
            'title': {'ar': title_ar, 'en': title_en},
            'company': {'ar': company_ar, 'en': company_en},
            'sector': {'ar': sector_ar, 'en': sector_en},
            'description': {'ar': description_ar, 'en': description_en},
            'location': {'ar': city_ar, 'en': city_en},
            'platform': ('supply', 'build', 'industry')[index % 3],
            'status': 'pending' if status == 'unpublished' else status,
            'expiry': (self.now + timedelta(days=30 + index % 300)).strftime('%Y-%m-%d'),
            'reference': f'REF-{index:06d}',
            'reporting': {'platformId': tenant,
                          'reference': external_reference or f'EXT-{index:06d}',
                          'sectorId': f'SEC-{index % len(SECTORS)}'},
            'collection': collection,
            'offers': [],
            'activity': [{'ar': 'تقديم الطلب', 'en': 'Request submitted'}],
        }
        if status == 'published':
            record['reporting']['publishedAt'] = updated_at or self.stamp(index)
        if manifest:
            documents = {}
            for language in ('ar', 'en'):
                entries = [dict(entry) for entry in manifest.get(language, ())]
                if not entries:
                    continue
                documents[language] = {
                    'fields': {'title': title_ar if language == 'ar' else title_en,
                               'company': company_ar if language == 'ar' else company_en,
                               'phone': '+20-2-0000-0000',
                               'email': f'scale{index:06d}@example.com',
                               'expiry': record['expiry'],
                               'reference': record['reference'],
                               'status': record['status'],
                               'publication': 'draft',
                               'delivery-location': city_en,
                               'delivery-terms': 'DAP'},
                    'sectors': [sector_en],
                    'html': f'<section lang="{language}" dir="'
                            f'{"rtl" if language == "ar" else "ltr"}"><p>'
                            f'{"وصف" if language == "ar" else "Description"} {index:06d}</p>'
                            f'</section>',
                    'attachmentManifest': entries,
                }
            record['documents'] = documents
        return record


def _item(record, *, revision, status, actor, updated_at, targets=(), delivery=(),
          approved_hash=None):
    return {'id': record['id'], 'revision': revision, 'status': status, 'record': record,
            'content_hash': hashlib.sha256(encode(record).encode()).hexdigest(),
            'targets': list(targets), 'approved_hash': approved_hash,
            'updated_at': updated_at, 'actor': actor, 'delivery': list(delivery)}


def _attachment_plan(index, generator, count, records_count):
    """``(record_index, language, slot, name, type, size, sha)`` for attachment ``index``."""
    record_index = index % records_count
    slot = index % 3
    language = 'ar' if (index // 3) % 2 == 0 else 'en'
    rng = random.Random(7919 * (index + 1))
    total = sum(profile[3] for profile in MEDIA)
    pick = rng.randrange(total)
    chosen = None
    for profile in MEDIA:
        pick -= profile[3]
        if pick < 0:
            chosen = profile
            break
    chosen = chosen or MEDIA[0]
    extension, content_type, (low, high), _weight = chosen
    size = rng.randint(low, high)
    name = f'spec-{index:05d}-{record_index:06d}.{extension}'
    blob = _blob(index, size, rng)
    return {'record_index': record_index, 'language': language, 'slot': slot, 'name': name,
            'type': content_type, 'size': size,
            'sha256': hashlib.sha256(blob).hexdigest(), 'blob': blob}


def _blob(index, size, rng):
    """Bytes that look like a document for small files, and incompressible for large ones."""
    if size > 200_000:
        return rng.randbytes(size)
    header = (f'RFQ-SCALE {index:05d}\n'
              f'{"%PDF-1.4" if index % 3 == 0 else "PK\x03\x04"} synthetic attachment\n').encode()
    line = (f'{index:05d} | synthetic worksheet row | {size} bytes | '
            f'{"".join(rng.choice("abcdef0123456789") for _ in range(24))}\n').encode()
    body = bytearray(header)
    while len(body) + len(line) < size:
        body.extend(line)
    body.extend(b'\x00' * (size - len(body)))
    return bytes(body[:size])


def seed(data_dir, *, rfqs, suppliers, attachments, shared, log, months=12, batch=500):
    """Write the whole dataset. Returns a summary of what was actually stored."""
    started = time.perf_counter()
    store = Store(data_dir)
    central = Central(store)
    attachment_store = Attachments(store)
    directory = Directory(store)
    platforms = Platforms(store)
    Mailer(store)          # creates the emails table the bridge itself would create
    Gateway(store)         # creates audit/controls
    generator = Records(months=months)

    def say(message):
        log.line('  ' + message)

    # ---------------------------------------------------------------- suppliers (~1,000)
    supplier_rows, contact_rows = [], []
    for index in range(suppliers):
        shared_entry = index % 5 == 0
        ident = f'SUP-{index:05d}'
        platform = None if shared_entry else PLATFORMS[index % len(PLATFORMS)]
        supplier_rows.append((ident, f'Supplier {index:05d} {REGIONS[index % 15].title()}',
                              ('EG', 'SA', 'AE', 'QA', 'BH', 'KW', 'OM')[index % 7],
                              json.dumps([SECTORS[index % len(SECTORS)][1]]),
                              json.dumps([f'CAT-{index % 40}']),
                              generator.stamp(index, 360), platform,
                              'shared' if shared_entry else 'private'))
        contact_rows.append((f'{ident}:buyer{index:05d}@example.com', ident,
                             f'Buyer {index:05d}',
                             f'buyer{index:05d}@example.com', '+20-100-000-0000'))
    with store.tx() as db:
        db.executemany('INSERT INTO suppliers (id,name,country,sectors,categories,created_at,'
                       'platform,visibility) VALUES (?,?,?,?,?,?,?,?)', supplier_rows)
        db.executemany('INSERT INTO supplier_contacts VALUES (?,?,?,?,?)', contact_rows)
    say(f'suppliers: {len(supplier_rows)} rows ({sum(1 for row in supplier_rows if row[7] == "shared")} '
        f'shared, {sum(1 for row in supplier_rows if row[7] == "private")} private), '
        f'{len(contact_rows)} contacts')

    # ---------------------------------------------------------------- attachments (~2,000)
    plans = [_attachment_plan(index, generator, attachments, rfqs) for index in range(attachments)]
    manifest_by_record = {}
    for plan in plans:
        manifest_by_record.setdefault(plan['record_index'], {}).setdefault(
            plan['language'], []).append(
            {'slot': plan['slot'], 'name': plan['name'], 'size': plan['size'],
             'type': plan['type'], 'sha256': plan['sha256']})
    attachment_rows = []
    for plan in plans:
        record = f'RC2S-{plan["record_index"]:06d}'
        attachment_store.save(record, plan['language'], plan['slot'], plan['name'],
                              plan['blob'], plan['type'])
        attachment_rows.append((record, plan['language'], plan['slot'], plan['name'],
                                plan['size'], plan['type'], plan['sha256'],
                                generator.stamp(plan['record_index'] + plan['slot'])))
    with store.tx() as db:
        db.executemany('UPDATE attachments SET created_at=? WHERE rfq_id=? AND language=? '
                       'AND slot=?', [(row[7], row[0], row[1], row[2]) for row in attachment_rows])
    total_bytes = sum(plan['size'] for plan in plans)
    attachment_count = len(plans)
    say(f'attachments: {attachment_count} files, {total_bytes / (1024 * 1024):.1f} MiB, '
        f'{len(manifest_by_record)} requests carry a document manifest')
    del plans

    # ---------------------------------------------------------------- requests (10,000)
    written = 0
    per_status, per_collection, per_tenant = {}, {}, {}
    for start in range(0, rfqs, batch):
        drafts, versions, events = [], [], []
        for index in range(start, min(start + batch, rfqs)):
            status = STATUS_CYCLE[index % len(STATUS_CYCLE)]
            collection = 'active'
            if index % 67 == 0:
                collection = 'deleted'
            elif index % 41 == 0:
                collection = 'archived'
            stamp = generator.stamp(index)
            record = generator.build(index, status=RECORD_STATUS[index % len(RECORD_STATUS)],
                                     collection=collection, updated_at=stamp,
                                     manifest=manifest_by_record.get(index) or {})
            validate_record(record)          # the bridge's own rule, applied to every row
            targets = (record['reporting']['platformId'],) if status == 'approved' else ()
            delivery = []
            if record['status'] == 'published':
                delivery = [{'platformId': record['reporting']['platformId'],
                             'status': 'published', 'published': True,
                             'publishedAt': stamp, 'externalId': f'EXT-{index:06d}',
                             'url': f'https://{record["reporting"]["platformId"]}.example.com/'
                                    f'{index:06d}'}]
            elif record['status'] in ('pending', 'draft') and index % 10 == 7:
                delivery = [{'platformId': record['reporting']['platformId'],
                             'status': 'unpublished', 'published': False,
                             'error': 'withdrawn by the owner'}]
            item = _item(record, revision=1, status=status, actor='owner', updated_at=stamp,
                         targets=targets, delivery=delivery,
                         approved_hash=(hashlib.sha256(encode(record).encode()).hexdigest()
                                        if status == 'approved' else None))
            drafts.append((item['id'], encode(item)))
            versions.append((item['id'], 1, encode(item)))
            events.append((encode({'id': item['id'], 'action': 'submitted', 'revision': 1,
                                   'actor': 'owner', 'at': stamp}),))
            if status != 'pending_review':
                events.append((encode({'id': item['id'], 'action': status, 'revision': 1,
                                       'actor': 'owner', 'at': stamp}),))
            written += 1
            per_status[status] = per_status.get(status, 0) + 1
            per_collection[collection] = per_collection.get(collection, 0) + 1
            per_tenant[record['reporting']['platformId']] = \
                per_tenant.get(record['reporting']['platformId'], 0) + 1
        with store.tx() as db:
            db.executemany('INSERT INTO central_drafts (id, payload) VALUES (?,?)', drafts)
            db.executemany('INSERT INTO central_versions (id, revision, payload) VALUES (?,?,?)',
                           versions)
            db.executemany('INSERT INTO central_events (payload) VALUES (?)', events)
        say(f'requests: {written}/{rfqs}')
    say(f'requests: {written} written, statuses {per_status}, collections {per_collection}')

    # ------------------------------------------------- shared copies on a second platform
    shared_rows = []
    for index in range(min(shared, rfqs)):
        other = PLATFORMS[(index + 7) % len(PLATFORMS)]
        if other == generator.tenant(index):
            other = PLATFORMS[(index + 8) % len(PLATFORMS)]
        record = generator.build(index, tenant=other,
                                 status=RECORD_STATUS[index % len(RECORD_STATUS)],
                                 updated_at=generator.stamp(index))
        record['id'] = f'RC2S-{index:06d}-S'
        item = _item(record, revision=1, status='pending_review', actor='agent',
                     updated_at=generator.stamp(index))
        shared_rows.append(item)
    with store.tx() as db:
        db.executemany('INSERT INTO central_drafts (id, payload) VALUES (?,?)',
                       [(item['id'], encode(item)) for item in shared_rows])
        db.executemany('INSERT INTO central_events (payload) VALUES (?)',
                       [(encode({'id': item['id'], 'action': 'submitted', 'revision': 1,
                                 'actor': 'agent', 'at': generator.stamp(index)}),)
                        for index, item in enumerate(shared_rows)])
    say(f'shared copies: {len(shared_rows)} rows on a second platform for '
        f'{len({item["record"]["reference"] for item in shared_rows})} references')

    # ------------------------------------------------- relations that hang off the requests
    dispatch_rows, quotation_rows, email_rows = [], [], []
    for index in range(rfqs):
        record = f'RC2S-{index:06d}'
        if index % 5 == 0:
            for step in (0, 1):
                supplier = f'SUP-{(index * 3 + step) % suppliers:05d}'
                dispatch_rows.append((f'{record}:{supplier}', record, supplier, 'platform',
                                      generator.stamp(index)))
        if index % 7 == 0:
            supplier = f'SUP-{(index * 5) % suppliers:05d}'
            quotation_rows.append((f'Q-{index:06d}', record, supplier,
                                   ('received', 'reviewed', 'accepted', 'rejected')[index % 4],
                                   f'{1000 + index * 7}', 'EGP', generator.stamp(index),
                                   json.dumps([])))
        if index % 13 == 0:
            email_rows.append((f'mail-{index:06d}', record,
                               ('draft', 'held', 'sent', 'delivered', 'failed',
                                'approved')[index % 6],
                               f'RFQ {index:06d} update', 'Synthetic email body.',
                               json.dumps([f'buyer{index:05d}@example.com']),
                               f'dedupe-{index:06d}', generator.stamp(index),
                               generator.stamp(index), 'smtp', None, None, json.dumps([]),
                               json.dumps([]), json.dumps([])))
    with store.tx() as db:
        db.executemany('INSERT OR IGNORE INTO dispatches VALUES (?,?,?,?,?)', dispatch_rows)
        db.executemany('INSERT OR IGNORE INTO quotations VALUES (?,?,?,?,?,?,?,?)',
                       quotation_rows)
        db.executemany('INSERT OR IGNORE INTO emails (id,rfq_id,state,subject,body,recipients,'
                       'dedupe,created_at,updated_at,provider,provider_id,error,events,cc,bcc) '
                       'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', email_rows)
        db.executemany('INSERT INTO audit (at, client, tool, scope, ok, detail) VALUES '
                       '(?,?,?,?,?,?)',
                       [(generator.stamp(index * 3), 'owner-ui',
                         ('rfq_list_drafts', 'backup_create', 'publish_rfq', 'send_email')
                         [index % 4],
                         ('rfq.read', 'backup.create', 'publish', 'email.send')[index % 4],
                         1 if index % 9 else 0, f'synthetic audit row {index}')
                        for index in range(1200)])
    say(f'relations: {len(dispatch_rows)} dispatches, {len(quotation_rows)} quotations, '
        f'{len(email_rows)} emails, 1200 audit rows')

    summary = {
        'seconds': round(time.perf_counter() - started, 3),
        'requests': written,
        'shared_copies': len(shared_rows),
        'suppliers': len(supplier_rows),
        'supplier_contacts': len(contact_rows),
        'attachments': attachment_count,
        'attachment_bytes': total_bytes,
        'dispatches': len(dispatch_rows),
        'quotations': len(quotation_rows),
        'emails': len(email_rows),
        'statuses': per_status,
        'collections': per_collection,
        'tenants': per_tenant,
        'attachment_types': sorted({row[5] for row in attachment_rows}),
        'months': months,
    }
    return summary


def apply_changes(data_dir, *, updates, creates, deletes, log, seed_index=100_000):
    """Apply one synthetic change round: content edits, new requests and soft deletions.

    Returns the exact id lists, so the increment's own manifest can be compared with what was
    actually changed rather than with a count that "looks right".
    """
    store = Store(data_dir)
    Central(store)
    generator = Records()
    stamp = iso(datetime.now(timezone.utc))
    changed, added, deleted = [], [], []
    with store.tx() as db:
        rows = dict(db.execute('SELECT id, payload FROM central_drafts').fetchall())
        for index in updates:
            ident = f'RC2S-{index:06d}'
            payload = rows.get(ident)
            if payload is None:
                raise RuntimeError(f'cannot update unknown request {ident}')
            item = json.loads(payload)
            revision = (item.get('revision') or 1) + 1
            # The edit is content-only and explicit: title, description and the review state.
            # Everything else - tenant, reference, expiry, attachments, publication metadata -
            # is carried over untouched, so the increment is exactly "these records changed".
            record = json.loads(json.dumps(item['record']))
            for language in ('ar', 'en'):
                title = record['title'][language]
                if '(edit' not in title:
                    record['title'][language] = f'{title} (edit {revision - 1})'
                description = record['description'][language]
                if 'تعديل' not in description and 'amendment' not in description:
                    record['description'][language] = (
                        f'{description} تعديل رقم {revision - 1} على الكميات.'
                        if language == 'ar' else
                        f'{description} amendment {revision - 1} to the quantities.')
            record['status'] = 'pending'
            validate_record(record)
            fresh = _item(record, revision=revision, status='pending_review', actor='owner',
                          updated_at=stamp)
            db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                       (encode(fresh), ident))
            db.execute('INSERT INTO central_versions VALUES (?,?,?)',
                       (ident, revision, encode(fresh)))
            db.execute('INSERT INTO central_events (payload) VALUES (?)',
                       (encode({'id': ident, 'action': 'edited_approval_revoked',
                                'revision': revision, 'actor': 'owner', 'at': stamp}),))
            changed.append(ident)
        for index in creates:
            ident = f'RC2S-{index:06d}'
            record = generator.build(index, status='pending', updated_at=stamp)
            validate_record(record)
            fresh = _item(record, revision=1, status='pending_review', actor='owner',
                          updated_at=stamp)
            db.execute('INSERT INTO central_drafts VALUES (?,?)', (ident, encode(fresh)))
            db.execute('INSERT INTO central_versions VALUES (?,?,?)',
                       (ident, 1, encode(fresh)))
            db.execute('INSERT INTO central_events (payload) VALUES (?)',
                       (encode({'id': ident, 'action': 'submitted', 'revision': 1,
                                'actor': 'owner', 'at': stamp}),))
            added.append(ident)
        for index in deletes:
            ident = f'RC2S-{index:06d}'
            payload = rows.get(ident)
            if payload is None:
                raise RuntimeError(f'cannot delete unknown request {ident}')
            item = json.loads(payload)
            record = dict(item['record'], collection='deleted')
            revision = (item.get('revision') or 1) + 1
            fresh = _item(record, revision=revision, status='pending_review', actor='owner',
                          updated_at=stamp)
            db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                       (encode(fresh), ident))
            db.execute('INSERT INTO central_versions VALUES (?,?,?)',
                       (ident, revision, encode(fresh)))
            db.execute('INSERT INTO central_events (payload) VALUES (?)',
                       (encode({'id': ident, 'action': 'deleted', 'revision': revision,
                                'actor': 'owner', 'at': stamp}),))
            deleted.append(ident)
    log.event('changes', updated=len(changed), created=len(added), deleted=len(deleted))
    return {'updated': changed, 'created': added, 'deleted': deleted, 'at': stamp}
