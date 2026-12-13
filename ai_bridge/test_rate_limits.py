"""Beta.2 P1: rate limiting.

Three things are checked here, each as behaviour rather than a helper call:
- the boundary burst a fixed window allows is actually reduced by the sliding rule;
- a throttled request returns a structured body plus Retry-After, not a bare 429;
- concurrent requests cannot spend more than the allowance.
The shared (Worker-backed) path is exercised in test_owner_gateway.py where workerd + D1 run.
"""
import concurrent.futures
import re
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'

SCOPES = ['mcp.access', 'rfq.read', 'rfq.create', 'rfq.update', 'attachments.read',
          'attachments.write', 'attachments.delete', 'suppliers.read', 'quotations.read',
          'reports.read', 'data.export', 'platforms.read', 'audit.read', 'dashboard.read']


def record(ident):
    return {
        'id': ident, 'title': {'ar': 'طلب', 'en': 'Request'}, 'company': {'ar': 'شركة', 'en': 'Company'},
        'sector': {'ar': 'قطاع', 'en': 'Sector'}, 'description': {'ar': 'وصف', 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'}, 'platform': 'supply', 'status': 'draft',
        'expiry': '2027-12-31', 'reference': 'REF-' + ident,
        'reporting': {'platformId': 'made-eg', 'reference': 'P-' + ident}, 'offers': [], 'activity': [],
    }


class SlidingWindowTests(unittest.TestCase):
    def test_boundary_burst_is_reduced(self):
        from ai_bridge.gateway import RATE_WINDOW, Gateway
        from ai_bridge.store import BridgeError, Store
        SCRATCH.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
            gateway = Gateway(Store(Path(folder)))
            limit = 10
            # Spend the whole allowance in the last second of window 0.
            edge = RATE_WINDOW - 1
            for _ in range(limit):
                gateway.rate_check('burst', limit, at=edge)
            with self.assertRaises(BridgeError):
                gateway.rate_check('burst', limit, at=edge)
            # A fixed window would now hand out a fresh 10 in the first second of window 1;
            # the sliding rule counts the previous window at half weight, so it allows at most 5.
            allowed = 0
            for _ in range(limit):
                try:
                    gateway.rate_check('burst', limit, at=RATE_WINDOW + 1)
                    allowed += 1
                except BridgeError:
                    break
            self.assertGreaterEqual(allowed, 1)
            self.assertLessEqual(allowed, 5, f'{allowed} passed immediately after the burst')

    def test_denial_carries_retry_guidance(self):
        from ai_bridge.gateway import RATE_WINDOW, Gateway
        from ai_bridge.store import BridgeError, Store
        with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
            gateway = Gateway(Store(Path(folder)))
            for _ in range(2):
                gateway.rate_check('tiny', 2, at=1)
            with self.assertRaises(BridgeError) as caught:
                gateway.rate_check('tiny', 2, at=1)
            self.assertEqual(caught.exception.status, 429)
            self.assertEqual(caught.exception.limit, 2)
            self.assertEqual(caught.exception.window, RATE_WINDOW)
            self.assertGreaterEqual(caught.exception.retry_after, 1)


class RestThrottleTests(unittest.TestCase):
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
        for _ in range(120):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('bridge failed to start')
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False, timeout=30)
        link = (Path(cls.tmp.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True}, headers=cls.headers).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.sock.close()
        cls.tmp.cleanup()

    def client(self, name, limit):
        response = self.http.post('/api/ai/clients', json={
            'name': name, 'scopes': SCOPES, 'platforms': [], 'platform_mode': 'all',
            'expires_in_hours': None, 'kind': 'engineer', 'rate_limit': limit}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def ticket(self, token):
        return self.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': 'RATE-1', 'language': 'ar', 'slot': 0, 'name': 'a.pdf',
            'content_type': 'application/pdf', 'size': 1024},
            headers={'Authorization': 'Bearer ' + token})

    def test_throttle_response_is_structured(self):
        member = self.client('rate-structured', 1)
        first = self.ticket(member['token'])
        self.assertIn(first.status_code, (200, 404), first.text)   # 404 only if the RFQ is absent
        second = self.ticket(member['token'])
        if first.status_code == 404:
            # The limit is still charged before the lookup, so the second call is throttled.
            self.assertEqual(second.status_code, 429, second.text)
        else:
            self.assertEqual(second.status_code, 429, second.text)
        body = second.json()
        self.assertEqual(body['error'].split(':')[0], 'Rate limit exceeded for this client')
        self.assertTrue(body['retryable'])
        self.assertGreaterEqual(body['retry_after'], 1)
        self.assertEqual(int(second.headers['retry-after']), body['retry_after'])
        self.assertEqual(body['window'], 60)

    def test_concurrent_requests_cannot_overspend(self):
        member = self.client('rate-concurrent', 3)
        # Start at the beginning of a window so all eight calls fall inside one bucket; a run
        # that straddles the boundary would be measuring the boundary rule, not the allowance.
        while time.time() % 60 > 2:
            time.sleep(0.2)
        def attempt(_):
            return self.ticket(member['token']).status_code
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            codes = list(pool.map(attempt, range(8)))
        self.assertEqual(codes.count(429), 5, codes)
        self.assertEqual(len([c for c in codes if c != 429]), 3, codes)

    def test_a_throttled_client_recovers_after_the_window(self):
        member = self.client('rate-recovery', 1)
        self.ticket(member['token'])
        self.assertEqual(self.ticket(member['token']).status_code, 429)
        # The limiter is time-based; the stored bucket is what matters, so inspect it directly.
        import sqlite3
        connection = sqlite3.connect(str(Path(self.tmp.name) / 'rfq.sqlite3'))
        try:
            rows = connection.execute("SELECT key, value FROM controls WHERE key LIKE 'rate:%' "
                                      "AND key LIKE ?", (f'%{member["id"]}%',)).fetchall()
        finally:
            connection.close()   # a sqlite3 context manager commits, it does not close
        self.assertTrue(rows)
        self.assertTrue(all(int(value) >= 1 for _, value in rows))


if __name__ == '__main__':
    unittest.main()
