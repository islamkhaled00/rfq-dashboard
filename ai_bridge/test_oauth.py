import base64, hashlib, html, json, re, secrets, tempfile, unittest
from pathlib import Path

from starlette.testclient import TestClient

from .server import create_app

SCRATCH = Path(__file__).resolve().parents[2] / 'oauth-qa-scratch'


def challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')


class OAuthTests(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.app = create_app(self.tmp.name + '/http', port=58821, ui_origin='http://127.0.0.1:8797')
        self.c = TestClient(self.app, base_url='http://127.0.0.1:58821')
        self.c.__enter__()
        self.owner_cookie()
        self.verifier = secrets.token_urlsafe(40)
        reg = self.c.post('/api/ai/oauth/register', json={
            'client_name': 'ChatGPT', 'redirect_uris': ['https://chat.openai.com/aip/callback'],
            'scope': 'mcp.access rfq.read dashboard.read',
        })
        self.assertEqual(reg.status_code, 201, reg.text)
        self.client_id = reg.json()['client_id']

    def owner_cookie(self):
        link = html.unescape(re.search(r'href="([^"]+)"', (Path(self.tmp.name) / 'http/owner-access.html').read_text(encoding='utf8'))[1])
        self.c.get(link)

    def tearDown(self):
        self.c.__exit__(None, None, None)
        self.tmp.cleanup()

    def authorize(self, client_id=None, redirect='https://chat.openai.com/aip/callback', scope='mcp.access rfq.read'):
        return self.c.get('/api/ai/oauth/authorize', params={
            'response_type': 'code', 'client_id': client_id or self.client_id, 'redirect_uri': redirect,
            'scope': scope, 'state': 'xyz', 'code_challenge': challenge(self.verifier),
            'code_challenge_method': 'S256',
        }, follow_redirects=False)

    def test_discovery_documents(self):
        meta = self.c.get('/.well-known/oauth-authorization-server').json()
        self.assertEqual(meta['code_challenge_methods_supported'], ['S256'])
        self.assertIn('authorization_code', meta['grant_types_supported'])
        resource = self.c.get('/.well-known/oauth-protected-resource').json()
        self.assertTrue(resource['resource'].endswith('/mcp'))

    def test_redirect_uri_and_pkce_validation(self):
        bad = self.authorize(redirect='https://evil.example/cb')
        self.assertEqual(bad.status_code, 400)
        weak = self.c.post('/api/ai/oauth/register', json={'redirect_uris': ['http://example.com/cb']})
        self.assertEqual(weak.status_code, 422)

    def test_full_code_flow_and_refresh_rotation(self):
        start = self.authorize()
        self.assertEqual(start.status_code, 302, start.text)
        code = re.search(r'code=([^&]+)', start.headers['location']).group(1)
        wrong = self.c.post('/api/ai/oauth/token', data={'grant_type': 'authorization_code', 'code': code,
                                                  'code_verifier': 'wrong-verifier-wrong-verifier-wrong-verifier'})
        self.assertEqual(wrong.status_code, 400)
        ok = self.c.post('/api/ai/oauth/token', data={'grant_type': 'authorization_code', 'code': code,
                                               'code_verifier': self.verifier, 'client_id': self.client_id})
        self.assertEqual(ok.status_code, 200, ok.text)
        tokens = ok.json()
        self.assertEqual(tokens['token_type'], 'Bearer')
        reused = self.c.post('/api/ai/oauth/token', data={'grant_type': 'authorization_code', 'code': code,
                                                   'code_verifier': self.verifier})
        self.assertEqual(reused.status_code, 400)
        rotated = self.c.post('/api/ai/oauth/token', data={'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']})
        self.assertEqual(rotated.status_code, 200)
        # Replaying a rotated refresh token is reuse: the whole family is revoked.
        again = self.c.post('/api/ai/oauth/token', data={'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']})
        self.assertEqual(again.status_code, 400)
        self.assertIn('refresh_token_reuse', again.text)
        blocked = self.c.post('/api/ai/oauth/token', data={'grant_type': 'refresh_token', 'refresh_token': rotated.json()['refresh_token']})
        self.assertEqual(blocked.status_code, 400)
        self.assertIn('refresh_token_reuse', blocked.text)

    def test_authorize_requires_owner_session(self):
        saved = dict(self.c.cookies)
        self.c.cookies.clear()
        try:
            response = self.c.get('/api/ai/oauth/authorize', params={
                'response_type': 'code', 'client_id': self.client_id,
                'redirect_uri': 'https://chat.openai.com/aip/callback', 'scope': 'mcp.access',
                'code_challenge': challenge(self.verifier),
            }, follow_redirects=False)
            self.assertEqual(response.status_code, 401)
        finally:
            self.c.cookies.update(saved)


if __name__ == '__main__':
    unittest.main()
