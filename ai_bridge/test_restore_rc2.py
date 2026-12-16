"""RC.2-C: the restore engine, exercised against archives that are trying to hurt it.

Every test builds a real ZIP in the documented RC.2-A layout, runs the real engine against a
real SQLite store, and asserts on rows and bytes - not on a mocked plan. The negative cases
(traversal, zip bomb, checksum mismatch, credential rows, unknown platform) assert the exact
refusal code, so a later refactor cannot quietly turn a refusal into a skip.
"""
import hashlib
import json
import os
import socket
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'

import ai_bridge.restore as restore_module
from ai_bridge import connectors, mailer
from ai_bridge.attachments import Attachments
from ai_bridge.authz import canonical_target
from ai_bridge.central import Central
from ai_bridge.directory import Directory
from ai_bridge.restore import Restore
from ai_bridge.store import BridgeError, Store


def record(ident, target, title='طلب', expiry='2027-12-31', published_at=None,
           reference='REF'):
    payload = {
        'id': ident,
        'title': {'ar': title, 'en': title},
        'company': {'ar': 'شركة', 'en': 'Company'},
        'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف', 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'draft', 'expiry': expiry,
        'reference': reference + '-' + ident,
        'offers': [], 'activity': [],
    }
    reporting = {'platformId': target, 'reference': 'P-' + ident}
    if published_at:
        reporting['publishedAt'] = published_at
    payload['reporting'] = reporting
    return payload


BLOB = os.urandom(4096)
BLOB_SHA = hashlib.sha256(BLOB).hexdigest()


def relations_fixture(attachment_rows=()):
    return {
        'suppliers': [
            {'id': 'SUP-1', 'name': 'Al Noor Co', 'country': 'EG',
             'sectors': ['Packaging'], 'categories': ['Supplier'], 'platform': 'made-eg',
             'visibility': 'private', 'created_at': '2026-01-01T00:00:00Z'},
            {'id': 'SUP-2', 'name': 'Riyadh Trading', 'country': 'SA',
             'sectors': ['Logistics'], 'categories': ['Supplier'], 'platform': 'tenders-sa',
             'visibility': 'private', 'created_at': '2026-01-01T00:00:00Z'},
            {'id': 'SUP-9', 'name': 'Unreferenced', 'country': 'EG',
             'sectors': [], 'categories': [], 'platform': 'made-eg',
             'visibility': 'private', 'created_at': '2026-01-01T00:00:00Z'},
        ],
        'supplier_contacts': [
            {'id': 'SUP-1:sales@example.invalid', 'supplier_id': 'SUP-1', 'name': 'Sales',
             'email': 'sales@example.invalid', 'phone': '000'},
            {'id': 'SUP-2:buyer@example.invalid', 'supplier_id': 'SUP-2', 'name': 'Buyer',
             'email': 'buyer@example.invalid', 'phone': '111'},
        ],
        'quotations': [
            {'id': 'QUO-1', 'rfq_id': 'EG-1', 'supplier_id': 'SUP-1', 'status': 'received',
             'amount': '1250.50', 'currency': 'EGP', 'attachments': [],
             'received_at': '2026-01-02T00:00:00Z'},
            {'id': 'QUO-2', 'rfq_id': 'SA-1', 'supplier_id': 'SUP-2', 'status': 'received',
             'amount': '900.00', 'currency': 'SAR', 'attachments': [],
             'received_at': '2026-01-03T00:00:00Z'},
        ],
        'dispatches': [
            {'id': 'EG-1:SUP-1', 'rfq_id': 'EG-1', 'supplier_id': 'SUP-1',
             'channel': 'platform', 'created_at': '2026-01-02T00:00:00Z'},
            {'id': 'SA-1:SUP-2', 'rfq_id': 'SA-1', 'supplier_id': 'SUP-2',
             'channel': 'platform', 'created_at': '2026-01-03T00:00:00Z'},
        ],
        'emails': [
            {'id': 'MAIL-1', 'rfq_id': 'EG-1', 'state': 'sent', 'subject': 'quote request',
             'body': 'body', 'recipients': ['sales@example.invalid'],
             'created_at': '2026-01-02T00:00:00Z', 'updated_at': '2026-01-02T00:00:00Z'},
        ],
        'attachments': list(attachment_rows),
    }


def attachment_row(rfq_id='EG-1', language='ar', slot=0, name='contract.pdf',
                   data=BLOB, content_type='application/pdf'):
    return {'rfq_id': rfq_id, 'language': language, 'slot': slot, 'name': name,
            'size': len(data), 'type': content_type,
            'sha256': hashlib.sha256(data).hexdigest(),
            'created_at': '2026-01-02T00:00:00Z'}


def build_archive(directory, requests, relations=None, blobs=(), schema='rc2.1',
                  counts=None, tamper=None, extra=(), manifest=None, omit_checksums=False,
                  name=None):
    """Write a valid RC.2-A style archive; ``tamper`` edits bytes after the checksums."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    body = {}
    blob_entries = {}
    for item in blobs:
        blob_entries[f"attachments/{item['rfq_id']}/{item['language']}-{item['slot']}-"
                     f"{item['name']}"] = item['bytes']
    tables = dict(relations or {})
    table_counts = {'requests': len(requests)}
    for table, rows in tables.items():
        table_counts[table] = len(rows)
    if counts:
        table_counts.update(counts)
    document = manifest if isinstance(manifest, (bytes, bytearray)) else json.dumps(
        manifest or {'schema_version': schema, 'created_at': '2026-12-01T00:00:00Z',
                     'counts': table_counts}).encode('utf-8')
    body['manifest.json'] = bytes(document)
    body['requests.json'] = json.dumps(requests).encode('utf-8')
    if tables:
        body['relations.json'] = json.dumps(tables).encode('utf-8')
    body.update(blob_entries)
    for entry_name, data in extra:
        body[entry_name] = data
    checksums = ''.join(f'{hashlib.sha256(data).hexdigest()}  {entry_name}\n'
                        for entry_name, data in sorted(body.items()))
    if tamper is not None:
        body = {entry_name: tamper(entry_name, data) for entry_name, data in body.items()}
    if not omit_checksums:
        body['checksums.sha256'] = checksums.encode('utf-8')
    target = directory / (name or f'archive-{len(list(directory.glob("*.zip")))}.zip')
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for entry_name, data in body.items():
            archive.writestr(entry_name, data)
    return target


def standard_requests():
    return [record('EG-1', 'made-eg', title='طلبية مصر', published_at='2026-01-05T10:00:00Z'),
            record('SA-1', 'tenders-sa', title='Saudi tender',
                   published_at='2026-02-05T10:00:00Z'),
            record('AE-1', 'made-ae', title='UAE request', expiry='2025-03-01')]


def standard_archive(directory, **kwargs):
    attachments = kwargs.pop('attachment_data', BLOB)
    blobs = [{'rfq_id': 'EG-1', 'language': 'ar', 'slot': 0, 'name': 'contract.pdf',
              'bytes': attachments}]
    relations = kwargs.pop('relations', None) or relations_fixture(
        [attachment_row(data=attachments)])
    return build_archive(directory, standard_requests(), relations, blobs, **kwargs)


class RestoreTestCase(unittest.TestCase):
    """One isolated store and archive directory per test."""

    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.root = Path(self.folder.name)
        self.data = self.root / 'data'
        self.store = Store(self.data)
        self.restore = Restore(self.store)
        self.archives = self.root / 'archives'
        self.archives.mkdir()

    def tearDown(self):
        self.folder.cleanup()

    # ------------------------------------------------------------------ helpers
    def execute(self, path, **kwargs):
        kwargs.setdefault('confirm', hashlib.sha256(Path(path).read_bytes()).hexdigest())
        return self.restore.execute(path, **kwargs)

    def preview(self, path, **kwargs):
        return self.restore.preview(path, **kwargs)

    def counts(self):
        return self.restore.validation_report()['counts']

    def refusal(self, callable_, *args, **kwargs):
        with self.assertRaises(BridgeError) as caught:
            callable_(*args, **kwargs)
        return str(caught.exception)


class ExtractionHardeningTests(RestoreTestCase):
    def test_traversal_member_is_refused(self):
        path = standard_archive(self.archives, extra=[('../escaped.txt', b'pwned')])
        message = self.refusal(self.preview, path)
        self.assertIn('restore_unsafe_entry', message)
        self.assertFalse((self.root / 'escaped.txt').exists())

    def test_absolute_member_is_refused(self):
        path = standard_archive(self.archives, extra=[('/tmp/absolute.txt', b'pwned')])
        self.assertIn('restore_unsafe_entry', self.refusal(self.preview, path))

    def test_drive_qualified_member_is_refused(self):
        path = standard_archive(self.archives, extra=[('C:/windows/evil.txt', b'pwned')])
        self.assertIn('restore_unsafe_entry', self.refusal(self.preview, path))

    def test_symlink_member_is_refused(self):
        path = standard_archive(self.archives)
        rewritten = self.archives / 'symlink.zip'
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(rewritten, 'w') as target:
            for info in source.infolist():
                target.writestr(info, source.read(info.filename))
            link = zipfile.ZipInfo('attachments/link')
            link.create_system = 3
            link.external_attr = (0o120777 << 16)
            target.writestr(link, '..')
        self.assertIn('restore_symlink_entry', self.refusal(self.preview, rewritten))

    def test_zip_bomb_is_refused(self):
        path = standard_archive(self.archives,
                                extra=[('attachments/bomb.bin', b'\x00' * (10 * 1024 * 1024))])
        message = self.refusal(self.preview, path)
        self.assertIn('restore_zip_bomb', message)

    def test_member_over_the_per_file_cap_is_refused(self):
        path = standard_archive(self.archives)
        with mock.patch.object(restore_module, 'MAX_FILE_BYTES', 1024):
            self.assertIn('restore_file_too_large', self.refusal(self.preview, path))

    def test_archive_over_the_total_cap_is_refused(self):
        path = standard_archive(self.archives)
        with mock.patch.object(restore_module, 'MAX_TOTAL_BYTES', 1000):
            self.assertIn('restore_archive_too_large', self.refusal(self.preview, path))

    def test_checksum_mismatch_is_refused(self):
        def tamper(name, data):
            if name == 'attachments/EG-1/ar-0-contract.pdf':
                return data[:-16] + b'0' * 16
            return data

        path = standard_archive(self.archives, tamper=tamper)
        self.assertIn('restore_checksum_mismatch', self.refusal(self.preview, path))

    def test_member_missing_from_checksums_is_refused(self):
        path = build_archive(self.archives, standard_requests(), relations_fixture(
            [attachment_row()]), [{'rfq_id': 'EG-1', 'language': 'ar', 'slot': 0,
                                   'name': 'contract.pdf', 'bytes': BLOB}],
            extra=[('requests-extra.json', b'{}')])
        # Remove one line from checksums.sha256: that member is then unverifiable.
        rewritten = self.archives / 'unlisted.zip'
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(rewritten, 'w') as target:
            for info in source.infolist():
                data = source.read(info.filename)
                if info.filename == 'checksums.sha256':
                    data = b'\n'.join(line for line in data.splitlines()
                                      if b'requests-extra.json' not in line)
                target.writestr(info, data)
        self.assertIn('restore_checksum_missing', self.refusal(self.preview, rewritten))

    def test_malformed_manifest_json_is_refused(self):
        path = standard_archive(self.archives, manifest=b'{"schema_version": ')
        self.assertIn('restore_malformed_json', self.refusal(self.preview, path))

    def test_raw_database_member_is_refused(self):
        path = standard_archive(self.archives,
                                extra=[('rfq.sqlite3', b'SQLite format 3\x00')])
        self.assertIn('restore_refused_database_dump', self.refusal(self.preview, path))


class ManifestValidationTests(RestoreTestCase):
    def test_unsupported_schema_version_is_refused(self):
        path = standard_archive(self.archives, schema='rc9.0')
        self.assertIn('restore_unsupported_schema', self.refusal(self.preview, path))

    def test_record_count_mismatch_is_refused(self):
        path = standard_archive(self.archives, counts={'requests': 99})
        self.assertIn('restore_count_mismatch', self.refusal(self.preview, path))

    def test_unknown_platform_is_an_explicit_error(self):
        requests = [record('XX-1', 'atlantis-xx')]
        path = build_archive(self.archives, requests, {})
        plan = self.preview(path)
        codes = [conflict['code'] for conflict in plan['conflicts']]
        self.assertIn('restore_unknown_platform', codes)
        message = self.refusal(self.execute, path)
        self.assertIn('restore_blocked', message)
        self.assertIn('restore_unknown_platform', message)
        self.assertEqual(self.counts()['requests'], 0)

    def test_canonical_platform_ids_resolve(self):
        path = standard_archive(self.archives)
        plan = self.preview(path)
        self.assertEqual(sorted(plan['platforms']), ['made-ae', 'made-eg', 'tenders-sa'])
        for target in plan['platforms']:
            self.assertEqual(canonical_target(target), target)


class ProhibitionTests(RestoreTestCase):
    def test_archive_with_a_clients_row_is_refused(self):
        tables = relations_fixture([attachment_row()])
        tables['clients'] = [{'id': 'c1', 'name': 'legacy', 'token_hash': 'deadbeef',
                              'scopes': '["mcp.access"]'}]
        path = build_archive(self.archives, standard_requests(), tables,
                             [{'rfq_id': 'EG-1', 'language': 'ar', 'slot': 0,
                               'name': 'contract.pdf', 'bytes': BLOB}])
        message = self.refusal(self.preview, path)
        self.assertIn('restore_refused_credentials', message)
        self.assertIn('clients', message)
        with self.store.tx() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                         "AND name='clients'").fetchone())

    def test_archive_with_settings_is_refused(self):
        tables = relations_fixture([attachment_row()])
        tables['settings'] = [{'key': 'agent_hash', 'value': 'scrypt$stolen'}]
        path = build_archive(self.archives, standard_requests(), tables,
                             [{'rfq_id': 'EG-1', 'language': 'ar', 'slot': 0,
                               'name': 'contract.pdf', 'bytes': BLOB}])
        self.assertIn('restore_refused_credentials', self.refusal(self.preview, path))

    def test_archive_with_oauth_tokens_is_refused(self):
        tables = relations_fixture([attachment_row()])
        tables['oauth_tokens'] = [{'token_hash': 'a' * 64, 'kind': 'access'}]
        path = build_archive(self.archives, standard_requests(), tables,
                             [{'rfq_id': 'EG-1', 'language': 'ar', 'slot': 0,
                               'name': 'contract.pdf', 'bytes': BLOB}])
        self.assertIn('restore_refused_credentials', self.refusal(self.preview, path))

    def test_no_email_or_publication_function_is_ever_called(self):
        path = standard_archive(self.archives)
        with mock.patch.object(mailer.Mailer, 'send') as send, \
                mock.patch.object(mailer.Mailer, 'transition') as transition, \
                mock.patch.object(connectors.PublicationExecutor, 'execute') as publish, \
                mock.patch.object(connectors.Connectors, 'run') as run, \
                mock.patch.object(connectors.Connectors, 'fetch') as fetch:
            result = self.execute(path)
        self.assertEqual(result['status'], 'complete')
        for patched in (send, transition, publish, run, fetch):
            self.assertEqual(patched.call_count, 0)
        # The restored email exists, but in a state no transport can send from.
        with self.store.tx() as db:
            state, = db.execute("SELECT state FROM emails WHERE id='MAIL-1'").fetchone()
        self.assertEqual(state, 'held')
        self.assertEqual(restore_module.Restore(self.store).prohibitions()
                         ['imports_send_or_publish'], [])

    def test_restored_record_is_never_pre_approved_or_published(self):
        path = standard_archive(self.archives)
        self.execute(path)
        item = Central(self.store).get('EG-1')
        self.assertEqual(item['status'], 'pending_review')
        self.assertEqual(item['targets'], [])
        self.assertIsNone(item['approved_hash'])
        self.assertEqual(item['delivery'], [])
        # External publication ids still travel with the record, as data.
        self.assertEqual(item['record']['reporting']['platformId'], 'made-eg')
        self.assertEqual(item['record']['reporting']['reference'], 'P-EG-1')
        self.assertEqual(item['record']['reporting']['publishedAt'], '2026-01-05T10:00:00Z')

    def test_prohibitions_are_reported_and_no_audit_row_is_deleted(self):
        with self.store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY '
                       'AUTOINCREMENT, at TEXT NOT NULL, client TEXT NOT NULL, tool TEXT '
                       'NOT NULL, scope TEXT, ok INTEGER NOT NULL, detail TEXT, '
                       'idempotency_key TEXT)')
            db.execute("INSERT INTO audit (at, client, tool, scope, ok, detail) VALUES "
                       "('2026-01-01T00:00:00Z','owner','download_backup','backup.download',"
                       "1,'first')")
            db.execute("INSERT INTO audit (at, client, tool, scope, ok, detail) VALUES "
                       "('2026-01-01T00:00:01Z','owner','download_backup','backup.download',"
                       "1,'second')")
        before = self.audit_rows()
        self.execute(standard_archive(self.archives))
        after = self.audit_rows()
        self.assertEqual(after[:2], before)
        self.assertGreater(len(after), len(before))
        self.assertIn('restore.execute', [row[2] for row in after])
        prohibitions = self.restore.prohibitions()
        self.assertFalse(prohibitions['email_dispatch'])
        self.assertFalse(prohibitions['external_publish'])
        self.assertFalse(prohibitions['credential_restore'])
        self.assertFalse(prohibitions['master_secret_restore'])
        self.assertFalse(prohibitions['audit_delete'])
        self.assertIn('clients', prohibitions['refused_tables'])

    def audit_rows(self):
        with self.store.tx() as db:
            return db.execute('SELECT at, client, tool, ok FROM audit ORDER BY seq').fetchall()


class PreviewTests(RestoreTestCase):
    def test_preview_writes_nothing_and_matches_execute(self):
        path = standard_archive(self.archives)
        plan = self.preview(path)
        self.assertEqual(plan['writes'], 0)
        self.assertEqual(self.counts(), {key: 0 for key in self.counts()})
        self.assertEqual(self.restore.journal(), [])
        self.assertEqual(plan['totals']['create'],
                         len(plan['tables']['requests']['create'])
                         + len(plan['tables']['suppliers']['create'])
                         + len(plan['tables']['supplier_contacts']['create'])
                         + len(plan['tables']['dispatches']['create'])
                         + len(plan['tables']['quotations']['create'])
                         + len(plan['tables']['emails']['create'])
                         + len(plan['tables']['attachments']['create']))

        result = self.execute(path)
        self.assertEqual(result['totals'], dict(plan['totals']))
        self.assertEqual(sum(result['counts'].values()), plan['totals']['create'])
        for table, written in result['counts'].items():
            self.assertEqual(len(plan['tables'][table]['create']), written, table)
        self.assertEqual(result['report']['integrity_check'], 'ok')
        self.assertTrue(result['report']['integrity_ok'])
        self.assertEqual(result['report']['orphan_count'], 0)

    def test_dependency_report_names_what_a_selected_rfq_needs(self):
        path = standard_archive(self.archives)
        plan = self.preview(path, mode='rfq', rfq_ids=['EG-1'])
        self.assertEqual(plan['dependencies']['requests'], ['EG-1'])
        self.assertEqual(plan['dependencies']['suppliers'], ['SUP-1'])
        self.assertEqual(plan['dependencies']['quotations'], ['QUO-1'])
        self.assertEqual(plan['dependencies']['attachments'], ['EG-1/ar/0'])
        self.assertEqual(plan['tables']['requests']['create'], ['EG-1'])

    def test_missing_attachment_bytes_are_reported_not_dropped(self):
        tables = relations_fixture([attachment_row(data=b'missing-bytes')])
        path = build_archive(self.archives, standard_requests(), tables, blobs=[])
        plan = self.preview(path)
        self.assertEqual(len(plan['missing_attachments']), 1)
        self.assertEqual(plan['missing_attachments'][0]['sha256'],
                         hashlib.sha256(b'missing-bytes').hexdigest())
        warnings = [warning['code'] for warning in plan['warnings']]
        self.assertIn('restore_missing_attachments', warnings)
        result = self.execute(path)
        self.assertEqual(len(result['missing_attachments']), 1)
        self.assertGreaterEqual(result['report']['unmatched_attachment_count'], 1)


class ExecutionTests(RestoreTestCase):
    def test_full_restore_reproduces_every_record_and_dependency(self):
        path = standard_archive(self.archives)
        result = self.execute(path)
        self.assertEqual(result['counts'], {'requests': 3, 'suppliers': 3,
                                            'supplier_contacts': 2, 'dispatches': 2,
                                            'quotations': 2, 'emails': 1,
                                            'attachments': 1})
        central = Central(self.store)
        self.assertEqual({item['id'] for item in central.list()},
                         {'EG-1', 'SA-1', 'AE-1'})
        stored = central.get('EG-1')['record']
        self.assertEqual(stored['title']['ar'], 'طلبية مصر')
        self.assertEqual(stored['reporting']['platformId'], 'made-eg')
        directory = Directory(self.store)
        self.assertEqual(len(directory.quotations('EG-1')), 1)
        self.assertEqual(float(directory.quotations('EG-1')[0]['amount']), 1250.5)
        self.assertEqual([row['id'] for row in directory.contacts('SUP-1')],
                         ['SUP-1:sales@example.invalid'])
        record_, blob = Attachments(self.store).read('EG-1', 'ar', 0)
        self.assertEqual(record_['name'], 'contract.pdf')
        self.assertEqual(blob, BLOB)
        journal = self.restore.journal()[0]
        self.assertEqual(journal['status'], 'complete')
        self.assertEqual(journal['schema_version'], 'rc2.1')
        self.assertEqual(journal['counts'], result['counts'])

    def test_platform_selective_restore_leaves_other_platforms_untouched(self):
        central = Central(self.store)
        central.save(record('SA-LIVE', 'tenders-sa', title='موجود'), 0, 'owner')
        path = standard_archive(self.archives)
        result = self.execute(path, mode='platform', platform='made-eg')
        self.assertEqual(result['selection']['platform'], 'made-eg')
        self.assertEqual({item['id'] for item in central.list()}, {'EG-1', 'SA-LIVE'})
        self.assertEqual(central.get('SA-LIVE')['record']['title']['ar'], 'موجود')
        report = self.restore.validation_report()['counts']
        self.assertEqual(report['requests'], 2)
        self.assertEqual(report['suppliers'], 1)
        with self.store.tx() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM suppliers WHERE id='SUP-2'").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM quotations WHERE id='QUO-2'")
                              .fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM central_drafts WHERE id='AE-1'")
                              .fetchone())

    def test_individual_rfq_restore_brings_supplier_quotation_and_attachment(self):
        path = standard_archive(self.archives)
        self.execute(path, mode='rfq', rfq_ids=['EG-1'])
        counts = self.counts()
        self.assertEqual(counts['requests'], 1)
        self.assertEqual(counts['suppliers'], 1)
        self.assertEqual(counts['quotations'], 1)
        self.assertEqual(counts['attachments'], 1)
        self.assertEqual(counts['supplier_contacts'], 1)
        self.assertEqual(Central(self.store).get('EG-1')['record']['title']['ar'], 'طلبية مصر')
        self.assertEqual(Attachments(self.store).read('EG-1', 'ar', 0)[1], BLOB)
        with self.store.tx() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM suppliers WHERE id='SUP-2'")
                              .fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM central_drafts WHERE id='SA-1'")
                              .fetchone())

    def test_date_range_restore_selects_by_record_date(self):
        path = standard_archive(self.archives)
        result = self.execute(path, mode='date', date_from='2025-01-01',
                             date_to='2025-12-31')
        self.assertEqual(result['selection']['requests'], 1)
        self.assertEqual({item['id'] for item in Central(self.store).list()}, {'AE-1'})

    def test_rerun_is_idempotent_and_skips_existing(self):
        path = standard_archive(self.archives)
        first = self.execute(path)
        second = self.execute(path)
        self.assertEqual(sum(second['counts'].values()), 0)
        self.assertEqual(second['totals']['create'], 0)
        self.assertEqual(second['totals']['skip'], sum(first['counts'].values()))
        self.assertEqual(self.counts(), self.restore.validation_report()['counts'])
        self.assertEqual(Central(self.store).get('EG-1')['revision'], 1)
        self.assertEqual(Attachments(self.store).read('EG-1', 'ar', 0)[1], BLOB)

    def test_update_existing_requires_the_explicit_flag(self):
        first = standard_archive(self.archives, name='v1.zip')
        self.execute(first)
        only_eg = relations_fixture([attachment_row()])
        for table in ('suppliers', 'supplier_contacts', 'quotations', 'dispatches', 'emails'):
            only_eg[table] = [row for row in only_eg[table]
                              if 'SA' not in json.dumps(row)]
        second = build_archive(self.archives,
                               [record('EG-1', 'made-eg', title='عنوان محدث')],
                               only_eg, [{'rfq_id': 'EG-1', 'language': 'ar', 'slot': 0,
                                          'name': 'contract.pdf', 'bytes': BLOB}],
                               name='v2.zip')
        skipped = self.execute(second)
        self.assertEqual(skipped['totals']['create'], 0)
        self.assertEqual(skipped['counts']['requests'], 0)
        self.assertEqual(Central(self.store).get('EG-1')['record']['title']['ar'], 'طلبية مصر')

        updated = self.execute(second, update_existing=True)
        self.assertEqual(updated['counts']['requests'], 1)
        item = Central(self.store).get('EG-1')
        self.assertEqual(item['record']['title']['ar'], 'عنوان محدث')
        self.assertEqual(item['revision'], 2)
        self.assertEqual(item['status'], 'pending_review')

    def test_confirmation_argument_must_name_the_archive(self):
        path = standard_archive(self.archives)
        with self.assertRaises(BridgeError) as caught:
            self.restore.execute(path, confirm='yes please')
        self.assertIn('restore_confirmation_mismatch', str(caught.exception))
        self.assertEqual(self.counts()['requests'], 0)
        with self.assertRaises(BridgeError) as caught:
            self.restore.execute(path, confirm='')
        self.assertIn('restore_confirmation_required', str(caught.exception))

    def test_selection_cannot_carry_an_ungranted_platform(self):
        path = standard_archive(self.archives)
        with self.assertRaises(BridgeError) as caught:
            self.execute(path, mode='date', date_from='2025-01-01', date_to='2025-12-31',
                         allowed_targets={'made-eg'})
        self.assertIn('platform_denied', str(caught.exception))
        self.assertEqual(self.counts()['requests'], 0)
        self.assertEqual(self.restore.journal(), [])
        # The same selection is allowed once the grant covers the record's tenant.
        self.execute(path, mode='date', date_from='2025-01-01', date_to='2025-12-31',
                     allowed_targets={'made-ae'})
        self.assertEqual(self.counts()['requests'], 1)

    def test_record_cannot_be_moved_between_tenants(self):
        Central(self.store).save(record('EG-1', 'tenders-sa', title='موجود'), 0, 'owner')
        path = standard_archive(self.archives)
        plan = self.preview(path, update_existing=True)
        codes = [conflict['code'] for conflict in plan['conflicts']]
        self.assertIn('restore_tenant_change', codes)
        message = self.refusal(self.execute, path, update_existing=True)
        self.assertIn('restore_blocked', message)
        self.assertEqual(Central(self.store).get('EG-1')['record']['reporting']['platformId'],
                         'tenders-sa')

    def test_quotation_may_reuse_a_supplier_the_installation_already_holds(self):
        Directory(self.store).add_supplier('SUP-1', 'Al Noor Co', platform='made-eg')
        tables = {'quotations': [{'id': 'QUO-1', 'rfq_id': 'EG-1', 'supplier_id': 'SUP-1',
                                  'status': 'received', 'amount': '10', 'currency': 'EGP',
                                  'attachments': [],
                                  'received_at': '2026-01-02T00:00:00Z'}],
                  'dispatches': [{'id': 'EG-1:SUP-1', 'rfq_id': 'EG-1',
                                  'supplier_id': 'SUP-1', 'channel': 'platform',
                                  'created_at': '2026-01-02T00:00:00Z'}]}
        path = build_archive(self.archives, [record('EG-1', 'made-eg')], tables)
        result = self.execute(path, mode='rfq', rfq_ids=['EG-1'])
        self.assertEqual(result['counts']['quotations'], 1)
        self.assertEqual(result['report']['orphan_count'], 0)


class CrashRecoveryTests(RestoreTestCase):
    def test_failure_mid_batch_rolls_everything_back_and_explains_it(self):
        path = standard_archive(self.archives)
        engine = self.restore

        def explode(count):
            if count == 2:
                raise RuntimeError('simulated crash mid-restore')

        engine._hook = explode
        with self.assertRaises(RuntimeError):
            self.execute(path)
        engine._hook = None
        counts = self.counts()
        for table, value in counts.items():
            self.assertEqual(value, 0, f'{table} was not rolled back')
        blob = Attachments(self.store).path_for(BLOB_SHA)
        self.assertFalse(blob.is_file(), 'a rolled-back blob left bytes on disk')
        journal = engine.journal()[0]
        self.assertEqual(journal['status'], 'interrupted')
        self.assertIn('simulated crash mid-restore', journal['error'])
        report = engine.validation_report()
        self.assertEqual(report['integrity_check'], 'ok')

    def test_journal_left_started_by_a_kill_is_reconciled_not_assumed(self):
        path = standard_archive(self.archives)
        engine = self.restore

        def explode(count):
            raise RuntimeError('hard stop')

        engine._hook = explode
        engine._journal_fail = lambda *args, **kwargs: None  # the process died here
        with self.assertRaises(RuntimeError):
            self.execute(path)
        engine._hook = None
        row = engine.journal()[0]
        self.assertEqual(row['status'], 'started')
        recovered = engine.recover()
        self.assertEqual(recovered['recovered'][0]['status'], 'interrupted')
        self.assertIn('0/3 planned records present', recovered['recovered'][0]['detail'])
        self.assertEqual(engine.journal()[0]['status'], 'interrupted')
        self.assertEqual(self.counts()['requests'], 0)
        self.assertEqual(recovered['report']['integrity_check'], 'ok')

    def test_a_completed_batch_survives_a_crash_before_the_final_update(self):
        path = standard_archive(self.archives)
        engine = self.restore
        engine._journal_finish = lambda *args, **kwargs: None
        self.execute(path)
        self.assertEqual(engine.journal()[0]['status'], 'committed')
        recovered = engine.recover()
        self.assertEqual(recovered['recovered'][0]['status'], 'complete')
        self.assertEqual(engine.journal()[0]['status'], 'complete')
        self.assertEqual(self.counts()['requests'], 3)


class ToolRegistrationTests(unittest.TestCase):
    def test_restore_tools_are_registered_with_their_own_scopes(self):
        from ai_bridge import approvals, gateway, server

        self.assertEqual(server.TOOL_SCOPES['restore_preview'], 'restore.preview')
        self.assertEqual(server.TOOL_SCOPES['restore_apply'], 'restore.execute')
        self.assertIn('restore_preview', server.TOOLS)
        self.assertIn('restore_apply', server.TOOLS)
        self.assertIn('restore.preview', server.SCOPES)
        self.assertIn('restore.execute', server.SCOPES)
        self.assertIn('restore.execute', gateway.SCOPES)
        self.assertIn('restore_apply', approvals.SENSITIVE)

        SCRATCH.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
            sock = socket.socket()
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
            sock.close()
            # The app is built without its ASGI lifespan here, so nothing closes the backup job
            # runner for us; the pool is lazy, but closing it is what keeps this temporary data
            # directory deletable on Windows either way.
            app = server.create_app(Path(folder), port, 'http://127.0.0.1:8788')
            store = Store(folder)
            client = gateway.Gateway(store).create_client(
                'restore-runner', ['mcp.access', 'restore.preview', 'restore.execute'],
                kind='owner', platform_mode='all')
            self.assertIn('restore.execute', client['scopes'])
            # An invented scope is still refused, so the extension above is a name list and
            # not an unconditional "anything goes" for credential creation.
            with self.assertRaises(BridgeError) as caught:
                gateway.Gateway(store).create_client(
                    'bad-runner', ['mcp.access', 'restore.publish'], kind='engineer',
                    platform_mode='none')
            self.assertIn('Invalid scope list', str(caught.exception))
            app.backup_jobs.close()

    def test_restore_apply_needs_an_owner_approval_even_for_an_owner_key(self):
        from ai_bridge import approvals
        SCRATCH.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
            gate = approvals.Approvals(Store(folder))
            with self.assertRaises(BridgeError) as caught:
                gate.consume({'id': 'engineer-1', 'kind': 'engineer'}, 'restore_apply',
                             'archive', {'sha256': 'a' * 64})
            self.assertIn('approval_required', str(caught.exception))
            # The tool passes exempt_owner=False: a backend owner key is still a credential,
            # so only the independent owner gateway can authorise the batch.
            with self.assertRaises(BridgeError) as caught:
                gate.consume({'id': 'owner-1', 'kind': 'owner', 'platform_mode': 'all'},
                             'restore_apply', 'archive', {'sha256': 'a' * 64},
                             exempt_owner=False)
            self.assertIn('approval_required', str(caught.exception))


class RestoreContractTests(RestoreTestCase):
    def test_documented_layout_variants_are_accepted(self):
        # A split relations/<table>.json layout, and a content-addressed blobs/ layout.
        requests = standard_requests()
        tables = relations_fixture([attachment_row()])
        payloads = {f'relations/{name}.json': json.dumps(rows).encode('utf-8')
                    for name, rows in tables.items()}
        payloads['attachments/blobs/' + BLOB_SHA[:2] + '/' + BLOB_SHA] = BLOB
        path = build_archive(self.archives, requests, None, (), extra=list(payloads.items()))
        result = self.execute(path)
        self.assertEqual(result['counts']['requests'], 3)
        self.assertEqual(result['counts']['attachments'], 1)
        self.assertEqual(Attachments(self.store).read('EG-1', 'ar', 0)[1], BLOB)

    def test_preview_accepts_requests_wrapped_in_items(self):
        path = self.archives / 'wrapped.zip'
        wrapped = {'items': standard_requests()}
        body = {'manifest.json': json.dumps({'schema_version': 'rc2.1',
                                             'created_at': '2026-12-01T00:00:00Z',
                                             'counts': {'requests': 3}}).encode(),
                'requests.json': json.dumps(wrapped).encode()}
        checksums = ''.join(f'{hashlib.sha256(data).hexdigest()}  {name}\n'
                            for name, data in body.items())
        body['checksums.sha256'] = checksums.encode()
        with zipfile.ZipFile(path, 'w') as archive:
            for name, data in body.items():
                archive.writestr(name, data)
        plan = self.preview(path)
        self.assertEqual(len(plan['tables']['requests']['create']), 3)

    def test_unknown_relation_table_is_reported_not_silently_used(self):
        tables = relations_fixture([attachment_row()])
        tables['mystery'] = [{'id': 'M-1', 'value': 'x'}]
        path = build_archive(self.archives, standard_requests(), tables,
                             [{'rfq_id': 'EG-1', 'language': 'ar', 'slot': 0,
                               'name': 'contract.pdf', 'bytes': BLOB}])
        plan = self.preview(path)
        codes = [warning['code'] for warning in plan['warnings']]
        self.assertIn('restore_unknown_table', codes)
        result = self.execute(path)
        self.assertEqual(result['counts']['requests'], 3)
        with self.store.tx() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                         "AND name='mystery'").fetchone())

    def test_publication_rows_are_reported_and_never_republished(self):
        tables = relations_fixture([attachment_row()])
        tables['publications'] = [{'id': 'PUB-1', 'rfq_id': 'EG-1', 'platformId': 'made-eg',
                                   'external_id': 'MADE-991'}]
        path = build_archive(self.archives, standard_requests(), tables,
                             [{'rfq_id': 'EG-1', 'language': 'ar', 'slot': 0,
                               'name': 'contract.pdf', 'bytes': BLOB}])
        plan = self.preview(path)
        codes = [warning['code'] for warning in plan['warnings']]
        self.assertIn('restore_publication_ids_preserved', codes)
        result = self.execute(path)
        item = Central(self.store).get('EG-1')
        self.assertEqual(item['record']['reporting']['reference'], 'P-EG-1')
        self.assertEqual(item['delivery'], [])
        self.assertEqual(result['report']['integrity_check'], 'ok')
        with self.store.tx() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                         "AND name='publications'").fetchone())

    def test_duplicate_record_ids_are_refused(self):
        duplicated = [record('EG-1', 'made-eg'), record('EG-1', 'made-eg')]
        path = build_archive(self.archives, duplicated, {})
        self.assertIn('restore_duplicate_record', self.refusal(self.preview, path))

    def test_invalid_record_payload_is_refused(self):
        broken = dict(record('EG-1', 'made-eg'))
        broken['title'] = {'ar': 'only arabic'}
        path = build_archive(self.archives, [broken], {})
        plan = self.preview(path)
        codes = [conflict['code'] for conflict in plan['conflicts']]
        self.assertIn('restore_invalid_record', codes)
        self.assertIn('restore_blocked', self.refusal(self.execute, path))

    def test_archive_is_cleaned_up_after_use(self):
        path = standard_archive(self.archives)
        self.preview(path)
        leftovers = [name for name in os.listdir(self.data) if name.startswith('restore-')]
        self.assertEqual(leftovers, [])


if __name__ == '__main__':
    unittest.main()
