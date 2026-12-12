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
        cls.worker_port = free_port()
        cls.worker_base = f'http://127.0.0.1:{cls.worker_port}'

        # The Worker reads secrets from .dev.vars; keep the previous file and restore it.
        dev_vars = GATEWAY_DIR / '.dev.vars'
        cls._dev_vars_backup = dev_vars.read_bytes() if dev_vars.exists() else None
        dev_vars.write_text(
            f'OWNER_TOKEN={cls.owner_token}\nSIGNING_KEY={cls.signing_key}\n'
            f'VERIFY_SECRET={cls.verify_secret}\n', encoding='utf-8')

        shutil.rmtree(GATEWAY_DIR / '.wrangler' / 'state', ignore_errors=True)
        env = {**os.environ, 'CI': '1', 'WRANGLER_SEND_METRICS': 'false'}
        cls.worker_log = tempfile.TemporaryFile()
        schema = subprocess.run(['node', str(WRANGLER), 'd1', 'execute', 'rfq-owner-gateway',
                                 '--local', '--file', 'schema.sql'],
                                cwd=GATEWAY_DIR, env=env, capture_output=True, text=True)
        if schema.returncode != 0:
            cls.tearDownClass()
            raise RuntimeError('schema could not be applied: ' + schema.stderr[-400:])
        cls.worker = subprocess.Popen(
            ['node', str(WRANGLER), 'dev', '--port', str(cls.worker_port), '--ip', '127.0.0.1'],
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
        cls.bridge_port = free_port()
        cls.bridge_base = f'http://127.0.0.1:{cls.bridge_port}'
        cls.origin = 'http://127.0.0.1:8788'
        cls._env_backup = {key: os.environ.get(key) for key in (
            'OWNER_GATEWAY_URL', 'OWNER_GATEWAY_VERIFY_SECRET', 'OWNER_GATEWAY_REQUIRED',
            'OWNER_GATEWAY_TIMEOUT_MS', 'APP_ENV', 'OWNER_TOKEN')}
        os.environ.update({
            'OWNER_GATEWAY_URL': cls.worker_base,
            'OWNER_GATEWAY_VERIFY_SECRET': cls.verify_secret,
            'OWNER_GATEWAY_REQUIRED': '1',
            'OWNER_GATEWAY_TIMEOUT_MS': '3000',
            'APP_ENV': 'development',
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
            if getattr(cls, '_dev_vars_backup', None) is None:
                dev_vars.unlink(missing_ok=True)
            else:
                dev_vars.write_bytes(cls._dev_vars_backup)
            for key, value in getattr(cls, '_env_backup', {}).items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            if getattr(cls, 'tmp', None):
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

    # ---------- token-level revocation and delegated issuance ----------
    def oauth_tokens(self, scopes='mcp.access rfq.read', grant_platforms=('made-eg',)):
        registered = self.oauth_register(scopes=scopes)
        self.activate_oauth_client(registered['client_id'], platforms=grant_platforms)
        verifier = 'q' * 48
        issued = self.oauth_exchange(registered['client_id'],
                                     self.oauth_code(registered['client_id'], verifier), verifier)
        self.assertEqual(issued.status_code, 200, issued.text)
        return registered, issued.json()

    def test_11_access_token_revocation_is_authoritative(self):
        registered, tokens = self.oauth_tokens()
        self.assertFalse(self.mcp(tokens['access_token'], 'list_rfqs').is_error)
        revoked = self.http.post('/api/ai/oauth/revoke', data={'token': tokens['access_token']})
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertTrue(revoked.json()['revoked'])
        denied = self.mcp(tokens['access_token'], 'list_rfqs')
        self.assertTrue(denied.is_error)
        self.assertIn('token_revoked', text(denied))
        # Unknown or already-revoked tokens get the same non-disclosing answer.
        again = self.http.post('/api/ai/oauth/revoke', data={'token': tokens['access_token']})
        self.assertEqual(again.status_code, 200)
        unknown = self.http.post('/api/ai/oauth/revoke', data={'token': 'not-a-real-token'})
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(unknown.json()['revoked'], False)

    def test_12_family_revocation_invalidates_live_access_tokens(self):
        registered, tokens = self.oauth_tokens()
        rotated = self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']})
        self.assertEqual(rotated.status_code, 200, rotated.text)
        second = rotated.json()
        self.assertFalse(self.mcp(second['access_token'], 'list_rfqs').is_error)
        # Replaying the rotated refresh token is reuse; the family must die at the Worker too,
        # so the access token that family already minted stops authorizing immediately.
        reuse = self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']})
        self.assertEqual(reuse.status_code, 400, reuse.text)
        dead = self.mcp(second['access_token'], 'list_rfqs')
        self.assertTrue(dead.is_error)
        self.assertIn('token_family_revoked', text(dead))

    def test_13_issuance_requires_a_real_authorization_transaction(self):
        registered = self.oauth_register()
        self.activate_oauth_client(registered['client_id'])
        client_id = registered['client_id']
        # No grant at all: the service credential alone must not mint a token.
        missing = http_json(self.worker_base + '/v1/oauth/issue', 'POST',
                            {'client_id': client_id, 'requested_scopes': ['mcp.access']},
                            headers={'x-service-key': self.verify_secret})
        self.assertEqual(missing[0], 403, missing[1])
        self.assertEqual(missing[1]['error'], 'grant_required')
        # A fabricated grant is refused.
        fake = http_json(self.worker_base + '/v1/oauth/issue', 'POST',
                         {'client_id': client_id, 'grant_id': 'g_deadbeefdeadbeef',
                          'requested_scopes': ['mcp.access']},
                         headers={'x-service-key': self.verify_secret})
        self.assertEqual(fake[0], 403, fake[1])
        self.assertEqual(fake[1]['error'], 'unknown_grant')
        # A real grant spent by the code exchange cannot be used a second time.
        grant = http_json(self.worker_base + '/v1/oauth/grant', 'POST',
                          {'client_id': client_id, 'scopes': ['mcp.access', 'rfq.read'],
                           'audience': f'{self.bridge_base}/mcp'},
                          headers={'x-service-key': self.verify_secret})
        self.assertEqual(grant[0], 200, grant[1])
        grant_id = grant[1]['grant_id']
        verifier = 'r' * 48
        # The bridge creates its own grant at consent time; this one is spent directly.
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
        # A grant for one client cannot mint for another.
        other = self.oauth_register()
        self.activate_oauth_client(other['client_id'])
        cross = http_json(self.worker_base + '/v1/oauth/issue', 'POST',
                          {'client_id': other['client_id'], 'grant_id': grant_id,
                           'requested_scopes': ['mcp.access']},
                          headers={'x-service-key': self.verify_secret})
        self.assertEqual(cross[0], 403, cross[1])

    # ---------- authoritative OAuth ----------
    def oauth_register(self, scopes='mcp.access rfq.read'):
        response = self.http.post('/api/ai/oauth/register', json={
            'client_name': 'QA MCP client',
            'redirect_uris': ['http://127.0.0.1:8899/callback'],
            'scope': scopes,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def oauth_code(self, client_id, verifier, scope='mcp.access rfq.read',
                   redirect='http://127.0.0.1:8899/callback'):
        import base64
        import hashlib
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        response = self.http.get('/api/ai/oauth/authorize', params={
            'response_type': 'code', 'client_id': client_id, 'redirect_uri': redirect,
            'scope': scope, 'code_challenge': challenge, 'code_challenge_method': 'S256',
        })
        self.assertEqual(response.status_code, 302, response.text)
        return re.search(r'code=([^&]+)', response.headers['location']).group(1)

    def oauth_exchange(self, client_id, code, verifier):
        return self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'authorization_code', 'code': code,
            'code_verifier': verifier, 'client_id': client_id})

    def activate_oauth_client(self, client_id, platform_mode='selected', platforms=('made-eg',)):
        enabled = http_json(self.worker_base + f'/v1/clients/{client_id}/enable', 'POST',
                            {'enabled': True}, headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(enabled[0], 200, enabled[1])
        granted = http_json(self.worker_base + f'/v1/clients/{client_id}/platforms', 'POST',
                            {'platform_mode': platform_mode, 'platforms': list(platforms)},
                            headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(granted[0], 200, granted[1])

    def test_07_oauth_needs_owner_activation_then_authorizes(self):
        registered = self.oauth_register()
        self.assertTrue(registered.get('owner_activation_required'))
        verifier = 'v' * 48
        code = self.oauth_code(registered['client_id'], verifier)
        # No token may be issued before the owner activates the Worker client.
        refused = self.oauth_exchange(registered['client_id'], code, verifier)
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertIn('oauth_client_not_activated', refused.text)

        self.activate_oauth_client(registered['client_id'])
        code = self.oauth_code(registered['client_id'], verifier)
        issued = self.oauth_exchange(registered['client_id'], code, verifier)
        self.assertEqual(issued.status_code, 200, issued.text)
        access = issued.json()['access_token']
        listing = payload(self.mcp(access, 'list_rfqs'))
        self.assertEqual([item['id'] for item in listing['items']], ['GW-EG-1'])
        self.assertTrue(self.mcp(access, 'get_rfq', {'id': 'GW-SA-1'}).is_error)

    def test_08_oauth_refresh_rotation_and_reuse_detection(self):
        registered = self.oauth_register()
        self.activate_oauth_client(registered['client_id'])
        verifier = 'w' * 48
        issued = self.oauth_exchange(registered['client_id'],
                                     self.oauth_code(registered['client_id'], verifier), verifier)
        self.assertEqual(issued.status_code, 200, issued.text)
        first = issued.json()
        rotated = self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'refresh_token', 'refresh_token': first['refresh_token']})
        self.assertEqual(rotated.status_code, 200, rotated.text)
        second = rotated.json()
        self.assertNotEqual(second['refresh_token'], first['refresh_token'])
        self.assertFalse(self.mcp(second['access_token'], 'list_rfqs').is_error)
        # Replaying the rotated refresh token is treated as a compromise: the family dies.
        reuse = self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'refresh_token', 'refresh_token': first['refresh_token']})
        self.assertEqual(reuse.status_code, 400, reuse.text)
        self.assertIn('refresh_token_reuse', reuse.text)
        after = self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'refresh_token', 'refresh_token': second['refresh_token']})
        self.assertEqual(after.status_code, 400, after.text)

    def test_09_oauth_escalation_replay_and_redirect_rules(self):
        registered = self.oauth_register(scopes='mcp.access rfq.read')
        self.activate_oauth_client(registered['client_id'])
        # The service may not ask for a scope the transaction did not authorize.
        grant = http_json(self.worker_base + '/v1/oauth/grant', 'POST',
                          {'client_id': registered['client_id'], 'scopes': ['mcp.access', 'rfq.read'],
                           'audience': f'{self.bridge_base}/mcp'},
                          headers={'x-service-key': self.verify_secret})
        self.assertEqual(grant[0], 200, grant[1])
        escalation = http_json(self.worker_base + '/v1/oauth/issue', 'POST',
                               {'client_id': registered['client_id'],
                                'grant_id': grant[1]['grant_id'],
                                'requested_scopes': ['mcp.access', 'backup.download']},
                               headers={'x-service-key': self.verify_secret})
        self.assertEqual(escalation[0], 403, escalation[1])
        self.assertEqual(escalation[1]['error'], 'scope_escalation')
        # A code is single-use.
        verifier = 'x' * 48
        code = self.oauth_code(registered['client_id'], verifier)
        self.assertEqual(self.oauth_exchange(registered['client_id'], code, verifier).status_code, 200)
        replay = self.oauth_exchange(registered['client_id'], code, verifier)
        self.assertEqual(replay.status_code, 400, replay.text)
        # An exact redirect URI is required.
        mismatched = self.http.get('/api/ai/oauth/authorize', params={
            'response_type': 'code', 'client_id': registered['client_id'],
            'redirect_uri': 'http://127.0.0.1:8899/other', 'scope': 'mcp.access',
            'code_challenge': 'c' * 43, 'code_challenge_method': 'S256'})
        self.assertEqual(mismatched.status_code, 400, mismatched.text)
        # An expired code is refused.
        verifier = 'y' * 48
        code = self.oauth_code(registered['client_id'], verifier)
        from ai_bridge.store import Store
        with Store(Path(self.tmp.name)).tx() as db:
            db.execute('UPDATE oauth_codes SET expires_at=? WHERE code_hash=?',
                       (time.time() - 1, __import__('ai_bridge.oauth', fromlist=['digest']).digest(code)))
        expired = self.oauth_exchange(registered['client_id'], code, verifier)
        self.assertEqual(expired.status_code, 400, expired.text)
        self.assertIn('expired', expired.text)

    def test_10_oauth_revocation_is_immediate(self):
        registered = self.oauth_register()
        self.activate_oauth_client(registered['client_id'])
        verifier = 'z' * 48
        issued = self.oauth_exchange(registered['client_id'],
                                     self.oauth_code(registered['client_id'], verifier), verifier)
        self.assertEqual(issued.status_code, 200, issued.text)
        access = issued.json()['access_token']
        self.assertFalse(self.mcp(access, 'list_rfqs').is_error)
        revoked = http_json(self.worker_base + f"/v1/clients/{registered['client_id']}/revoke",
                            'POST', {}, headers={'Authorization': 'Bearer ' + self.owner_token})
        self.assertEqual(revoked[0], 200, revoked[1])
        denied = self.mcp(access, 'list_rfqs')
        self.assertTrue(denied.is_error)
        self.assertIn('revoked_or_disabled', text(denied))
        refreshed = self.http.post('/api/ai/oauth/token', data={
            'grant_type': 'refresh_token', 'refresh_token': issued.json()['refresh_token']})
        self.assertEqual(refreshed.status_code, 403, refreshed.text)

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
