"""RC.2-C: the restore engine, exercised against archives that are trying to hurt it.

Every test builds a real ZIP in the documented RC.2-A layout, runs the real engine against a
real SQLite store, and asserts on rows and bytes - not on a mocked plan. The negative cases
(traversal, zip bomb, checksum mismatch, credential rows, unknown platform) assert the exact
refusal code, so a later refactor cannot quietly turn a refusal into a skip.

Three areas are covered beyond the archive guards, because they are the RC.2 scale findings:

* **size.** A production archive (thousands of requests) restores, a selection taken out of one
  is not refused because the archive is large, the record cap is still enforced against the
  *selected* count and named in the refusal, and the request file is streamed rather than parsed
  whole;
* **chain deletions.** A full backup plus increments is restored link by link and the soft
  deletions each link records are applied - as a soft delete (``collection=deleted``, history
  appended, never a ``DELETE``), after that link's records, so a later link that re-adds a record
  wins;
* **encrypted owner archives.** The intake adapter refuses an AES-256-GCM container by name and
  the documented decryption step is executed, not just printed.
"""
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import tracemalloc
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'

import ai_bridge.restore as restore_module
from ai_bridge import backup_intake, connectors, mailer
from ai_bridge.attachments import Attachments
from ai_bridge.authz import canonical_target
from ai_bridge.backup import BackupService
from ai_bridge.central import Central
from ai_bridge.directory import Directory
from ai_bridge.platforms import Platforms
from ai_bridge.restore import Restore
from ai_bridge.store import BridgeError, Store, encode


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
        # ``ignore_cleanup_errors``: a store connection held by the thing under test makes the
        # Windows rmtree fail; that is a property of the host, not of the assertion.
        self.folder = tempfile.TemporaryDirectory(dir=SCRATCH, ignore_cleanup_errors=True)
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
        with tempfile.TemporaryDirectory(dir=SCRATCH,
                                     ignore_cleanup_errors=True) as folder:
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
        with tempfile.TemporaryDirectory(dir=SCRATCH,
                                     ignore_cleanup_errors=True) as folder:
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


def bulk_requests(count, target='made-eg', padding=0):
    """``count`` distinct request records; ``padding`` widens each description, nothing else."""
    items = []
    for index in range(count):
        payload = record(f'RC-{index:05d}', target, title=f'طلبية {index}')
        if padding:
            payload['description'] = {'ar': 'x' * padding, 'en': 'x' * padding}
        items.append(payload)
    return items


def build_stored_archive(directory, requests, name):
    """The same archive the helpers build, but stored instead of deflated.

    A padding-widened request list compresses about 150:1, which the engine refuses as a zip
    bomb - correctly. This builder keeps the members stored so a *memory* test measures the
    reader rather than tripping a compression guard.
    """
    body = {'requests.json': json.dumps(requests).encode('utf-8'),
            'manifest.json': json.dumps({'schema_version': 'rc2.1',
                                         'created_at': '2026-12-01T00:00:00Z',
                                         'counts': {'requests': len(requests)}}).encode()}
    body['checksums.sha256'] = ''.join(
        f'{hashlib.sha256(data).hexdigest()}  {entry}\n' for entry, data in body.items()
    ).encode()
    target = Path(directory) / name
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_STORED) as archive:
        for entry, data in body.items():
            archive.writestr(entry, data)
    return target


class RecordScaleTests(RestoreTestCase):
    """The 500-request ceiling is gone; a real resource guard took its place."""
    def test_a_two_thousand_record_archive_restores(self):
        path = build_archive(self.archives, bulk_requests(2000), {}, name='bulk.zip')
        plan = self.preview(path)
        self.assertEqual(plan['totals']['create'], 2000)
        self.assertEqual(plan['conflicts'], [])
        result = self.execute(path)
        self.assertEqual(result['counts']['requests'], 2000)
        self.assertEqual(result['writes'], 2000)
        self.assertEqual(self.counts()['requests'], 2000)
        self.assertEqual(Central(self.store).get('RC-01999')['status'], 'pending_review')

    def test_selection_runs_before_the_cap(self):
        requests = bulk_requests(400) + [record('OLD-1', 'made-eg', expiry='2025-03-01')]
        path = build_archive(self.archives, requests, {}, name='pick.zip')
        with mock.patch.dict(os.environ, {restore_module.RECORD_CAP_ENV: '10'}):
            # 401 records in the archive, small selections: allowed, nothing refused.
            plan = self.preview(path, mode='rfq', rfq_ids=['RC-00042'])
            self.assertEqual(plan['selection']['requests'], 1)
            self.assertEqual(self.execute(path, mode='rfq',
                                          rfq_ids=['RC-00042'])['counts']['requests'], 1)
            window = self.preview(path, mode='date', date_from='2025-01-01',
                                  date_to='2025-12-31')
            self.assertEqual(window['selection']['requests'], 1)
            self.execute(path, mode='date', date_from='2025-01-01', date_to='2025-12-31')
            self.assertEqual(self.counts()['requests'], 2)
            # The same archive as a full restore is refused, because the *selection* is 401.
            message = self.refusal(self.preview, path)
        self.assertIn('restore_too_many_records', message)
        self.assertIn('401 selected records > 10', message)
        self.assertIn(restore_module.RECORD_CAP_ENV, message)
        self.assertEqual(self.counts()['requests'], 2)

    def test_the_cap_refusal_needs_no_extraction(self):
        path = build_archive(self.archives, bulk_requests(300), {}, name='cap.zip')
        work = self.root / 'capwork'
        work.mkdir()
        with mock.patch.dict(os.environ, {restore_module.RECORD_CAP_ENV: '50'}):
            message = self.refusal(restore_module.load_archive, path, work, False)
        self.assertIn('restore_too_many_records', message)
        self.assertIn('> 50', message)
        # The manifest was enough: not one member was written to the work directory.
        self.assertEqual(list(work.iterdir()), [])

    def test_a_manifest_above_the_structural_ceiling_is_refused_before_extraction(self):
        path = build_archive(self.archives, [record('RC-1', 'made-eg')], {},
                             counts={'requests': 600000}, name='absurd.zip')
        message = self.refusal(restore_module.preflight, path, mode='any')
        self.assertIn('structural ceiling', message)
        self.assertEqual(self.counts()['requests'], 0)

    def test_the_restore_archive_ceiling_matches_the_producer(self):
        from ai_bridge import backup_jobs
        # A backup the job API is willing to build is one the engine must be willing to read.
        self.assertEqual(restore_module.MAX_ARCHIVE_BYTES,
                         backup_jobs.DEFAULT_MAX_ARCHIVE_BYTES)
        self.assertGreaterEqual(restore_module.MAX_TOTAL_BYTES,
                                restore_module.MAX_ARCHIVE_BYTES)

    def test_the_configured_cap_is_read_per_call_and_must_be_a_number(self):
        path = standard_archive(self.archives)
        self.assertEqual(restore_module.record_cap(), restore_module.DEFAULT_MAX_RECORDS)
        self.assertGreaterEqual(restore_module.DEFAULT_MAX_RECORDS, 10000,
                                'the default cap must cover the measured owner scale')
        with mock.patch.dict(os.environ, {restore_module.RECORD_CAP_ENV: '2500'}):
            self.assertEqual(restore_module.record_cap(), 2500)
        for bad in ('lots', '0', '-5', ' '):
            with mock.patch.dict(os.environ, {restore_module.RECORD_CAP_ENV: bad}):
                if not bad.strip():
                    self.assertEqual(restore_module.record_cap(),
                                     restore_module.DEFAULT_MAX_RECORDS)
                    continue
                self.assertIn('restore_misconfigured', self.refusal(self.preview, path))

    def test_a_large_request_file_is_streamed_not_parsed_whole(self):
        requests = bulk_requests(2000, padding=2000)
        path = build_stored_archive(self.archives, requests, 'streamed.zip')
        encoded = len(json.dumps(requests).encode('utf-8'))
        self.assertGreater(encoded, 8 * 1024 * 1024)
        tracemalloc.start()
        try:
            plan = self.preview(path)
            peak, _ = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(plan['totals']['create'], 2000)
        # Parsed records would cost several times the 9 MiB of JSON they come from; the plan
        # keeps one small ref per record and decodes a record only when it needs it.
        self.assertLess(peak, 4 * 1024 * 1024,
                        f'the plan allocated {peak / 1024 / 1024:.1f} MiB for '
                        f'{encoded / 1024 / 1024:.1f} MiB of request JSON')


def chain_record(index, collection='active', title=None):
    """One request record of the synthetic chain, in the shape ``validate_record`` accepts."""
    ident = f'R-{index}'
    return {'id': ident,
            'title': {'ar': title or f'طلب {index}', 'en': title or f'Request {index}'},
            'company': {'ar': 'شركة', 'en': 'Company'},
            'sector': {'ar': 'قطاع', 'en': 'Sector'},
            'description': {'ar': 'وصف', 'en': 'Description'},
            'location': {'ar': 'مصر', 'en': 'Egypt'},
            'platform': 'supply', 'status': 'pending',
            'expiry': '2027-12-31', 'reference': f'REF-{index}',
            'reporting': {'platformId': 'made-eg', 'reference': f'EXT-{index}'},
            'collection': collection, 'offers': [], 'activity': []}


def write_draft(store, index, collection='active', title=None):
    """Store one request exactly as the application stores a new draft."""
    payload = chain_record(index, collection, title)
    item = {'id': f'R-{index}', 'revision': 1, 'status': 'pending_review',
            'record': payload,
            'content_hash': hashlib.sha256(encode(payload).encode()).hexdigest(),
            'targets': [], 'approved_hash': None,
            'updated_at': '2026-01-01T00:00:00Z', 'actor': 'owner', 'delivery': []}
    with store.tx() as db:
        db.execute('INSERT OR REPLACE INTO central_drafts (id, payload) VALUES (?,?)',
                   (item['id'], encode(item)))
        db.execute('INSERT OR REPLACE INTO central_versions (id, revision, payload) '
                   'VALUES (?,?,?)', (item['id'], 1, encode(item)))
    return item


def mark_record(store, index, collection, title=None):
    """Soft-delete or re-add one record exactly as the application does: never a DELETE."""
    payload = chain_record(index, collection, title)
    with store.tx() as db:
        row = db.execute('SELECT payload FROM central_drafts WHERE id=?',
                         (f'R-{index}',)).fetchone()
        revision = int(json.loads(row[0]).get('revision') or 1) + 1
        item = {'id': f'R-{index}', 'revision': revision, 'status': 'pending_review',
                'record': payload,
                'content_hash': hashlib.sha256(encode(payload).encode()).hexdigest(),
                'targets': [], 'approved_hash': None,
                'updated_at': '2026-01-02T00:00:00Z', 'actor': 'owner', 'delivery': []}
        db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                   (encode(item), f'R-{index}'))
        db.execute('INSERT INTO central_versions (id, revision, payload) VALUES (?,?,?)',
                   (f'R-{index}', revision, encode(item)))
        db.execute('INSERT INTO central_events (payload) VALUES (?)',
                   (encode({'id': f'R-{index}', 'action': collection,
                            'revision': revision, 'actor': 'owner'}),))


def request_state(store):
    """``(live {id: content digest}, soft-deleted ids)`` for one store."""
    live, deleted = {}, []
    for item in Central(store).list():
        payload = item.get('record') or {}
        if payload.get('collection') == 'deleted':
            deleted.append(item['id'])
        else:
            live[item['id']] = hashlib.sha256(encode(payload).encode()).hexdigest()
    return live, sorted(deleted)


class ChainDeletionTests(RestoreTestCase):
    """A full archive plus increments, restored link by link onto a clean destination."""

    def setUp(self):
        super().setUp()
        self.source = Store(self.root / 'source')
        Central(self.source)
        Attachments(self.source)
        Directory(self.source)
        Platforms(self.source).add('made-eg', 'Made in Egypt', 'https://made.example.com')
        self.builder = BackupService(self.source)
        for index in (1, 2, 3, 4):
            write_draft(self.source, index)
        # Relations travel with a chain link too: an increment carries the requests that changed
        # and their suppliers/quotations, so the restore has to plan them for a partial record set.
        directory = Directory(self.source)
        directory.add_supplier('SUP-1', 'Al Noor Co', country='EG',
                               platform='made-eg')
        directory.add_contact('SUP-1', 'sales@example.invalid', 'Sales')
        directory.dispatch('R-1', ['SUP-1'])
        directory.add_quotation('QUO-1', 'R-1', 'SUP-1', amount='1250.50', currency='EGP')

    # ------------------------------------------------------------------ destination helpers
    def restore_link(self, row, update_existing):
        with backup_intake.prepare(row['path'], workdir=self.data) as prepared:
            plan = self.preview(prepared.path, mode='full',
                                update_existing=update_existing)
            result = self.execute(prepared.path, mode='full',
                                  update_existing=update_existing,
                                  confirm=prepared.sha256)
        return plan, result

    def stored(self, ident):
        with self.store.tx() as db:
            row = db.execute('SELECT payload FROM central_drafts WHERE id=?',
                             (ident,)).fetchone()
        return None if row is None else json.loads(row[0])

    # ------------------------------------------------------------------------- the proofs
    def test_a_chain_restore_applies_the_soft_deletions(self):
        full = self.builder.create(kind='full')
        mark_record(self.source, 3, 'deleted')
        increment = self.builder.create(kind='incremental', parent_id=full['id'])
        self.assertEqual(increment['deletions'], ['R-3'])

        plan, result = self.restore_link(full, False)
        self.assertEqual(result['counts']['requests'], 4)
        self.assertEqual(result['deletions']['requested'], 0)
        plan, result = self.restore_link(increment, True)
        # A deletion-only increment: no record changed, one deletion was applied.
        self.assertEqual(result['counts']['requests'], 0)
        self.assertEqual(result['deletions']['requested'], 1)
        self.assertEqual(result['deletions']['applied'], ['R-3'])
        self.assertEqual(result['writes'], 1)
        self.assertEqual(plan['deletions']['apply'], ['R-3'])

        self.assertEqual(sorted(request_state(self.store)[0]), ['R-1', 'R-2', 'R-4'])
        self.assertEqual(request_state(self.store)[1], ['R-3'])
        item = self.stored('R-3')
        self.assertEqual(item['record']['collection'], 'deleted')
        self.assertEqual(item['status'], 'pending_review')
        # Soft, not a DELETE: the row and its history are still there, appended to.
        self.assertEqual(item['revision'], 2)
        with self.store.tx() as db:
            versions = db.execute('SELECT COUNT(*) FROM central_versions WHERE id=?',
                                  ('R-3',)).fetchone()[0]
            events = [json.loads(row[0])['action'] for row in
                      db.execute('SELECT payload FROM central_events').fetchall()
                      if json.loads(row[0]).get('id') == 'R-3']
        self.assertEqual(versions, 2)
        self.assertEqual(events, ['restored', 'deleted'])
        self.assertFalse(self.restore.prohibitions()['record_delete'])
        # The relations travelled with the link and were planned for the increment's request set.
        counts = self.counts()
        self.assertEqual(counts['suppliers'], 1)
        self.assertEqual(counts['supplier_contacts'], 1)
        self.assertEqual(counts['dispatches'], 1)
        self.assertEqual(counts['quotations'], 1)

    def test_a_record_readded_by_a_later_link_is_live(self):
        full = self.builder.create(kind='full')
        mark_record(self.source, 2, 'deleted')
        first = self.builder.create(kind='incremental', parent_id=full['id'])
        mark_record(self.source, 2, 'active', title='أعيد إضافته')
        second = self.builder.create(kind='incremental', parent_id=first['id'])
        self.assertEqual(first['deletions'], ['R-2'])
        self.assertEqual(second['deletions'], [])

        self.restore_link(full, False)
        _, after_first = self.restore_link(first, True)
        self.assertEqual(after_first['deletions']['applied'], ['R-2'])
        self.assertIn('R-2', request_state(self.store)[1])
        _, after_second = self.restore_link(second, True)
        self.assertIn('R-2', sorted(request_state(self.store)[0]))
        self.assertEqual(self.stored('R-2')['record']['title']['ar'], 'أعيد إضافته')
        self.assertEqual(after_second['deletions']['applied'], [])

    def test_a_deletion_for_a_record_the_destination_never_had_is_a_noop(self):
        full = self.builder.create(kind='full')
        mark_record(self.source, 3, 'deleted')
        increment = self.builder.create(kind='incremental', parent_id=full['id'])
        # The increment alone, onto an empty destination: nothing to delete, nothing to lose.
        _, result = self.restore_link(increment, True)
        self.assertEqual(result['deletions']['applied'], [])
        self.assertEqual(result['deletions']['skipped'],
                         [{'id': 'R-3', 'reason': 'not_present_on_destination'}])
        self.assertEqual(sorted(request_state(self.store)[0]), [])

    def test_the_second_application_of_the_same_deletion_is_idempotent(self):
        full = self.builder.create(kind='full')
        mark_record(self.source, 3, 'deleted')
        increment = self.builder.create(kind='incremental', parent_id=full['id'])
        self.restore_link(full, False)
        self.restore_link(increment, True)
        _, again = self.restore_link(increment, True)
        self.assertEqual(again['deletions']['applied'], [])
        self.assertEqual(again['deletions']['skipped'],
                         [{'id': 'R-3', 'reason': 'already_deleted'}])
        self.assertEqual(self.stored('R-3')['revision'], 2)

    def test_the_intake_view_carries_the_deletion_evidence(self):
        full = self.builder.create(kind='full')
        mark_record(self.source, 3, 'deleted')
        increment = self.builder.create(kind='incremental', parent_id=full['id'])
        with backup_intake.prepare(increment['path'], workdir=self.data) as prepared:
            report = dict(prepared.report)
            with zipfile.ZipFile(prepared.path) as archive:
                names = archive.namelist()
                carried = json.loads(archive.read('deletions.json'))
        self.assertTrue(prepared.converted)
        self.assertEqual(report['deletions']['count'], 1)
        self.assertEqual(report['deletions']['ids'], ['R-3'])
        self.assertEqual(carried[0]['id'], 'R-3')
        self.assertEqual(carried[0]['reason'], 'soft_deleted_on_source')
        self.assertEqual(carried[0]['revision'], 2)
        self.assertIn('deletions.json', names)
        self.assertNotIn('deleted.json', report['not_carried'],
                         'the deletion evidence must not be listed as dropped')

    def test_no_transport_or_publish_call_during_a_chain_restore(self):
        full = self.builder.create(kind='full')
        mark_record(self.source, 3, 'deleted')
        increment = self.builder.create(kind='incremental', parent_id=full['id'])
        with mock.patch.object(mailer.Mailer, 'send') as send, \
                mock.patch.object(connectors.PublicationExecutor, 'execute') as publish, \
                mock.patch.object(connectors.Connectors, 'fetch') as fetch:
            self.restore_link(full, False)
            _, result = self.restore_link(increment, True)
        self.assertEqual(result['status'], 'complete')
        for patched in (send, publish, fetch):
            self.assertEqual(patched.call_count, 0)
        self.assertEqual(result['prohibitions']['imports_send_or_publish'], [])
        self.assertFalse(result['prohibitions']['email_dispatch'])
        self.assertFalse(result['prohibitions']['external_publish'])


class DeletionContractTests(RestoreTestCase):
    """The deletion list itself: absent, malformed, duplicated, partial, and never a DELETE."""

    def deletion_archive(self, entries, name='deletions.zip', requests=None):
        blobs = [{'rfq_id': 'EG-1', 'language': 'ar', 'slot': 0, 'name': 'contract.pdf',
                  'bytes': BLOB}]
        return build_archive(self.archives, requests if requests is not None else [],
                             {}, blobs, name=name,
                             extra=[('deletions.json',
                                     json.dumps(entries).encode('utf-8'))])

    def test_an_archive_without_a_deletion_list_is_unchanged(self):
        path = standard_archive(self.archives)
        plan = self.preview(path)
        self.assertEqual(plan['deletions']['requested'], 0)
        self.assertEqual(plan['deletions']['apply'], [])
        self.assertIsNone(plan['deletions']['source'])
        result = self.execute(path)
        self.assertEqual(result['counts']['requests'], 3)
        self.assertEqual(result['deletions']['applied'], [])
        self.assertEqual(result['writes'], 14)

    def test_a_deletion_only_archive_soft_deletes_the_record_it_names(self):
        self.execute(standard_archive(self.archives, name='base.zip'))
        self.assertEqual(sorted(request_state(self.store)[0]), ['AE-1', 'EG-1', 'SA-1'])
        path = self.deletion_archive([{'id': 'EG-1', 'deleted_at': '2026-02-01T00:00:00Z',
                                       'reason': 'soft_deleted_on_source'}])
        plan = self.preview(path)
        self.assertEqual(plan['tables']['requests']['create'], [])
        self.assertEqual(plan['deletions']['source'], 'deletions.json')
        result = self.execute(path)
        self.assertEqual(result['counts']['requests'], 0)
        self.assertEqual(result['deletions']['applied'], ['EG-1'])
        self.assertEqual(sorted(request_state(self.store)[0]), ['AE-1', 'SA-1'])
        with self.store.tx() as db:
            rows = db.execute("SELECT COUNT(*) FROM central_drafts WHERE id='EG-1'").fetchone()[0]
        self.assertEqual(rows, 1, 'a soft deletion must never remove the row')
        self.assertEqual(Central(self.store).get('EG-1')['record']['collection'], 'deleted')

    def test_a_partial_restore_defers_the_deletion_list_and_says_so(self):
        self.execute(standard_archive(self.archives, name='base2.zip'))
        path = self.deletion_archive([{'id': 'EG-1', 'reason': 'soft_deleted_on_source'}],
                                     name='deletions-rfq.zip',
                                     requests=[record('EG-1', 'made-eg')])
        plan = self.preview(path, mode='rfq', rfq_ids=['EG-1'])
        self.assertEqual(plan['deletions']['requested'], 1)
        self.assertEqual(plan['deletions']['apply'], [])
        self.assertIn('partial selection', plan['deletions']['deferred'])
        self.assertIn('restore_deletions_deferred',
                      [warning['code'] for warning in plan['warnings']])
        result = self.execute(path, mode='rfq', rfq_ids=['EG-1'])
        self.assertEqual(result['deletions']['applied'], [])
        self.assertIn('EG-1', sorted(request_state(self.store)[0]))

    def test_a_malformed_deletion_entry_is_refused(self):
        self.execute(standard_archive(self.archives, name='base3.zip'))
        path = self.deletion_archive([{'id': 5}], name='bad-deletion.zip')
        self.assertIn('restore_malformed_json', self.refusal(self.preview, path))
        path = self.deletion_archive(['   '], name='blank-deletion.zip')
        self.assertIn('restore_malformed_json', self.refusal(self.preview, path))
        path = self.deletion_archive({'id': 'EG-1'}, name='not-a-list.zip')
        self.assertIn('restore_malformed_json', self.refusal(self.preview, path))

    def test_a_duplicated_deletion_id_is_one_deletion(self):
        self.execute(standard_archive(self.archives, name='base4.zip'))
        path = self.deletion_archive([{'id': 'EG-1'}, {'id': 'EG-1'},
                                      'EG-1'], name='dup-deletion.zip')
        plan = self.preview(path)
        self.assertEqual(plan['deletions']['requested'], 1)
        result = self.execute(path)
        self.assertEqual(result['deletions']['applied'], ['EG-1'])

    def test_the_deletion_list_is_not_read_as_a_relation_table(self):
        self.execute(standard_archive(self.archives, name='base5.zip'))
        path = self.deletion_archive([{'id': 'EG-1'}], name='clean-deletion.zip')
        plan = self.preview(path)
        codes = [warning['code'] for warning in plan['warnings']]
        self.assertNotIn('restore_unknown_table', codes)
        self.assertNotIn('deletions', plan['dependencies'])

    def test_an_increment_that_understates_its_deletions_is_refused(self):
        self.execute(standard_archive(self.archives, name='base6.zip'))
        tables = {}
        path = build_archive(self.archives, [], tables, name='counted.zip',
                             extra=[('deletions.json',
                                     json.dumps([{'id': 'EG-1'}, {'id': 'SA-1'}]).encode())],
                             manifest={'schema_version': 'rc2.1',
                                       'created_at': '2026-12-01T00:00:00Z',
                                       'counts': {'requests': 0, 'deleted_in_increment': 1},
                                       'incremental': {'parent_id': 'bk-x', 'deletions':
                                                       ['EG-1', 'SA-1']}})
        self.assertIn('restore_count_mismatch', self.refusal(self.preview, path))


class EncryptedOwnerArchiveTests(RestoreTestCase):
    """An AES-256-GCM owner container is refused by name, and the documented step opens it."""

    def owner_backup(self):
        path = ROOT / 'tools' / 'owner-backup'
        if not (path / 'owner_backup.py').is_file():       # pragma: no cover - layout guard
            self.skipTest('the owner backup tool is not present in this tree')
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
        import owner_backup
        if not owner_backup.encryption_available():         # pragma: no cover - optional dep
            self.skipTest('cryptography is not installed')
        return owner_backup

    def portable_archive(self):
        source = Store(self.root / 'portable-source')
        Central(source)
        Attachments(source)
        Directory(source)
        Platforms(source).add('made-eg', 'Made in Egypt', 'https://made.example.com')
        write_draft(source, 1)
        write_draft(source, 2)
        return BackupService(source).create(kind='full')

    def test_an_encrypted_archive_is_refused_with_the_exact_decryption_step(self):
        tool = self.owner_backup()
        row = self.portable_archive()
        key = tool.create_key(self.root / 'secrets' / 'owner-backup-key.json')
        container = self.root / 'encrypted.zip.enc'
        tool.encrypt_file(Path(row['path']), container, tool.load_key(key))

        message = self.refusal(backup_intake.prepare, container)
        self.assertIn('restore_encrypted_archive', message)
        self.assertIn('AES-256-GCM', message)
        self.assertIn('decrypt_file', message)
        self.assertIn('owner_backup', message)
        self.assertIn('docs/rc2/SCALE_SIMULATION.md', message)

        # The documented step, executed as printed: the owner's tool, the owner's key, and
        # then the plain archive the engine can read.
        plain = self.root / 'decrypted.zip'
        command = backup_intake.DECRYPT_STEP
        command = command.replace('<archive>.zip.enc', container.as_posix()) \
                         .replace('<archive>.zip', plain.as_posix()) \
                         .replace('<owner-key>.json', key.as_posix())
        finished = subprocess.run(command, shell=True, cwd=str(ROOT),
                                  capture_output=True, text=True, timeout=120)
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertTrue(plain.is_file())

        with backup_intake.prepare(plain, workdir=self.data) as prepared:
            result = self.execute(prepared.path, confirm=prepared.sha256, mode='full')
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['counts']['requests'], 2)
        self.assertEqual(sorted(request_state(self.store)[0]), ['R-1', 'R-2'])


if __name__ == '__main__':
    unittest.main()

