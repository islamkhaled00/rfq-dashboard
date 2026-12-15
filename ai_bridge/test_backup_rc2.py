"""RC.2-A: backup metadata, portable archive, exact platform/date filtering, chains.

Everything here is synthetic and local: a temporary store, injected data, a fixed clock. No
network, no production database, and no assertion about a manifest alone - the archives are
opened, their checksums recomputed, the attachment bytes compared, and the incremental chain
replayed to a state that is compared with a fresh full backup taken at the same instant.
"""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from ai_bridge import backup as backup_module
from ai_bridge.attachments import Attachments
from ai_bridge.backup import BackupService, cairo_midnight, parse_utc, preset_window
from ai_bridge.central import Central
from ai_bridge.directory import Directory
from ai_bridge.gateway import Gateway
from ai_bridge.mailer import Mailer
from ai_bridge.platforms import Platforms
from ai_bridge.spreadsheet import MASTER_COLUMNS
from ai_bridge.store import BridgeError, Store

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
NOW = '2026-03-15T12:00:00Z'

#: Cairo-local receipt times, chosen so every preset has a different, hand-checked answer.
#: (id, reference, tenant, received Cairo, modified Cairo, extra earlier event)
SEED = [
    ('R0', 'REF-TODAY', 'made-eg', '2026-03-15T00:00:00', '2026-03-15T05:00:00', None),
    ('R1', 'REF-TODAY-LATE', 'made-eg', '2026-03-15T23:59:59', '2026-03-15T23:59:59', None),
    ('R2', 'REF-3D', 'tenders-sa', '2026-03-12T06:00:00', '2026-03-12T07:00:00', None),
    ('R3', 'REF-10D', 'made-ae', '2026-03-05T06:00:00', '2026-03-05T08:00:00',
     '2026-03-04T23:00:00'),
    ('R4', 'REF-40D', 'made-eg', '2026-02-03T06:00:00', '2026-02-03T06:30:00', None),
    ('R5', 'REF-FEB-END', 'tenders-sa', '2026-02-28T23:59:59', '2026-03-01T00:30:00', None),
    ('R6', 'REF-MAR-1', 'made-eg', '2026-03-01T00:00:00', '2026-03-01T00:00:00', None),
    ('R7', 'REF-JAN', 'made-ae', '2026-01-10T06:00:00', '2026-01-10T06:00:00', None),
    ('R8', 'REF-2025', 'made-eg', '2025-11-20T06:00:00', '2025-11-20T06:00:00', None),
]

REGISTRY = [('made-eg', 'Made in Egypt'), ('tenders-sa', 'Tenders Saudi'),
            ('made-ae', 'Industry UAE')]


def utc(cairo_local):
    """A Cairo-local wall clock string as the canonical UTC spelling the store holds."""
    moment = datetime.fromisoformat(cairo_local).replace(tzinfo=backup_module.CAIRO)
    return datetime.fromtimestamp(int(moment.timestamp()), timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def cairo_epoch(cairo_local):
    return int(datetime.fromisoformat(cairo_local).replace(
        tzinfo=backup_module.CAIRO).timestamp())


def record(ident, reference, tenant, title=None, collection='active'):
    value = {
        'id': ident,
        'title': {'ar': title or 'طلب ' + ident, 'en': 'Request ' + ident},
        'company': {'ar': 'شركة ' + ident, 'en': 'Company ' + ident},
        'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف الطلب', 'en': 'Request description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
        'reference': reference, 'collection': collection, 'offers': [], 'activity': [],
    }
    if tenant:
        value['reporting'] = {'platformId': tenant, 'reference': 'EXT-' + ident}
    return value


class Fixture:
    """One seeded deployment: registry, requests, relations, attachments and credentials."""

    def __init__(self, root, now=NOW):
        self.store = Store(root)
        self.platforms = Platforms(self.store)
        self.central = Central(self.store)
        self.directory = Directory(self.store)
        self.attachments = Attachments(self.store)
        self.mailer = Mailer(self.store)
        self.gateway = Gateway(self.store)
        self._now = parse_utc(now)
        self.service = BackupService(self.store, platforms=self.platforms,
                                     attachments=self.attachments, clock=lambda: self._now)
        for ident, name in REGISTRY:
            self.platforms.add(ident, name, f'https://api.{ident}.example.com', 'oauth2',
                               ['list', 'read'])
        self.seed()
        self.blob = os.urandom(4096)
        self.digest = hashlib.sha256(self.blob).hexdigest()
        self.attachments.save('R0', 'ar', 0, 'contract final.PDF', self.blob,
                              'application/pdf')
        self.attachments.save('R0', 'ar', 1, 'عقد-توريد.pdf', b'%PDF-arabic',
                              'application/pdf')
        _, self.blob = self.attachments.read('R0', 'ar', 0)
        self.digest = hashlib.sha256(self.blob).hexdigest()

    # -- clock -------------------------------------------------------------
    def advance(self, seconds):
        self._now += int(seconds)
        return self._now

    # -- seeding -----------------------------------------------------------
    def seed(self):
        for ident, reference, tenant, received, modified, earlier in SEED:
            self.central.save(record(ident, reference, tenant), 0, 'owner')
            with self.store.tx() as db:
                row = db.execute('SELECT payload FROM central_drafts WHERE id=?', (ident,)).fetchone()
                item = json.loads(row[0])
                item['updated_at'] = utc(modified)
                db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                           (json.dumps(item), ident))
                db.execute('INSERT INTO central_events(payload) VALUES (?)',
                           (json.dumps({'id': ident, 'action': 'submitted', 'revision': 1,
                                        'actor': 'owner', 'at': utc(received)}),))
                if earlier:
                    db.execute('INSERT INTO central_events(payload) VALUES (?)',
                               (json.dumps({'id': ident, 'action': 'edited', 'revision': 1,
                                            'actor': 'owner', 'at': utc(earlier)}),))
        # One request stored twice, once per platform: the dedup case.
        for ident, tenant in (('D1', 'made-eg'), ('D2', 'tenders-sa')):
            self.central.save(record(ident, 'REF-DUP', tenant), 0, 'owner')
            with self.store.tx() as db:
                db.execute('INSERT INTO central_events(payload) VALUES (?)',
                           (json.dumps({'id': ident, 'action': 'submitted', 'revision': 1,
                                        'actor': 'owner', 'at': utc('2026-03-10T10:00:00')}),))
        # A published delivery on R0 (the only record with a stored publish instant) and a
        # request that names no platform at all.
        with self.store.tx() as db:
            row = db.execute('SELECT payload FROM central_drafts WHERE id=?', ('R0',)).fetchone()
            item = json.loads(row[0])
            item['record']['reporting']['publishedAt'] = '2026-03-15T06:00:00Z'
            item['targets'] = ['made-eg']
            item['delivery'] = [{'platformId': 'made-eg', 'status': 'published', 'published': True,
                                 'url': 'https://www.made-in-egypt.com/rfq/R0',
                                 'externalId': 'EXT-R0-PUB', 'at': utc('2026-03-15T09:00:00')}]
            db.execute('UPDATE central_drafts SET payload=? WHERE id=?', (json.dumps(item), 'R0'))
            db.execute('INSERT INTO central_events(payload) VALUES (?)',
                       (json.dumps({'id': 'NOTENANT', 'action': 'submitted', 'revision': 1,
                                    'actor': 'owner', 'at': utc('2026-03-14T09:00:00')}),))
        self.central.save(record('NOTENANT', 'REF-NO-TENANT', None), 0, 'owner')
        # Relations: a private supplier per platform, one shared entry, a quotation, an email.
        self.directory.add_supplier('SUP-1', 'Al Noor Co', 'EG', ['Packaging'], ['Supplier'],
                                    platform='made-eg')
        self.directory.add_contact('SUP-1', 'sales@example.invalid', 'Sales', '000')
        self.directory.add_supplier('SUP-2', 'Saudi Trader', 'SA', ['Logistics'], ['Supplier'],
                                    platform='tenders-sa')
        self.directory.add_contact('SUP-2', 'buyer@example.invalid', 'Buyer', '111')
        self.directory.add_supplier('SUP-3', 'Public Directory', 'EG', [], ['Supplier'],
                                    visibility='shared')
        self.directory.dispatch('R0', ['SUP-1'])
        self.directory.add_quotation('Q1', 'R0', 'SUP-1', 'received', '1250.50', 'EGP', [])
        with self.store.tx() as db:
            db.execute('INSERT INTO emails (id, rfq_id, state, subject, body, recipients, dedupe, '
                       'created_at, updated_at, provider, provider_id, error, events, cc, bcc) '
                       'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       ('E1', 'R0', 'sent', 'طلب عرض سعر', 'body', '["sales@example.invalid"]',
                        'dedupe-key-1', utc('2026-03-15T08:00:00'), utc('2026-03-15T08:05:00'),
                        'smtp', 'provider-1', '', '[]', '', ''))
        # Credential material that must never travel.
        self.token = self.gateway.create_client('rc2-qa', ['mcp.access', 'rfq.read'],
                                                kind='engineer')['token']
        self.store.set_setting('owner_hash', hashlib.sha256(self.token.encode()).hexdigest())
        self.store.set_setting('agent_hash', hashlib.sha256(b'other').hexdigest())
        with self.store.tx() as db:
            self.client_hash = db.execute('SELECT token_hash FROM clients').fetchone()[0]
            self.setting_hashes = [row[0] for row in
                                   db.execute("SELECT value FROM settings WHERE key IN "
                                              "('owner_hash','agent_hash')")]

    @classmethod
    def attach(cls, root, now=NOW):
        """Bind to an already seeded store (a copied template) without seeding again."""
        instance = cls.__new__(cls)
        instance.store = Store(root)
        instance.platforms = Platforms(instance.store)
        instance.central = Central(instance.store)
        instance.directory = Directory(instance.store)
        instance.attachments = Attachments(instance.store)
        instance.mailer = Mailer(instance.store)
        instance.gateway = Gateway(instance.store)
        instance._now = parse_utc(now)
        instance.service = BackupService(instance.store, platforms=instance.platforms,
                                         attachments=instance.attachments,
                                         clock=lambda: instance._now)
        with instance.store.tx() as db:
            instance.client_hash = db.execute('SELECT token_hash FROM clients').fetchone()[0]
            instance.setting_hashes = [row[0] for row in
                                       db.execute("SELECT value FROM settings WHERE key IN "
                                                  "('owner_hash','agent_hash')")]
        _, instance.blob = instance.attachments.read('R0', 'ar', 0)
        instance.digest = hashlib.sha256(instance.blob).hexdigest()
        return instance

    # -- helpers -----------------------------------------------------------
    def ids(self, row):
        found = self.service.verify(row['id'])['records']
        return set(found)


class BackupFoundationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Seed once, then hand every test its own copy: SQLite file creation dominates the
        # runtime on Windows, and a copied store keeps each test fully isolated.
        SCRATCH.mkdir(exist_ok=True)
        cls.template_dir = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.template = Path(cls.template_dir.name) / 'store'
        Fixture(cls.template)

    @classmethod
    def tearDownClass(cls):
        cls.template_dir.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        root = Path(self.tmp.name) / 'store'
        shutil.copytree(self.template, root)
        self.fx = Fixture.attach(root)
        self.service = self.fx.service

    def tearDown(self):
        self.tmp.cleanup()

    # ---------- schema ----------
    def test_01_metadata_table_is_created_idempotently_with_the_declared_columns(self):
        with self.fx.store.tx() as db:
            created = db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                                 "AND name='backups'").fetchone()[0]
            columns = [row[1] for row in db.execute('PRAGMA table_info(backups)')]
        self.assertEqual(created, 1)
        declared = ['id', 'kind', 'state', 'created_at', 'finished_at', 'platforms', 'date_field',
                    'date_from', 'date_to', 'tz', 'counts', 'bytes', 'sha256', 'path',
                    'expires_at', 'error']
        self.assertEqual(columns[:len(declared)], declared)
        # A second service over the same store must not try to create it again.
        second = BackupService(self.fx.store, platforms=self.fx.platforms,
                              attachments=self.fx.attachments)
        self.assertEqual(second.list(), [])
        with self.fx.store.tx() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                                        "AND name='backups'").fetchone()[0], 1)

    # ---------- presets ----------
    def test_02_rolling_presets_are_exact_cairo_windows(self):
        today = self.service.create(kind='selective', preset='today')
        week = self.service.create(kind='selective', preset='7d')
        month = self.service.create(kind='selective', preset='30d')
        self.assertEqual(self.fx.ids(today), {'R0', 'R1'})
        self.assertEqual(self.fx.ids(week), {'R0', 'R1', 'R2', 'D1', 'NOTENANT'})
        self.assertEqual(self.fx.ids(month), {'R0', 'R1', 'R2', 'R3', 'R5', 'R6', 'D1',
                                              'NOTENANT'})
        self.assertEqual(today['date_from'], '2026-03-15')
        self.assertEqual(week['date_from'], '2026-03-09')
        self.assertEqual(month['date_from'], '2026-02-14')

    def test_03_calendar_presets_cover_whole_cairo_periods(self):
        current = self.service.create(kind='selective', preset='current_month')
        previous = self.service.create(kind='selective', preset='previous_month')
        year = self.service.create(kind='selective', preset='current_year')
        self.assertEqual(self.fx.ids(current), {'R0', 'R1', 'R2', 'R3', 'R6', 'D1', 'NOTENANT'})
        self.assertEqual(self.fx.ids(previous), {'R4', 'R5'})
        self.assertEqual(self.fx.ids(year), {'R0', 'R1', 'R2', 'R3', 'R4', 'R5', 'R6', 'R7',
                                             'NOTENANT', 'D1'})
        self.assertEqual((previous['date_from'], previous['date_to']), ('2026-02-01', '2026-02-28'))
        self.assertEqual((year['date_from'], year['date_to']), ('2026-01-01', '2026-12-31'))

    def test_04_custom_boundaries_are_midnight_in_africa_cairo(self):
        february = self.service.create(kind='selective', preset='custom',
                                       date_from='2026-02-28', date_to='2026-02-28')
        march = self.service.create(kind='selective', preset='custom',
                                    date_from='2026-03-01', date_to='2026-03-01')
        # 23:59:59 Cairo on 28 February belongs to February; 00:00:00 Cairo on 1 March to March.
        self.assertEqual(self.fx.ids(february), {'R5'})
        self.assertEqual(self.fx.ids(march), {'R6'})
        self.assertEqual(february['selection']['start_epoch'], cairo_epoch('2026-02-28T00:00:00'))
        self.assertEqual(february['selection']['end_epoch'], cairo_epoch('2026-03-01T00:00:00'))
        self.assertEqual(february['tz'], 'Africa/Cairo')

    def test_05_stored_timestamps_are_never_rewritten(self):
        built = self.service.create(kind='selective', preset='current_year')
        archive = self.service.verify(built['id'])
        entry = archive['records']['R0']
        self.assertEqual(entry['record']['reporting']['publishedAt'], '2026-03-15T06:00:00Z')
        self.assertEqual(entry['timestamps']['received_utc'], utc('2026-03-15T00:00:00'))
        self.assertEqual(entry['timestamps']['modified_utc'], utc('2026-03-15T05:00:00'))
        # R3 carries an earlier 'edited' event: created precedes received, and both are stored
        # values, not recomputed ones.
        self.assertEqual(archive['records']['R3']['timestamps']['created_utc'],
                         utc('2026-03-04T23:00:00'))
        self.assertEqual(archive['records']['R3']['timestamps']['received_utc'],
                         utc('2026-03-05T06:00:00'))
        with self.fx.store.tx() as db:
            payload = json.loads(db.execute('SELECT payload FROM central_drafts WHERE id=?',
                                            ('R0',)).fetchone()[0])
        self.assertEqual(payload['updated_at'], utc('2026-03-15T05:00:00'))

    def test_06_date_field_selects_the_right_stored_instant(self):
        modified = self.service.create(kind='selective', preset='custom', date_field='modified',
                                       date_from='2026-03-01', date_to='2026-03-01')
        received = self.service.create(kind='selective', preset='custom', date_field='received',
                                       date_from='2026-03-01', date_to='2026-03-01')
        # R5 was received on 28 February but modified on 1 March; R6 is both.
        self.assertEqual(self.fx.ids(modified), {'R5', 'R6'})
        self.assertEqual(self.fx.ids(received), {'R6'})
        self.assertEqual(modified['date_field'], 'modified')

    # ---------- platforms ----------
    def test_07_platforms_are_read_from_the_registry(self):
        single = self.service.create(kind='selective', platforms=['made-eg'], preset='current_year')
        multi = self.service.create(kind='selective', platforms=['made-eg', 'tenders-sa'],
                                    preset='current_year')
        everyone = self.service.create(kind='full')
        self.assertEqual(single['platforms'], ['made-eg'])
        self.assertEqual(single['platforms_mode'], 'selected')
        self.assertEqual(self.fx.ids(single), {'R0', 'R1', 'R4', 'R6', 'D1'})
        self.assertEqual(self.fx.ids(multi), {'R0', 'R1', 'R2', 'R4', 'R5', 'R6', 'D1'})
        # 'all' is the registry, not a hardcoded list - and it keeps the request whose stored
        # record names no platform at all, which a selective backup must exclude.
        self.assertEqual(everyone['platforms_mode'], 'all')
        self.assertEqual(everyone['platforms'], ['made-ae', 'made-eg', 'tenders-sa'])
        self.assertIn('NOTENANT', self.fx.ids(everyone))
        self.assertEqual(len(self.fx.ids(everyone)), len(SEED) + 2)  # D1+D2 merged, NOTENANT

    def test_08_unknown_platforms_and_illegal_selections_are_refused(self):
        with self.assertRaises(BridgeError) as caught:
            self.service.create(kind='selective', platforms=['made-zz'], preset='today')
        self.assertIn('unknown_platform', str(caught.exception))
        self.assertEqual(caught.exception.status, 422)

    def test_09_full_backup_refuses_a_subset_or_a_range(self):
        with self.assertRaises(BridgeError) as caught:
            self.service.create(kind='full', platforms=['made-eg'])
        self.assertEqual(caught.exception.status, 422)
        self.assertIn('full_requires_all_platforms', str(caught.exception))

    # ---------- dedup ----------
    def test_10_a_request_on_two_platforms_is_exported_once_with_both(self):
        built = self.service.create(kind='full')
        archive = self.service.verify(built['id'])
        merged = [entry for entry in archive['records'].values()
                  if 'D1' in entry['source_ids']]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['platforms'], ['made-eg', 'tenders-sa'])
        self.assertEqual(merged[0]['source_ids'], ['D1', 'D2'])
        self.assertEqual(archive['manifest']['dedup']['merged'], 1)
        self.assertNotIn('D2', archive['records'])
        # A selective backup that names one of the platforms still exports it once.
        single = self.service.verify(
            self.service.create(kind='selective', platforms=['tenders-sa'],
                                preset='current_year')['id'])
        only = [entry for entry in single['records'].values() if 'D2' in entry['source_ids']]
        self.assertEqual(len(only), 1)
        self.assertEqual(only[0]['platforms'], ['tenders-sa'])

    # ---------- attachments ----------
    def test_11_attachment_bytes_round_trip_under_their_original_names(self):
        built = self.service.create(kind='full')
        archive = self.service.verify(built['id'])
        names = [name for name in archive['files'] if name.startswith('attachments/')]
        self.assertEqual(sorted(names), ['attachments/R0/ar-0-contract final.PDF',
                                         'attachments/R0/ar-1-عقد-توريد.pdf'])
        path = self.service.artifact(built['id'])['path']
        with zipfile.ZipFile(path) as handle:
            inside = handle.read('attachments/R0/ar-0-contract final.PDF')
        self.assertEqual(len(inside), len(self.fx.blob))
        self.assertEqual(hashlib.sha256(inside).hexdigest(), self.fx.digest)
        self.assertEqual(inside, self.fx.blob)
        items = {item['name']: item for item in
                 json.loads(zipfile.ZipFile(path).read('attachments.json'))['items']}
        self.assertEqual(items['contract final.PDF']['sha256'], self.fx.digest)
        self.assertEqual(items['عقد-توريد.pdf']['path'], 'attachments/R0/ar-1-عقد-توريد.pdf')
        self.assertTrue(archive['manifest']['completeness']['complete'])

    # ---------- manifest / checksums ----------
    def test_12_manifest_and_checksums_cover_every_file_in_the_archive(self):
        built = self.service.create(kind='selective', platforms=['made-eg'], preset='current_year')
        artifact = self.service.artifact(built['id'])
        self.assertEqual(artifact['sha256'], built['sha256'])
        with zipfile.ZipFile(artifact['path']) as handle:
            names = handle.namelist()
            listed = {}
            for line in handle.read('checksums.sha256').decode('utf-8').splitlines():
                digest, _, name = line.partition('  ')
                listed[name] = digest
            for name in names:
                if name == 'checksums.sha256':
                    continue
                self.assertIn(name, listed)
                self.assertEqual(hashlib.sha256(handle.read(name)).hexdigest(), listed[name])
            manifest = json.loads(handle.read('manifest.json'))
        self.assertEqual(set(listed) - {'manifest.json'}, set(manifest['checksums']))
        self.assertEqual(set(names) - {'checksums.sha256', 'manifest.json'},
                         set(manifest['checksums']))
        for required in ('backup_id', 'kind', 'type', 'created_at', 'platforms', 'range',
                         'date_field', 'date_from', 'date_to', 'schema_version', 'app_version',
                         'counts', 'checksums', 'incremental'):
            self.assertIn(required, manifest)
        self.assertIn('RESTORE_GUIDE.txt', names)
        self.assertIn('RFQ_Master_Report.xlsx', names)
        self.assertIn('schema_version', manifest)
        self.assertEqual(manifest['range']['tz'], 'Africa/Cairo')
        self.assertEqual(manifest['counts']['requests'], 5)
        self.assertEqual(manifest['counts']['attachments'], 2)

    def test_13_master_workbook_is_the_twelve_column_report(self):
        from io import BytesIO
        from openpyxl import load_workbook
        built = self.service.create(kind='selective', preset='today')
        with zipfile.ZipFile(built['path']) as handle:
            blob = handle.read('RFQ_Master_Report.xlsx')
        sheet = load_workbook(BytesIO(blob)).active
        self.assertEqual([cell.value for cell in sheet[1]], MASTER_COLUMNS)
        self.assertEqual(sheet.max_column, 12)
        self.assertEqual(sheet.max_row, 1 + 2)  # header plus R0 and R1
        header = [cell.value for cell in sheet[1]]
        row = {header[index]: cell.value for index, cell in enumerate(sheet[2])}
        self.assertEqual(row['RFQ-number'], 'EXT-R0')
        self.assertEqual(row['Link'], 'https://www.made-in-egypt.com/rfq/R0')
        # The workbook is the display surface: Cairo local, as documented in the guide.
        self.assertIn('+02:00', row['Received Date'])

    # ---------- secrets ----------
    def test_14_no_credential_material_travels_in_the_archive(self):
        built = self.service.create(kind='full')
        with zipfile.ZipFile(built['path']) as handle:
            names = handle.namelist()
            payload = ''
            for name in names:
                if name.endswith(('.json', '.csv', '.txt')):
                    payload += handle.read(name).decode('utf-8', 'ignore')
        for forbidden in ('clients.json', 'oauth_tokens.json', 'settings.json',
                          'accounts.json', 'sessions.json', 'approvals.json'):
            self.assertNotIn(forbidden, names)
        secrets = [self.fx.client_hash] + [value for value in self.fx.setting_hashes if value]
        self.assertTrue(secrets)
        for secret in secrets + ['token_hash', 'password_hash', 'scrypt$']:
            self.assertNotIn(secret, payload)
        self.assertIn('R0', payload)

    def test_15_the_deny_list_is_enforced_by_an_assertion(self):
        with self.assertRaises(AssertionError):
            backup_module.assert_no_secrets({'records': [{'token_hash': 'x'}]})
        with self.assertRaises(AssertionError):
            backup_module.assert_no_secrets({'body': 'scrypt$whatever'})
        self.assertEqual(backup_module.assert_no_secrets({'id': 'R0'}), {'id': 'R0'})
        for table in ('clients', 'oauth_tokens', 'accounts', 'settings'):
            self.assertIn(table, backup_module.FORBIDDEN_TABLES)

    # ---------- incremental ----------
    def test_16_incremental_chain_replays_to_the_same_state(self):
        full = self.service.create(kind='full')
        self.fx.advance(3600)
        # add one, modify one, delete one
        self.fx.central.save(record('R9', 'REF-NEW', 'made-eg'), 0, 'owner')
        with self.fx.store.tx() as db:
            db.execute('INSERT INTO central_events(payload) VALUES (?)',
                       (json.dumps({'id': 'R9', 'action': 'submitted', 'revision': 1,
                                    'actor': 'owner', 'at': utc('2026-03-14T10:00:00')}),))
        self.fx.central.save(record('R3', 'REF-10D', 'made-ae', title='عنوان معدّل'), 1, 'owner')
        self.fx.central.save(record('R4', 'REF-40D', 'made-eg', collection='deleted'), 1, 'owner')
        inc1 = self.service.create(kind='incremental', parent_id=full['id'])
        self.assertEqual(inc1['counts']['requests'], 2)
        self.assertEqual(inc1['deletions'], ['R4'])
        with zipfile.ZipFile(inc1['path']) as handle:
            changes = json.loads(handle.read('changes.json'))
        self.assertEqual(changes['added'], ['R9'])
        self.assertEqual(changes['modified'], ['R3'])
        self.assertEqual(changes['deleted'], ['R4'])

        self.fx.advance(3600)
        self.fx.central.save(record('R0', 'REF-TODAY', 'made-eg', title='عنوان ثانٍ'), 1, 'owner')
        self.fx.central.save(record('R5', 'REF-FEB-END', 'tenders-sa', collection='deleted'), 1,
                             'owner')
        inc2 = self.service.create(kind='incremental', parent_id=inc1['id'])
        self.assertEqual(inc2['deletions'], ['R5'])
        self.assertEqual((inc2['depth'], inc2['chain_root']), (2, full['id']))

        replayed = self.service.replay(inc2['id'])
        self.assertEqual(replayed['chain'], [full['id'], inc1['id'], inc2['id']])
        # Replaying twice is deterministic, and a full backup at the same instant agrees.
        self.assertEqual(self.service.replay(inc2['id'])['state_sha256'], replayed['state_sha256'])
        fresh = self.service.create(kind='full')
        self.assertEqual(replayed['state_sha256'], fresh['state_sha256'])
        self.assertEqual(sorted(replayed['records']), sorted(self.service.verify(fresh['id'])['records']))
        self.assertNotIn('R4', replayed['records'])
        self.assertNotIn('R5', replayed['records'])
        self.assertEqual(replayed['records']['R3']['record']['title']['ar'], 'عنوان معدّل')

    def test_17_incremental_requires_a_ready_parent_and_its_own_selection(self):
        full = self.service.create(kind='full')
        with self.assertRaises(BridgeError) as caught:
            self.service.create(kind='incremental', parent_id=full['id'], platforms=['made-eg'])
        self.assertEqual(caught.exception.status, 422)
        with self.assertRaises(BridgeError) as caught:
            self.service.create(kind='incremental')
        self.assertIn('incremental_requires_parent_id', str(caught.exception))

    def test_18_a_broken_parent_chain_is_refused(self):
        full = self.service.create(kind='full')
        self.fx.advance(60)
        inc = self.service.create(kind='incremental', parent_id=full['id'])
        with self.fx.store.tx() as db:
            db.execute('UPDATE backups SET state_sha256=? WHERE id=?', ('0' * 64, full['id']))
        with self.assertRaises(BridgeError) as caught:
            self.service.replay(inc['id'])
        self.assertIn('chain_replay_mismatch', str(caught.exception))

    # ---------- expiry ----------
    def test_19_an_expired_artifact_refuses_to_serve(self):
        built = self.service.create(kind='selective', preset='today', ttl=60)
        self.fx.advance(61)
        with self.assertRaises(BridgeError) as caught:
            self.service.artifact(built['id'])
        self.assertEqual(caught.exception.status, 410)
        self.assertIn('expired', str(caught.exception))
        with self.assertRaises(BridgeError) as caught:
            self.service.replay(built['id'])
        self.assertIn('backup_artifact_expired', str(caught.exception))
        self.assertIn(built['id'], self.service.prune())
        self.assertEqual(self.service.get(built['id'])['state'], 'expired')

    def test_20_a_tampered_archive_is_refused(self):
        built = self.service.create(kind='selective', preset='today')
        path = Path(built['path'])
        broken = path.with_name('tampered.zip')
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(broken, 'w') as target:
            for name in source.namelist():
                data = source.read(name)
                if name == 'requests.json':
                    data = data.replace(b'R0', b'X0')
                target.writestr(name, data)
        os.replace(broken, path)
        with self.assertRaises(BridgeError) as caught:
            self.service.verify(built['id'])
        self.assertIn('backup_archive_corrupt', str(caught.exception))
        with self.assertRaises(BridgeError) as caught:
            self.service.artifact(built['id'])
        self.assertIn('corrupt', str(caught.exception))

    # ---------- relations ----------
    def test_21_relations_follow_the_selection_and_the_platform_scope(self):
        built = self.service.create(kind='selective', platforms=['made-eg'], preset='current_year')
        archive = self.service.verify(built['id'])
        with zipfile.ZipFile(built['path']) as handle:
            suppliers = json.loads(handle.read('suppliers.json'))
            contacts = json.loads(handle.read('supplier_contacts.json'))
            quotations = json.loads(handle.read('quotations.json'))
            publications = json.loads(handle.read('publications.json'))
            emails = json.loads(handle.read('emails.json'))
            revisions = json.loads(handle.read('revisions.json'))
        self.assertEqual([row['id'] for row in suppliers], ['SUP-1', 'SUP-3'])
        self.assertEqual([row['supplier_id'] for row in contacts], ['SUP-1'])
        self.assertEqual([row['id'] for row in quotations], ['Q1'])
        self.assertEqual([row['external_id'] for row in publications], ['EXT-R0-PUB'])
        self.assertEqual(publications[0]['url'], 'https://www.made-in-egypt.com/rfq/R0')
        self.assertEqual([row['id'] for row in emails], ['E1'])
        self.assertTrue(revisions)
        self.assertEqual(archive['manifest']['counts']['suppliers'], 2)

    def test_22_soft_deleted_records_travel_in_their_own_section(self):
        self.fx.central.save(record('R7', 'REF-JAN', 'made-ae', collection='deleted'), 1, 'owner')
        built = self.service.create(kind='selective', platforms='all', preset='current_year')
        with zipfile.ZipFile(built['path']) as handle:
            deleted = json.loads(handle.read('deleted.json'))
        self.assertEqual([item['id'] for item in deleted], ['R7'])
        self.assertNotIn('R7', self.service.verify(built['id'])['records'])
        self.assertEqual(built['counts']['soft_deleted'], 1)


class SelectionUnitTests(unittest.TestCase):
    """The pure helpers, exercised without a store."""

    def test_presets_and_midnight_helpers_agree_with_africa_cairo(self):
        at = parse_utc(NOW)
        self.assertEqual(preset_window('today', at),
                         (datetime(2026, 3, 15).date(), datetime(2026, 3, 15).date()))
        self.assertEqual(preset_window('7d', at)[0], datetime(2026, 3, 9).date())
        self.assertEqual(preset_window('previous_month', at),
                         (datetime(2026, 2, 1).date(), datetime(2026, 2, 28).date()))
        self.assertEqual(cairo_midnight(datetime(2026, 3, 1).date()),
                         int(datetime(2026, 3, 1, tzinfo=backup_module.CAIRO).timestamp()))
        self.assertEqual(parse_utc('2026-03-15T12:00:00Z'), int(datetime(
            2026, 3, 15, 12, tzinfo=backup_module.timezone.utc).timestamp()))
        self.assertIsNone(parse_utc('not a timestamp'))


if __name__ == '__main__':
    unittest.main()
