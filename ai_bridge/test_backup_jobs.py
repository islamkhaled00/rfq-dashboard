"""RC.2-B: persistent asynchronous backup jobs.

Two layers, both synthetic and both offline:

* **The job system itself** - a real SQLite store in a temporary directory, a scripted runner
  and the real worker pool. Cancellation, restart recovery, progress monotonicity, token
  expiry, single use, client binding, retention and the concurrency cap are all observed on
  stored rows and real files, never on a mock.
* **The tools and the download route** - a live bridge over loopback, with real credentials,
  exactly like the approvals suite: a refusal is the server's own status, and an allowed call
  is a real archive that can be streamed back.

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

from ai_bridge.store import BridgeError, Store
from ai_bridge.central import Central
from ai_bridge.attachments import Attachments
from ai_bridge.directory import Directory
from ai_bridge.backup_jobs import (BackupJobs, Cancelled, canonical_request, is_full_scope,
                                   is_owner_credential)

SCOPES = ['mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update',
          'attachments.read', 'attachments.write', 'suppliers.read', 'quotations.read',
          'data.export', 'platforms.read', 'audit.read',
          'backup.create', 'backup.read', 'backup.verify', 'backup.download']


def wait_for(predicate, timeout=20, interval=0.02):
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


class BackupJobSystemTests(unittest.TestCase):
    """The store, the worker pool, the tokens and the retention pass, without HTTP."""

    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.directory = Path(self._tmp.name)
        self.store = Store(self.directory)
        self.store.set_setting('csrf_secret', 'unit-secret-' + 'x' * 32)
        Central(self.store)
        Attachments(self.store)
        Directory(self.store)
        self.instances = []

    def tearDown(self):
        for instance in self.instances:
            instance.stop(2)
        self._tmp.cleanup()

    # ---------- helpers ----------
    def jobs(self, runner=None, **kwargs):
        instance = BackupJobs(self.store, secret=self.store.setting('csrf_secret'),
                              runner=runner, **kwargs)
        self.instances.append(instance)
        return instance

    def drafts(self, entries):
        with self.store.tx() as db:
            for ident, platform in entries:
                db.execute('INSERT OR REPLACE INTO central_drafts (id, payload) VALUES (?,?)',
                           (ident, json.dumps({'id': ident,
                                               'reporting': {'platformId': platform},
                                               'title': {'ar': 'عنوان', 'en': 'title'}})))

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
        instance = self.jobs(runner=simple_runner(self.directory), retention_hours=72)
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
        instance = self.jobs(runner=simple_runner(self.directory), retention_hours=72)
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

    # ---------- 7. scope of the archive ----------
    def test_11_a_platform_scoped_archive_holds_only_granted_rows(self):
        self.drafts([('D-EG', 'made-eg'), ('D-SA', 'tenders-sa')])
        instance = self.jobs(runner=None)          # the real snapshot writer
        instance.start()
        scoped = self.succeeded(instance, {'kind': 'platforms', 'platforms': ['made-eg']})
        self.assertEqual(scoped['state'], 'succeeded', scoped['error'])
        manifest = scoped['result']['manifest']
        self.assertEqual(manifest['scope'], {'mode': 'platforms', 'platforms': ['made-eg']})
        self.assertIn('clients', manifest['excluded_tables'])
        extracted = self.directory / 'scoped'
        extracted.mkdir(exist_ok=True)
        with zipfile.ZipFile(scoped['archive']) as archive:
            archive.extract('rfq.sqlite3', extracted)
        connection = sqlite3.connect(str(extracted / 'rfq.sqlite3'))
        try:
            ids = [row[0] for row in connection.execute('SELECT id FROM central_drafts')]
        finally:
            connection.close()
        self.assertEqual(ids, ['D-EG'], 'a scoped archive leaked another tenant')

        full = self.succeeded(instance, {'kind': 'database'})
        extracted_full = self.directory / 'full'
        extracted_full.mkdir(exist_ok=True)
        with zipfile.ZipFile(full['archive']) as archive:
            archive.extract('rfq.sqlite3', extracted_full)
        connection = sqlite3.connect(str(extracted_full / 'rfq.sqlite3'))
        try:
            ids = sorted(row[0] for row in connection.execute('SELECT id FROM central_drafts'))
        finally:
            connection.close()
        self.assertEqual(ids, ['D-EG', 'D-SA'])
        self.assertEqual(full['result']['manifest']['scope']['mode'], 'full')

    def test_12_request_normalisation_and_owner_identity(self):
        self.assertEqual(canonical_request({'platforms': ['tenders-sa']}, ['made-eg', 'tenders-sa']),
                         {'kind': 'platforms', 'platforms': ['tenders-sa'], 'attachments': True})
        # Listing every platform is the full-database scope, not a way around the owner gate.
        self.assertEqual(sorted(canonical_request({'platforms': ['tenders-sa', 'made-eg']},
                                                  ['made-eg', 'tenders-sa'])['platforms']), [])
        self.assertTrue(is_full_scope({'platforms': None}, ['made-eg']))
        self.assertFalse(is_full_scope({'platforms': ['made-eg']}, ['made-eg', 'tenders-sa']))
        with self.assertRaises(BridgeError) as unknown:
            canonical_request({'platforms': ['nowhere']}, ['made-eg'])
        self.assertEqual(unknown.exception.status, 422)
        self.assertIn('unknown_platform', str(unknown.exception))
        with self.assertRaises(BridgeError):
            canonical_request({'kind': 'everything'}, ['made-eg'])
        self.assertTrue(is_owner_credential({'kind': 'owner', 'platform_mode': 'all'}))
        self.assertFalse(is_owner_credential({'kind': 'owner', 'platform_mode': 'selected'}))
        self.assertFalse(is_owner_credential({'kind': 'engineer', 'platform_mode': 'all'}))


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
        for item in (('BJ-EG', 'made-eg'), ('BJ-SA', 'tenders-sa')):
            with cls.store.tx() as db:
                db.execute('INSERT OR REPLACE INTO central_drafts (id, payload) VALUES (?,?)',
                           (item[0], json.dumps({'id': item[0],
                                                 'reporting': {'platformId': item[1]},
                                                 'title': {'ar': 'ع', 'en': 't'}})))

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.sock.close()
        cls.tmp.cleanup()  # a daemon worker may still hold a file on Windows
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

        self.approve(self.owner['token'], params={})
        result, text, payload = self.call(self.owner['token'], 'backup_create', {})
        self.assertFalse(result.is_error, text)
        job_id = payload['job']['id']
        self.assertEqual(payload['job']['kind'], 'database')
        self.assertEqual(payload['limits']['concurrent'], 1)
        finished = self.wait_for_job(self.owner['token'], job_id)['job']
        self.assertEqual(finished['state'], 'succeeded', finished['error'])
        self.assertEqual(finished['progress'], 100)
        self.assertTrue(finished['result']['sha256'])
        self.assertGreater(finished['result']['bytes'], 0)
        type(self).owner_job = job_id

        result, text, verified = self.call(self.owner['token'], 'backup_verify', {'id': job_id})
        self.assertFalse(result.is_error, text)
        self.assertTrue(verified['ok'], verified)
        self.assertTrue(verified['digest_matches'])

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
                self.assertIn('manifest.json', archive.namelist())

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
        self.assertEqual(job['request']['kind'], 'platforms')
        self.assertEqual(job['request']['platforms'], ['made-eg'])
        manifest = job['result']['manifest']
        self.assertEqual(manifest['scope'], {'mode': 'platforms', 'platforms': ['made-eg']})
        self.assertIn('clients', manifest['excluded_tables'])
        self.assertEqual(manifest['counts']['central_drafts'], 1)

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


if __name__ == '__main__':
    unittest.main(verbosity=2)
