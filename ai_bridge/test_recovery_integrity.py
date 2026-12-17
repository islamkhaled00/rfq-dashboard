"""RC.2 recovery integrity: publication provenance and the digest chain.

Two questions this suite answers with executables rather than prose:

* **Is ``delivery[]`` recoverable?** It is the per-platform publication provenance of a stored
  draft (``central.py:146``). Before the correction this engine wrote ``delivery: []`` on every
  restored record, so a disaster recovery silently lost the platform-side record id, url, status
  and publish instant of *every* platform except the one named in ``reporting``. The tests below
  build a three-platform RFQ, back it up with the real RC.2-A producer, restore it through the
  real intake adapter into a clean store, and compare the entries field by field - and they pin
  the two ways the reconstruction could cheat: inventing an external id from the producer's
  derived report, or trusting an unvalidated archive.
* **Does the journal bind the archive the owner approved?** The approval and ``confirm`` name the
  artifact the owner downloaded; the engine executes a derived intake view with a different
  digest. The journal now records *both* and the documented relationship, and the tests prove the
  derivation is reproducible, that a substituted archive cannot ride an old confirmation, and
  that a same-content archive in a different container is either the same archive (identical
  bytes) or refused (different bytes).

Nothing here touches a network, a platform connector or a mail transport; every store, archive
and blob lives in a temporary directory that the test deletes.
"""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'

import ai_bridge.restore as restore_module
from ai_bridge import backup_intake, server as server_module
from ai_bridge.approvals import Approvals, SENSITIVE, params_digest
from ai_bridge.attachments import Attachments
from ai_bridge.backup import BackupService
from ai_bridge.central import Central
from ai_bridge.directory import Directory
from ai_bridge.mailer import Mailer
from ai_bridge.platforms import Platforms
from ai_bridge.restore import Restore
from ai_bridge.store import BridgeError, Store, encode

PLATFORMS = ('made-eg', 'tenders-sa', 'made-ae')

#: The three deliveries of the synthetic RFQ: published, unpublished, failed - each with its own
#: platform, external record id, url and status.
DELIVERY = [
    {'platformId': 'made-eg', 'status': 'published', 'published': True,
     'url': 'https://made-eg.example/rfq/MP-1', 'externalId': 'EG-EXT-9001',
     'publishedAt': '2026-03-15T09:00:00Z', 'error': ''},
    {'platformId': 'tenders-sa', 'status': 'unpublished', 'published': False,
     'url': 'https://tenders-sa.example/rfq/MP-1', 'externalId': 'SA-EXT-4242',
     'publishedAt': '2026-03-16T11:30:00Z', 'error': ''},
    # No external id at all: the producer's derived report substitutes reporting.reference here,
    # and a reconstruction that used it would invent a platform-side id that never existed.
    {'platformId': 'made-ae', 'status': 'failed', 'published': False, 'url': '',
     'externalId': '', 'error': 'platform permission not configured'},
]


def record(ident='MP-1', target='made-eg', reference='REF-MP-1'):
    return {
        'id': ident,
        'title': {'ar': 'طلب', 'en': 'Request'},
        'company': {'ar': 'شركة', 'en': 'Company'},
        'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف', 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'published', 'expiry': '2027-12-31',
        'reference': reference, 'collection': 'active', 'offers': [], 'activity': [],
        'reporting': {'platformId': target, 'reference': 'EG-EXT-9001',
                      'publishedAt': '2026-03-15T09:00:00Z'},
    }


def delivery_view(entries):
    """The comparable facts of a delivery list: absent and empty mean the same thing."""
    return sorted(({'platformId': entry.get('platformId'),
                    'externalId': entry.get('externalId') or '',
                    'url': entry.get('url') or '',
                    'status': entry.get('status') or '',
                    'published': bool(entry.get('published')),
                    'publishedAt': entry.get('publishedAt') or '',
                    'error': entry.get('error') or ''} for entry in entries or []),
                  key=lambda row: str(row['platformId']))


class Fixture(unittest.TestCase):
    """One temporary tree per test: a source store, a target store and an archive folder."""

    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(dir=SCRATCH, ignore_cleanup_errors=True)
        self.root = Path(self.folder.name)
        self.archives = self.root / 'archives'
        self.archives.mkdir()
        self.source_data = self.root / 'A' / 'data'
        self.target_data = self.root / 'B' / 'data'

    def tearDown(self):
        self.folder.cleanup()

    # ---------------------------------------------------------------- fixtures
    def source_store(self, deliveries=None, targets=None):
        """A real store holding one RFQ with publication provenance, as the bridge writes it."""
        store = Store(self.source_data)
        central = Central(store)
        Mailer(store)
        Directory(store)
        platforms = Platforms(store)
        for ident in PLATFORMS:
            platforms.add(ident, ident, f'https://api.{ident}.example.com', 'oauth2',
                          ['list', 'read'])
        central.save(record(), 0, 'owner')
        with store.tx() as db:
            payload = json.loads(db.execute('SELECT payload FROM central_drafts WHERE id=?',
                                            ('MP-1',)).fetchone()[0])
            payload['targets'] = list(PLATFORMS if targets is None else targets)
            payload['delivery'] = [dict(entry) for entry in
                                   (DELIVERY if deliveries is None else deliveries)]
            payload['approved_hash'] = payload['content_hash']
            payload['status'] = 'approved'
            db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                       (json.dumps(payload), 'MP-1'))
        Attachments(store).save('MP-1', 'ar', 0, 'offer.pdf', b'%PDF-1.4 synthetic\n',
                                'application/pdf')
        return store, platforms

    def portable_archive(self):
        """The RC.2-A artifact the owner downloads, built by the real producer."""
        store, platforms = self.source_store()
        service = BackupService(store, platforms=platforms, attachments=Attachments(store))
        return Path(service.create(kind='full')['path'])

    def target(self):
        store = Store(self.target_data)
        return store, Restore(store)

    def restore_portable(self, artifact):
        """Back up -> adapter -> engine, exactly what the bridge's restore_apply does."""
        store, engine = self.target()
        with backup_intake.prepare(artifact, workdir=self.root) as prepared:
            result = engine.execute(prepared.path, confirm=prepared.sha256)
            return store, result, prepared.report, prepared.sha256, prepared.source_sha256

    def restored_item(self, store, ident='MP-1'):
        with store.tx() as db:
            row = db.execute('SELECT payload FROM central_drafts WHERE id=?', (ident,)).fetchone()
        return json.loads(row[0]) if row else None

    def write_intake(self, items, relations=None, name='intake.zip', counts=None):
        """A hand-built archive in the engine's own intake layout (untrusted input)."""
        body = {}
        table_counts = {'requests': len(items)}
        for table, rows in (relations or {}).items():
            table_counts[table] = len(rows)
        table_counts.update(counts or {})
        body['manifest.json'] = json.dumps(
            {'schema_version': 'rc2.1', 'created_at': '2026-12-01T00:00:00Z',
             'counts': table_counts}).encode('utf-8')
        body['requests.json'] = json.dumps(items, ensure_ascii=False).encode('utf-8')
        for table, rows in (relations or {}).items():
            body[f'relations/{table}.json'] = json.dumps(rows, ensure_ascii=False).encode('utf-8')
        body['checksums.sha256'] = ''.join(
            f'{hashlib.sha256(data).hexdigest()}  {member}\n'
            for member, data in sorted(body.items())).encode('utf-8')
        target = self.archives / name
        with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
            for member, data in body.items():
                archive.writestr(member, data)
        return target


class PublicationProvenanceTests(Fixture):
    """Q2/Q3: every platform relationship and every external id survives a real restore."""

    def test_three_platform_delivery_is_restored_verbatim(self):
        artifact = self.portable_archive()
        store, result, _, _, _ = self.restore_portable(artifact)
        item = self.restored_item(store)
        self.assertIsNotNone(item)
        self.assertEqual(delivery_view(item['delivery']), delivery_view(DELIVERY))
        self.assertEqual([entry['status'] for entry in item['delivery']],
                         ['published', 'unpublished', 'failed'])
        self.assertEqual(result['publications']['delivery_entries'], 3)
        self.assertEqual(result['publications']['records_with_delivery'], 1)
        self.assertTrue(result['publications']['not_republished'])

    def test_a_failed_delivery_does_not_inherit_the_records_reference(self):
        """The producer's report substitutes ``reporting.reference``; a restore must not."""
        artifact = self.portable_archive()
        with zipfile.ZipFile(artifact) as handle:
            report = json.loads(handle.read('publications.json').decode('utf-8'))
        failed = [row for row in report if row['platform'] == 'made-ae'][0]
        self.assertEqual(failed['external_id'], 'EG-EXT-9001',
                         'the producer falls back to reporting.reference for this entry')
        store, _, _, _, _ = self.restore_portable(artifact)
        entry = [value for value in self.restored_item(store)['delivery']
                 if value['platformId'] == 'made-ae'][0]
        self.assertNotIn('externalId', entry,
                         'the fallback value would be an invented platform-side id')
        self.assertEqual(entry['status'], 'failed')
        self.assertEqual(entry['error'], 'platform permission not configured')

    def test_publications_table_cannot_mint_an_external_id(self):
        """An intake archive that carries the derived report must not be read for it."""
        item = {'id': 'MP-1', 'record': record(),
                'delivery': [{'platformId': 'made-ae', 'status': 'failed', 'published': False,
                              'error': 'not connected'}]}
        relations = {'publications': [
            {'rfq_id': 'MP-1', 'platform': 'made-ae', 'external_id': 'REPORT-SAYS-9999',
             'url': 'https://made-ae.example/x', 'status': 'published', 'published': True,
             'published_at': '2026-01-01T00:00:00Z', 'error': '', 'source': 'delivery'}]}
        archive = self.write_intake([item], relations)
        store, engine = self.target()
        plan = engine.preview(archive)
        self.assertIn('restore_publications_reconciled',
                      [warning['code'] for warning in plan['warnings']])
        engine.execute(archive, confirm=hashlib.sha256(archive.read_bytes()).hexdigest())
        entry = self.restored_item(store)['delivery'][0]
        self.assertEqual(entry['platformId'], 'made-ae')
        self.assertEqual(entry['status'], 'failed')
        self.assertNotIn('externalId', entry)
        self.assertNotIn('url', entry)

    def test_hostile_delivery_list_is_sanitised_not_trusted(self):
        entry = {'platformId': 'made-eg', 'status': 'published', 'published': 'true',
                 'url': 'https://x.example/' + 'a' * 5000, 'externalId': 'x' * 900,
                 'publishedAt': 'z' * 200, 'error': 12345}
        long_list = [entry] + [{'platformId': f'p-{index}', 'status': 'failed',
                                'published': False} for index in range(60)]
        junk = ['not-an-entry', None, {'status': 'published'},
                {'platformId': '   ', 'status': 'published', 'published': True}, 7]
        archive = self.write_intake([{'id': 'MP-1', 'record': record(), 'delivery': long_list},
                                     {'id': 'MP-2', 'record': record('MP-2'),
                                      'delivery': junk}])
        store, engine = self.target()
        engine.execute(archive, confirm=hashlib.sha256(archive.read_bytes()).hexdigest())
        entries = self.restored_item(store)['delivery']
        self.assertEqual(len(entries), restore_module.DELIVERY_ENTRY_LIMIT,
                         'a long list is truncated to the documented ceiling')
        first = entries[0]
        self.assertIs(first['published'], False, 'the string "true" is not a publication claim')
        self.assertEqual(len(first['url']), 2048)
        self.assertEqual(len(first['externalId']), 256)
        self.assertNotIn('error', first, 'a non-string error is dropped, never stringified')
        self.assertEqual(self.restored_item(store, 'MP-2')['delivery'], [],
                         'junk entries are dropped, not coerced into publication facts')

    def test_record_without_delivery_restores_an_empty_list(self):
        archive = self.write_intake([{'id': 'MP-1', 'record': record()}])
        store, engine = self.target()
        engine.execute(archive, confirm=hashlib.sha256(archive.read_bytes()).hexdigest())
        self.assertEqual(self.restored_item(store)['delivery'], [])

    def test_provenance_is_restored_but_authority_is_not(self):
        """A restored record can never be dispatched: no targets, no approval, held status."""
        artifact = self.portable_archive()
        store, result, _, _, _ = self.restore_portable(artifact)
        item = self.restored_item(store)
        self.assertEqual(item['targets'], [])
        self.assertIsNone(item['approved_hash'])
        self.assertEqual(item['status'], 'pending_review')
        self.assertEqual(item['actor'], 'restore')
        self.assertTrue(item['delivery'], 'provenance travels even though authority does not')
        # Nothing in this process may publish: the claim is about the module, checked the way
        # the engine checks it (no connector/mailer import in its namespace).
        self.assertEqual(result['prohibitions']['imports_send_or_publish'], [])
        with store.tx() as db:
            published = db.execute("SELECT COUNT(*) FROM audit WHERE tool LIKE '%publish%'"
                                   ).fetchone()[0] if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit'"
            ).fetchone() else 0
        self.assertEqual(published, 0)

    def test_restored_provenance_reaches_the_destination_report(self):
        """The restored store can still answer 'which platform holds which external id?'."""
        artifact = self.portable_archive()
        store, _, _, _, _ = self.restore_portable(artifact)
        service = BackupService(store)
        snapshot = service._select(service._selection('full', None, None, None, None, None, 0))
        rows = service._publications(snapshot['records'])
        by_platform = {row['platform']: row['external_id'] for row in rows}
        self.assertEqual(by_platform, {'made-eg': 'EG-EXT-9001', 'tenders-sa': 'SA-EXT-4242',
                                       'made-ae': 'EG-EXT-9001'})
        self.assertEqual(sorted(row['status'] for row in rows),
                         ['failed', 'published', 'unpublished'])


class DigestBindingTests(Fixture):
    """Q4: approval -> archive -> derived intake -> journal."""

    def test_journal_records_the_owner_digest_and_the_derived_digest(self):
        artifact = self.portable_archive()
        owner_digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        store, result, report, derived, source = self.restore_portable(artifact)
        self.assertEqual(source, owner_digest, 'the adapter reports the artifact the owner holds')
        self.assertEqual(report['derived_sha256'], derived)
        self.assertNotEqual(derived, owner_digest,
                            'the intake view is re-shaped, so its bytes differ')
        rows = Restore(store).journal(1)
        journal = rows[0]
        self.assertEqual(journal['source_sha256'], owner_digest)
        self.assertEqual(journal['archive_sha256'], derived)
        self.assertEqual(journal['plan']['binding']['source_sha256'], owner_digest)
        self.assertEqual(journal['plan']['binding']['derived_sha256'], derived)
        self.assertFalse(journal['plan']['binding']['source_is_derived'])
        self.assertIn('re-deriving from the source reproduces this digest',
                      journal['plan']['binding']['relationship'])
        # The documented relationship, executed: deriving again from the same source reproduces
        # the digest the journal recorded, and the source bytes are untouched.
        with backup_intake.prepare(artifact, workdir=self.root) as again:
            self.assertEqual(again.sha256, derived)
            self.assertEqual(again.source_sha256, owner_digest)
        self.assertEqual(hashlib.sha256(artifact.read_bytes()).hexdigest(), owner_digest)

    def test_intake_archive_binds_one_digest(self):
        archive = self.write_intake([{'id': 'MP-1', 'record': record()}])
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        store, engine = self.target()
        engine.execute(archive, confirm=digest)
        journal = Restore(store).journal(1)[0]
        self.assertEqual(journal['source_sha256'], digest)
        self.assertEqual(journal['archive_sha256'], digest)
        self.assertTrue(journal['plan']['binding']['source_is_derived'])

    def test_same_bytes_under_a_different_name_is_the_same_archive(self):
        """(a) A container/extension change that leaves the bytes alone changes nothing."""
        artifact = self.portable_archive()
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        renamed = self.archives / 'owner-backup-full-20261217T115912Z.zip.bak'
        renamed.write_bytes(artifact.read_bytes())
        self.assertEqual(backup_intake.prepare(renamed).source_sha256, digest)
        store, _, _, derived, source = self.restore_portable(renamed)
        self.assertEqual(source, digest)
        self.assertEqual(delivery_view(self.restored_item(store)['delivery']),
                         delivery_view(DELIVERY))

    def test_repacked_archive_under_the_old_confirmation_is_refused(self):
        """(a) Same content, different container bytes: the confirmed digest no longer names it."""
        artifact = self.portable_archive()
        owner_digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        repacked = self.archives / 'repacked.zip'
        with zipfile.ZipFile(artifact) as source_zip:
            with zipfile.ZipFile(repacked, 'w', zipfile.ZIP_STORED) as target_zip:
                for info in source_zip.infolist():
                    target_zip.writestr(info.filename, source_zip.read(info.filename))
        self.assertNotEqual(hashlib.sha256(repacked.read_bytes()).hexdigest(), owner_digest)
        with backup_intake.prepare(repacked, workdir=self.root) as prepared:
            store, engine = self.target()
            with self.assertRaises(BridgeError) as caught:
                engine.execute(prepared.path, confirm=owner_digest)
        self.assertEqual(caught.exception.status, 422)
        self.assertIn('restore_confirmation_mismatch', str(caught.exception))
        self.assertIsNone(self.restored_item(store))

    def test_substituting_a_valid_archive_after_approval_is_refused(self):
        """(b) A second, valid archive cannot be restored under the first one's digest."""
        first = self.portable_archive()
        approved = hashlib.sha256(first.read_bytes()).hexdigest()
        # A different but entirely valid artifact: another backup of another store.
        shutil.rmtree(self.source_data.parent, ignore_errors=True)
        second = self.portable_archive()
        other = hashlib.sha256(second.read_bytes()).hexdigest()
        self.assertNotEqual(approved, other)
        with backup_intake.prepare(second, workdir=self.root) as prepared:
            store, engine = self.target()
            with self.assertRaises(BridgeError) as caught:
                engine.execute(prepared.path, confirm=approved)
            self.assertIn('restore_confirmation_mismatch', str(caught.exception))
            # And the digest the substituted archive would derive is not the approved one either,
            # so the approval (bound to the approved digest) cannot reach a journal row.
            self.assertNotEqual(prepared.source_sha256, approved)
            self.assertIsNone(self.restored_item(store))
            self.assertEqual(Restore(store).journal(5), [],
                             'a refused restore writes no journal row')

    def test_restore_apply_is_gated_on_an_authoritative_approval(self):
        """(d) The only restore-execute surface spends a single-use approval first.

        Proven three ways, each named: the tool is registered as a sensitive operation with its
        own scope; the consume call sits *before* the archive is prepared or executed and is
        gated on the bridge being authoritative; and the approval store itself refuses a call
        with no matching approval (428) and spends one when it exists.
        """
        source = Path(server_module.__file__).read_text(encoding='utf-8')
        self.assertIn("SENSITIVE_OPERATIONS.setdefault('restore_apply'", source)
        self.assertIn("'restore_apply': 'restore.execute'", source)
        self.assertIn("approvals.consume(client, 'restore_apply', 'archive'", source)
        gate = source.index("approvals.consume(client, 'restore_apply', 'archive'")
        prepare = source.index('with backup_intake.prepare(path, workdir=store.directory)',
                               source.index('def restore_apply'))
        self.assertIn('if owner_gateway.authoritative:', source[gate - 400:gate])
        self.assertLess(gate, prepare, 'the approval is spent before the archive is prepared')
        self.assertIn('restore_apply', SENSITIVE)
        # Behaviour: the local approval store refuses without a pending approval, then accepts.
        store = Store(self.target_data)
        approvals = Approvals(store)
        params = {'sha256': 'a' * 64, 'mode': 'full', 'platform': '', 'update_existing': False}
        with self.assertRaises(BridgeError) as caught:
            approvals.consume({'id': 'c1', 'kind': 'engineer'}, 'restore_apply', 'archive',
                              params, exempt_owner=False)
        self.assertEqual(caught.exception.status, 428)
        self.assertIn('approval_required', str(caught.exception))
        records = Approvals(store)
        pending = records.request('c1', 'restore_apply', 'archive', params)
        records.decide(pending['id'], True, 'owner')
        spent = records.consume({'id': 'c1', 'kind': 'engineer'}, 'restore_apply', 'archive',
                                params, exempt_owner=False)
        self.assertTrue(spent)
        with self.assertRaises(BridgeError):
            records.consume({'id': 'c1', 'kind': 'engineer'}, 'restore_apply', 'archive',
                            params, exempt_owner=False)


if __name__ == '__main__':
    unittest.main()
