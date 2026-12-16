"""RC.2-B: persistent asynchronous backup jobs, wired to the RC.2-A archive builder.

Two layers, both synthetic and both offline:

* **The job system itself** - a real SQLite store in a temporary directory, and either a
  scripted runner (queueing, cancellation, limits, restart recovery) or the real default runner,
  which delegates to :class:`ai_bridge.backup.BackupService`. The archive it produces is
  asserted on as bytes: ``checksums.sha256``, a manifest carrying a ``schema_version``, every
  member matching its hash, the Africa/Cairo range it covered, and - for an incremental - the
  parent it continues plus the deletions it recorded.
* **The tools and the download route** - a live bridge over loopback, with real credentials,
  exactly like the approvals suite: a refusal is the server's own status, and an allowed call is
  a real archive that can be streamed back.

The acceptance case in the first class is the reason this suite exists: an archive a job
produced is handed to the RC.2-C restore engine and restored into a clean installation. A backup
nothing can restore is not a backup, and that is asserted on real rows, not on a mock.

The expired-archive and expired-token cases use a second ``BackupJobs`` handle over the same
store. That is the honest way to move time forward: the store is the authority, so a handle
that sees a future timestamp sees what a later cleanup pass would have done.
"""
import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'


def delete_scratch(folder, grace=2.0):
    """Delete a temporary store directory, waiting (bounded) for the host to release it.

    Nothing in this process is holding ``rfq.sqlite3`` when this runs: ``Store.tx`` closes every
    connection it opens in its ``finally`` and every worker is joined first, and the suite run
    under ``qa/rc2/handle/run_with_probe.py`` shows no open connection, no failed close and no
    OS-level handle under the directory at any teardown. Closing is fast here too - a correct
    close releases the file in well under a millisecond (``qa/rc2/handle/close_delay_probe.py``,
    150 of 150 unlinks at zero delay).

    What is left is the case the probe cannot rule out by construction: while *some* handle is
    open the unlink is refused with ``WinError 32``, and that holder need not be this process - a
    scanner reading the store the moment it was written looks identical from here. So the
    deletion waits for the OS rather than for one of our descriptors, and the wait is bounded on
    purpose: a handle we really leaked holds the file for the whole grace period, so the
    deadline still fails the test. ``test_00_a_leaked_handle_is_never_forgiven`` proves that by
    leaking one on purpose.
    """
    deadline = time.monotonic() + grace
    while True:
        try:
            folder.cleanup()
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


from ai_bridge.store import BridgeError, Store
from ai_bridge.central import Central
from ai_bridge.attachments import Attachments
from ai_bridge.directory import Directory
from ai_bridge.platforms import Platforms
from ai_bridge.backup import BACKUP_SCHEMA_VERSION
from ai_bridge.backup_jobs import (BackupJobs, Cancelled, canonical_request, is_full_scope,
                                   is_owner_credential)
from ai_bridge import backup_intake
from ai_bridge.restore import Restore

SCOPES = ['mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update',
          'attachments.read', 'attachments.write', 'suppliers.read', 'quotations.read',
          'data.export', 'platforms.read', 'audit.read',
          'backup.create', 'backup.read', 'backup.verify', 'backup.download']

PLATFORM_ROWS = (('made-eg', 'Made in Egypt'), ('tenders-sa', 'Tenders SA'))


def wait_for(predicate, timeout=30, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError('timed out waiting for the expected state')


def write_archive(path, blob=b'sqlite-snapshot'):
    path = Path(path)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('rfq.sqlite3', blob)
    return path


def simple_runner(root, stages=(5, 40, 90)):
    """A runner that does what a real one does: report, then leave an archive behind."""
    def runner(job, report, cancelled):
        for percent in stages:
            report(percent, f'stage-{percent}')
            if cancelled():
                raise Cancelled()
        return {'path': str(write_archive(Path(root) / f"{job['id']}.zip"))}
    return runner


def register_platforms(store):
    """The connector registry a selective backup resolves its platforms against."""
    registry = Platforms(store)
    for ident, name in PLATFORM_ROWS:
        registry.add(ident, name, f'https://api.{ident}.example.com', 'oauth2', ['publish'])
    return registry


def record(ident, platform, title='طلب', updated='2026-12-01T10:00:00Z'):
    """A stored draft payload ``validate_record`` accepts, so a restore can actually land it."""
    return {
        'id': ident, 'revision': 1, 'status': 'pending', 'updated_at': updated,
        'collection': 'active', 'targets': [], 'approved_hash': None, 'actor': 'seed',
        'delivery': [], 'content_hash': hashlib.sha256(ident.encode()).hexdigest(),
        'record': {
            'id': ident,
            'title': {'ar': title, 'en': title},
            'company': {'ar': 'شركة ' + ident, 'en': 'Company ' + ident},
            'sector': {'ar': 'قطاع', 'en': 'Sector'},
            'description': {'ar': 'وصف', 'en': 'Description'},
            'location': {'ar': 'مصر', 'en': 'Egypt'},
            'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
            'reference': 'REF-' + ident,
            'offers': [], 'activity': [],
            'reporting': {'platformId': platform, 'reference': 'EXT-' + ident},
        },
    }


def members(path):
    """``{name: sha256}`` for every member except the checksum file itself."""
    with zipfile.ZipFile(path) as archive:
        return {name: hashlib.sha256(archive.read(name)).hexdigest()
                for name in archive.namelist() if name != 'checksums.sha256'}


def checksums(path):
    """The archive's own ``checksums.sha256`` as a mapping."""
    with zipfile.ZipFile(path) as archive:
        listed = {}
        for line in archive.read('checksums.sha256').decode('utf-8').splitlines():
            if not line.strip():
                continue
            digest, _, name = line.partition('  ')
            listed[name.strip()] = digest.strip()
        return listed


def manifest_of(path):
    with zipfile.ZipFile(path) as archive:
        return json.loads(archive.read('manifest.json'))


def wait_until_idle(store, timeout=60):
    """Wait until no job row is queued or running.

    Two ``BackupJobs`` handles over one store both claim from the same table, so a job a test
    handed to its own handle can be built by the server's worker instead. The next create would
    then be refused with 429 for a job nobody is waiting for; this makes the test wait for the
    real thing rather than for one thread.
    """
    def idle():
        with store.tx() as db:
            return not db.execute("SELECT 1 FROM backup_jobs WHERE state IN ('queued','running')"
                                  ).fetchone()
    wait_for(idle, timeout=timeout)


class BackupJobSystemTests(unittest.TestCase):
    """The store, the worker pool, the tokens, the retention pass and the real builder."""

    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.directory = Path(self._tmp.name)
        self.store = Store(self.directory)
        self.store.set_setting('csrf_secret', 'unit-secret-' + 'x' * 32)
        Central(self.store)
        Attachments(self.store)
        Directory(self.store)
        register_platforms(self.store)
        self.instances = []

    def tearDown(self):
        for instance in self.instances:
            # The workers own this store's SQLite handle while they run, so they must be gone
            # before the temporary directory is deleted: on Windows an open handle turns the
            # unlink into `PermissionError [WinError 32]`. stop() joins them, and its answer is
            # checked rather than assumed - a worker that outlived the join is the leak itself,
            # not something to retry around.
            self.assertTrue(instance.stop(10),
                            'a backup worker outlived stop(); its store handle would leak')
        delete_scratch(self._tmp)

    def test_00_a_leaked_handle_is_never_forgiven(self):
        """The teardown waits for the host, never for us: a handle we forget still fails it."""
        handle = sqlite3.connect(self.store.path)      # a connection nobody will close
        try:
            with self.assertRaises(PermissionError):
                delete_scratch(self._tmp, grace=0.2)
        finally:
            handle.close()
        delete_scratch(self._tmp, grace=0.2)
        self.assertFalse(self.directory.exists(), 'the teardown did not remove its own store')

    # ---------- helpers ----------
    def jobs(self, runner=None, **kwargs):
        instance = BackupJobs(self.store, secret=self.store.setting('csrf_secret'),
                              runner=runner, **kwargs)
        self.instances.append(instance)
        return instance

    def seed(self, entries):
        """``(id, platform, submitted_at)`` triples: a draft plus the event that dates it."""
        with self.store.tx() as db:
            for ident, platform, submitted in entries:
                db.execute('INSERT OR REPLACE INTO central_drafts (id, payload) VALUES (?,?)',
                           (ident, json.dumps(record(ident, platform), ensure_ascii=False)))
                if submitted:
                    db.execute('INSERT INTO central_events (payload) VALUES (?)',
                               (json.dumps({'id': ident, 'action': 'submitted',
                                            'at': submitted}),))

    def succeeded(self, instance, request=None, client='client-a'):
        job = instance.submit(request or {'kind': 'database'}, client)
        wait_for(lambda: instance.get(job['id'])['state'] in
                 ('succeeded', 'failed', 'cancelled'))
        return instance.get(job['id'])

    # ---------- 1. lifecycle ----------
    def test_01_lifecycle_persists_states_and_monotonic_progress(self):
        instance = self.jobs(runner=simple_runner(self.directory))
        instance.start()
        job = instance.submit({'kind': 'database'}, 'client-a')
        self.assertEqual(job['state'], 'queued')
        finished = wait_for(lambda: (instance.get(job['id'])['state'] == 'succeeded'
                                     and instance.get(job['id'])))
        self.assertEqual(finished['progress'], 100)
        self.assertEqual(finished['attempts'], 1)
        self.assertTrue(finished['started_at'] and finished['finished_at'])
        self.assertEqual(finished['result']['bytes'],
                         Path(finished['archive']).stat().st_size)
        self.assertEqual(finished['result']['sha256'],
                         hashlib.sha256(Path(finished['archive']).read_bytes()).hexdigest())

        history = instance.events(job['id'])
        states = [event['state'] for event in history]
        self.assertEqual(states[0], 'queued')
        self.assertIn('running', states)
        self.assertEqual(states[-1], 'succeeded')
        progress = [event['progress'] for event in history]
        self.assertEqual(progress, sorted(progress), 'progress went backwards')

        # The job is a row, not a memory: a new process reads the same answer.
        self.assertEqual(instance.list('client-a')[0]['id'], job['id'])
        self.assertEqual(len(instance.list('someone-else')), 0)

    # ---------- 2. cancellation ----------
    def test_02_cancel_is_cooperative_and_leaves_no_archive(self):
        started = threading.Event()
        release = threading.Event()

        def runner(job, report, cancelled):
            report(10, 'snapshot')
            started.set()
            while not release.wait(0.05):
                if cancelled():
                    # Between stages, never mid-write: the archive is simply never produced.
                    raise Cancelled()
            raise AssertionError('the cancellation flag was never observed')

        instance = self.jobs(runner=runner)
        instance.start()
        job = instance.submit({'kind': 'database'}, 'client-a')
        self.assertTrue(started.wait(10))
        requested = instance.cancel(job['id'], 'client-a')
        self.assertTrue(requested['cancel_requested'])
        cancelled = wait_for(lambda: (instance.get(job['id'])['state'] == 'cancelled'
                                      and instance.get(job['id'])))
        self.assertIn('cancelled', cancelled['error'])
        self.assertIsNone(cancelled['result'])
        self.assertEqual(list(instance.root.glob(f"{job['id']}*.zip")), [])
        self.assertEqual(list(instance.work.glob(f"{job['id']}*")), [])
        self.assertIn('cancelled', [event['state'] for event in instance.events(job['id'])])
        # A cancelled job cannot be cancelled twice.
        with self.assertRaises(BridgeError) as refusal:
            instance.cancel(job['id'], 'client-a')
        self.assertEqual(refusal.exception.status, 409)
        # Nor can another credential cancel it in the first place.
        second = instance.submit({'kind': 'database'}, 'client-a')
        with self.assertRaises(BridgeError) as foreign:
            instance.cancel(second['id'], 'client-b')
        self.assertEqual(foreign.exception.status, 403)
        release.set()

    def test_03_cancel_while_queued_never_runs(self):
        release = threading.Event()

        def runner(job, report, cancelled):
            release.wait(20)
            raise Cancelled()

        instance = self.jobs(runner=runner, max_concurrent=1, max_queue=5)
        instance.start()
        first = instance.submit({'kind': 'database'}, 'client-a')
        wait_for(lambda: instance.get(first['id'])['state'] == 'running')
        queued = instance.submit({'kind': 'database'}, 'client-a')
        self.assertEqual(queued['state'], 'queued')
        stopped = instance.cancel(queued['id'], 'client-a')
        self.assertEqual(stopped['state'], 'cancelled')
        self.assertIn('cancelled', stopped['error'])
        time.sleep(0.3)
        self.assertEqual(instance.get(queued['id'])['attempts'], 0, 'a cancelled job ran anyway')
        release.set()

    # ---------- 3. restart recovery ----------
    def test_04_restart_marks_running_jobs_interrupted_and_resumable(self):
        def never(job, report, cancelled):
            raise AssertionError('the new process must not execute the dead job by itself')

        first = self.jobs(runner=never)          # never started: nothing owns its work
        job = first.submit({'kind': 'database'}, 'client-a')
        with self.store.tx() as db:
            db.execute("UPDATE backup_jobs SET state='running', attempts=1, progress=42 "
                       'WHERE id=?', (job['id'],))

        second = self.jobs(runner=simple_runner(self.directory))
        recovered = second.get(job['id'])
        self.assertEqual(recovered['state'], 'interrupted')
        self.assertIn('restart', recovered['error'])
        self.assertIn('attempt 1', recovered['error'])
        self.assertEqual(recovered['progress'], 42, 'the interrupted job lost its progress')

        second.start()
        resumed = second.resume(job['id'], 'client-a')
        # A fast worker may claim (and even finish) the job before this read: what matters is
        # that it left `interrupted` and is being run again, not that it is still queued.
        self.assertIn(resumed['state'], ('queued', 'running', 'succeeded'))
        done = wait_for(lambda: (second.get(job['id'])['state'] == 'succeeded'
                                 and second.get(job['id'])))
        self.assertEqual(done['attempts'], 2)
        progress = [event['progress'] for event in second.events(job['id'])]
        self.assertEqual(progress, sorted(progress), 'a resumed job went backwards')
        self.assertTrue(Path(done['archive']).is_file())

    def test_05_resume_is_refused_when_the_job_is_not_interrupted(self):
        instance = self.jobs(runner=simple_runner(self.directory))
        instance.start()
        done = self.succeeded(instance)
        with self.assertRaises(BridgeError) as refusal:
            instance.resume(done['id'], 'client-a')
        self.assertEqual(refusal.exception.status, 409)
        self.assertIn('job_not_resumable', str(refusal.exception))

    # ---------- 4. signed links ----------
    def test_06_tokens_are_signed_single_use_bound_and_expiring(self):
        clock = [time.time()]
        instance = self.jobs(runner=simple_runner(self.directory), clock=lambda: clock[0],
                             token_ttl=600)
        instance.start()
        done = self.succeeded(instance)
        issued = instance.issue_token(done['id'], 'client-a')
        self.assertEqual(issued['expires_in'], 600)
        self.assertTrue(issued['single_use'])
        self.assertIn('.', issued['token'])

        redeemed = instance.redeem(issued['token'], 'client-a')
        self.assertEqual(redeemed['id'], done['id'])

        with self.assertRaises(BridgeError) as replay:
            instance.redeem(issued['token'], 'client-a')
        self.assertEqual(replay.exception.status, 409)
        self.assertIn('token_already_used', str(replay.exception))

        fresh = instance.issue_token(done['id'], 'client-a')
        with self.assertRaises(BridgeError) as foreign:
            instance.redeem(fresh['token'], 'client-b')
        self.assertEqual(foreign.exception.status, 403)
        self.assertIn('token_client_mismatch', str(foreign.exception))

        tampered = fresh['token'][:-4] + ('aaaa' if not fresh['token'].endswith('aaaa') else 'bbbb')
        with self.assertRaises(BridgeError) as forged:
            instance.redeem(tampered, 'client-a')
        self.assertEqual(forged.exception.status, 403)
        self.assertIn('signature mismatch', str(forged.exception))

        # Ten minutes is a default, not a promise: past its expiry the link is dead.
        late_token = instance.issue_token(done['id'], 'client-a')
        clock[0] += 601
        with self.assertRaises(BridgeError) as late:
            instance.redeem(late_token['token'], 'client-a')
        self.assertEqual(late.exception.status, 410)
        self.assertIn('token_expired', str(late.exception))

    def test_07_a_different_secret_cannot_forge_a_link(self):
        instance = self.jobs(runner=simple_runner(self.directory))
        instance.start()
        done = self.succeeded(instance)
        issued = instance.issue_token(done['id'], 'client-a')
        other = BackupJobs(self.store, secret='y' * 40, root=self.directory / 'other')
        self.instances.append(other)
        with self.assertRaises(BridgeError) as refusal:
            other.redeem(issued['token'], 'client-a')
        self.assertEqual(refusal.exception.status, 403)

    # ---------- 5. retention ----------
    def test_08_retention_expires_archives_but_never_under_a_download(self):
        self.seed([('R-1', 'made-eg', '2026-12-01T09:00:00Z')])
        instance = self.jobs(retention_hours=72)          # the real builder
        instance.start()
        older = self.succeeded(instance)
        newer = self.succeeded(instance)
        older_path = Path(older['archive'])
        newer_path = Path(newer['archive'])
        self.assertTrue(older_path.is_file() and newer_path.is_file())

        # A download of the newest archive is in progress: that file must survive the pass.
        with instance.download_window(newer['id']):
            result = instance.cleanup(now=time.time() + 100 * 3600)
            self.assertIn(newer['id'], result['skipped'])
            self.assertTrue(newer_path.is_file())
            self.assertFalse(older_path.is_file(), 'the expired archive was not deleted')
        self.assertEqual(instance.get(older['id'])['state'], 'expired')
        self.assertIsNotNone(instance.get(older['id'])['expired_at'])
        self.assertTrue(instance.get(older['id'])['result']['sha256'],
                        'the history of a successful job was thrown away with its file')
        # The RC.2-A metadata row must not keep advertising a file retention just deleted.
        with self.store.tx() as db:
            row = db.execute('SELECT state, path FROM backups WHERE id=?',
                             (older['result']['backup_id'],)).fetchone()
        self.assertEqual(row[0], 'expired')
        self.assertIsNone(row[1])

        result = instance.cleanup(now=time.time() + 100 * 3600)
        self.assertIn(newer['id'], result['expired'])
        self.assertFalse(newer_path.is_file())
        self.assertEqual(instance.get(newer['id'])['state'], 'expired')

        # An expired archive is not downloadable and not verifiable, and says why.
        with self.assertRaises(BridgeError) as gone:
            instance.issue_token(newer['id'], 'client-a')
        self.assertEqual(gone.exception.status, 409)
        with self.assertRaises(BridgeError) as unverifiable:
            instance.verify(newer['id'])
        self.assertEqual(unverifiable.exception.status, 409)

    def test_09_a_fresh_archive_is_not_swept(self):
        self.seed([('R-1', 'made-eg', '2026-12-01T09:00:00Z')])
        instance = self.jobs(retention_hours=72)
        instance.start()
        done = self.succeeded(instance)
        result = instance.cleanup()
        self.assertEqual(result['expired'], [])
        self.assertTrue(Path(done['archive']).is_file())

    # ---------- 6. resource limits ----------
    def test_10_concurrency_cap_refuses_with_429(self):
        release = threading.Event()

        def runner(job, report, cancelled):
            report(10, 'snapshot')
            release.wait(20)
            raise Cancelled()

        instance = self.jobs(runner=runner, max_concurrent=1, max_queue=0)
        instance.start()
        try:
            first = instance.submit({'kind': 'database'}, 'client-a')
            wait_for(lambda: instance.get(first['id'])['state'] == 'running')
            with self.assertRaises(BridgeError) as refusal:
                instance.submit({'kind': 'database'}, 'client-a')
            self.assertEqual(refusal.exception.status, 429)
            self.assertIn('backup_busy', str(refusal.exception))
            self.assertIn('1 concurrent and 0 queued', str(refusal.exception))
            self.assertTrue(refusal.exception.retry_after)
        finally:
            release.set()

    # ---------- 7. the archive a job produces ----------
    def test_11_a_job_archive_is_a_verifiable_portable_archive(self):
        """The point of the wiring: a job writes the RC.2-A artifact, not a zip of its own."""
        self.seed([('R-1', 'made-eg', '2026-12-01T09:00:00Z')])
        instance = self.jobs()                            # the real default runner
        instance.start()
        job = self.succeeded(instance)
        self.assertEqual(job['state'], 'succeeded', job['error'])
        archive = Path(job['archive'])

        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
        self.assertIn('checksums.sha256', names)
        self.assertIn('manifest.json', names)
        manifest = manifest_of(archive)
        self.assertEqual(manifest['schema_version'], BACKUP_SCHEMA_VERSION)
        self.assertEqual(manifest['kind'], 'full')
        self.assertEqual(manifest['backup_id'], job['result']['backup_id'])
        self.assertEqual(manifest['counts']['requests'], 1)
        self.assertEqual(manifest['tz'], 'Africa/Cairo')

        # Every member is covered, and every hash matches the bytes it claims.
        listed, actual = checksums(archive), members(archive)
        self.assertEqual(set(listed), set(actual), 'the file list differs from checksums.sha256')
        for name, digest in actual.items():
            self.assertEqual(listed[name], digest, f'{name} does not match its recorded digest')

        # The job row records what was produced, not what was intended.
        self.assertEqual(job['result']['sha256'],
                         hashlib.sha256(archive.read_bytes()).hexdigest())
        self.assertEqual(job['result']['bytes'], archive.stat().st_size)
        self.assertEqual(job['result']['files'], len(actual))
        self.assertEqual(job['result']['schema_version'], BACKUP_SCHEMA_VERSION)
        self.assertEqual(job['result']['manifest']['schema_version'], BACKUP_SCHEMA_VERSION)

        # And the tool's own verifier agrees with the file it serves.
        report = instance.verify(job['id'])
        self.assertTrue(report['ok'], report)
        self.assertTrue(report['checksums_ok'])
        self.assertTrue(report['digest_matches'])
        self.assertEqual(report['schema_version'], BACKUP_SCHEMA_VERSION)
        self.assertEqual(report['manifest_kind'], 'full')
        self.assertEqual(len(report['members']), len(actual))

    def test_12_a_selective_job_exports_only_the_granted_platform(self):
        self.seed([('D-EG', 'made-eg', '2026-12-01T09:00:00Z'),
                   ('D-SA', 'tenders-sa', '2026-12-02T09:00:00Z')])
        instance = self.jobs()
        instance.start()
        scoped = self.succeeded(instance, {'platforms': ['made-eg']})
        self.assertEqual(scoped['state'], 'succeeded', scoped['error'])
        self.assertEqual(scoped['kind'], 'selective')
        manifest = manifest_of(scoped['archive'])
        self.assertEqual(manifest['kind'], 'selective')
        self.assertEqual(manifest['platforms'], ['made-eg'])
        self.assertEqual(manifest['platforms_mode'], 'selected')
        self.assertEqual(manifest['counts']['requests'], 1)
        with zipfile.ZipFile(scoped['archive']) as archive:
            exported = sorted(name for name in archive.namelist()
                              if name.startswith('records/'))
            payload = json.loads(archive.read('records/D-EG.json'))
        self.assertEqual(exported, ['records/D-EG.json'])
        self.assertEqual(payload['record']['reporting']['platformId'], 'made-eg')

        full = self.succeeded(instance, {'kind': 'database'})
        self.assertEqual(full['kind'], 'full')
        full_manifest = manifest_of(full['archive'])
        self.assertEqual(full_manifest['kind'], 'full')
        self.assertEqual(full_manifest['platforms_mode'], 'all')
        self.assertEqual(full_manifest['counts']['requests'], 2)
        with zipfile.ZipFile(full['archive']) as archive:
            exported = sorted(name for name in archive.namelist()
                              if name.startswith('records/'))
        self.assertEqual(exported, ['records/D-EG.json', 'records/D-SA.json'])

    def test_13_a_selective_job_honours_the_cairo_range_and_date_field(self):
        self.seed([('R-NOV', 'made-eg', '2026-11-10T09:00:00Z'),
                   ('R-DEC', 'made-eg', '2026-12-05T09:00:00Z')])
        instance = self.jobs()
        instance.start()
        job = self.succeeded(instance, {'platforms': ['made-eg'], 'date_field': 'received',
                                        'preset': 'custom', 'date_from': '2026-12-01',
                                        'date_to': '2026-12-31'})
        self.assertEqual(job['state'], 'succeeded', job['error'])
        manifest = manifest_of(job['archive'])
        self.assertEqual(manifest['tz'], 'Africa/Cairo')
        self.assertEqual(manifest['date_field'], 'received')
        self.assertEqual(manifest['range']['date_from'], '2026-12-01')
        self.assertEqual(manifest['range']['date_to'], '2026-12-31')
        # Cairo midnight, not UTC midnight: December 1st starts at 2026-11-30T22:00Z.
        self.assertEqual(manifest['range']['start_epoch'], 1796076000)
        self.assertEqual(manifest['range']['end_epoch'], 1798754400)   # 2027-01-01 00:00 Cairo
        self.assertEqual(manifest['counts']['requests'], 1)
        with zipfile.ZipFile(job['archive']) as archive:
            exported = sorted(name for name in archive.namelist()
                              if name.startswith('records/'))
        self.assertEqual(exported, ['records/R-DEC.json'])

    def test_14_an_incremental_references_its_parent_and_its_chain_replays(self):
        self.seed([('R-1', 'made-eg', '2026-12-01T09:00:00Z'),
                   ('R-2', 'tenders-sa', '2026-12-02T09:00:00Z')])
        instance = self.jobs()
        instance.start()
        full = self.succeeded(instance)
        parent_id = full['result']['backup_id']
        self.assertTrue(parent_id)

        self.seed([('R-3', 'made-eg', '2026-12-03T09:00:00Z')])
        with self.store.tx() as db:
            db.execute('DELETE FROM central_drafts WHERE id=?', ('R-2',))

        increment = self.succeeded(instance, {'kind': 'incremental'})
        self.assertEqual(increment['state'], 'succeeded', increment['error'])
        self.assertEqual(increment['kind'], 'incremental')
        result = increment['result']
        self.assertEqual(result['parent_id'], parent_id)
        self.assertEqual(result['chain'], [parent_id, result['backup_id']])
        self.assertEqual(result['deletions'], ['R-2'], 'the deletion was not recorded')
        self.assertEqual(result['counts']['requests'], 1, 'an increment carried unchanged rows')
        manifest = manifest_of(increment['archive'])
        self.assertEqual(manifest['kind'], 'incremental')
        self.assertEqual(manifest['incremental']['parent_id'], parent_id)
        self.assertEqual(manifest['incremental']['depth'], 1)
        self.assertEqual(manifest['incremental']['chain_root'], parent_id)
        self.assertEqual(manifest['incremental']['deletions'], ['R-2'])
        self.assertEqual(manifest['incremental']['added'], ['R-3'])

        # The chain replays to exactly the state the increment claims, from verified parents.
        service = instance.backup_service
        replay = service.replay(result['backup_id'])
        self.assertEqual(replay['state_sha256'], result['replayed_state_sha256'])
        self.assertEqual(sorted(replay['records']), ['R-1', 'R-3'])

    def test_15_an_incremental_without_a_live_parent_is_refused_not_downgraded(self):
        self.seed([('R-1', 'made-eg', '2026-12-01T09:00:00Z')])
        instance = self.jobs()
        with self.assertRaises(BridgeError) as refusal:
            instance.submit({'kind': 'incremental'}, 'client-a')
        self.assertEqual(refusal.exception.status, 409)
        self.assertIn('incremental_requires_live_parent', str(refusal.exception))
        self.assertEqual(instance.list(None), [], 'a refused request inserted a job row')

        # With a parent present the same request is accepted, and it is still an increment.
        instance.start()
        full = self.succeeded(instance)
        self.assertTrue(full['result']['backup_id'])
        queued = instance.submit({'kind': 'incremental'}, 'client-a')
        self.assertEqual(queued['kind'], 'incremental')
        done = wait_for(lambda: (instance.get(queued['id'])['state'] == 'succeeded'
                                 and instance.get(queued['id'])))
        self.assertEqual(done['request']['kind'], 'incremental')
        self.assertEqual(done['result']['kind'], 'incremental')

        # A parent that is not there cannot be named either.
        with self.assertRaises(BridgeError) as unknown:
            instance.submit({'kind': 'incremental', 'parent_id': 'bk-does-not-exist'}, 'client-a')
        self.assertIn(unknown.exception.status, (404, 409))

    def test_16_the_job_request_and_the_archive_agree(self):
        """A request that contradicts itself is refused before a job row exists."""
        self.assertEqual(canonical_request({'platforms': ['tenders-sa']}, ['made-eg', 'tenders-sa']),
                         {'kind': 'selective', 'platforms': ['tenders-sa'], 'attachments': True,
                          'date_field': 'received', 'preset': 'custom',
                          'date_from': '1970-01-01', 'date_to': '2100-01-01',
                          'parent_id': None})
        self.assertEqual(canonical_request({'kind': 'incremental'})['kind'], 'incremental')
        # Listing every platform is the full-database scope, not a way around the owner gate.
        self.assertEqual(sorted(canonical_request({'platforms': ['tenders-sa', 'made-eg']},
                                                  ['made-eg', 'tenders-sa'])['platforms']), [])
        self.assertTrue(is_full_scope({'platforms': None}, ['made-eg']))
        self.assertFalse(is_full_scope({'platforms': ['made-eg']}, ['made-eg', 'tenders-sa']))
        self.assertTrue(is_owner_credential({'kind': 'owner', 'platform_mode': 'all'}))
        self.assertFalse(is_owner_credential({'kind': 'owner', 'platform_mode': 'selected'}))
        self.assertFalse(is_owner_credential({'kind': 'engineer', 'platform_mode': 'all'}))

        refusals = (
            ({'kind': 'everything'}, 'kind must be one of'),
            ({'kind': 'full', 'platforms': ['made-eg']}, 'full_takes_no_platforms'),
            ({'kind': 'selective'}, 'platforms_required'),
            ({'kind': 'incremental', 'platforms': ['made-eg']},
             'incremental_inherits_parent_selection'),
            ({'kind': 'full', 'preset': '7d'}, 'full_backup_has_no_range'),
            ({'platforms': ['made-eg'], 'date_From': '2026-01-01'}, 'unknown fields'),
            ({'platforms': ['made-eg'], 'date_field': 'sent'}, 'unknown_date_field'),
            ({'platforms': ['nowhere']}, 'unknown_platform'),
        )
        for request, message in refusals:
            with self.assertRaises(BridgeError) as refusal:
                canonical_request(request, ['made-eg', 'tenders-sa'])
            self.assertEqual(refusal.exception.status, 422, request)
            self.assertIn(message, str(refusal.exception), request)

    def test_17_a_job_archive_restores_into_a_clean_installation(self):
        """RC.2 acceptance: backup -> (download) -> restore onto an empty store."""
        self.seed([('R-1', 'made-eg', '2026-12-01T09:00:00Z'),
                   ('R-2', 'tenders-sa', '2026-12-02T09:00:00Z')])
        with self.store.tx() as db:
            db.execute('INSERT OR REPLACE INTO suppliers (id,name,country,sectors,categories,'
                       'created_at,platform,visibility) VALUES (?,?,?,?,?,?,?,?)',
                       ('S-1', 'Al Noor Co', 'EG', '[]', '[]', '2026-01-01T00:00:00Z',
                        'made-eg', 'private'))
        instance = self.jobs()
        instance.start()
        job = self.succeeded(instance)
        self.assertEqual(job['state'], 'succeeded', job['error'])

        clean = Path(tempfile.mkdtemp(dir=SCRATCH))
        self.addCleanup(shutil.rmtree, clean, ignore_errors=True)
        target = Store(clean)
        Central(target)
        Attachments(target)
        Directory(target)
        Platforms(target)
        engine = Restore(target)

        with backup_intake.prepare(Path(job['archive']), workdir=clean) as prepared:
            self.assertTrue(prepared.converted)
            self.assertEqual(prepared.report['source']['sha256'], job['result']['sha256'])
            self.assertEqual(prepared.report['source']['backup_id'], job['result']['backup_id'])
            plan = engine.preview(prepared.path)
            self.assertEqual(plan['totals']['create'], 3)
            self.assertEqual(sorted(plan['tables']['requests']['create']), ['R-1', 'R-2'])
            self.assertEqual(plan['conflicts'], [])
            report = engine.execute(prepared.path, confirm=prepared.sha256)

        self.assertEqual(report['counts']['requests'], 2)
        self.assertEqual(report['counts']['suppliers'], 1)
        self.assertTrue(report['report']['integrity_ok'])
        self.assertEqual(report['report']['orphan_count'], 0)
        self.assertEqual(report['report']['unmatched_attachment_count'], 0)
        with target.tx() as db:
            ids = sorted(row[0] for row in db.execute('SELECT id FROM central_drafts'))
            restored = json.loads(db.execute('SELECT payload FROM central_drafts WHERE id=?',
                                             ('R-1',)).fetchone()[0])
            suppliers = sorted(row[0] for row in db.execute('SELECT id FROM suppliers'))
        self.assertEqual(ids, ['R-1', 'R-2'])
        self.assertEqual(suppliers, ['S-1'])
        # A restored record is never pre-approved and never carries a delivery attempt.
        self.assertEqual(restored['status'], 'pending_review')
        self.assertEqual(restored['targets'], [])
        self.assertIsNone(restored['approved_hash'])
        self.assertEqual(restored['delivery'], [])


class BackupJobToolTests(unittest.TestCase):
    """The six tools and GET /backup/download, against a live bridge on loopback."""

    @classmethod
    def setUpClass(cls):
        import uvicorn
        import httpx2
        from ai_bridge.server import create_app
        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.directory = Path(cls.tmp.name)
        cls.sock = socket.socket()
        cls.sock.bind(('127.0.0.1', 0))
        cls.port = cls.sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{cls.port}'
        cls.origin = 'http://127.0.0.1:8788'
        os.environ['RFQ_BACKUP_MAX_CONCURRENT'] = '1'
        os.environ['RFQ_BACKUP_MAX_QUEUE'] = '0'
        os.environ['RFQ_BACKUP_MAX_ARCHIVE_MB'] = '64'
        os.environ['RFQ_BACKUP_RETENTION_HOURS'] = '72'
        cls.app = create_app(cls.directory, cls.port, cls.origin)
        cls.server = uvicorn.Server(uvicorn.Config(cls.app, host='127.0.0.1', port=cls.port,
                                                   access_log=False, log_level='critical'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets': [cls.sock]},
                                      daemon=True)
        cls.thread.start()
        for _ in range(120):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('bridge failed to start')
        cls.store = Store(cls.directory)
        # The connector registry a selective job resolves its platforms against.
        register_platforms(cls.store)
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False, timeout=60)
        link = (cls.directory / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True},
                             headers=cls.headers).status_code == 200
        cls.owner = cls.client('bj-owner', 'owner', mode='all')
        cls.scoped = cls.client('bj-engineer', 'engineer', mode='selected',
                                platforms=['made-in-egypt'])
        cls.powerful = cls.client('bj-powerful-engineer', 'engineer', mode='all')
        with cls.store.tx() as db:
            for ident, platform, day in (('BJ-EG', 'made-eg', '1'), ('BJ-SA', 'tenders-sa', '2')):
                db.execute('INSERT OR REPLACE INTO central_drafts (id, payload) VALUES (?,?)',
                           (ident, json.dumps(record(ident, platform), ensure_ascii=False)))
                # A submitted request is what `received` dates: without the event the record
                # would be excluded from a ranged export, which is right but not what this
                # fixture is about.
                db.execute('INSERT INTO central_events (payload) VALUES (?)',
                           (json.dumps({'id': ident, 'action': 'submitted',
                                        'at': f'2026-12-0{day}T09:00:00Z'}),))

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.sock.close()
        # This class really runs jobs, so the pool really exists: quiesce it before the store's
        # directory is deleted, not after. A daemon worker still inside a snapshot holds a file.
        cls.app.backup_jobs.close()
        delete_scratch(cls.tmp)
        for key in ('RFQ_BACKUP_MAX_CONCURRENT', 'RFQ_BACKUP_MAX_QUEUE',
                    'RFQ_BACKUP_MAX_ARCHIVE_MB', 'RFQ_BACKUP_RETENTION_HOURS'):
            os.environ.pop(key, None)

    # ---------- helpers ----------
    @classmethod
    def client(cls, name, kind, mode=None, platforms=None):
        payload = {'name': name, 'scopes': SCOPES, 'platforms': platforms or [],
                   'expires_in_hours': None, 'kind': kind, 'rate_limit': 5000}
        if mode:
            payload['platform_mode'] = mode
        response = cls.http.post('/api/ai/clients', json=payload, headers=cls.headers)
        assert response.status_code == 200, response.text
        return response.json()

    @classmethod
    def mcp(cls, token, tool, args=None):
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token},
                                          timeout=120) as http:
                async with streamable_http_client(cls.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, args or {})
        return asyncio.run(run())

    def call(self, token, tool, args=None):
        result = self.mcp(token, tool, args)
        text = result.content[0].text if result.content else ''
        payload = None
        if not result.is_error:
            try:
                payload = json.loads(text)
            except ValueError:
                payload = None
        return result, text, payload

    def wait_for_job(self, token, job_id, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            result, text, payload = self.call(token, 'backup_status', {'id': job_id})
            if result.is_error:
                self.fail(text)
            state = payload['job']['state']
            if state in ('succeeded', 'failed', 'cancelled', 'expired'):
                return payload
            time.sleep(0.1)
        self.fail(f'job {job_id} never finished')

    def bearer(self, token):
        import httpx2
        return httpx2.Client(base_url=self.base, follow_redirects=False, timeout=60,
                             headers={'Authorization': 'Bearer ' + token})

    def handle(self, **kwargs):
        """A second BackupJobs over the same store: what a later process or an operator sees."""
        return BackupJobs(self.store, secret=self.store.setting('csrf_secret'), **kwargs)

    def approve(self, token, target='database', params=None):
        requested = self.http.post('/api/ai/approvals', json={
            'tool': 'backup_create', 'target': target,
            'params': params if params is not None else {},
            'reason': 'rc2-b test'}, headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(requested.status_code, 200, requested.text)
        ident = requested.json()['id']
        decided = self.http.post(f'/api/ai/approvals/{ident}/decision',
                                 json={'decision': 'approve'}, headers=self.headers)
        self.assertEqual(decided.status_code, 200, decided.text)
        return ident

    # ---------- 1. platform scope ----------
    def test_01_a_non_owner_cannot_create_an_all_platform_job(self):
        result, text, _ = self.call(self.scoped['token'], 'backup_create', {})
        self.assertTrue(result.is_error, text)
        self.assertIn('backup_owner_only', text)

        result, text, _ = self.call(self.scoped['token'], 'backup_create',
                                    {'platforms': ['tenders-sa']})
        self.assertTrue(result.is_error, text)
        self.assertIn('platform_denied', text)

        # An all-platform grant is still not an owner identity: the full copy stays owner work.
        result, text, _ = self.call(self.powerful['token'], 'backup_create', {})
        self.assertTrue(result.is_error, text)
        self.assertIn('backup_owner_only', text)

        result, text, _ = self.call(self.scoped['token'], 'backup_create',
                                    {'platforms': ['nowhere-at-all']})
        self.assertTrue(result.is_error, text)
        self.assertIn('unknown_platform', text)

        # Nor may a scoped credential continue a chain it cannot see.
        result, text, _ = self.call(self.scoped['token'], 'backup_create',
                                    {'kind': 'incremental'})
        self.assertTrue(result.is_error, text)
        self.assertIn('backup_owner_only', text)

    # ---------- 2. approval ----------
    def test_02_a_full_backup_needs_an_approval_even_for_an_owner_credential(self):
        result, text, _ = self.call(self.owner['token'], 'backup_create', {})
        self.assertTrue(result.is_error, text)
        self.assertIn('approval_required', text)
        self.assertIn('(refused 428)', text)

        # The approval has to name the exact job: a different scope is not the same operation.
        self.approve(self.owner['token'], params={'platforms': ['made-in-egypt']})
        result, text, _ = self.call(self.owner['token'], 'backup_create', {})
        self.assertTrue(result.is_error, text)
        self.assertIn('approval_required', text)

        # Nor is a different kind the same operation.
        self.approve(self.owner['token'], params={'kind': 'incremental'})
        result, text, _ = self.call(self.owner['token'], 'backup_create', {})
        self.assertTrue(result.is_error, text)
        self.assertIn('approval_required', text)

        self.approve(self.owner['token'], params={})
        result, text, payload = self.call(self.owner['token'], 'backup_create', {})
        self.assertFalse(result.is_error, text)
        job_id = payload['job']['id']
        self.assertEqual(payload['job']['kind'], 'full')
        self.assertEqual(payload['limits']['concurrent'], 1)
        finished = self.wait_for_job(self.owner['token'], job_id)['job']
        self.assertEqual(finished['state'], 'succeeded', finished['error'])
        self.assertEqual(finished['progress'], 100)
        self.assertTrue(finished['result']['sha256'])
        self.assertGreater(finished['result']['bytes'], 0)
        self.assertEqual(finished['result']['schema_version'], BACKUP_SCHEMA_VERSION)
        self.assertEqual(finished['result']['manifest']['kind'], 'full')
        self.assertEqual(finished['result']['counts']['requests'], 2)
        type(self).owner_job = job_id

        result, text, verified = self.call(self.owner['token'], 'backup_verify', {'id': job_id})
        self.assertFalse(result.is_error, text)
        self.assertTrue(verified['ok'], verified)
        self.assertTrue(verified['digest_matches'])
        self.assertTrue(verified['checksums_ok'])
        self.assertEqual(verified['schema_version'], BACKUP_SCHEMA_VERSION)

        # A second full backup cannot reuse the approval it spent.
        result, text, _ = self.call(self.owner['token'], 'backup_create', {})
        self.assertTrue(result.is_error, text)
        self.assertIn('approval_required', text)

    # ---------- 3. download link ----------
    def test_03_the_download_link_works_once_and_only_for_its_client(self):
        result, text, link = self.call(self.owner['token'], 'backup_download_link',
                                       {'id': self.owner_job})
        self.assertFalse(result.is_error, text)
        self.assertEqual(link['served_by'], 'engineer-server')
        self.assertTrue(link['single_use'])
        self.assertTrue(link['expires_in'] <= 600)
        self.assertIn('/backup/download?t=', link['url'])

        download = self.bearer(self.owner['token'])
        try:
            first = download.get('/backup/download', params={'t': link['token']})
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.headers.get('x-rfq-sha256'), link['sha256'])
            self.assertEqual(hashlib.sha256(first.content).hexdigest(), link['sha256'])
            with zipfile.ZipFile(io.BytesIO(first.content)) as archive:
                names = archive.namelist()
                self.assertIn('manifest.json', names)
                self.assertIn('checksums.sha256', names)

            replay = download.get('/backup/download', params={'t': link['token']})
            self.assertEqual(replay.status_code, 409, replay.text)
            self.assertIn('token_already_used', replay.text)
        finally:
            download.close()

        # Same archive, a link issued to the owner: another client's credential is refused.
        fresh = self.call(self.owner['token'], 'backup_download_link',
                          {'id': self.owner_job})[2]
        stranger = self.bearer(self.scoped['token'])
        try:
            refused = stranger.get('/backup/download', params={'t': fresh['token']})
            self.assertEqual(refused.status_code, 403, refused.text)
            self.assertIn('token_client_mismatch', refused.text)
        finally:
            stranger.close()

        # A bogus credential is a refusal, not a link.
        anonymous = self.bearer('not-a-credential')
        try:
            self.assertIn(anonymous.get('/backup/download',
                                        params={'t': fresh['token']}).status_code, (401, 403))
        finally:
            anonymous.close()

        # A damaged signature is refused before anything is read from disk.
        damaged = fresh['token'][:-3] + 'zzz'
        owner = self.bearer(self.owner['token'])
        try:
            forged = owner.get('/backup/download', params={'t': damaged})
            self.assertEqual(forged.status_code, 403, forged.text)
        finally:
            owner.close()

    def test_04_an_expired_token_is_410(self):
        handle = self.handle(clock=lambda: time.time() - 3600)
        issued = handle.issue_token(self.owner_job, self.owner['id'])
        # The handle signed a link that was already past its ten minutes by the server's clock.
        download = self.bearer(self.owner['token'])
        try:
            response = download.get('/backup/download', params={'t': issued['token']})
            self.assertEqual(response.status_code, 410, response.text)
            self.assertIn('token_expired', response.text)
        finally:
            download.close()

    def test_05_an_expired_archive_is_410_and_cannot_be_relinked(self):
        result, text, link = self.call(self.owner['token'], 'backup_download_link',
                                       {'id': self.owner_job})
        self.assertFalse(result.is_error, text)
        handle = self.handle()
        swept = handle.cleanup(now=time.time() + 100 * 3600)
        self.assertIn(self.owner_job, swept['expired'])

        download = self.bearer(self.owner['token'])
        try:
            gone = download.get('/backup/download', params={'t': link['token']})
            self.assertEqual(gone.status_code, 410, gone.text)
            self.assertIn('archive_expired', gone.text)
        finally:
            download.close()

        result, text, _ = self.call(self.owner['token'], 'backup_download_link',
                                    {'id': self.owner_job})
        self.assertTrue(result.is_error, text)
        self.assertIn('job_not_downloadable', text)

    # ---------- 4. a scoped job over HTTP ----------
    def test_06_a_scoped_job_exports_only_the_granted_platform(self):
        result, text, payload = self.call(self.scoped['token'], 'backup_create',
                                          {'platforms': ['made-eg']})
        self.assertFalse(result.is_error, text)
        job = self.wait_for_job(self.scoped['token'], payload['job']['id'])['job']
        self.assertEqual(job['state'], 'succeeded', job['error'])
        self.assertEqual(job['request']['kind'], 'selective')
        self.assertEqual(job['request']['platforms'], ['made-eg'])
        manifest = job['result']['manifest']
        self.assertEqual(manifest['kind'], 'selective')
        self.assertEqual(manifest['platforms'], ['made-eg'])
        self.assertEqual(manifest['platforms_mode'], 'selected')
        self.assertEqual(manifest['counts']['requests'], 1)
        self.assertEqual(manifest['schema_version'], BACKUP_SCHEMA_VERSION)

        # The owner's view sees both jobs; the scoped credential sees only its own.
        _, _, owner_view = self.call(self.owner['token'], 'backup_list', {})
        self.assertEqual(owner_view['view'], 'all')
        self.assertTrue(len(owner_view['items']) >= 2)
        _, _, own_view = self.call(self.scoped['token'], 'backup_list', {})
        self.assertEqual(own_view['view'], 'own')
        self.assertEqual({item['client_id'] for item in own_view['items']},
                         {self.scoped['id']})

        # Another client cannot read this job's history.
        result, text, _ = self.call(self.powerful['token'], 'backup_status',
                                    {'id': job['id']})
        self.assertTrue(result.is_error, text)
        self.assertIn('not_job_owner', text)

    # ---------- 5. limits ----------
    def test_07_the_concurrency_cap_answers_429(self):
        release = threading.Event()

        def runner(job, report, cancelled):
            report(5, 'snapshot')
            release.wait(30)
            raise Cancelled()

        handle = self.handle(runner=runner, max_concurrent=1, max_queue=0)
        handle.start()
        # Two pools read this store: `handle`, and the application's own worker (this class keeps
        # a live bridge). A claim is first-come, so the app's worker could take `busy` and finish
        # it before `handle` ever sees it running, and then there is no job left to be refused.
        # The cap under test is about the job row, not about which pool runs it, so the app's pool
        # is quiesced for the duration and restarted afterwards - the same "shared store" fact
        # this test already waits out at the end.
        app_pool = self.app.backup_jobs
        app_pool.stop(10)
        try:
            busy = handle.submit({'kind': 'platforms', 'platforms': ['made-eg']}, 'elsewhere')
            wait_for(lambda: handle.get(busy['id'])['state'] == 'running')
            result, text, _ = self.call(self.scoped['token'], 'backup_create',
                                        {'platforms': ['made-eg']})
            self.assertTrue(result.is_error, text)
            self.assertIn('backup_busy', text)
            self.assertIn('(refused 429)', text)
        finally:
            release.set()
            handle.stop(5)
            app_pool.start(app_pool.maintenance_seconds)
            # The server's own worker shares this store and may have claimed `busy` before it was
            # quiesced; wait for the row to settle so the next test is not refused for a job
            # nobody is waiting for.
            wait_until_idle(self.store)

    def test_08_a_credential_without_the_scope_is_refused(self):
        payload = {'name': 'bj-narrow-r', 'scopes': ['mcp.access', 'backup.read'],
                   'platforms': ['made-in-egypt'], 'expires_in_hours': None,
                   'kind': 'reporting', 'rate_limit': 5000, 'platform_mode': 'selected'}
        response = self.http.post('/api/ai/clients', json=payload, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        reader = response.json()
        result, text, _ = self.call(reader['token'], 'backup_create',
                                    {'platforms': ['made-eg']})
        self.assertTrue(result.is_error, text)
        self.assertIn('Missing scope backup.create', text)
        # Reading is allowed with backup.read alone.
        result, text, payload = self.call(reader['token'], 'backup_list', {})
        self.assertFalse(result.is_error, text)

    # ---------- 6. the kind is honoured ----------
    def test_09_the_bridge_honours_the_kind_it_was_asked_for(self):
        """RC.2-E's defect: `backup_create` ignored `kind` and filed a full copy as one."""
        # A chain of this test's own: an earlier case expires the owner's other archive.
        wait_until_idle(self.store)
        self.approve(self.owner['token'], params={'kind': 'full'})
        result, text, payload = self.call(self.owner['token'], 'backup_create', {'kind': 'full'})
        self.assertFalse(result.is_error, text)
        full = self.wait_for_job(self.owner['token'], payload['job']['id'])['job']
        self.assertEqual(full['state'], 'succeeded', full['error'])
        self.assertEqual(full['request']['kind'], 'full')
        self.assertEqual(full['result']['kind'], 'full')

        self.approve(self.owner['token'], params={'kind': 'incremental'})
        result, text, payload = self.call(self.owner['token'], 'backup_create',
                                          {'kind': 'incremental', 'include_attachments': True})
        self.assertFalse(result.is_error, text)
        self.assertEqual(payload['job']['kind'], 'incremental')
        self.assertEqual(payload['job']['request']['kind'], 'incremental')
        finished = self.wait_for_job(self.owner['token'], payload['job']['id'])['job']
        self.assertEqual(finished['state'], 'succeeded', finished['error'])
        self.assertEqual(finished['request']['kind'], 'incremental')
        self.assertEqual(finished['result']['kind'], 'incremental')
        self.assertEqual(finished['result']['parent_id'], full['result']['backup_id'])
        self.assertEqual(finished['result']['chain'],
                         [full['result']['backup_id'], finished['result']['backup_id']])
        self.assertEqual(finished['result']['manifest']['kind'], 'incremental')
        # Nothing changed since the parent, so the increment is empty rather than a full copy.
        self.assertEqual(finished['result']['counts']['requests'], 0)
        self.assertEqual(finished['result']['counts']['selected_records'], 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
