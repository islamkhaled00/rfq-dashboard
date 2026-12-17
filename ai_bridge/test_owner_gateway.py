"""Beta.2 P0-2: backend-to-Worker integration against real workerd + local D1.

This is not a mocked verification test. It starts the actual Cloudflare Worker through
`wrangler dev` (workerd) with a fresh local D1, starts the real bridge pointed at it, and
exercises the decisions end to end:

* API-key authorization through the Worker (allow, scope denial, platform denial);
* platform grants coming from the Worker, not from local SQLite;
* immediate revocation;
* the global kill switch, and emergency recovery while it is active;
* the Worker refusing a replayed request id;
* the service credential being distinct from the Owner Master token;
* fail-closed behaviour when the Worker is gone.

If the Worker toolchain is absent the test skips - unless RFQ_REQUIRE_WORKER=1 (set by
tools/run-acceptance.sh), in which case it fails, so "not run" can never read as "passed".
"""
import asyncio
import base64
import hashlib
import hmac as hmaclib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_DIR = ROOT / 'owner-gateway'
WRANGLER = GATEWAY_DIR / 'node_modules' / 'wrangler' / 'bin' / 'wrangler.js'
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'


def local_d1(args, env, attempts=4):
    """Run one local-only wrangler D1 command, tolerating a momentarily locked database.

    ``workerd`` can still be releasing the SQLite file of the previous command when the next one
    starts, which shows up as ``SQLITE_BUSY: database is locked``. Both commands used here are
    idempotent (``CREATE TABLE IF NOT EXISTS`` and versioned migrations), so retrying is safe; a
    genuine failure still surfaces with the tool's own output.
    """
    result = None
    for attempt in range(attempts):
        result = subprocess.run(['node', str(WRANGLER), *args], cwd=GATEWAY_DIR, env=env,
                                capture_output=True, text=True)
        if result.returncode == 0:
            return result
        combined = (result.stdout + result.stderr).lower()
        if 'sqlite_busy' not in combined and 'database is locked' not in combined:
            return result
        time.sleep(2 * (attempt + 1))
    return result


def d1_database_name():
    """The database name the owner actually configured, so the gate never assumes one.

    The owner deploys with his own D1; `wrangler.toml` is his file and this test must work with
    whatever name it declares.
    """
    config = (GATEWAY_DIR / 'wrangler.toml').read_text(encoding='utf-8')
    match = re.search(r'^\s*database_name\s*=\s*"([^"]+)"', config, re.MULTILINE)
    if not match:
        raise AssertionError('wrangler.toml declares no [[d1_databases]] database_name')
    return match.group(1)


def free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def http_json(url, method='GET', payload=None, headers=None, timeout=5):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method,
                                     headers={'content-type': 'application/json', **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            return response.status, (json.loads(body) if body else None)
    except urllib.error.HTTPError as failure:
        try:
            body = failure.read()
        finally:
            failure.close()
        try:
            return failure.code, json.loads(body)
        except ValueError:
            return failure.code, {'raw': body[:200].decode('utf-8', 'replace')}


def record(ident, target, title='Synthetic RFQ'):
    return {
        'id': ident,
        'title': {'ar': title, 'en': title},
        'company': {'ar': 'شركة', 'en': 'Company'},
        'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف', 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
        'reporting': {'platformId': target, 'reference': 'P-' + ident},
        'offers': [], 'activity': [],
    }


def text(result):
    return result.content[0].text if result.content else ''


def payload(result):
    return result.structured_content or json.loads(result.content[0].text)


def mint(signing_key, client_id, ttl=3600, jti=None, fam='api', exp=None, signature=None):
    """Forge a token exactly the way the Worker signs one, so a test can vary one claim.

    Everything else stays genuine: the signature really is this run's key, so a refusal is the
    Worker's credential policy and never a decoding accident.
    """
    exp = int(time.time()) + ttl if exp is None else int(exp)
    jti = jti if jti is not None else 'j_' + base64.urlsafe_b64encode(os.urandom(9)).decode().rstrip('=')
    claim = f'{client_id}.{exp}.{jti}.{fam}'
    signature = signature or base64.urlsafe_b64encode(
        hmaclib.new(signing_key.encode(), claim.encode(), hashlib.sha256).digest()).decode().rstrip('=')
    return f'{claim}.{signature}'


class WorkerIntegrationTests(unittest.TestCase):
    worker = None
    worker_log = None
    gateway_id = None

    @classmethod
    def setUpClass(cls):
        if not WRANGLER.exists():
            if os.environ.get('RFQ_REQUIRE_WORKER') == '1':
                raise AssertionError('RFQ_REQUIRE_WORKER=1 but wrangler is not installed in '
                                     'owner-gateway/node_modules - the Worker gate did not run')
            raise unittest.SkipTest('wrangler is not installed in owner-gateway/node_modules')
        import uvicorn
        import httpx2
        from ai_bridge.server import create_app

        cls.owner_token = 'own_' + os.urandom(18).hex()
        cls.signing_key = os.urandom(24).hex()
        cls.verify_secret = os.urandom(24).hex()
        # RC.2-D's console calls the bridge server-to-server with its own credential; both
        # sides must hold the same value or the modules answer 503 and the page cannot load
        # its two panels. It is deliberately neither the owner token nor the verify secret.
        cls.service_key = os.urandom(24).hex()
        cls.worker_port = free_port()
        cls.worker_base = f'http://127.0.0.1:{cls.worker_port}'
        cls.bridge_port = free_port()
        cls.bridge_base = f'http://127.0.0.1:{cls.bridge_port}'

        # Secrets are passed as CLI vars so this test never reads or rewrites the developer's own
        # .dev.vars file.
        cls.worker_vars = ['--var', f'OWNER_TOKEN:{cls.owner_token}',
                           '--var', f'SIGNING_KEY:{cls.signing_key}',
                           '--var', f'VERIFY_SECRET:{cls.verify_secret}',
                           '--var', f'OWNER_SERVICE_KEY:{cls.service_key}',
                           '--var', f'BRIDGE_ORIGIN:{cls.bridge_base}']

        shutil.rmtree(GATEWAY_DIR / '.wrangler' / 'state', ignore_errors=True)
        env = {**os.environ, 'CI': '1', 'WRANGLER_SEND_METRICS': 'false'}
        cls.worker_log = tempfile.TemporaryFile()
        cls.db_name = d1_database_name()
        schema = local_d1(['d1', 'execute', cls.db_name, '--local', '--file', 'schema.sql'], env)
        if schema.returncode != 0:
            cls.tearDownClass()
            raise RuntimeError('schema could not be applied: ' + schema.stderr[-400:])
        # A fresh database is the deployment that was installed before RC.1: schema.sql plus the
        # versioned migrations the owner applies. Without this the clients table has no
        # token_jti column and every credential test would be measuring an unmigrated schema.
        migrate = local_d1(['d1', 'migrations', 'apply', cls.db_name, '--local'], env)
        if migrate.returncode != 0:
            cls.tearDownClass()
            raise RuntimeError('migrations could not be applied: '
                               + (migrate.stdout[-300:] + migrate.stderr[-300:]))
        cls.worker = subprocess.Popen(
            ['node', str(WRANGLER), 'dev', '--port', str(cls.worker_port), '--ip', '127.0.0.1']
            + cls.worker_vars,
            cwd=GATEWAY_DIR, env=env, stdout=cls.worker_log, stderr=subprocess.STDOUT)
        for _ in range(120):
            try:
                status, data = http_json(cls.worker_base + '/health', timeout=2)
                if status == 200 and data.get('ok'):
                    break
            except Exception:
                pass
            if cls.worker.poll() is not None:
                cls.tearDownClass()
                raise RuntimeError('wrangler dev exited before becoming ready')
            time.sleep(1)
        else:
            cls.tearDownClass()
            raise RuntimeError('wrangler dev did not become ready on ' + cls.worker_base)

        # Bridge in authoritative mode, pointed at the real local Worker.
        cls.origin = 'http://127.0.0.1:8788'
        cls._env_backup = {key: os.environ.get(key) for key in (
            'OWNER_GATEWAY_URL', 'OWNER_GATEWAY_VERIFY_SECRET', 'OWNER_GATEWAY_REQUIRED',
            'OWNER_GATEWAY_TIMEOUT_MS', 'APP_ENV', 'OWNER_TOKEN', 'OWNER_SERVICE_KEY')}
        os.environ.update({
            'OWNER_GATEWAY_URL': cls.worker_base,
            'OWNER_GATEWAY_VERIFY_SECRET': cls.verify_secret,
            'OWNER_GATEWAY_REQUIRED': '1',
            'OWNER_GATEWAY_TIMEOUT_MS': '3000',
            'APP_ENV': 'development',
            'OWNER_SERVICE_KEY': cls.service_key,
        })
        os.environ.pop('OWNER_TOKEN', None)
        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.app = create_app(Path(cls.tmp.name), cls.bridge_port, cls.origin)
        cls.server = uvicorn.Server(uvicorn.Config(cls.app, host='127.0.0.1', port=cls.bridge_port,
                                                   access_log=False, log_level='critical'))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('bridge failed to start')

        cls.http = httpx2.Client(base_url=cls.bridge_base, follow_redirects=False)
        link = (Path(cls.tmp.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True},
                             headers=cls.headers).status_code == 200

        status = cls.http.get('/api/ai/status').json()
        if status.get('authorization', {}).get('mode') != 'authoritative':
            raise RuntimeError('bridge did not enter authoritative mode: ' + json.dumps(status.get('authorization')))

        # Two synthetic drafts from different publication targets, created by the owner.
        for item in (record('GW-EG-1', 'made-eg', 'Egypt RFQ'), record('GW-SA-1', 'tenders-sa', 'Saudi RFQ')):
            created = cls.http.post('/api/ai/central/draft', json={'record': item, 'revision': 0},
                                    headers=cls.headers)
            assert created.status_code == 200, created.text

        # The console's credential form is a picker filled from the bridge's platform registry
        # (`GET /v1/owner/platforms` -> `GET /api/ai/platforms`), never from a hardcoded list,
        # so the registry has to carry the two synthetic targets this suite grants. Without it
        # the picker has no options and the browser checks cannot create a scoped client.
        for ident, label in (('made-eg', 'Made in Egypt'), ('tenders-sa', 'Tenders Saudi Arabia')):
            registered = cls.http.post('/api/ai/platforms', headers=cls.headers, json={
                'id': ident, 'name': label, 'api_base': f'https://{ident}.example.com',
                'auth_method': 'api_key', 'capabilities': ['list', 'read'], 'site_url': ''})
            assert registered.status_code == 200, registered.text

    @classmethod
    def tearDownClass(cls):
        try:
            if getattr(cls, 'http', None):
                cls.http.close()
        finally:
            if getattr(cls, 'server', None):
                cls.server.should_exit = True
                cls.thread.join(10)
            if getattr(cls, 'worker', None) and cls.worker.poll() is None:
                cls.worker.terminate()
                try:
                    cls.worker.wait(15)
                except subprocess.TimeoutExpired:
                    cls.worker.kill()
            if getattr(cls, 'worker_log', None):
                cls.worker_log.close()
            dev_vars = GATEWAY_DIR / '.dev.vars'
            for key, value in getattr(cls, '_env_backup', {}).items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            if getattr(cls, 'tmp', None):
                # The backup runner is app-owned: close it before the data directory goes away.
                if getattr(cls, 'app', None) is not None:
                    cls.app.backup_jobs.close()
                cls.tmp.cleanup()

    # ---------- helpers ----------
    def worker_client(self, name, scopes, platforms, mode):
        status, data = http_json(self.worker_base + '/v1/clients', 'POST', {
            'name': name, 'kind': 'chatgpt', 'scopes': scopes, 'platforms': platforms,
            'platform_mode': mode, 'expires_in_hours': None, 'rate_limit': 120,
        }, headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(status, 201, data)
        return data

    def mcp(self, token, tool, arguments=None):
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                async with streamable_http_client(self.bridge_base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, arguments or {})
        return asyncio.run(run())

    # ---------- the decisions ----------
    def test_01_worker_issues_and_bridge_obeys_the_decision(self):
        created = self.worker_client('gw-eg', ['mcp.access', 'rfq.read'], ['made-eg'], 'selected')
        self.assertEqual(created['platform_mode'], 'selected')
        self.assertEqual(created['platforms'], ['made-eg'])
        listing = payload(self.mcp(created['token'], 'list_rfqs'))
        self.assertEqual([item['id'] for item in listing['items']], ['GW-EG-1'])
        self.assertEqual(listing['scope']['mode'], 'selected')
        self.assertTrue(listing['scope']['restricted'])
        denied = self.mcp(created['token'], 'get_rfq', {'id': 'GW-SA-1'})
        self.assertTrue(denied.is_error)
        # The refusal is the Worker's, for this exact record's platform.
        self.assertIn('platform_access_denied', text(denied))
        self.assertFalse(self.mcp(created['token'], 'get_rfq', {'id': 'GW-EG-1'}).is_error)

    def test_02_authoritative_scope_and_platform_denials_come_from_the_worker(self):
        reader = self.worker_client('gw-sa', ['mcp.access', 'rfq.read'], ['tenders-sa'], 'selected')
        listing = payload(self.mcp(reader['token'], 'list_rfqs'))
        self.assertEqual([item['id'] for item in listing['items']], ['GW-SA-1'])
        # A local SQLite row with the same shape must not change anything: the Worker is the
        # only authority in this mode.
        local_response = self.http.post('/api/ai/clients', json={
            'name': 'local-ignored', 'scopes': ['mcp.access', 'rfq.read'], 'platforms': [],
            'platform_mode': 'all', 'expires_in_hours': None, 'kind': 'engineer', 'rate_limit': 120,
        }, headers=self.headers)
        self.assertEqual(local_response.status_code, 200, local_response.text)
        local = local_response.json()
        denied = self.mcp(local['token'], 'list_rfqs')
        self.assertTrue(denied.is_error)
        self.assertIn('invalid_token', text(denied))

        no_scope = self.worker_client('gw-noscope', ['mcp.access', 'rfq.read'], ['made-eg'], 'selected')
        forbidden = self.mcp(no_scope['token'], 'create_rfq', {'record': record('GW-NEW-1', 'made-eg')})
        self.assertTrue(forbidden.is_error)
        self.assertIn('missing_scope', text(forbidden))

        empty = self.worker_client('gw-empty', ['mcp.access', 'rfq.read'], [], 'none')
        empty_list = payload(self.mcp(empty['token'], 'list_rfqs'))
        self.assertEqual(empty_list['items'], [])
        self.assertEqual(empty_list['scope']['mode'], 'none')

    def test_03_revocation_is_immediate(self):
        created = self.worker_client('gw-revoke', ['mcp.access', 'rfq.read'], ['made-eg'], 'selected')
        self.assertFalse(self.mcp(created['token'], 'list_rfqs').is_error)
        status, data = http_json(self.worker_base + '/v1/clients/' + created['id'] + '/revoke', 'POST', {},
                                 headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(status, 200, data)
        denied = self.mcp(created['token'], 'list_rfqs')
        self.assertTrue(denied.is_error)
        self.assertIn('revoked_or_disabled', text(denied))

    def test_04_kill_switch_then_emergency_recovery(self):
        created = self.worker_client('gw-kill', ['mcp.access', 'rfq.read'], ['made-eg'], 'selected')
        status, _ = http_json(self.worker_base + '/v1/controls', 'POST',
                              {'key': 'kill_switch', 'value': True},
                              headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(status, 200)
        blocked = self.mcp(created['token'], 'list_rfqs')
        self.assertTrue(blocked.is_error)
        self.assertIn('kill_switch_active', text(blocked))
        # Recovery stays reachable while the switch is on, and is single-use.
        status, recovery = http_json(self.worker_base + '/v1/recovery', 'POST', {},
                                     headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(status, 200, recovery)
        status, recovered = http_json(self.worker_base + '/v1/recover', 'POST',
                                      {'code': recovery['code']})
        self.assertEqual(status, 200, recovered)
        self.assertEqual(recovered['controls']['kill_switch'], False)
        status, replay = http_json(self.worker_base + '/v1/recover', 'POST',
                                   {'code': recovery['code']})
        self.assertEqual(status, 401, replay)
        self.assertFalse(self.mcp(created['token'], 'list_rfqs').is_error)

    def test_05_service_credential_is_not_the_owner_token(self):
        status, _ = http_json(self.worker_base + '/v1/authorize', 'POST', {'request_id': 'x'})
        self.assertEqual(status, 401)
        status, _ = http_json(self.worker_base + '/v1/authorize', 'POST',
                              {'request_id': 'a' * 32, 'nonce': 'b' * 32},
                              headers={'x-service-key': self.owner_token})
        self.assertEqual(status, 401)
        status, body = http_json(self.worker_base + '/v1/authorize', 'POST',
                                 {'request_id': 'a' * 32, 'nonce': 'b' * 32},
                                 headers={'x-service-key': self.verify_secret})
        self.assertEqual(status, 422, body)
        # The service key cannot perform owner administration.
        status, _ = http_json(self.worker_base + '/v1/controls', 'GET', None,
                              headers={'x-service-key': self.verify_secret})
        self.assertEqual(status, 401)

    def test_10_shared_rate_limiter_counts_in_the_worker_store(self):
        """The same key throttles across callers because the count lives in D1, not in a process."""
        key = f'qa-{int(time.time() * 1000)}'
        limit, window = 2, 60
        first = http_json(f'{self.worker_base}/v1/ratelimit', 'POST',
                          {'key': key, 'limit': limit, 'window': window},
                          headers={'x-service-key': self.verify_secret})
        self.assertEqual(first[0], 200, first[1])
        self.assertTrue(first[1]['allowed'], first[1])
        second = http_json(f'{self.worker_base}/v1/ratelimit', 'POST',
                           {'key': key, 'limit': limit, 'window': window},
                           headers={'x-service-key': self.verify_secret})
        self.assertTrue(second[1]['allowed'], second[1])
        third = http_json(f'{self.worker_base}/v1/ratelimit', 'POST',
                          {'key': key, 'limit': limit, 'window': window},
                          headers={'x-service-key': self.verify_secret})
        self.assertEqual(third[0], 200, third[1])
        self.assertFalse(third[1]['allowed'], third[1])
        self.assertEqual(third[1]['limit'], limit)
        self.assertGreaterEqual(third[1]['retry_after'], 1)
        # The service credential is required; an unauthenticated caller is refused outright.
        anonymous = http_json(f'{self.worker_base}/v1/ratelimit', 'POST',
                              {'key': key, 'limit': limit, 'window': window})
        self.assertEqual(anonymous[0], 401, anonymous[1])

    # ---------- B1: approvals belong to the gateway, not to the backend ----------
    def _approval_client(self):
        return self.worker_client('approval-agent',
                                  ['mcp.access', 'rfq.create', 'rfq.read', 'rfq.delete',
                                   'rfq.approve'], [], 'all')

    def _record(self, ident='APR-1'):
        return {'id': ident, 'title': {'ar': 'طلب', 'en': 'Request'},
                'company': {'ar': 'شركة', 'en': 'Company'}, 'sector': {'ar': 'قطاع', 'en': 'Sector'},
                'description': {'ar': 'وصف', 'en': 'Description'},
                'location': {'ar': 'مصر', 'en': 'Egypt'}, 'platform': 'supply', 'status': 'draft',
                'expiry': '2027-12-31', 'reference': 'REF-APR',
                'reporting': {'platformId': 'made-eg', 'reference': 'P-APR'},
                'offers': [], 'activity': []}

    def test_11_backend_and_service_credentials_cannot_approve(self):
        client = self._approval_client()
        created = http_json(self.bridge_base + '/api/ai/approvals', 'POST', {
            'tool': 'delete_rfq', 'target': 'APR-1', 'params': {'id': 'APR-1'}, 'reason': 'qa'},
            headers={'Authorization': 'Bearer ' + client['token']})
        self.assertEqual(created[0], 200, created[1])
        self.assertEqual(created[1]['authority'], 'owner_gateway')
        ident = created[1]['id']

        # 1. The backend service credential cannot decide, at the Worker.
        service = http_json(self.worker_base + '/v1/owner/approvals/decide', 'POST',
                            {'id': ident, 'decision': 'approve'},
                            headers={'x-service-key': self.verify_secret})
        self.assertEqual(service[0], 401, service[1])

        # 2. The bridge refuses to decide locally while authoritative.
        local = http_json(self.bridge_base + '/api/ai/approvals/' + ident + '/decision', 'POST',
                          {'decision': 'approve'}, headers={'Origin': 'http://127.0.0.1:8788',
                                                            'X-RFQ-Review': '1'})
        self.assertIn(local[0], (401, 403), local[1])

        # 3. A fabricated identifier never verifies.
        fake = http_json(self.worker_base + '/v1/approvals/verify', 'POST',
                         {'id': 'not-a-real-approval', 'client_id': client['id'],
                          'tool': 'delete_rfq', 'target': 'APR-1', 'params_hash': 'x'},
                         headers={'x-service-key': self.verify_secret})
        self.assertEqual(fake[0], 403, fake[1])

    def test_12_owner_approval_at_the_gateway_unlocks_exactly_one_execution(self):
        client = self._approval_client()
        created = http_json(self.bridge_base + '/api/ai/approvals', 'POST', {
            'tool': 'delete_rfq', 'target': 'APR-1', 'params': {'id': 'APR-1'}, 'reason': 'qa'},
            headers={'Authorization': 'Bearer ' + client['token']})
        self.assertEqual(created[0], 200, created[1])
        ident = created[1]['id']

        # Not granted yet: the operation is refused with the approval requirement.
        seeded = self.mcp(client['token'], 'create_rfq', {'record': self._record()})
        self.assertFalse(seeded.is_error, seeded.content)
        before = self.mcp(client['token'], 'delete_rfq', {'id': 'APR-1'})
        self.assertTrue(before.is_error)
        self.assertIn('approval_required', before.content[0].text)

        # The owner approves on the gateway origin (Owner Master bearer here).
        decided = http_json(self.worker_base + '/v1/owner/approvals/decide', 'POST',
                            {'id': ident, 'decision': 'approve'},
                            headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(decided[0], 200, decided[1])

        first = self.mcp(client['token'], 'delete_rfq', {'id': 'APR-1'})
        self.assertFalse(first.is_error, first.content)
        replay = self.mcp(client['token'], 'delete_rfq', {'id': 'APR-1'})
        self.assertTrue(replay.is_error)
        self.assertIn('approval_required', replay.content[0].text)

    def test_13_approval_is_bound_to_target_and_consumed_once(self):
        client = self._approval_client()
        # The record the approval names must exist, otherwise this would test a 404.
        self.assertFalse(self.mcp(client['token'], 'create_rfq',
                                  {'record': self._record('APR-OTHER')}).is_error)
        created = http_json(self.bridge_base + '/api/ai/approvals', 'POST', {
            'tool': 'delete_rfq', 'target': 'APR-OTHER', 'params': {'id': 'APR-OTHER'}, 'reason': 'qa'},
            headers={'Authorization': 'Bearer ' + client['token']})
        self.assertEqual(created[0], 200, created[1])
        ident = created[1]['id']
        decided = http_json(self.worker_base + '/v1/owner/approvals/decide', 'POST',
                            {'id': ident, 'decision': 'approve'},
                            headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(decided[0], 200, decided[1])

        # The approval names another target, so APR-1 stays locked.
        wrong = self.mcp(client['token'], 'delete_rfq', {'id': 'APR-1'})
        self.assertTrue(wrong.is_error)
        self.assertIn('approval_required', wrong.content[0].text)

        # Concurrent consumption: exactly one execution may spend the approval.
        import concurrent.futures
        def attempt(_):
            return self.mcp(client['token'], 'delete_rfq', {'id': 'APR-OTHER'}).is_error
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, range(2)))
        self.assertEqual(sorted(results), [False, True], results)

    def test_15_revocation_after_approval_still_blocks_execution(self):
        client = self._approval_client()
        self.assertFalse(self.mcp(client['token'], 'create_rfq',
                                  {'record': self._record('APR-REV')}).is_error)
        created = http_json(self.bridge_base + '/api/ai/approvals', 'POST', {
            'tool': 'delete_rfq', 'target': 'APR-REV', 'params': {'id': 'APR-REV'}, 'reason': 'qa'},
            headers={'Authorization': 'Bearer ' + client['token']})
        ident = created[1]['id']
        approved = http_json(self.worker_base + '/v1/owner/approvals/decide', 'POST',
                             {'id': ident, 'decision': 'approve'},
                             headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(approved[0], 200, approved[1])
        # Revoked after the owner approved: the Worker re-reads the client at consumption.
        http_json(self.worker_base + '/v1/clients/' + client['id'] + '/revoke', 'POST', {},
                  headers={'Authorization': 'Bearer ' + self.owner_token})
        refused = self.mcp(client['token'], 'delete_rfq', {'id': 'APR-REV'})
        self.assertTrue(refused.is_error)
        # Revoked credentials are refused before approval is even consulted; either way the
        # record is not deleted.
        self.assertTrue('approval_required' in refused.content[0].text
                        or 'revoked_or_disabled' in refused.content[0].text, refused.content[0].text)

    def test_16_expired_approval_is_refused(self):
        client = self._approval_client()
        created = http_json(self.worker_base + '/v1/approvals/request', 'POST', {
            'client_id': client['id'], 'tool': 'delete_rfq', 'target': 'APR-1',
            'params_hash': 'deadbeef', 'ttl': 1},
            headers={'x-service-key': self.verify_secret})
        self.assertEqual(created[0], 200, created[1])
        ident = created[1]['id']
        approved = http_json(self.worker_base + '/v1/owner/approvals/decide', 'POST',
                             {'id': ident, 'decision': 'approve'},
                             headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(approved[0], 200, approved[1])
        time.sleep(1.5)
        verify = http_json(self.worker_base + '/v1/approvals/verify', 'POST', {
            'id': ident, 'client_id': client['id'], 'tool': 'delete_rfq', 'target': 'APR-1',
            'params_hash': 'deadbeef'}, headers={'x-service-key': self.verify_secret})
        self.assertEqual(verify[0], 410, verify[1])
        self.assertFalse(verify[1]['allowed'])

    def test_14_rejected_approval_leaves_the_operation_locked(self):
        client = self._approval_client()
        created = http_json(self.bridge_base + '/api/ai/approvals', 'POST', {
            'tool': 'delete_rfq', 'target': 'APR-1', 'params': {'id': 'APR-1'}, 'reason': 'qa'},
            headers={'Authorization': 'Bearer ' + client['token']})
        ident = created[1]['id']
        rejected = http_json(self.worker_base + '/v1/owner/approvals/decide', 'POST',
                             {'id': ident, 'decision': 'reject'},
                             headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(rejected[0], 200, rejected[1])
        blocked = self.mcp(client['token'], 'delete_rfq', {'id': 'APR-1'})
        self.assertTrue(blocked.is_error)
        self.assertIn('approval_required', blocked.content[0].text)

    def test_06_replayed_request_identity_is_refused(self):
        created = self.worker_client('gw-replay', ['mcp.access', 'rfq.read'], ['made-eg'], 'selected')
        now = int(time.time())
        body = {'request_id': 'c' * 32, 'nonce': 'd' * 32, 'issued_at': now,
                'token': created['token'], 'operation': 'list_rfqs', 'scope': 'rfq.read',
                'platform': 'made-eg', 'record': '', 'audience': f'{self.bridge_base}/mcp'}
        status, first = http_json(self.worker_base + '/v1/authorize', 'POST', body,
                                  headers={'x-service-key': self.verify_secret})
        self.assertEqual(status, 200, first)
        self.assertEqual(first['decision']['client_id'], created['id'])
        status, second = http_json(self.worker_base + '/v1/authorize', 'POST', body,
                                   headers={'x-service-key': self.verify_secret})
        self.assertEqual(status, 409, second)
        self.assertEqual(second['error'], 'replayed_request')
        # A stale request is refused too.
        stale = {**body, 'request_id': 'e' * 32, 'issued_at': now - 120}
        status, refused = http_json(self.worker_base + '/v1/authorize', 'POST', stale,
                                    headers={'x-service-key': self.verify_secret})
        self.assertEqual(status, 401, refused)
        self.assertEqual(refused['error'], 'stale_request')

    def test_98_worker_outage_fails_closed(self):
        created = self.worker_client('gw-outage', ['mcp.access', 'rfq.read'], ['made-eg'], 'selected')
        self.assertFalse(self.mcp(created['token'], 'list_rfqs').is_error)
        self.worker.terminate()
        try:
            self.worker.wait(15)
        except subprocess.TimeoutExpired:
            self.worker.kill()
        denied = self.mcp(created['token'], 'list_rfqs')
        self.assertTrue(denied.is_error)
        self.assertIn('gateway_unavailable', text(denied))

    # ---------- independent owner console (served by the Worker origin) ----------
    def test_20_owner_console_page_is_hardened(self):
        import httpx2
        with httpx2.Client(base_url=self.worker_base) as client:
            page = client.get('/owner')
        self.assertEqual(page.status_code, 200, page.text[:200])
        csp = page.headers.get('content-security-policy', '')
        self.assertIn("default-src 'none'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("script-src 'nonce-", csp)
        self.assertEqual(page.headers.get('x-frame-options'), 'DENY')
        self.assertEqual(page.headers.get('cache-control'), 'no-store')
        self.assertIn('Independent owner sign-in', page.text)
        # No third-party scripts, no external form target, no secret in the markup.
        self.assertNotIn('src="http', page.text)
        self.assertNotIn(self.owner_token, page.text)
        import re as _re
        self.assertTrue(_re.search(r'<script nonce="[A-Za-z0-9_-]+">', page.text))

    # ---------- production regression: D1 TEXT columns in the owner console ----------
    def seed_sql(self, statement):
        """Write to the local D1 directly, the way a real deployment's rows can look."""
        result = local_d1(['d1', 'execute', self.db_name, '--local', '--command', statement],
                          {**os.environ, 'CI': '1', 'WRANGLER_SEND_METRICS': 'false'})
        self.assertEqual(result.returncode, 0, result.stdout[-300:] + result.stderr[-300:])

    def test_28_kill_switch_denies_clients_but_not_the_owner(self):
        """Production failure: enabling the switch locked the owner out of his own console."""
        import httpx2
        with httpx2.Client(base_url=self.worker_base, follow_redirects=False) as client:
            login = client.post('/v1/owner/login', json={'token': self.owner_token})
            self.assertEqual(login.status_code, 200, login.text)
            csrf = {'x-csrf': login.json()['csrf']}

            # 2. a restricted synthetic client
            created = client.post('/v1/clients', headers=csrf, json={
                'name': 'ks-client', 'kind': 'chatgpt', 'scopes': ['mcp.access', 'rfq.read'],
                'platforms': ['made-eg'], 'platform_mode': 'selected'})
            self.assertEqual(created.status_code, 201, created.text)
            token = created.json()['token']

            # 3. authorized while the switch is off
            self.assertEqual(client.post('/v1/verify', json={
                'token': token, 'scope': 'rfq.read'}).status_code, 200)

            # 4. enable the switch from the owner console
            flipped = client.post('/v1/controls', headers=csrf,
                                  json={'key': 'kill_switch', 'value': True})
            self.assertEqual(flipped.status_code, 200, flipped.text)
            self.assertTrue(flipped.json()['controls']['kill_switch'])

            # 5. ordinary client operations are denied - including service-key routes
            for path, payload, headers in (
                    ('/v1/verify', {'token': token, 'scope': 'rfq.read'}, {}),
                    ('/v1/authorize', {'request_id': 'a' * 32, 'nonce': 'b' * 32,
                                       'issued_at': int(time.time()), 'token': token,
                                       'operation': 'list_rfqs', 'scope': 'rfq.read',
                                       'platform': 'made-eg', 'record': '',
                                       'audience': f'{self.bridge_base}/mcp'},
                     {'x-service-key': self.verify_secret}),
                    ('/v1/ratelimit', {'key': 'ks', 'window': 60, 'limit': 5},
                     {'x-service-key': self.verify_secret}),
                    ('/v1/approvals/request', {'tool': 'delete_rfq', 'target': 'X',
                                               'params': {'id': 'X'}, 'client_id': created.json()['id']},
                     {'x-service-key': self.verify_secret})):
                refused = client.post(path, json=payload, headers=headers)
                self.assertEqual(refused.status_code, 503, (path, refused.text))
                self.assertEqual(refused.json()['error'], 'kill_switch_active', path)

            # 6. the owner console keeps working
            self.assertTrue(client.get('/v1/owner/session').json()['authenticated'])
            listing = client.get('/v1/clients')
            self.assertEqual(listing.status_code, 200, listing.text)
            self.assertTrue(any(item['id'] == created.json()['id'] for item in listing.json()['items']))
            self.assertEqual(client.get('/v1/controls').status_code, 200)
            self.assertEqual(client.get('/v1/audit').status_code, 200)
            self.assertEqual(client.get('/owner').status_code, 200)

            # 7. the owner can sign out and back in while the switch is on
            self.assertEqual(client.post('/v1/owner/logout', headers=csrf).status_code, 200)
            anonymous = client.get('/v1/clients')
            self.assertEqual(anonymous.status_code, 401, anonymous.text)
            self.assertEqual(anonymous.json()['error'], 'owner_authentication_required')
            again = client.post('/v1/owner/login', json={'token': self.owner_token})
            self.assertEqual(again.status_code, 200, again.text)
            csrf = {'x-csrf': again.json()['csrf']}
            self.assertEqual(client.get('/v1/clients').status_code, 200)

            # 8. turn the switch off from the console
            off = client.post('/v1/controls', headers=csrf,
                              json={'key': 'kill_switch', 'value': False})
            self.assertEqual(off.status_code, 200, off.text)
            self.assertFalse(off.json()['controls']['kill_switch'])

            # 9. authorized access resumes
            self.assertEqual(client.post('/v1/verify', json={
                'token': token, 'scope': 'rfq.read'}).status_code, 200)

            # 10. revocation is a real rejection, not a kill-switch artefact
            self.assertEqual(client.post(f"/v1/clients/{created.json()['id']}/revoke",
                                         headers=csrf).status_code, 200)
            rejected = client.post('/v1/verify', json={'token': token, 'scope': 'rfq.read'})
            self.assertEqual(rejected.status_code, 401, rejected.text)
            self.assertEqual(rejected.json()['error'], 'revoked_or_disabled')

    def test_29_kill_switch_sequence_in_a_real_browser(self):
        """The full ten-step sequence, driven through the console in Chromium."""
        if not (GATEWAY_DIR.parent / 'node_modules' / 'playwright').exists():
            # Same rule as test_27: the browser leg needs a repository-level Playwright install.
            # test_28 proves this exact sequence headlessly, so nothing is left unverified here -
            # this test only adds the rendering.
            raise unittest.SkipTest('playwright is not installed at the repository root')
        shots = Path(tempfile.mkdtemp(prefix='killswitch-', dir=str(SCRATCH)))
        result = subprocess.run(
            ['node', str(Path(__file__).parents[1] / 'owner-gateway' / 'kill-switch-browser-check.mjs')],
            cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=300,
            env={**os.environ, 'GATEWAY_BASE': self.worker_base,
                 'GATEWAY_OWNER_TOKEN': self.owner_token, 'SHOT_DIR': str(shots), 'CI': '1'})
        self.assertEqual(result.returncode, 0,
                         ('STDOUT ' + result.stdout[-1500:] + '\nSTDERR ' + result.stderr[-1500:]).strip())
        report = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(report['ok'])
        for expected in ('owner signs in from the console form',
                         'restricted client created from the console',
                         'authorized client access before the switch',
                         'kill switch enabled from the console',
                         'client access denied while the switch is on',
                         'owner console stays functional with the switch on',
                         'owner signs out and back in while the switch is on',
                         'kill switch disabled from the console',
                         'authorized access resumes',
                         'revoked client is rejected by the API'):
            self.assertIn(expected, report['steps'])
        self.assertTrue((shots / 'kill-switch.png').exists())

    def test_24_clients_list_returns_arrays_not_d1_text(self):
        """The production failure: `(c.platforms || []).join is not a function`."""
        import httpx2
        created = self.worker_client('gw-list-arrays', ['mcp.access', 'rfq.read'],
                                     ['made-eg', 'tenders-sa'], 'selected')
        with httpx2.Client(base_url=self.worker_base, follow_redirects=False) as client:
            signed = client.post('/v1/owner/login', json={'token': self.owner_token})
            self.assertEqual(signed.status_code, 200, signed.text)
            csrf = {'x-csrf': signed.json()['csrf']}
            listed = client.get('/v1/clients')
            self.assertEqual(listed.status_code, 200, listed.text)
            items = listed.json()['items']
            item = next(entry for entry in items if entry['id'] == created['id'])
            # D1 stores TEXT; the console needs arrays.
            self.assertIsInstance(item['platforms'], list)
            self.assertIsInstance(item['scopes'], list)
            self.assertEqual(','.join(item['platforms']), 'made-eg,tenders-sa')
            self.assertEqual(item['platform_mode'], 'selected')
            self.assertIn('rfq.read', item['scopes'])
            self.assertNotIn('token', item)  # never re-issue credential material in a listing
            # Disabled and revoked records still render.
            self.assertEqual(client.post(f"/v1/clients/{created['id']}/enable",
                                         json={'enabled': False}, headers=csrf).status_code, 200)
            item = next(entry for entry in client.get('/v1/clients').json()['items']
                        if entry['id'] == created['id'])
            self.assertFalse(item['enabled'])
            self.assertEqual(client.post(f"/v1/clients/{created['id']}/revoke",
                                         headers=csrf).status_code, 200)
            item = next(entry for entry in client.get('/v1/clients').json()['items']
                        if entry['id'] == created['id'])
            self.assertTrue(item['revoked'])

    def test_25_malformed_text_rows_are_default_deny(self):
        """A truncated or non-JSON value must read as an empty grant, not as access."""
        created = self.worker_client('gw-malformed', ['mcp.access', 'rfq.read'], ['made-eg'], 'selected')
        self.seed_sql(
            "UPDATE clients SET platforms='[\"made-eg\"', platform_mode='selected' "
            f"WHERE id='{created['id']}'")
        import httpx2
        with httpx2.Client(base_url=self.worker_base, follow_redirects=False) as client:
            client.post('/v1/owner/login', json={'token': self.owner_token})
            item = next(entry for entry in client.get('/v1/clients').json()['items']
                        if entry['id'] == created['id'])
            self.assertEqual(item['platforms'], [])          # malformed -> no platforms
            self.assertEqual(item['platform_mode'], 'selected')
        now = int(time.time())
        body = {'request_id': 'f' * 32, 'nonce': 'a' * 32, 'issued_at': now,
                'token': created['token'], 'operation': 'list_rfqs', 'scope': 'rfq.read',
                'platform': 'made-eg', 'record': '', 'audience': f'{self.bridge_base}/mcp'}
        status, answer = http_json(self.worker_base + '/v1/authorize', 'POST', body,
                                   headers={'x-service-key': self.verify_secret})
        self.assertIn(status, (401, 403), answer)
        self.assertFalse(answer.get('allowed', False))
        self.assertEqual(answer.get('error'), 'platform_access_denied', answer)

    def test_26_normalisation_unit_contract(self):
        """The same rules, asserted directly against the shipped Worker module."""
        result = subprocess.run(['node', 'test-normalisation.mjs'], cwd=GATEWAY_DIR,
                                capture_output=True, text=True,
                                env={**os.environ, 'CI': '1'})
        self.assertEqual(result.returncode, 0, result.stdout[-500:] + result.stderr[-500:])
        self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1])['passed'], 5)

    def test_27_owner_console_renders_every_client_shape_in_a_real_browser(self):
        """The console, in Chromium, against workerd/D1: no `join is not a function`."""
        import httpx2
        playwright = GATEWAY_DIR.parent / 'node_modules' / 'playwright'
        if not playwright.exists():
            raise unittest.SkipTest('playwright is not installed at the repository root')

        full = self.worker_client('gw-browser-full', ['mcp.access', 'rfq.read'],
                                  ['made-eg', 'tenders-sa'], 'selected')
        empty = self.worker_client('gw-browser-empty', ['mcp.access'], [], 'none')
        broken = self.worker_client('gw-browser-broken', ['mcp.access', 'rfq.read'],
                                    ['made-eg'], 'selected')
        self.seed_sql(f"UPDATE clients SET platforms='[\"made-eg\"' WHERE id='{broken['id']}'")
        disabled = self.worker_client('gw-browser-disabled', ['mcp.access'], ['made-eg'], 'selected')
        revoked = self.worker_client('gw-browser-revoked', ['mcp.access'], ['made-eg'], 'selected')
        with httpx2.Client(base_url=self.worker_base, follow_redirects=False) as client:
            csrf = {'x-csrf': client.post('/v1/owner/login',
                                          json={'token': self.owner_token}).json()['csrf']}
            self.assertEqual(client.post(f"/v1/clients/{disabled['id']}/enable",
                                         json={'enabled': False}, headers=csrf).status_code, 200)
            self.assertEqual(client.post(f"/v1/clients/{revoked['id']}/revoke",
                                         headers=csrf).status_code, 200)

        expected = [
            {'id': full['id'], 'platforms': ['made-eg', 'tenders-sa'], 'editable': True},
            {'id': empty['id'], 'noPlatforms': True},
            {'id': broken['id'], 'noPlatforms': True},
            {'id': disabled['id'], 'disabled': True},
            {'id': revoked['id'], 'revoked': True},
        ]
        shots = Path(tempfile.mkdtemp(prefix='console-', dir=str(SCRATCH)))
        result = subprocess.run(
            ['node', str(Path(__file__).parents[1] / 'owner-gateway' / 'console-browser-check.mjs')],
            cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=300,
            env={**os.environ, 'GATEWAY_BASE': self.worker_base,
                 'GATEWAY_OWNER_TOKEN': self.owner_token, 'SHOT_DIR': str(shots),
                 'EXPECTED_CLIENTS': json.dumps(expected), 'CI': '1'})
        self.assertEqual(result.returncode, 0,
                         ('STDOUT ' + result.stdout[-1500:] + '\nSTDERR ' + result.stderr[-1500:]).strip())
        report = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(report['ok'])
        self.assertIn('populated, empty, malformed, disabled and revoked rows all render',
                      report['steps'])
        self.assertIn('security controls render and toggle', report['steps'])
        self.assertTrue((shots / 'owner-console.png').exists())

    def test_21_owner_login_session_csrf_and_logout(self):
        import httpx2
        with httpx2.Client(base_url=self.worker_base, follow_redirects=False) as client:
            # No credential: nothing to see.
            self.assertEqual(client.get('/v1/clients').status_code, 401)
            self.assertFalse(client.get('/v1/owner/session').json()['authenticated'])
            # A bridge-owner cookie means nothing here: the Worker has its own origin.
            client.cookies.set('rfq_owner', 'whatever')
            self.assertEqual(client.get('/v1/clients').status_code, 401)
            self.assertFalse(client.get('/v1/owner/session').json()['authenticated'])
            client.cookies.clear()
            # Wrong Owner Master is refused.
            self.assertEqual(client.post('/v1/owner/login', json={'token': 'own_wrong'}).status_code, 401)
            signed = client.post('/v1/owner/login', json={'token': self.owner_token})
            self.assertEqual(signed.status_code, 200, signed.text)
            cookie = signed.headers.get('set-cookie', '').lower()
            self.assertIn('rfq_owner_admin=', cookie)
            self.assertIn('httponly', cookie)
            self.assertIn('samesite=strict', cookie)
            self.assertIn('path=/', cookie)
            csrf = signed.json()['csrf']
            self.assertTrue(csrf)
            # The session works for reads and is bound to the cookie, not to a bearer.
            session = client.get('/v1/owner/session').json()
            self.assertTrue(session['authenticated'])
            self.assertLessEqual(session['expires_at'] - int(time.time()), 15 * 60 + 5)
            self.assertEqual(client.get('/v1/clients').status_code, 200)
            # A mutation without the CSRF token is refused; with it, accepted.
            no_csrf = client.post('/v1/controls', json={'key': 'kill_switch', 'value': False})
            self.assertEqual(no_csrf.status_code, 403, no_csrf.text)
            self.assertEqual(no_csrf.json()['error'], 'csrf_required')
            with_csrf = client.post('/v1/controls', json={'key': 'kill_switch', 'value': False},
                                    headers={'x-csrf': csrf})
            self.assertEqual(with_csrf.status_code, 200, with_csrf.text)
            # Signing out revokes the session immediately.
            self.assertEqual(client.post('/v1/owner/logout', headers={'x-csrf': csrf}).status_code, 200)
            self.assertEqual(client.get('/v1/owner/session').json()['authenticated'], False)

    def test_22_owner_login_is_rate_limited(self):
        import httpx2
        headers = {'cf-connecting-ip': '203.0.113.77'}
        with httpx2.Client(base_url=self.worker_base) as client:
            for _ in range(5):
                self.assertEqual(client.post('/v1/owner/login', json={'token': 'own_nope'},
                                             headers=headers).status_code, 401)
            locked = client.post('/v1/owner/login', json={'token': self.owner_token}, headers=headers)
            self.assertEqual(locked.status_code, 429, locked.text)
            self.assertIn('retry_in', locked.json())

    def test_23_admin_session_cookie_is_required_and_not_transferable(self):
        import httpx2
        with httpx2.Client(base_url=self.worker_base) as client:
            # A forged cookie is rejected.
            client.cookies.set('rfq_owner_admin', 'forged-session-token')
            self.assertEqual(client.get('/v1/clients').status_code, 401)
            # A real session token would work, but it lives only in that HttpOnly cookie:
            # the service credential cannot mint admin sessions.
            service = client.post('/v1/owner/login', json={'token': self.verify_secret})
            self.assertEqual(service.status_code, 401)

    # ---------- independent owner consent ----------
    def oauth_register(self, scopes='mcp.access rfq.read', uris=None):
        response = self.http.post('/api/ai/oauth/register', json={
            'client_name': 'QA MCP client',
            'redirect_uris': uris or ['http://127.0.0.1:8899/callback'],
            'scope': scopes,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def activate_oauth_client(self, client_id, platform_mode='selected', platforms=('made-eg',)):
        enabled = http_json(self.worker_base + f'/v1/clients/{client_id}/enable', 'POST',
                            {'enabled': True}, headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(enabled[0], 200, enabled[1])
        granted = http_json(self.worker_base + f'/v1/clients/{client_id}/platforms', 'POST',
                            {'platform_mode': platform_mode, 'platforms': list(platforms)},
                            headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(granted[0], 200, granted[1])

    @staticmethod
    def challenge_for(verifier):
        import base64
        import hashlib
        return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')

    def authorize_url(self, client_id, verifier, scope='mcp.access rfq.read',
                      redirect='http://127.0.0.1:8899/callback'):
        return self.http.get('/api/ai/oauth/authorize', params={
            'response_type': 'code', 'client_id': client_id, 'redirect_uri': redirect,
            'scope': scope, 'code_challenge': self.challenge_for(verifier),
            'code_challenge_method': 'S256',
        })

    def owner_decision(self, consent_url, approve=True, tamper=None):
        """Act as the owner's browser on the Worker origin: sign in, then approve or reject."""
        import httpx2
        from urllib.parse import parse_qs, urlsplit
        fields = {key: value[0] for key, value in parse_qs(urlsplit(consent_url).query).items()}
        with httpx2.Client(base_url=self.worker_base, follow_redirects=False) as owner:
            login = owner.post('/v1/owner/login', json={'token': self.owner_token})
            self.assertEqual(login.status_code, 200, login.text)
            csrf = login.json()['csrf']
            form = {'csrf': csrf, 'action': 'approve' if approve else 'reject',
                    'client_id': fields['client_id'], 'redirect_uri': fields['redirect_uri'],
                    'scopes': fields['scopes'], 'challenge': fields['challenge'],
                    'tx': fields['tx'], 'audience': fields['audience']}
            if 'state' in fields:
                form['state'] = fields['state']
            if tamper:
                form.update(tamper)
            return owner.post('/v1/owner/consent', data=form, follow_redirects=False)

    def finish_callback(self, callback):
        import httpx2
        with httpx2.Client(follow_redirects=False) as visitor:
            return visitor.get(callback)

    def oauth_code(self, client_id, verifier, scope='mcp.access rfq.read',
                   redirect='http://127.0.0.1:8899/callback'):
        start = self.authorize_url(client_id, verifier, scope, redirect)
        self.assertEqual(start.status_code, 302, start.text)
        self.assertTrue(start.headers['location'].startswith(self.worker_base + '/owner/consent'),
                        start.headers['location'])
        decision = self.owner_decision(start.headers['location'])
        self.assertEqual(decision.status_code, 303, decision.text)
        hop = self.finish_callback(decision.headers['location'])
        self.assertEqual(hop.status_code, 303, hop.text)
        return re.search(r'code=([^&]+)', hop.headers['location']).group(1)

    def oauth_exchange(self, client_id, code, verifier):
        return self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'authorization_code', 'code': code,
            'code_verifier': verifier, 'client_id': client_id})

    def oauth_tokens(self, scopes='mcp.access rfq.read', grant_platforms=('made-eg',)):
        registered = self.oauth_register(scopes=scopes)
        self.activate_oauth_client(registered['client_id'], platforms=grant_platforms)
        verifier = 'q' * 48
        issued = self.oauth_exchange(registered['client_id'],
                                     self.oauth_code(registered['client_id'], verifier), verifier)
        self.assertEqual(issued.status_code, 200, issued.text)
        return registered, issued.json()

    def test_07_owner_consent_is_independent_and_required(self):
        registered = self.oauth_register()
        verifier = 'v' * 48
        start = self.authorize_url(registered['client_id'], verifier)
        self.assertEqual(start.status_code, 302)
        consent = start.headers['location']
        self.assertTrue(consent.startswith(self.worker_base + '/owner/consent'), consent)
        # The consent page shows a sign-in form; it approves nothing by itself.
        import httpx2
        from urllib.parse import parse_qs, urlsplit
        fields = {key: value[0] for key, value in parse_qs(urlsplit(consent).query).items()}
        with httpx2.Client(base_url=self.worker_base) as anonymous:
            page = anonymous.get(consent)
            self.assertEqual(page.status_code, 200)
            # The client is not activated yet, so the page explains the refusal instead of
            # offering an approve button, even before the owner signs in.
            self.assertIn('cannot be approved', page.text)
            self.assertIn('oauth_client_not_activated', page.text)
            self.assertNotIn('name="action" value="approve"', page.text)
            refused = anonymous.post('/v1/owner/consent', data={
                'csrf': 'x', 'action': 'approve', 'client_id': fields['client_id'],
                'redirect_uri': fields['redirect_uri'], 'scopes': fields['scopes'],
                'challenge': fields['challenge'], 'tx': fields['tx'],
                'audience': fields['audience']})
            self.assertEqual(refused.status_code, 401, refused.text)
        # The backend service credential cannot consent, and its grant endpoint is gone.
        service = http_json(self.worker_base + '/v1/owner/consent', 'POST',
                            {'client_id': registered['client_id'], 'tx': 'x' * 20,
                             'action': 'approve'}, headers={'x-service-key': self.verify_secret})
        self.assertEqual(service[0], 401, service[1])
        legacy = http_json(self.worker_base + '/v1/oauth/grant', 'POST',
                           {'client_id': registered['client_id'], 'scopes': ['mcp.access']},
                           headers={'x-service-key': self.verify_secret})
        # The service-key grant endpoint is gone: it is not routable for the service
        # credential at all (it falls through to the owner gate).
        self.assertIn(legacy[0], (401, 404), legacy[1])
        self.assertNotIn('grant_id', legacy[1])
        # An inactive client cannot be approved.
        inactive = self.owner_decision(consent)
        self.assertEqual(inactive.status_code, 400, inactive.text)
        self.assertIn('oauth_client_not_activated', inactive.text)
        # After owner activation the flow completes, and the token is platform-bound.
        self.activate_oauth_client(registered['client_id'])
        code = self.oauth_code(registered['client_id'], verifier)
        issued = self.oauth_exchange(registered['client_id'], code, verifier)
        self.assertEqual(issued.status_code, 200, issued.text)
        listing_call = self.mcp(issued.json()['access_token'], 'list_rfqs')
        self.assertFalse(listing_call.is_error, text(listing_call))
        listing = payload(listing_call)
        self.assertEqual([item['id'] for item in listing['items']], ['GW-EG-1'])
        self.assertTrue(self.mcp(issued.json()['access_token'], 'get_rfq', {'id': 'GW-SA-1'}).is_error)

    def test_08_owner_rejection_is_honoured(self):
        registered = self.oauth_register()
        self.activate_oauth_client(registered['client_id'])
        start = self.authorize_url(registered['client_id'], 'r' * 48)
        decision = self.owner_decision(start.headers['location'], approve=False)
        self.assertEqual(decision.status_code, 303, decision.text)
        hop = self.finish_callback(decision.headers['location'])
        self.assertEqual(hop.status_code, 303, hop.text)
        self.assertIn('error=access_denied', hop.headers['location'])
        self.assertNotIn('code=', hop.headers['location'])

    def test_09_tampered_and_replayed_transactions_are_refused(self):
        registered = self.oauth_register()
        self.activate_oauth_client(registered['client_id'])
        client_id = registered['client_id']
        verifier = 's' * 48
        consent = self.authorize_url(client_id, verifier).headers['location']
        # Refusals that never create anything.
        escalation = self.owner_decision(consent, tamper={'scopes': 'mcp.access backup.download'})
        self.assertEqual(escalation.status_code, 400, escalation.text)
        self.assertIn('scope_escalation', escalation.text)
        broken = self.owner_decision(consent, tamper={'challenge': 'short'})
        self.assertEqual(broken.status_code, 400, broken.text)
        no_csrf = self.owner_decision(consent, tamper={'csrf': 'wrong'})
        self.assertEqual(no_csrf.status_code, 403, no_csrf.text)
        self.assertIn('csrf_required', no_csrf.text)
        # A real approval; the same transaction cannot be decided twice.
        approved = self.owner_decision(consent)
        self.assertEqual(approved.status_code, 303, approved.text)
        replay = self.owner_decision(consent)
        self.assertEqual(replay.status_code, 409, replay.text)
        self.assertIn('transaction_already_decided', replay.text)
        hop = self.finish_callback(approved.headers['location'])
        self.assertEqual(hop.status_code, 303, hop.text)
        code = re.search(r'code=([^&]+)', hop.headers['location']).group(1)
        again = self.finish_callback(approved.headers['location'])
        self.assertEqual(again.status_code, 409, again.text)
        self.assertEqual(self.oauth_exchange(client_id, code, verifier).status_code, 200)
        self.assertEqual(self.oauth_exchange(client_id, code, verifier).status_code, 400)
        code2 = self.oauth_code(client_id, verifier)
        wrong = self.oauth_exchange(client_id, code2, 'z' * 48)
        self.assertEqual(wrong.status_code, 400, wrong.text)
        self.assertIn('PKCE', wrong.text)
        bad = self.authorize_url(client_id, 'y' * 48, redirect='http://127.0.0.1:8899/other')
        self.assertEqual(bad.status_code, 400, bad.text)
        # A consent approved for a different client cannot be turned into a code for this one.
        other = self.oauth_register()
        self.activate_oauth_client(other['client_id'])
        crossed_url = self.authorize_url(client_id, 'a' * 48).headers['location']
        crossed = self.owner_decision(crossed_url, tamper={'client_id': other['client_id']})
        if crossed.status_code == 303:
            mismatch = self.finish_callback(crossed.headers['location'])
            self.assertEqual(mismatch.status_code, 400, mismatch.text)
            self.assertIn('client_binding_mismatch', mismatch.text)
        else:
            self.assertEqual(crossed.status_code, 400, crossed.text)

    def test_10_expired_transaction_is_refused(self):
        registered = self.oauth_register()
        self.activate_oauth_client(registered['client_id'])
        start = self.authorize_url(registered['client_id'], 't' * 48)
        decision = self.owner_decision(start.headers['location'])
        self.assertEqual(decision.status_code, 303, decision.text)
        from ai_bridge.store import Store
        with Store(Path(self.tmp.name)).tx() as db:
            db.execute('UPDATE oauth_tx SET expires_at=?', (time.time() - 1,))
        hop = self.finish_callback(decision.headers['location'])
        self.assertEqual(hop.status_code, 400, hop.text)
        self.assertIn('transaction_expired', hop.text)

    def test_11_refresh_rotation_and_family_revocation(self):
        registered, tokens = self.oauth_tokens()
        rotated = self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']})
        self.assertEqual(rotated.status_code, 200, rotated.text)
        second = rotated.json()
        first = self.mcp(second['access_token'], 'list_rfqs')
        self.assertFalse(first.is_error, text(first))
        reuse = self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']})
        self.assertEqual(reuse.status_code, 400, reuse.text)
        self.assertIn('refresh_token_reuse', reuse.text)
        dead = self.mcp(second['access_token'], 'list_rfqs')
        self.assertTrue(dead.is_error)
        self.assertIn('token_family_revoked', text(dead))
        # A revoked family cannot mint again, even directly at the Worker.
        mint = http_json(self.worker_base + '/v1/oauth/refresh', 'POST',
                         {'client_id': registered['client_id'], 'fam': registered['client_id']},
                         headers={'x-service-key': self.verify_secret})
        self.assertIn(mint[0], (403, 404), mint[1])

    def test_12_access_token_revocation_is_authoritative(self):
        registered, tokens = self.oauth_tokens()
        allowed = self.mcp(tokens['access_token'], 'list_rfqs')
        self.assertFalse(allowed.is_error, text(allowed))
        revoked = self.http.post('/api/ai/oauth/revoke', data={'token': tokens['access_token']})
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertTrue(revoked.json()['revoked'])
        denied = self.mcp(tokens['access_token'], 'list_rfqs')
        self.assertTrue(denied.is_error)
        self.assertIn('token_revoked', text(denied))
        again = self.http.post('/api/ai/oauth/revoke', data={'token': tokens['access_token']})
        self.assertEqual(again.status_code, 200)
        unknown = self.http.post('/api/ai/oauth/revoke', data={'token': 'not-a-real-token'})
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(unknown.json()['revoked'], False)

    def test_13_issuance_requires_an_independent_grant(self):
        registered = self.oauth_register()
        self.activate_oauth_client(registered['client_id'])
        client_id = registered['client_id']
        missing = http_json(self.worker_base + '/v1/oauth/issue', 'POST',
                            {'client_id': client_id, 'requested_scopes': ['mcp.access']},
                            headers={'x-service-key': self.verify_secret})
        self.assertEqual(missing[0], 403, missing[1])
        self.assertEqual(missing[1]['error'], 'grant_required')
        fake = http_json(self.worker_base + '/v1/oauth/issue', 'POST',
                         {'client_id': client_id, 'grant_id': 'g_deadbeefdeadbeef',
                          'requested_scopes': ['mcp.access']},
                         headers={'x-service-key': self.verify_secret})
        self.assertEqual(fake[0], 403, fake[1])
        self.assertEqual(fake[1]['error'], 'unknown_grant')
        # A grant obtained by real consent for one client cannot mint for another.
        start = self.authorize_url(client_id, 'u' * 48)
        approved = self.owner_decision(start.headers['location'])
        self.assertEqual(approved.status_code, 303, approved.text)
        grant_id = re.search(r'grant=([^&]+)', approved.headers['location']).group(1)
        other = self.oauth_register()
        self.activate_oauth_client(other['client_id'])
        cross = http_json(self.worker_base + '/v1/oauth/issue', 'POST',
                          {'client_id': other['client_id'], 'grant_id': grant_id,
                           'requested_scopes': ['mcp.access']},
                          headers={'x-service-key': self.verify_secret})
        self.assertEqual(cross[0], 403, cross[1])
        first = http_json(self.worker_base + '/v1/oauth/issue', 'POST',
                          {'client_id': client_id, 'grant_id': grant_id,
                           'requested_scopes': ['mcp.access', 'rfq.read']},
                          headers={'x-service-key': self.verify_secret})
        self.assertEqual(first[0], 200, first[1])
        second = http_json(self.worker_base + '/v1/oauth/issue', 'POST',
                           {'client_id': client_id, 'grant_id': grant_id,
                            'requested_scopes': ['mcp.access']},
                           headers={'x-service-key': self.verify_secret})
        self.assertEqual(second[0], 403, second[1])
        self.assertEqual(second[1]['error'], 'grant_already_used')

    def test_14_concurrent_redemption_is_exactly_once(self):
        registered = self.oauth_register()
        self.activate_oauth_client(registered['client_id'])
        verifier = 'c' * 48
        code = self.oauth_code(registered['client_id'], verifier)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda _: self.oauth_exchange(registered['client_id'], code, verifier).status_code,
                range(2)))
        self.assertEqual(sorted(results), [200, 400], results)
        start = self.authorize_url(registered['client_id'], 'd' * 48)
        with ThreadPoolExecutor(max_workers=2) as pool:
            decisions = list(pool.map(lambda _: self.owner_decision(start.headers['location']),
                                      range(2)))
        codes = sorted(decision.status_code for decision in decisions)
        self.assertEqual(codes, [303, 409], codes)

    # ---------- RC.1-D: the operation policy, proved against the live Worker ----------
    def authorize_call(self, token, operation, scope='', platform='', record='', audience=None,
                       service=True):
        """One /v1/authorize request with a fresh, single-use identity."""
        body = {'request_id': os.urandom(16).hex(), 'nonce': os.urandom(16).hex(),
                'issued_at': int(time.time()), 'token': token, 'operation': operation,
                'scope': scope, 'platform': platform, 'record': record,
                'audience': f'{self.bridge_base}/mcp' if audience is None else audience}
        return http_json(self.worker_base + '/v1/authorize', 'POST', body,
                         headers={'x-service-key': self.verify_secret} if service else {})

    def verify_token(self, token, scope=None):
        payload = {'token': token}
        if scope:
            payload['scope'] = scope
        return http_json(self.worker_base + '/v1/verify', 'POST', payload)

    def revoke(self, payload):
        return http_json(self.worker_base + '/v1/oauth/revoke', 'POST', payload,
                         headers={'x-service-key': self.verify_secret})

    def test_30_unknown_operations_are_refused_and_scope_must_match_exactly(self):
        client = self.worker_client('policy-client', ['mcp.access', 'rfq.read', 'rfq.create'],
                                    ['made-eg'], 'selected')
        token = client['token']
        # The policy map is the only source of operations: a tool name that is not in it, a
        # different case, an empty scope and a near-miss scope all refuse.
        for operation, scope, expected in (
                ('no_such_tool', 'mcp.access', 'unknown_operation'),
                ('List_RFQs', 'rfq.read', 'unknown_operation'),
                ('list_rfqs', '', 'scope_required'),
                ('list_rfqs', 'rfq', 'scope_mismatch'),
                ('list_rfqs', 'rfq.read rfq.create', 'scope_mismatch'),
                ('list_rfqs', 'mcp.access', 'scope_mismatch'),
                ('request_approval', 'rfq.read', 'scope_mismatch')):
            with self.subTest(operation=operation, scope=scope):
                status, body = self.authorize_call(token, operation, scope)
                self.assertEqual(status, 403, body)
                self.assertEqual(body['error'], expected, body)
        # Exact equality is what authorises: the declared scope of the operation, only.
        status, body = self.authorize_call(token, 'list_rfqs', 'rfq.read')
        self.assertEqual(status, 200, body)
        self.assertEqual(body['decision']['operation'], 'list_rfqs')
        self.assertEqual(body['decision']['scope'], 'rfq.read')

    def test_31_platform_and_record_context_is_mandatory_and_comes_from_the_grant(self):
        client = self.worker_client('context-client', ['mcp.access', 'rfq.read'],
                                    ['made-eg'], 'selected')
        token = client['token']
        for platform, record, status_expected, error in (
                ('', 'R-1', 403, 'platform_required'),
                ('made-eg', '', 403, 'record_required'),
                ('not-a-platform', 'R-1', 422, 'invalid_platform'),
                ('tenders-sa', 'R-1', 403, 'platform_access_denied'),
                ('made-eg', 'R-1', 200, None)):
            with self.subTest(platform=platform, record=record):
                status, body = self.authorize_call(token, 'get_rfq', 'rfq.read', platform, record)
                self.assertEqual(status, status_expected, body)
                if error:
                    self.assertEqual(body['error'], error, body)
        # A global operation needs no platform and is still decided against the grant.
        status, body = self.authorize_call(token, 'list_rfqs', 'rfq.read')
        self.assertEqual(status, 200, body)
        # A credential with no platform grant cannot act on any platform-targeted operation.
        empty = self.worker_client('context-none', ['mcp.access', 'rfq.read'], [], 'none')
        status, body = self.authorize_call(empty['token'], 'get_rfq', 'rfq.read', 'made-eg', 'R-1')
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'platform_access_denied')

    def test_32_the_request_identity_and_audience_are_required(self):
        client = self.worker_client('identity-client', ['mcp.access', 'rfq.read'],
                                    ['made-eg'], 'selected')
        # An empty audience is refused rather than echoed into a decision.
        status, body = self.authorize_call(client['token'], 'list_rfqs', 'rfq.read', audience='')
        self.assertEqual(status, 422, body)
        self.assertEqual(body['error'], 'invalid_request')
        # The service credential is mandatory; the owner credential cannot stand in for it.
        status, body = self.authorize_call(client['token'], 'list_rfqs', 'rfq.read', service=False)
        self.assertEqual(status, 401, body)
        status, body = http_json(self.worker_base + '/v1/authorize', 'POST', {
            'request_id': os.urandom(16).hex(), 'nonce': os.urandom(16).hex(),
            'issued_at': int(time.time()), 'token': client['token'], 'operation': 'list_rfqs',
            'scope': 'rfq.read', 'audience': f'{self.bridge_base}/mcp'},
            headers={'x-service-key': self.owner_token})
        self.assertEqual(status, 401, body)

    def test_33_credential_matrix_signature_expiry_and_missing_claims(self):
        client = self.worker_client('matrix-client', ['mcp.access', 'rfq.read'],
                                    ['made-eg'], 'selected')
        client_id, good = client['id'], client['token']
        exp = int(time.time()) + 600
        cases = (
            ('tampered-signature', '.'.join(good.split('.')[:4]) + '.AAAAAAAAAAAAAAAAAAAAAA',
             401, 'invalid_token'),
            ('expired', mint(self.signing_key, client_id, exp=exp - 3600), 401, 'invalid_token'),
            ('no-family', f'{client_id}.{exp}.j_abcdefghi', 401, 'invalid_token'),
            ('no-jti', f'{client_id}.{exp}..api', 401, 'invalid_token'),
            ('unknown-family', mint(self.signing_key, client_id, fam='internal'),
             401, 'unknown_credential_family'),
            ('not-a-token', 'not-a-token', 401, 'invalid_token'),
            ('empty', '', 401, 'invalid_token'),
            ('random-jti', mint(self.signing_key, client_id), 401, 'superseded_token'),
        )
        for label, token, expected_status, expected_error in cases:
            with self.subTest(label=label):
                status, body = self.verify_token(token)
                self.assertEqual(status, expected_status, (label, body))
                self.assertEqual(body['error'], expected_error, (label, body))
        # The same policy answers /v1/authorize, so a forbidden credential cannot slip through
        # the decision path that every protected operation actually uses.
        status, body = self.authorize_call(
            mint(self.signing_key, client_id, fam='internal'), 'list_rfqs', 'rfq.read')
        self.assertEqual(status, 401, body)
        self.assertEqual(body['error'], 'unknown_credential_family')
        # The genuine credential stays valid throughout.
        self.assertEqual(self.verify_token(good, 'rfq.read')[0], 200)
        # A legacy row (issued before RC.1, so it carries no jti) can never match a presented
        # credential: NULL is not a wildcard, and the owner has to reissue it.
        legacy = self.worker_client('legacy-row', ['mcp.access', 'rfq.read'], ['made-eg'],
                                    'selected')
        self.seed_sql(f"UPDATE clients SET token_jti=NULL WHERE id='{legacy['id']}'")
        status, body = self.verify_token(legacy['token'])
        self.assertEqual(status, 401, body)
        self.assertEqual(body['error'], 'superseded_token')
        status, body = self.authorize_call(legacy['token'], 'list_rfqs', 'rfq.read')
        self.assertEqual(status, 401, body)
        self.assertEqual(body['error'], 'superseded_token')

    def test_34_rotation_supersedes_the_previous_credential(self):
        client = self.worker_client('rotate-client', ['mcp.access', 'rfq.read'],
                                    ['made-eg'], 'selected')
        rotated = http_json(self.worker_base + f"/v1/clients/{client['id']}/rotate", 'POST', {},
                            headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(rotated[0], 200, rotated[1])
        fresh = rotated[1]['token']
        self.assertEqual(self.verify_token(fresh)[0], 200)
        status, body = self.verify_token(client['token'])
        self.assertEqual(status, 401, body)
        self.assertEqual(body['error'], 'superseded_token')
        status, body = self.authorize_call(client['token'], 'list_rfqs', 'rfq.read')
        self.assertEqual(status, 401, body)
        self.assertEqual(body['error'], 'superseded_token')
        self.assertEqual(self.authorize_call(fresh, 'list_rfqs', 'rfq.read')[0], 200)

    def test_35_token_and_family_revocation_are_authoritative(self):
        client = self.worker_client('revoke-client', ['mcp.access', 'rfq.read'],
                                    ['made-eg'], 'selected')
        # One access token, revoked by its own jti.
        revoked = self.revoke({'token': client['token']})
        self.assertEqual(revoked[0], 200, revoked[1])
        self.assertTrue(revoked[1]['revoked'])
        status, body = self.verify_token(client['token'])
        self.assertEqual(status, 401, body)
        self.assertEqual(body['error'], 'token_revoked')
        status, body = self.authorize_call(client['token'], 'list_rfqs', 'rfq.read')
        self.assertEqual(status, 401, body)   # same status as verify: a dead credential, not a policy denial
        self.assertEqual(body['error'], 'token_revoked')

        # A whole delegated family: the grant id the Worker minted tokens for. The grant has to
        # exist and be live — a family claim is only believed when the Worker actually issued it,
        # so the fixture seeds the grant the consent path would have written.
        family = 'g_' + os.urandom(8).hex()
        self.seed_grant(family, client['id'])
        member = mint(self.signing_key, client['id'], fam=family)
        self.assertEqual(self.verify_token(member)[0], 200,
                         'a delegated token of a live grant is not judged by the API generation rule')
        self.assertEqual(self.revoke({'fam': family})[0], 200)
        status, body = self.verify_token(member)
        self.assertEqual(status, 401, body)
        self.assertEqual(body['error'], 'token_family_revoked')
        status, body = self.authorize_call(member, 'list_rfqs', 'rfq.read')
        self.assertEqual(status, 401, body)   # same status as verify: a dead credential, not a policy denial
        self.assertEqual(body['error'], 'token_family_revoked')
        # Reporting revocation is idempotent and never becomes a token oracle.
        self.assertEqual(self.revoke({'token': client['token']})[0], 200)
        self.assertFalse(self.revoke({'token': 'not-a-real-token'})[1]['revoked'])

    def test_36_disabled_revoked_and_expired_rows_are_all_refused(self):
        disabled = self.worker_client('row-disabled', ['mcp.access', 'rfq.read'],
                                      ['made-eg'], 'selected')
        toggled = http_json(self.worker_base + f"/v1/clients/{disabled['id']}/enable", 'POST',
                            {'enabled': False}, headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(toggled[0], 200, toggled[1])
        revoked = self.worker_client('row-revoked', ['mcp.access', 'rfq.read'],
                                     ['made-eg'], 'selected')
        self.assertEqual(http_json(self.worker_base + f"/v1/clients/{revoked['id']}/revoke",
                                   'POST', {}, headers={'Authorization': 'Bearer '
                                                        + self.owner_token})[0], 200)
        expiring = self.worker_client('row-expired', ['mcp.access', 'rfq.read'],
                                      ['made-eg'], 'selected')
        self.seed_sql(f"UPDATE clients SET expires_at=1000 WHERE id='{expiring['id']}'")
        for label, token, error in (('disabled', disabled['token'], 'revoked_or_disabled'),
                                    ('revoked', revoked['token'], 'revoked_or_disabled'),
                                    ('expired', expiring['token'], 'client_expired')):
            with self.subTest(label=label):
                status, body = self.verify_token(token)
                self.assertEqual(status, 401, (label, body))
                self.assertEqual(body['error'], error, (label, body))
                status, body = self.authorize_call(token, 'list_rfqs', 'rfq.read')
                self.assertEqual(status, 401, (label, body))  # credentials fail as 401 on both endpoints
                self.assertEqual(body['error'], error, (label, body))

    def seed_grant(self, ident, client_id, scopes='["mcp.access"]', used=0, minted=0,
                   expires_in=120):
        """Insert a grant the way the consent path does: milliseconds since the epoch."""
        expires_at = int((time.time() + expires_in) * 1000)
        self.seed_sql(
            'INSERT INTO oauth_grants (id,client_id,scopes,audience,expires_at,used,minted,'
            f"last_mint,redirect_uri,challenge,tx) VALUES ('{ident}','{client_id}',"
            f"'{scopes}','aud',{expires_at},{used},{minted},0,"
            f"'http://127.0.0.1:8899/cb','{'c' * 43}','tx_{ident}')")

    def test_37_grant_lifecycle_ownership_expiry_and_reuse(self):
        client = self.worker_client('grant-client', ['mcp.access'], [], 'all')
        other = self.worker_client('grant-other', ['mcp.access'], [], 'all')
        issue = lambda payload: http_json(self.worker_base + '/v1/oauth/issue', 'POST', payload,
                                         headers={'x-service-key': self.verify_secret})
        # No grant at all: the Worker cannot be talked into minting one.
        status, body = issue({'client_id': client['id'], 'requested_scopes': ['mcp.access']})
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'grant_required')
        # A grant that does not exist, and one that belongs to another client.
        status, body = issue({'client_id': client['id'], 'grant_id': 'g_doesnotexist1',
                              'requested_scopes': ['mcp.access']})
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'unknown_grant')
        self.seed_grant('g_ownedbyother1', other['id'])
        status, body = issue({'client_id': client['id'], 'grant_id': 'g_ownedbyother1',
                              'requested_scopes': ['mcp.access']})
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'unknown_grant',
                         'a grant issued to one client must be unknown to another')

        # Expired grant.
        self.seed_grant('g_expiredgrant1', client['id'], expires_in=-60)
        status, body = issue({'client_id': client['id'], 'grant_id': 'g_expiredgrant1',
                              'requested_scopes': ['mcp.access']})
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'grant_expired')

        # Scope escalation beyond the approved grant.
        self.seed_grant('g_narrowscope01', client['id'])
        status, body = issue({'client_id': client['id'], 'grant_id': 'g_narrowscope01',
                              'requested_scopes': ['mcp.access', 'rfq.read']})
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'scope_escalation')

        # A real consumption, then reuse of the same grant.
        self.seed_grant('g_consumable001', client['id'])
        status, body = issue({'client_id': client['id'], 'grant_id': 'g_consumable001',
                              'requested_scopes': ['mcp.access']})
        self.assertEqual(status, 200, body)
        self.assertTrue(body['access_token'])
        status, again = issue({'client_id': client['id'], 'grant_id': 'g_consumable001',
                               'requested_scopes': ['mcp.access']})
        self.assertEqual(status, 403, again)
        self.assertEqual(again['error'], 'grant_already_used')

        # Refresh stays inside a spent family, with a hard mint budget.
        refresh = lambda payload: http_json(self.worker_base + '/v1/oauth/refresh', 'POST',
                                            payload,
                                            headers={'x-service-key': self.verify_secret})
        self.seed_grant('g_unspent000001', client['id'])
        status, body = refresh({'client_id': client['id'], 'fam': 'g_unspent000001'})
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'grant_not_spent')
        status, body = refresh({'client_id': client['id'], 'fam': 'g_consumable001'})
        self.assertEqual(status, 200, body)
        status, body = refresh({'client_id': client['id'], 'fam': 'g_ownedbyother1'})
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'unknown_grant')
        self.seed_grant('g_overminted001', client['id'], used=1, minted=500)
        status, body = refresh({'client_id': client['id'], 'fam': 'g_overminted001'})
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'family_mint_limit')
        # A revoked family cannot mint again.
        self.assertEqual(self.revoke({'fam': 'g_consumable001'})[0], 200)
        status, body = refresh({'client_id': client['id'], 'fam': 'g_consumable001'})
        self.assertEqual(status, 403, body)
        self.assertEqual(body['error'], 'token_family_revoked')


class OperationPolicyRegistryTests(unittest.TestCase):
    """The generated policy file must describe every operation the bridge can authorize."""

    def policy(self):
        source = (GATEWAY_DIR / 'operation-policy.js').read_text(encoding='utf-8')
        return {(name, scope, platform, record) for name, scope, platform, record in re.findall(
            r"^  (\w+): \{ scope: '([^']+)', platform: '(\w+)', record: '(\w+)' \}", source,
            re.MULTILINE)}

    def test_the_policy_covers_every_tool_and_request_approval(self):
        from ai_bridge.server import TOOL_SCOPES, TOOLS
        # 55 RC.1 tools + 6 RC.2 backup + 2 RC.2 restore + 9 RC.2.1 supplier-request tools. The
        # number is derived from the bridge, so a tool added without a policy entry fails here,
        # not in production.
        self.assertEqual(len(TOOL_SCOPES), 72)
        self.assertEqual(set(TOOLS), set(TOOL_SCOPES))
        entries = self.policy()
        names = {entry[0] for entry in entries}
        self.assertEqual(len(entries), 73, 'one entry per tool plus request_approval')
        self.assertEqual(names, set(TOOL_SCOPES) | {'request_approval'})
        # Every scope in the policy is the bridge's own, so the Worker cannot disagree.
        for name, scope, platform, record in entries:
            expected = TOOL_SCOPES.get(name, 'mcp.access')
            self.assertEqual(scope, expected, name)
            self.assertIn(platform, ('required', 'optional'), name)
            self.assertIn(record, ('required', 'none'), name)
        self.assertIn(('request_approval', 'mcp.access', 'optional', 'none'), entries)

    def test_the_policy_is_generated_from_the_bridge_not_hand_maintained(self):
        """Regenerating the file from TOOL_SCOPES must reproduce the committed content."""
        import subprocess
        import sys
        script = ROOT / 'tools' / 'build-operation-policy.py'
        target = GATEWAY_DIR / 'operation-policy.js'
        self.assertTrue(script.exists())
        before = target.read_text(encoding='utf-8')
        original = target.read_bytes()
        try:
            result = subprocess.run([sys.executable, str(script)], cwd=str(ROOT),
                                    capture_output=True, text=True)
            regenerated = target.read_text(encoding='utf-8')
        finally:
            # Never leave a modified policy file (or its line endings) behind.
            target.write_bytes(original)
        self.assertEqual(result.returncode, 0, result.stdout[-400:] + result.stderr[-400:])
        self.assertEqual(before, regenerated,
                         'operation-policy.js is stale: regenerate it from TOOL_SCOPES')


class DecisionBindingTests(unittest.TestCase):
    """The response-binding rules, exercised without a socket."""

    def gateway(self):
        from ai_bridge.owngateway import OwnerGateway
        return OwnerGateway(audience=f'http://127.0.0.1:9/mcp', env={}, url='https://gw.example.com',
                            secret='s3cret', required=True)

    def sent(self):
        return {'request_id': 'a' * 32, 'nonce': 'b' * 32, 'audience': 'http://127.0.0.1:9/mcp',
                'operation': 'get_rfq', 'scope': 'rfq.read', 'platform': 'made-eg', 'record': 'R-1'}

    def decision(self, **overrides):
        base = {'request_id': 'a' * 32, 'nonce': 'b' * 32, 'audience': 'http://127.0.0.1:9/mcp',
                'operation': 'get_rfq', 'scope': 'rfq.read', 'platform': 'made-eg', 'record': 'R-1',
                'client_id': 'cli_1', 'kind': 'chatgpt', 'scopes': ['mcp.access'],
                'platforms': ['made-eg'], 'platform_mode': 'selected',
                'expires_at': int(time.time()) + 10}
        base.update(overrides)
        return base

    def test_mismatched_or_stale_decisions_are_invalid(self):
        from ai_bridge.store import BridgeError
        gateway = self.gateway()
        gateway._validate(self.decision(), self.sent())
        for field, value in (('request_id', 'z' * 32), ('nonce', 'y' * 32),
                             ('operation', 'delete_rfq'), ('platform', 'tenders-sa'),
                             ('record', 'R-2'), ('audience', 'http://evil.example'),
                             ('platform_mode', 'everything')):
            with self.subTest(field=field):
                with self.assertRaises(BridgeError) as caught:
                    gateway._validate(self.decision(**{field: value}), self.sent())
                self.assertEqual(caught.exception.status, 503)
                self.assertIn('gateway_invalid_response', str(caught.exception))
        with self.assertRaises(BridgeError):
            gateway._validate(self.decision(expires_at=int(time.time()) - 60), self.sent())

    def test_required_gateway_without_configuration_refuses_to_start(self):
        from ai_bridge.owngateway import OwnerGateway
        with self.assertRaises(RuntimeError):
            OwnerGateway(env={'OWNER_GATEWAY_REQUIRED': '1'})
        with self.assertRaises(RuntimeError):
            OwnerGateway(env={'APP_ENV': 'production'})
        with self.assertRaises(RuntimeError):
            OwnerGateway(env={'OWNER_TOKEN': 'same', 'OWNER_GATEWAY_VERIFY_SECRET': 'same',
                              'OWNER_GATEWAY_URL': 'https://gw.example.com'})
        local = OwnerGateway(env={})
        self.assertFalse(local.authoritative)
        self.assertEqual(local.describe()['mode'], 'local_development')
        production = OwnerGateway(env={'OWNER_GATEWAY_URL': 'https://gw.example.com',
                                       'OWNER_GATEWAY_VERIFY_SECRET': 'x', 'APP_ENV': 'production'})
        self.assertTrue(production.authoritative)
        self.assertTrue(production.describe()['cache'] == 'none')


if __name__ == '__main__':
    unittest.main()
