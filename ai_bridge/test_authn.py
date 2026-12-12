"""Beta.2 P0-4: server-verified authentication tests.

Every HTTP assertion runs against a real bridge with real cookies. Nothing here re-implements
the check it is testing: the login endpoint, the session cookie, the owner gate and the
account administration routes are the production code paths.
"""
import os
import re
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'


class PasswordTests(unittest.TestCase):
    def test_scrypt_round_trip_and_rejection(self):
        from ai_bridge.authn import hash_password, verify_password
        stored = hash_password('correct horse battery staple')
        self.assertTrue(stored.startswith('scrypt$16384$8$1$'))
        self.assertTrue(verify_password('correct horse battery staple', stored))
        self.assertFalse(verify_password('correct horse battery stapl', stored))
        self.assertFalse(verify_password('', stored))
        self.assertFalse(verify_password('x', 'not-a-hash'))
        with self.assertRaises(Exception):
            hash_password('short')

    def test_session_csrf_token_is_derived_and_bound(self):
        from ai_bridge.authn import csrf_for
        first = csrf_for('s' * 32, 'session-a')
        self.assertEqual(first, csrf_for('s' * 32, 'session-a'))
        self.assertNotEqual(first, csrf_for('s' * 32, 'session-b'))
        self.assertNotEqual(first, csrf_for('t' * 32, 'session-a'))


class AccountHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import uvicorn
        import httpx2
        from ai_bridge.server import create_app
        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.sock = socket.socket()
        cls.sock.bind(('127.0.0.1', 0))
        cls.port = cls.sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{cls.port}'
        cls.origin = 'http://127.0.0.1:8788'
        cls.app = create_app(Path(cls.tmp.name), cls.port, cls.origin)
        cls.server = uvicorn.Server(uvicorn.Config(cls.app, host='127.0.0.1', port=cls.port,
                                                   access_log=False, log_level='critical'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets': [cls.sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('bridge failed to start')
        cls.owner = httpx2.Client(base_url=cls.base, follow_redirects=False)
        link = (Path(cls.tmp.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.owner.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.http_headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.owner.post('/api/ai/config', json={'enabled': True},
                              headers=cls.http_headers).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.owner.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.sock.close()
        cls.tmp.cleanup()

    # ---------- helpers ----------
    def make_account(self, email, role='member', password='correct horse battery'):
        created = self.owner.post('/api/ai/accounts', json={
            'email': email, 'name': 'Synthetic ' + role, 'role': role,
        }, headers=self.http_headers)
        self.assertEqual(created.status_code, 200, created.text)
        body = created.json()
        activated = self.owner.post('/api/ai/auth/activate',
                                    json={'code': body['activation_code'], 'password': password},
                                    headers=self.http_headers)
        self.assertEqual(activated.status_code, 200, activated.text)
        return body, password

    def client(self):
        import httpx2
        return httpx2.Client(base_url=self.base, follow_redirects=False)

    def login(self, client, email, password):
        return client.post('/api/ai/auth/login', json={'email': email, 'password': password},
                           headers=self.http_headers)

    # ---------- provisioning and login ----------
    def test_provisioning_activation_and_login(self):
        fresh = self.client()
        try:
            created = self.owner.post('/api/ai/accounts', json={
                'email': 'Pending@Example.invalid', 'name': 'Pending User', 'role': 'member',
            }, headers=self.http_headers)
            self.assertEqual(created.status_code, 200, created.text)
            pending = created.json()
            self.assertEqual(pending['status'], 'pending')
            self.assertEqual(pending['email'], 'pending@example.invalid')
            # A pending account cannot log in, and the refusal is uniform.
            refused = self.login(fresh, 'pending@example.invalid', 'correct horse battery')
            self.assertEqual(refused.status_code, 401)
            self.assertEqual(refused.json()['error'], 'invalid_credentials')
            # Activation is single-use.
            first = self.owner.post('/api/ai/auth/activate',
                                    json={'code': pending['activation_code'],
                                          'password': 'correct horse battery'},
                                    headers=self.http_headers)
            self.assertEqual(first.status_code, 200, first.text)
            again = self.owner.post('/api/ai/auth/activate',
                                    json={'code': pending['activation_code'],
                                          'password': 'another passphrase'},
                                    headers=self.http_headers)
            self.assertEqual(again.status_code, 401)
            # Now the real login works and sets an HttpOnly, SameSite=Strict, path-scoped cookie.
            signed = self.login(fresh, 'pending@example.invalid', 'correct horse battery')
            self.assertEqual(signed.status_code, 200, signed.text)
            cookie = signed.headers.get('set-cookie', '').lower()
            self.assertIn('httponly', cookie)
            self.assertIn('samesite=strict', cookie)
            self.assertIn('path=/api/ai', cookie)
            self.assertIn('rfq_session=', cookie)
            self.assertNotIn('mock-access-token', signed.text)
            session = fresh.get('/api/ai/auth/session')
            self.assertEqual(session.status_code, 200)
            self.assertEqual(session.json()['account']['email'], 'pending@example.invalid')
            self.assertEqual(session.json()['account']['role'], 'member')
            self.assertTrue(session.json()['csrf'])
        finally:
            fresh.close()

    def test_wrong_password_and_lockout(self):
        self.make_account('lock@example.invalid', password='correct horse battery')
        client = self.client()
        try:
            # Five failures reach the threshold; the sixth attempt is throttled - even with
            # the correct password, so the lockout is not a password oracle.
            for _ in range(5):
                self.assertEqual(self.login(client, 'lock@example.invalid', 'wrong password!!').status_code, 401)
            blocked = self.login(client, 'lock@example.invalid', 'correct horse battery')
            self.assertEqual(blocked.status_code, 429)
            self.assertIn('retry', blocked.json()['error'])
        finally:
            client.close()

    def test_unknown_account_is_indistinguishable(self):
        client = self.client()
        try:
            missing = self.login(client, 'nobody@example.invalid', 'correct horse battery')
            self.assertEqual(missing.status_code, 401)
            self.assertEqual(missing.json()['error'], 'invalid_credentials')
        finally:
            client.close()

    def test_disabled_account_and_revocation(self):
        body, password = self.make_account('disabled@example.invalid')
        client = self.client()
        try:
            self.assertEqual(self.login(client, 'disabled@example.invalid', password).status_code, 200)
            self.assertEqual(client.get('/api/ai/auth/session').status_code, 200)
            disabled = self.owner.post(f"/api/ai/accounts/{body['id']}/disable", json={},
                                       headers=self.http_headers)
            self.assertEqual(disabled.status_code, 200, disabled.text)
            # The existing session is revoked immediately and login is refused.
            self.assertIn(client.get('/api/ai/auth/session').status_code, (401, 403))
            self.assertEqual(self.login(client, 'disabled@example.invalid', password).status_code, 401)
        finally:
            client.close()

    def test_logout_and_session_expiry(self):
        body, password = self.make_account('session@example.invalid')
        client = self.client()
        try:
            self.assertEqual(self.login(client, 'session@example.invalid', password).status_code, 200)
            self.assertEqual(client.get('/api/ai/auth/session').status_code, 200)
            self.assertEqual(client.post('/api/ai/auth/logout', json={},
                                         headers=self.http_headers).status_code, 200)
            self.assertEqual(client.get('/api/ai/auth/session').status_code, 401)
            # A second login, then let the idle window pass by moving the stored timestamps.
            self.assertEqual(self.login(client, 'session@example.invalid', password).status_code, 200)
            from ai_bridge.authn import SESSION_IDLE_TTL
            with self.cls_store().tx() as db:
                db.execute('UPDATE sessions SET last_seen=? WHERE account_id=?',
                           (time.time() - SESSION_IDLE_TTL - 5, body['id']))
            self.assertEqual(client.get('/api/ai/auth/session').status_code, 401)
        finally:
            client.close()

    def cls_store(self):
        from ai_bridge.store import Store
        return Store(Path(self.tmp.name))

    def test_password_change_revokes_other_sessions(self):
        body, password = self.make_account('rotate@example.invalid')
        first, second = self.client(), self.client()
        try:
            self.assertEqual(self.login(first, 'rotate@example.invalid', password).status_code, 200)
            self.assertEqual(self.login(second, 'rotate@example.invalid', password).status_code, 200)
            changed = second.post('/api/ai/auth/password',
                                  json={'current': password, 'password': 'a much longer passphrase'},
                                  headers=self.http_headers)
            self.assertEqual(changed.status_code, 200, changed.text)
            self.assertEqual(first.get('/api/ai/auth/session').status_code, 401)
            self.assertEqual(second.get('/api/ai/auth/session').status_code, 200)
            probe = self.client()
            try:
                self.assertEqual(self.login(probe, 'rotate@example.invalid', password).status_code, 401)
            finally:
                probe.close()
        finally:
            first.close()
            second.close()

    # ---------- server-side enforcement ----------
    def test_admin_routes_require_owner_authority(self):
        self.make_account('member@example.invalid', role='member', password='correct horse battery')
        self.make_account('admin@example.invalid', role='admin', password='correct horse battery')
        self.make_account('owner2@example.invalid', role='owner', password='correct horse battery')
        for email, expected in (('member@example.invalid', 401),
                                ('admin@example.invalid', 401),
                                ('owner2@example.invalid', 200)):
            client = self.client()
            try:
                self.assertEqual(self.login(client, email, 'correct horse battery').status_code, 200)
                response = client.get('/api/ai/clients')
                self.assertEqual(response.status_code, expected, f'{email}: {response.text[:200]}')
                accounts = client.get('/api/ai/accounts')
                self.assertEqual(accounts.status_code, expected)
            finally:
                client.close()

    def test_throttling_ignores_forwarded_headers(self):
        """A client cannot pick its own bucket with X-Forwarded-For.

        The bridge never reads forwarded headers, so two attempts with different values are
        still the same (email, address) key and the lockout holds.
        """
        self.make_account('forward@example.invalid', password='correct horse battery')
        client = self.client()
        try:
            last = None
            for index in range(5):
                last = client.post('/api/ai/auth/login',
                                   json={'email': 'forward@example.invalid', 'password': 'wrong password!!'},
                                   headers={**self.http_headers, 'X-Forwarded-For': f'10.0.0.{index}'})
                self.assertEqual(last.status_code, 401)
            blocked = client.post('/api/ai/auth/login',
                                  json={'email': 'forward@example.invalid', 'password': 'correct horse battery'},
                                  headers={**self.http_headers, 'X-Forwarded-For': '10.9.9.9'})
            self.assertEqual(blocked.status_code, 429)
        finally:
            client.close()

    def test_production_refuses_insecure_session_cookies(self):
        from ai_bridge.authn import Authn
        from ai_bridge.store import Store
        from pathlib import Path as _Path
        previous = os.environ.get('APP_ENV')
        os.environ['APP_ENV'] = 'production'
        try:
            with self.assertRaises(RuntimeError):
                Authn(Store(_Path(self.tmp.name)), cookie_secure=False)
        finally:
            if previous is None:
                os.environ.pop('APP_ENV', None)
            else:
                os.environ['APP_ENV'] = previous

    def test_login_requires_exact_origin_and_review_header(self):
        client = self.client()
        try:
            payload = {'email': 'nobody@example.invalid', 'password': 'correct horse battery'}
            self.assertEqual(client.post('/api/ai/auth/login', json=payload).status_code, 403)
            self.assertEqual(client.post('/api/ai/auth/login', json=payload,
                                         headers={'Origin': 'http://evil.example',
                                                  'X-RFQ-Review': '1'}).status_code, 403)
            self.assertEqual(client.post('/api/ai/auth/login', json=payload,
                                         headers={'Origin': self.origin}).status_code, 403)
        finally:
            client.close()

    def test_activation_code_is_bound_and_expires(self):
        created = self.owner.post('/api/ai/accounts', json={
            'email': 'expire@example.invalid', 'name': 'Expiring', 'role': 'member',
        }, headers=self.http_headers).json()
        store = self.cls_store()
        with store.tx() as db:
            db.execute('UPDATE accounts SET activation_until=? WHERE id=?',
                       (time.time() - 1, created['id']))
        expired = self.owner.post('/api/ai/auth/activate',
                                  json={'code': created['activation_code'],
                                        'password': 'correct horse battery'},
                                  headers=self.http_headers)
        self.assertEqual(expired.status_code, 401)
        self.assertIn('expired', expired.json()['error'])

    def test_weak_passwords_are_refused(self):
        created = self.owner.post('/api/ai/accounts', json={
            'email': 'weak@example.invalid', 'name': 'Weak', 'role': 'member',
        }, headers=self.http_headers).json()
        for password in ('short', 'weak@example.invalid'):
            with self.subTest(password=password):
                response = self.owner.post('/api/ai/auth/activate',
                                           json={'code': created['activation_code'], 'password': password},
                                           headers=self.http_headers)
                self.assertEqual(response.status_code, 422, response.text)


class FrontendMockRemovalTests(unittest.TestCase):
    """The mock path must not exist in the shipped sign-in code."""

    def test_no_mock_user_or_mock_token_in_the_sign_in_path(self):
        form = (ROOT / 'src' / 'features' / 'auth' / 'sign-in' / 'components' /
                'user-auth-form.tsx').read_text(encoding='utf-8')
        for marker in ('mockUser', 'mock-access-token', 'setAccessToken('):
            self.assertNotIn(marker, form)
        self.assertIn('/api/ai/auth/login', form)
        self.assertIn("credentials: 'include'", form)


if __name__ == '__main__':
    unittest.main()
