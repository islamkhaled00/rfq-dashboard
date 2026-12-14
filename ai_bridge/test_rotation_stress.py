"""RC.1-B.1 rotation stress: 30 credential-rotation cycles against one local workerd.

Every mutation goes through the Worker API - no CLI writes - so a failure here can only be an
application (or Worker-mediated) defect, never fixture propagation. Negative assertions are
single-shot: a superseded credential that is accepted once fails the cycle immediately.
"""
import json
import os
import re
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_DIR = ROOT / 'owner-gateway'
WRANGLER = GATEWAY_DIR / 'node_modules' / 'wrangler' / 'bin' / 'wrangler.js'
ENV = {**os.environ, 'CI': '1', 'WRANGLER_SEND_METRICS': 'false'}
SCOPES = ['mcp.access', 'rfq.read']


def d1_name():
    config = (GATEWAY_DIR / 'wrangler.toml').read_text(encoding='utf-8')
    return re.search(r'^\s*database_name\s*=\s*"([^"]+)"', config, re.MULTILINE).group(1)


def free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def call(base, path, method='POST', payload=None, headers=None, timeout=10):
    import httpx2
    with httpx2.Client(timeout=timeout, follow_redirects=False) as client:
        response = client.request(method, base + path, json=payload, headers=headers or {})
        try:
            return response.status_code, response.json()
        except Exception:
            return response.status_code, {'raw': response.text[:200]}


class RotationStressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not WRANGLER.exists():
            raise unittest.SkipTest('wrangler is not installed in owner-gateway/node_modules')
        cls.db = d1_name()
        cls.owner_token = 'own_' + os.urandom(18).hex()
        cls.signing_key = os.urandom(24).hex()
        cls.verify_secret = os.urandom(24).hex()
        cls.persist = tempfile.mkdtemp(prefix='rotation-persist-')
        env = ENV
        for args in (['d1', 'execute', cls.db, '--local', '--file', 'schema.sql'],
                     ['d1', 'migrations', 'apply', cls.db, '--local']):
            result = subprocess.run(['node', str(WRANGLER), *args, '--persist-to', cls.persist],
                                    cwd=GATEWAY_DIR, env=env, capture_output=True, text=True)
            if result.returncode != 0:
                raise RuntimeError((result.stdout + result.stderr)[-400:])
        port = free_port()
        cls.base = f'http://127.0.0.1:{port}'
        cls.log = tempfile.TemporaryFile()
        cls.worker = subprocess.Popen(
            ['node', str(WRANGLER), 'dev', '--port', str(port), '--ip', '127.0.0.1',
             '--var', f'OWNER_TOKEN:{cls.owner_token}', '--var', f'SIGNING_KEY:{cls.signing_key}',
             '--var', f'VERIFY_SECRET:{cls.verify_secret}',
             '--var', 'BRIDGE_ORIGIN:http://127.0.0.1:8799', '--persist-to', cls.persist],
            cwd=GATEWAY_DIR, env=env, stdout=cls.log, stderr=subprocess.STDOUT)
        deadline = time.time() + 90
        while time.time() < deadline:
            try:
                status, data = call(cls.base, '/health', 'GET')
                if status == 200 and data.get('ok'):
                    login = call(cls.base, '/v1/owner/login', payload={'token': cls.owner_token})
                    if login[0] == 200:
                        return
            except Exception:
                pass
            time.sleep(.25)
        cls.worker.kill()
        raise RuntimeError('worker did not start')

    @classmethod
    def tearDownClass(cls):
        cls.worker.terminate()
        try:
            cls.worker.wait(15)
        except subprocess.TimeoutExpired:
            cls.worker.kill()
        import shutil
        shutil.rmtree(cls.persist, ignore_errors=True)

    def owner(self):
        return {'Authorization': 'Bearer ' + self.owner_token}

    def test_01_thirty_rotation_cycles(self):
        created = call(self.base, '/v1/clients', payload={
            'name': 'stress-rotation', 'kind': 'chatgpt', 'scopes': SCOPES,
            'platforms': ['made-eg'], 'platform_mode': 'selected',
            'expires_in_hours': None, 'rate_limit': 120}, headers=self.owner())
        self.assertEqual(created[0], 201, created[1])
        client_id = created[1]['id']
        token = created[1]['token']

        status, body = call(self.base, '/v1/verify', payload={'token': token, 'scope': 'rfq.read'})
        self.assertEqual(status, 200, body)
        self.assertEqual(body['client']['platforms'], ['made-eg'])

        for cycle in range(30):
            rotated = call(self.base, f'/v1/clients/{client_id}/rotate', payload={},
                           headers=self.owner())
            self.assertEqual(rotated[0], 200, f'cycle {cycle}: {rotated[1]}')
            fresh = rotated[1]['token']
            self.assertNotEqual(fresh, token, f'cycle {cycle}: rotation returned the same token')

            status, body = call(self.base, '/v1/verify', payload={'token': fresh, 'scope': 'rfq.read'})
            self.assertEqual(status, 200, f'cycle {cycle}: new credential refused {body}')
            self.assertEqual(body['client']['platforms'], ['made-eg'],
                             f'cycle {cycle}: platform grants changed {body}')
            self.assertEqual(body['client']['scopes'], SCOPES,
                             f'cycle {cycle}: scopes changed {body}')

            # single shot: one acceptance of the superseded credential is a security failure
            status, body = call(self.base, '/v1/verify', payload={'token': token, 'scope': 'rfq.read'})
            self.assertEqual(status, 401, f'cycle {cycle}: previous credential accepted {body}')
            self.assertEqual(body['error'], 'superseded_token', f'cycle {cycle}: {body}')

            status, body = call(self.base, '/v1/authorize', payload={
                'request_id': os.urandom(16).hex(), 'nonce': os.urandom(16).hex(),
                'issued_at': int(time.time()), 'token': token, 'operation': 'list_rfqs',
                'scope': 'rfq.read', 'platform': 'made-eg', 'record': '',
                'audience': 'http://127.0.0.1:8799/mcp'},
                headers={'x-service-key': self.verify_secret})
            self.assertEqual(status, 401, f'cycle {cycle}: authorize accepted old token {body}')
            self.assertEqual(body['error'], 'superseded_token', f'cycle {cycle}: {body}')

            # a fresh request identity must be authorised: 409 would mean the Worker treated a
            # brand-new request as a replay, which is a defect, not a success
            status, body = call(self.base, '/v1/authorize', payload={
                'request_id': os.urandom(16).hex(), 'nonce': os.urandom(16).hex(),
                'issued_at': int(time.time()), 'token': fresh, 'operation': 'list_rfqs',
                'scope': 'rfq.read', 'platform': 'made-eg', 'record': '',
                'audience': 'http://127.0.0.1:8799/mcp'},
                headers={'x-service-key': self.verify_secret})
            self.assertEqual(status, 200, f'cycle {cycle}: authorize refused new token {body}')
            self.assertTrue(body.get('ok'), body)
            token = fresh

        # the credential that ends the run is the one that still works
        status, body = call(self.base, '/v1/verify', payload={'token': token, 'scope': 'rfq.read'})
        self.assertEqual(status, 200, body)


    def test_02_deliberate_replay_is_rejected(self):
        """409 is the replay guard, and it is asserted here - nowhere else accepts it."""
        created = call(self.base, '/v1/clients', payload={
            'name': 'stress-replay', 'kind': 'chatgpt', 'scopes': SCOPES,
            'platforms': ['made-eg'], 'platform_mode': 'selected',
            'expires_in_hours': None, 'rate_limit': 120}, headers=self.owner())
        self.assertEqual(created[0], 201, created[1])
        token = created[1]['token']
        identity = {'request_id': os.urandom(16).hex(), 'nonce': os.urandom(16).hex()}
        payload = {**identity, 'issued_at': int(time.time()), 'token': token,
                   'operation': 'list_rfqs', 'scope': 'rfq.read', 'platform': 'made-eg',
                   'record': '', 'audience': 'http://127.0.0.1:8799/mcp'}
        headers = {'x-service-key': self.verify_secret}
        first = call(self.base, '/v1/authorize', payload=payload, headers=headers)
        self.assertEqual(first[0], 200, first[1])
        again = call(self.base, '/v1/authorize', payload=payload, headers=headers)
        self.assertEqual(again[0], 409, again[1])
        self.assertEqual(again[1]['error'], 'replayed_request')


if __name__ == '__main__':
    unittest.main()
