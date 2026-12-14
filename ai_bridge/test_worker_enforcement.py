"""RC.1 Decision 2 and Decision 3, proven against the real application.

Decision 2 - one explicitly configured public origin. The OAuth issuer, both
``/.well-known`` documents, the advertised endpoints, the ``resource`` value, the token
audience and the audience the Owner Gateway is asked about all come from
``RFQ_PUBLIC_ORIGIN``. Nothing is derived from ``Host`` or ``X-Forwarded-*``, because those
are attacker controlled; a spoofed value must therefore leave the issuer untouched.

Decision 3 - ``RFQ_REQUIRE_WORKER`` is a runtime enforcement switch, not a test flag. With it
enabled every protected operation needs an Owner Gateway decision, and every failure mode
(missing configuration, connection refused, timeout, 5xx, malformed response, denial,
unreachable limiter) refuses the call. There is no error path that falls back to the local
permissive SQLite view - the last test proves a locally valid credential is refused while the
gateway is unreachable.

The gateway here is a local stub: it speaks the same HTTP contract as ``owner-gateway/worker.js``
and lets each failure mode be produced on purpose. No Cloudflare account, no remote D1, no
network egress, and every directory is a temporary one.
"""
import asyncio
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'

#: A synthetic origin. ``.invalid`` is reserved by RFC 2606, so this can never be mistaken for
#: - or resolve to - a real deployment.
PUBLIC_ORIGIN = 'https://rfq-auth.example.invalid'
ISSUER = PUBLIC_ORIGIN

ENV_KEYS = ('APP_ENV', 'RFQ_PUBLIC_ORIGIN', 'RFQ_PUBLIC_ORIGIN_FILE', 'OWNER_GATEWAY_URL',
            'OWNER_GATEWAY_VERIFY_SECRET', 'OWNER_GATEWAY_REQUIRED', 'OWNER_GATEWAY_TIMEOUT_MS',
            'RFQ_REQUIRE_WORKER', 'RATE_LIMIT_BACKEND', 'RFQ_COOKIE_SECURE', 'OWNER_TOKEN',
            'RFQ_ALLOW_HTTPS_ORIGIN', 'RFQ_ENV')


def free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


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


class Environment:
    """Apply a set of environment variables for the duration of one test."""

    def __init__(self, **values):
        self.values = values
        self.saved = {}

    def __enter__(self):
        for key in ENV_KEYS:
            self.saved[key] = os.environ.get(key)
            os.environ.pop(key, None)
        for key, value in self.values.items():
            if value is not None:
                os.environ[key] = str(value)
        return self

    def __exit__(self, *_):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return False


class StubGateway:
    """A local Owner Gateway that can be told how to fail.

    It records every request the bridge made, so a test can assert exactly which operation,
    scope, platform, record and audience the bridge asked about - and that the audience is the
    configured origin rather than anything that arrived in a header.
    """

    def __init__(self, mode='allow'):
        self.mode = mode
        self.calls = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get('content-length') or 0)
                raw = self.rfile.read(length) if length else b'{}'
                try:
                    body = json.loads(raw or b'{}')
                except ValueError:
                    body = {}
                stub.calls.append({'path': self.path, 'body': body,
                                   'service_key': self.headers.get('x-service-key')})
                status, payload = stub.answer(self.path, body)
                out = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                try:
                    self.send_response(status)
                    self.send_header('content-type', 'application/json')
                    self.send_header('content-length', str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                except OSError:
                    pass  # the bridge already gave up, which is what a timeout test wants

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.base = f'http://127.0.0.1:{self.port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    # ---------- lifecycle ----------
    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        return False

    # ---------- behaviour ----------
    def decision(self, body, audience=None):
        return {
            'ok': True,
            'decision': {
                'request_id': body.get('request_id'), 'nonce': body.get('nonce'),
                'audience': body.get('audience') if audience is None else audience,
                'operation': body.get('operation'), 'scope': body.get('scope', ''),
                'platform': body.get('platform', ''), 'record': body.get('record', ''),
                'client_id': 'cli_stub', 'kind': 'chatgpt',
                'scopes': ['mcp.access', 'rfq.read', 'rfq.create', 'rfq.update'],
                'platforms': ['made-eg'], 'platform_mode': 'selected',
                'issued_at': body.get('issued_at'), 'expires_at': int(time.time()) + 15,
            },
        }

    def answer(self, path, body):
        if self.mode == 'sleep':
            time.sleep(2)
        if path == '/v1/ratelimit':
            if self.mode == 'limiter_down':
                return 503, {'allowed': False, 'error': 'kill_switch_active'}
            return 200, {'allowed': True, 'used': 1, 'limit': 120, 'window': 60,
                         'retry_after': 60}
        if path != '/v1/authorize':
            return 404, {'error': 'not_found'}
        if self.mode == 'deny_invalid_token':
            return 401, {'ok': False, 'error': 'invalid_token'}
        if self.mode == 'deny_revoked':
            return 403, {'ok': False, 'error': 'revoked_or_disabled'}
        if self.mode == 'deny_platform':
            return 403, {'ok': False, 'error': 'platform_access_denied'}
        if self.mode == 'deny_unknown_operation':
            return 403, {'ok': False, 'error': 'unknown_operation'}
        if self.mode == 'deny_missing_scope':
            return 403, {'ok': False, 'error': 'missing_scope', 'scope': 'rfq.read'}
        if self.mode == 'error500':
            return 500, {'error': 'gateway_error'}
        if self.mode == 'not_json':
            return 200, b'<html>not json</html>'
        if self.mode == 'wrong_audience':
            return 200, self.decision(body, audience='https://evil.invalid/mcp')
        return 200, self.decision(body)


def serve(app, port):
    """Run the real ASGI app on loopback, exactly as ``__main__`` does."""
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port,
                                           access_log=False, log_level='critical'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            return server, thread
        time.sleep(.05)
    raise RuntimeError('bridge failed to start')


class Bridge:
    """One isolated bridge process: its own data directory, its own port, its own stop."""

    def __init__(self, **env):
        self.env = env
        self.tmp = None
        self.server = None
        self.thread = None
        self.base = None
        self._http = None

    def __enter__(self):
        SCRATCH.mkdir(exist_ok=True)
        self._tempdir = tempfile.TemporaryDirectory(dir=str(SCRATCH))
        self.port = free_port()
        self.base = f'http://127.0.0.1:{self.port}'
        self._environment = Environment(**{'APP_ENV': 'development', **self.env}).__enter__()
        from ai_bridge.server import create_app
        self.app = create_app(Path(self._tempdir.name), self.port, 'http://127.0.0.1:8788')
        self.server, self.thread = serve(self.app, self.port)
        return self

    def __exit__(self, *_):
        try:
            if self._http is not None:
                self._http.close()
            self.server.should_exit = True
            self.thread.join(10)
        finally:
            self._environment.__exit__()
            self._tempdir.cleanup()
        return False

    # ---------- helpers ----------
    @property
    def http(self):
        if self._http is None:
            import httpx2
            self._http = httpx2.Client(base_url=self.base, follow_redirects=False)
        return self._http

    @property
    def owner_headers(self):
        return {'Origin': 'http://127.0.0.1:8788', 'X-RFQ-Review': '1'}

    def bootstrap_owner(self):
        """Complete the owner bootstrap the way the operator does: the single-use link."""
        import re
        link = (Path(self._tempdir.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        response = self.http.get('/api/ai/bootstrap', params={'code': code})
        return self.enable_intake()

    def enable_intake(self):
        enabled = self.http.post('/api/ai/config', json={'enabled': True},
                                 headers=self.owner_headers)
        return enabled

    def mcp(self, token, tool, arguments=None):
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, arguments or {})
        return asyncio.run(run())


class PublicOriginValidationTests(unittest.TestCase):
    """Decision 2: the value is validated once, at startup, and never repaired."""

    def resolve(self, origin, **env):
        from ai_bridge.oauth import resolve_public_origin
        values = {key: None for key in ENV_KEYS}
        values.update(env)
        with Environment(**values):
            return resolve_public_origin(port=8801, env=dict(os.environ), explicit=origin)

    def test_a_valid_origin_is_normalised_and_accepted(self):
        for value, expected in (
                ('https://rfq-auth.example.invalid', 'https://rfq-auth.example.invalid'),
                ('https://rfq-auth.example.invalid/', 'https://rfq-auth.example.invalid'),
                ('https://RFQ-Auth.Example.Invalid', 'https://rfq-auth.example.invalid'),
                ('https://rfq-auth.example.invalid:8443',
                 'https://rfq-auth.example.invalid:8443'),
                ('http://127.0.0.1:8800', 'http://127.0.0.1:8800')):
            with self.subTest(value=value):
                self.assertEqual(self.resolve(value), expected)

    def test_an_origin_is_never_a_url(self):
        """A path, query, fragment or credentials would change what the issuer means."""
        from ai_bridge.oauth import validate_public_origin
        for value in ('https://rfq-auth.example.invalid/mcp',
                      'https://rfq-auth.example.invalid/api/ai',
                      'https://rfq-auth.example.invalid?x=1',
                      'https://rfq-auth.example.invalid#fragment',
                      'https://owner:secret@rfq-auth.example.invalid',
                      'https://rfq-auth.example.invalid:',
                      'ftp://rfq-auth.example.invalid',
                      'rfq-auth.example.invalid',
                      '//rfq-auth.example.invalid',
                      'https://',
                      '',
                      '   '):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_public_origin(value)

    def test_https_is_required_outside_local_mode(self):
        from ai_bridge.oauth import validate_public_origin
        with self.assertRaises(ValueError):
            validate_public_origin('http://rfq-auth.example.invalid', production=True)
        with self.assertRaises(ValueError):
            # Even in local mode, plain http on a public name is refused: only loopback may.
            validate_public_origin('http://rfq-auth.example.invalid', production=False)

    def test_local_development_keeps_an_explicit_loopback_origin(self):
        from ai_bridge.oauth import resolve_public_origin
        with Environment(APP_ENV='development'):
            # Nothing configured: the documented local default, derived from the port only.
            self.assertEqual(resolve_public_origin(port=8801), 'http://127.0.0.1:8801')
        with Environment(APP_ENV='development', RFQ_PUBLIC_ORIGIN='http://127.0.0.1:9900'):
            self.assertEqual(resolve_public_origin(port=8801), 'http://127.0.0.1:9900')

    def test_production_refuses_to_start_without_a_public_origin(self):
        from ai_bridge.oauth import resolve_public_origin
        with Environment(APP_ENV='production'):
            with self.assertRaises(RuntimeError) as missing:
                resolve_public_origin(port=8801)
            self.assertIn('RFQ_PUBLIC_ORIGIN', str(missing.exception))

    def test_production_refuses_an_invalid_public_origin(self):
        from ai_bridge.oauth import resolve_public_origin
        for value in ('http://rfq-auth.example.invalid',      # not https
                      'https://127.0.0.1',                    # a loopback issuer
                      'https://localhost:8443',
                      'https://rfq-auth.example.invalid/mcp',  # a path
                      ''):
            with self.subTest(value=value):
                with Environment(APP_ENV='production', RFQ_PUBLIC_ORIGIN=value or None):
                    with self.assertRaises(RuntimeError):
                        resolve_public_origin(port=8801)

    def test_a_settings_file_is_an_acceptable_source(self):
        from ai_bridge.oauth import resolve_public_origin
        folder = Path(tempfile.mkdtemp(prefix='origin-', dir=str(SCRATCH)))
        settings = folder / 'public-origin'
        settings.write_text(PUBLIC_ORIGIN + '\n', encoding='utf-8')
        with Environment(APP_ENV='production', RFQ_PUBLIC_ORIGIN_FILE=settings):
            self.assertEqual(resolve_public_origin(port=8801), PUBLIC_ORIGIN)
        with Environment(APP_ENV='production',
                         RFQ_PUBLIC_ORIGIN_FILE=str(folder / 'absent')):
            with self.assertRaises(RuntimeError):
                resolve_public_origin(port=8801)

    def test_the_env_switch_reaches_the_same_decision(self):
        from ai_bridge.authz import enforcement_environment, worker_required
        with Environment(APP_ENV='development'):
            self.assertFalse(worker_required())
            self.assertNotIn('OWNER_GATEWAY_REQUIRED', enforcement_environment())
        with Environment(APP_ENV='development', RFQ_REQUIRE_WORKER='1'):
            self.assertTrue(worker_required())
            self.assertEqual(enforcement_environment()['OWNER_GATEWAY_REQUIRED'], '1')
        with Environment(APP_ENV='development', RFQ_REQUIRE_WORKER='true'):
            self.assertTrue(worker_required(), 'the documented "true" spelling must work too')
        with Environment(APP_ENV='production'):
            self.assertTrue(worker_required())
        with Environment(APP_ENV='development', RFQ_REQUIRE_WORKER='0'):
            self.assertFalse(worker_required())


class IssuerWiringTests(unittest.TestCase):
    """Decision 2: one origin drives every OAuth surface, and headers cannot change it."""

    @classmethod
    def setUpClass(cls):
        cls.bridge = Bridge(RFQ_PUBLIC_ORIGIN=PUBLIC_ORIGIN).__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.bridge.__exit__()

    def test_the_authorization_server_metadata_is_built_from_the_origin(self):
        data = self.bridge.http.get('/.well-known/oauth-authorization-server').json()
        self.assertEqual(data['issuer'], ISSUER)
        for field in ('authorization_endpoint', 'token_endpoint', 'registration_endpoint',
                      'revocation_endpoint'):
            self.assertTrue(data[field].startswith(ISSUER + '/'), (field, data[field]))

    def test_the_protected_resource_metadata_is_built_from_the_origin(self):
        data = self.bridge.http.get('/.well-known/oauth-protected-resource').json()
        self.assertEqual(data['resource'], ISSUER + '/mcp')
        self.assertEqual(data['authorization_servers'], [ISSUER])

    def test_the_advertised_mcp_endpoint_is_the_origin(self):
        status = self.bridge.http.get('/api/ai/status').json()
        self.assertEqual(status['endpoint'], ISSUER + '/mcp',
                         'the endpoint the owner is told to configure must be the public one')

    def test_a_spoofed_host_or_forwarded_header_cannot_change_the_issuer(self):
        """The whole point of Decision 2: the issuer is configuration, not a header."""
        spoofed = {'X-Forwarded-Host': 'evil.invalid', 'X-Forwarded-Proto': 'https',
                   'Forwarded': 'host=evil.invalid;proto=https',
                   'X-Original-Host': 'evil.invalid'}
        # The genuine Host (the socket) still answers, and the issuer is unchanged.
        honest = self.bridge.http.get('/.well-known/oauth-authorization-server', headers=spoofed)
        self.assertEqual(honest.status_code, 200, honest.text)
        self.assertEqual(honest.json()['issuer'], ISSUER)
        self.assertNotIn('evil.invalid', honest.text)
        resource = self.bridge.http.get('/.well-known/oauth-protected-resource', headers=spoofed)
        self.assertEqual(resource.json()['resource'], ISSUER + '/mcp')
        self.assertNotIn('evil.invalid', resource.text)
        # A forged Host is refused outright rather than believed.
        forged = self.bridge.http.get('/.well-known/oauth-authorization-server',
                                      headers={'Host': 'evil.invalid'})
        self.assertEqual(forged.status_code, 403, forged.text)
        self.assertIn('Invalid Host', forged.text)

    def test_the_token_audience_is_the_configured_origin(self):
        """End to end: the audience stored at issuance is the origin, not the socket."""
        from ai_bridge.store import Store
        bridge = self.bridge
        bridge.bootstrap_owner()
        registered = bridge.http.post('/api/ai/oauth/register', json={
            'client_name': 'QA MCP client', 'redirect_uris': ['http://127.0.0.1:8899/callback'],
            'scope': 'mcp.access rfq.read'})
        self.assertEqual(registered.status_code, 201, registered.text)
        client_id = registered.json()['client_id']
        verifier = 'z' * 48
        import base64
        import hashlib
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        started = bridge.http.get('/api/ai/oauth/authorize', params={
            'response_type': 'code', 'client_id': client_id,
            'redirect_uri': 'http://127.0.0.1:8899/callback', 'scope': 'mcp.access rfq.read',
            'code_challenge': challenge.decode().rstrip('='), 'code_challenge_method': 'S256'})
        self.assertEqual(started.status_code, 302, started.text)
        self.assertTrue(started.headers['location'].startswith('http://127.0.0.1:8899/callback?'),
                        started.headers['location'])
        import re
        code = re.search(r'code=([^&]+)', started.headers['location']).group(1)
        issued = bridge.http.post('/api/ai/oauth/token', data={
            'grant_type': 'authorization_code', 'code': code,
            'code_verifier': verifier, 'client_id': client_id})
        self.assertEqual(issued.status_code, 200, issued.text)
        with Store(Path(bridge._tempdir.name)).tx() as db:
            audiences = [row[0] for row in db.execute('SELECT audience FROM oauth_tokens')]
        self.assertTrue(audiences, 'no token was stored')
        self.assertEqual(set(audiences), {ISSUER + '/mcp'},
                         'the token audience must be the configured origin')
        # Redirect URIs are still matched exactly: no prefix matching, no open redirect.
        wrong = bridge.http.get('/api/ai/oauth/authorize', params={
            'response_type': 'code', 'client_id': client_id,
            'redirect_uri': 'http://127.0.0.1:8899/callback/../elsewhere',
            'scope': 'mcp.access', 'code_challenge': challenge.decode().rstrip('='),
            'code_challenge_method': 'S256'})
        self.assertEqual(wrong.status_code, 400, wrong.text)


class EnforcementStartupTests(unittest.TestCase):
    """Decision 3: the switch is enforced at startup, with a clear refusal."""

    def build(self, **env):
        values = {key: None for key in ENV_KEYS}
        values.update(env)
        folder = tempfile.TemporaryDirectory(dir=str(SCRATCH))
        try:
            with Environment(**values):
                from ai_bridge.server import create_app
                return create_app(Path(folder.name), free_port(), 'http://127.0.0.1:8788')
        finally:
            folder.cleanup()

    def test_required_gateway_without_configuration_refuses_to_start(self):
        with self.assertRaises(RuntimeError) as missing:
            self.build(RFQ_REQUIRE_WORKER='1')
        self.assertIn('RFQ_REQUIRE_WORKER', str(missing.exception))
        self.assertIn('OWNER_GATEWAY_URL', str(missing.exception))

    def test_required_gateway_without_a_service_secret_refuses_to_start(self):
        with self.assertRaises(RuntimeError) as missing:
            self.build(RFQ_REQUIRE_WORKER='1',
                       OWNER_GATEWAY_URL='http://127.0.0.1:9')
        self.assertIn('RFQ_REQUIRE_WORKER', str(missing.exception))

    def test_the_service_secret_may_not_be_the_owner_token(self):
        with self.assertRaises(RuntimeError):
            self.build(RFQ_REQUIRE_WORKER='1', OWNER_GATEWAY_URL='http://127.0.0.1:9',
                       OWNER_GATEWAY_VERIFY_SECRET='shared', OWNER_TOKEN='shared')

    def test_the_switch_alone_makes_the_gateway_authoritative(self):
        """No OWNER_GATEWAY_REQUIRED in the environment: RFQ_REQUIRE_WORKER did this."""
        self.assertIsNone(os.environ.get('OWNER_GATEWAY_REQUIRED'))
        with StubGateway() as gateway:
            with Bridge(RFQ_REQUIRE_WORKER='1', OWNER_GATEWAY_URL=gateway.base,
                        OWNER_GATEWAY_VERIFY_SECRET='s' * 32) as bridge:
                status = bridge.http.get('/api/ai/status')
                self.assertNotIn('OWNER_GATEWAY_REQUIRED', os.environ)
                self.assertEqual(status.json()['authorization']['mode'], 'authoritative')

    def test_without_the_switch_development_stays_local_and_says_so(self):
        with Bridge() as bridge:
            described = bridge.http.get('/api/ai/status').json()['authorization']
            self.assertEqual(described['mode'], 'local_development')


class FailClosedEnforcementTests(unittest.TestCase):
    """Decision 3: every failure mode refuses the operation, with no local fallback."""

    def run_tool(self, gateway, tool='list_rfqs', arguments=None, **extra):
        """One protected MCP call through a bridge wired to ``gateway``."""
        env = {'RFQ_REQUIRE_WORKER': '1', 'RFQ_PUBLIC_ORIGIN': PUBLIC_ORIGIN, **extra}
        if gateway is None:
            env.update(OWNER_GATEWAY_URL=f'http://127.0.0.1:{free_port()}',
                       OWNER_GATEWAY_VERIFY_SECRET='s' * 32)
        else:
            env.update(OWNER_GATEWAY_URL=gateway.base,
                       OWNER_GATEWAY_VERIFY_SECRET='s' * 32)
        with Bridge(**env) as bridge:
            bridge.bootstrap_owner()
            return bridge, bridge.mcp('tok_' + 'a' * 24, tool, arguments)

    # ---------- the positive control ----------
    def test_an_allowed_decision_executes_the_operation(self):
        with StubGateway() as gateway:
            bridge, result = self.run_tool(gateway, 'list_rfqs')
            self.assertFalse(result.is_error, text(result))
            self.assertEqual(json.loads(result.content[0].text)['items'], [])
            authorize = [call for call in gateway.calls if call['path'] == '/v1/authorize']
            self.assertEqual(len(authorize), 1, gateway.calls)
            self.assertEqual(authorize[0]['body']['operation'], 'list_rfqs')
            self.assertEqual(authorize[0]['body']['scope'], 'rfq.read')
            self.assertEqual(authorize[0]['body']['audience'], ISSUER + '/mcp')
            self.assertEqual(authorize[0]['service_key'], 's' * 32)

    def test_the_platform_of_a_stored_record_is_what_the_worker_is_asked_about(self):
        """The caller cannot substitute a platform: the stored record decides."""
        with StubGateway() as gateway:
            with Bridge(RFQ_REQUIRE_WORKER='1', OWNER_GATEWAY_URL=gateway.base,
                        OWNER_GATEWAY_VERIFY_SECRET='s' * 32,
                        RFQ_PUBLIC_ORIGIN=PUBLIC_ORIGIN) as bridge:
                bridge.bootstrap_owner()
                created = bridge.http.post('/api/ai/central/draft',
                                           json={'record': record('D-1', 'made-eg'), 'revision': 0},
                                           headers=bridge.owner_headers)
                self.assertEqual(created.status_code, 200, created.text)
                read = bridge.mcp('tok_' + 'a' * 24, 'get_rfq', {'id': 'D-1'})
                self.assertFalse(read.is_error, text(read))
                asked = [call['body'] for call in gateway.calls
                         if call['path'] == '/v1/authorize']
                target = [body for body in asked if body['operation'] == 'get_rfq']
                self.assertTrue(target, asked)
                self.assertEqual(target[-1]['platform'], 'made-eg')
                self.assertEqual(target[-1]['record'], 'D-1')
                # A move to another tenant is refused locally, whatever the payload says.
                moved = bridge.mcp('tok_' + 'a' * 24, 'update_rfq', {
                    'id': 'D-1', 'patch': {'reporting': {'platformId': 'tenders-sa'}},
                    'revision': 1})
                self.assertTrue(moved.is_error)
                self.assertIn('platform_change_denied', text(moved))

    # ---------- transport failures ----------
    def test_an_unreachable_gateway_fails_closed(self):
        _, result = self.run_tool(None)
        self.assertTrue(result.is_error)
        self.assertIn('gateway_unavailable', text(result))

    def test_a_timed_out_gateway_fails_closed(self):
        with StubGateway('sleep') as gateway:
            started = time.time()
            _, result = self.run_tool(gateway, OWNER_GATEWAY_TIMEOUT_MS=250)
            self.assertTrue(result.is_error)
            self.assertIn('gateway_unavailable', text(result))
            self.assertLess(time.time() - started, 10, 'the bridge must give up, not hang')

    def test_a_5xx_gateway_fails_closed(self):
        with StubGateway('error500') as gateway:
            _, result = self.run_tool(gateway)
            self.assertTrue(result.is_error)
            self.assertIn('gateway_', text(result))
            self.assertNotIn('items', text(result))

    def test_a_malformed_response_fails_closed(self):
        with StubGateway('not_json') as gateway:
            _, result = self.run_tool(gateway)
            self.assertTrue(result.is_error)
            self.assertIn('gateway_invalid_response', text(result))

    def test_a_decision_for_another_audience_is_refused(self):
        with StubGateway('wrong_audience') as gateway:
            _, result = self.run_tool(gateway)
            self.assertTrue(result.is_error)
            self.assertIn('audience mismatch', text(result))

    # ---------- authorization failures ----------
    def test_invalid_credentials_are_rejected(self):
        with StubGateway('deny_invalid_token') as gateway:
            _, result = self.run_tool(gateway)
            self.assertTrue(result.is_error)
            self.assertIn('invalid_token', text(result))

    def test_revoked_credentials_are_rejected(self):
        with StubGateway('deny_revoked') as gateway:
            _, result = self.run_tool(gateway)
            self.assertTrue(result.is_error)
            self.assertIn('revoked_or_disabled', text(result))

    def test_an_unauthorized_platform_is_rejected(self):
        with StubGateway('deny_platform') as gateway:
            _, result = self.run_tool(gateway, 'get_rfq', {'id': 'D-1'})
            self.assertTrue(result.is_error)
            self.assertIn('platform_access_denied', text(result))

    def test_an_unknown_or_under_scoped_operation_is_rejected(self):
        with StubGateway('deny_unknown_operation') as gateway:
            _, result = self.run_tool(gateway)
            self.assertTrue(result.is_error)
            self.assertIn('unknown_operation', text(result))
        with StubGateway('deny_missing_scope') as gateway:
            _, result = self.run_tool(gateway)
            self.assertTrue(result.is_error)
            self.assertIn('missing_scope', text(result))

    # ---------- the fallback that must not exist ----------
    def test_a_locally_valid_credential_grants_nothing_while_the_gateway_is_down(self):
        """The SQLite row is not authority in this mode, so an outage cannot widen access."""
        dead = free_port()
        with Bridge(RFQ_REQUIRE_WORKER='1', OWNER_GATEWAY_URL=f'http://127.0.0.1:{dead}',
                    OWNER_GATEWAY_VERIFY_SECRET='s' * 32) as bridge:
            bridge.bootstrap_owner()
            created = bridge.http.post('/api/ai/clients', json={
                'name': 'local-only', 'scopes': ['mcp.access', 'rfq.read'],
                'platforms': ['made-eg'], 'platform_mode': 'selected', 'kind': 'chatgpt',
                'expires_in_hours': None, 'rate_limit': 120}, headers=bridge.owner_headers)
            self.assertEqual(created.status_code, 200, created.text)
            token = created.json()['token']
            refused = bridge.mcp(token, 'list_rfqs')
            self.assertTrue(refused.is_error,
                            'a locally minted credential must not survive a gateway outage')
            self.assertIn('gateway_unavailable', text(refused))

    # ---------- shared rate limiter interplay ----------
    def test_the_shared_limiter_cannot_bypass_or_soften_authorization(self):
        # Authorization denies while the limiter would allow: the authorization stands.
        with StubGateway('deny_missing_scope') as gateway:
            _, result = self.run_tool(gateway, RATE_LIMIT_BACKEND='worker')
            self.assertTrue(result.is_error)
            self.assertIn('missing_scope', text(result))

    def test_a_dead_shared_limiter_refuses_the_operation(self):
        """An allowed decision is not enough when the limiter that guards it is gone."""
        with StubGateway('limiter_down') as gateway:
            _, result = self.run_tool(gateway, RATE_LIMIT_BACKEND='worker')
            self.assertTrue(result.is_error)
            self.assertIn('gateway_unavailable', text(result))

    def test_the_worker_limiter_is_asked_once_per_allowed_call(self):
        with StubGateway() as gateway:
            bridge, result = self.run_tool(gateway, RATE_LIMIT_BACKEND='worker')
            self.assertFalse(result.is_error, text(result))
            rates = [call for call in gateway.calls if call['path'] == '/v1/ratelimit']
            self.assertEqual(len(rates), 1, gateway.calls)
            self.assertTrue(rates[0]['body']['key'].startswith('client:'))

    # ---------- owner administration stays reachable ----------
    def test_owner_administration_and_recovery_survive_a_gateway_outage(self):
        dead = free_port()
        with Bridge(RFQ_REQUIRE_WORKER='1', OWNER_GATEWAY_URL=f'http://127.0.0.1:{dead}',
                    OWNER_GATEWAY_VERIFY_SECRET='s' * 32) as bridge:
            bridge.bootstrap_owner()
            # The owner's own surface never asks the gateway, so it keeps working.
            self.assertEqual(bridge.http.get('/api/ai/clients').status_code, 200)
            self.assertEqual(bridge.http.get('/api/ai/status').json()['authorization']['mode'],
                             'authoritative')
            toggled = bridge.http.post('/api/ai/controls',
                                       json={'key': 'enable_mcp', 'value': True},
                                       headers=bridge.owner_headers)
            self.assertEqual(toggled.status_code, 200, toggled.text)
            self.assertEqual(bridge.http.get('/api/ai/audit').status_code, 200)
            # And a protected call is still refused: the outage is not an exemption.
            refused = bridge.mcp('tok_' + 'a' * 24, 'list_rfqs')
            self.assertTrue(refused.is_error)
            self.assertIn('gateway_unavailable', text(refused))


if __name__ == '__main__':
    unittest.main()
