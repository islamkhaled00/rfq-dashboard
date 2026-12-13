"""RC.1 regression tests: approval payload binding, publication binding, PDF report scope.

These run against the bridge alone (local development mode) so they exercise the *content* of an
approval rather than the transport: mutate one material field, and the approval must no longer
match.
"""
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'

SCOPES = ['mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update', 'rfq.approve',
          'rfq.delete', 'rfq.restore', 'rfq.publish', 'rfq.unpublish', 'attachments.read',
          'attachments.write', 'attachments.delete', 'sectors.read', 'suppliers.read',
          'quotations.read', 'mail.read', 'mail.send', 'reports.read', 'reports.export',
          'data.export', 'platforms.read', 'audit.read']


def record(ident, target):
    return {
        'id': ident, 'title': {'ar': 'طلب', 'en': 'Request'},
        'company': {'ar': 'شركة', 'en': 'Company'}, 'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف', 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'}, 'platform': 'supply', 'status': 'draft',
        'expiry': '2027-12-31', 'reference': 'REF-' + ident,
        'reporting': {'platformId': target, 'reference': 'P-' + ident},
        'offers': [], 'activity': [],
    }


class Rc1BindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import uvicorn
        import httpx2
        from ai_bridge.server import create_app
        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        cls.port = sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{cls.port}'
        cls.origin = 'http://127.0.0.1:8788'
        cls.app = create_app(Path(cls.tmp.name), cls.port, cls.origin)
        cls.server = uvicorn.Server(uvicorn.Config(cls.app, host='127.0.0.1', port=cls.port,
                                                   access_log=False, log_level='critical'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets': [sock]}, daemon=True)
        cls.thread.start()
        for _ in range(120):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('bridge failed to start')
        import re
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False, timeout=90)
        link = (Path(cls.tmp.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True},
                             headers=cls.headers).status_code == 200
        # The actor is an unrestricted engineer credential (as in the other acceptance suites);
        # platform restriction is exercised separately, not used to mask a tool failure.
        cls.client_row = cls.http.post('/api/ai/clients', json={
            'name': 'rc1', 'scopes': SCOPES, 'platforms': [], 'platform_mode': 'all',
            'expires_in_hours': None, 'kind': 'engineer',
            'rate_limit': 5000}, headers=cls.headers).json()

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.tmp.cleanup()

    def bearer(self):
        return {'Authorization': 'Bearer ' + self.client_row['token']}

    def approve(self, tool, target, params):
        requested = self.http.post('/api/ai/approvals', json={
            'tool': tool, 'target': target, 'params': params, 'reason': 'rc1'}, headers=self.bearer())
        self.assertEqual(requested.status_code, 200, requested.text)
        decided = self.http.post(f"/api/ai/approvals/{requested.json()['id']}/decision",
                                 json={'decision': 'approve'}, headers=self.headers)
        self.assertEqual(decided.status_code, 200, decided.text)

    def make_email(self, body='hello', cc=None):
        created = self.http.post('/api/ai/emails', json={
            'rfq_id': 'RC1-1', 'subject': 'Quote request', 'body': body,
            'recipients': ['a@example.invalid'], 'cc': cc or []}, headers=self.headers)
        self.assertEqual(created.status_code, 200, created.text)
        ident = created.json()['id']
        for action in ('submit', 'approve'):
            step = self.http.post(f'/api/ai/emails/{ident}/{action}', json={},
                                  headers=self.headers)
            self.assertEqual(step.status_code, 200, f'{action}: {step.text[:200]}')
        return ident

    # ---------- email approvals are bound to the send payload ----------
    def test_01_email_approval_covers_the_payload(self):
        made = self.mcp('create_rfq', {'record': record('RC1-1', 'made-eg')})
        self.assertFalse(made.is_error, self.text(made))
        ident = self.make_email()
        payload = self.mcp('send_email', {'id': ident})
        self.assertTrue(payload.is_error)
        self.assertIn('approval_required', self.text(payload))
        # The bridge computed the payload: recipients, subject, body digest and attachments.
        detail = self.http.post('/api/ai/approvals', json={
            'tool': 'send_email', 'target': ident, 'params': {'probe': 1},
            'reason': 'rc1'}, headers=self.bearer())
        self.assertEqual(detail.status_code, 200, detail.text)
        shown = detail.json()['params']
        for field in ('email_id', 'rfq_id', 'recipients', 'subject', 'body_sha256', 'attachments'):
            self.assertIn(field, shown)
        self.assertNotIn('probe', shown)

    def test_02_changing_the_body_invalidates_the_approval(self):
        ident = self.make_email(body='original body')
        # Approve against the payload as it is now.
        self.approve('send_email', ident, {})
        # Edit the stored body behind the API's back: the approval must no longer match.
        self.edit_email(ident, body='tampered body')
        refused = self.mcp('send_email', {'id': ident})
        self.assertTrue(refused.is_error)
        self.assertIn('approval_required', self.text(refused))

    def test_03_changing_the_recipients_invalidates_the_approval(self):
        ident = self.make_email()
        self.approve('send_email', ident, {})
        self.edit_email(ident, recipients=['attacker@example.invalid'])
        refused = self.mcp('send_email', {'id': ident})
        self.assertTrue(refused.is_error)
        self.assertIn('approval_required', self.text(refused))

    # ---------- publication approvals are bound to platform + revision ----------
    def test_04_publish_approval_is_bound_to_the_stored_platform(self):
        self.mcp('create_rfq', {'record': record('RC1-2', 'made-eg')}, expect='ok')
        self.mcp('create_rfq', {'record': record('RC1-4', 'tenders-sa')}, expect='ok')
        payload = self.payload_of('publish_rfq', 'RC1-2')
        self.assertEqual(payload['platform'], 'made-eg')
        self.approve('publish_rfq', 'RC1-2', payload)

        # a) an approval for one RFQ cannot publish another
        other = self.mcp('publish_rfq', {'record': record('RC1-4', 'tenders-sa')})
        self.assertTrue(other.is_error)
        self.assertIn('approval_required', self.text(other))

        # b) the caller cannot redirect execution to another platform: the stored record is the
        #    authority, so a caller that claims tenders-sa still runs the approved made-eg payload
        substituted = self.mcp('publish_rfq', {'record': record('RC1-2', 'tenders-sa')})
        self.assertTrue(substituted.is_error)
        self.assertIn('integration_unavailable', self.text(substituted))

        # c) changing the *stored* tenant invalidates the approval
        self.mcp('update_rfq', {'id': 'RC1-2', 'revision': 1, 'patch': {
            'reporting': {'platformId': 'tenders-sa', 'reference': 'P-RC1-2'}}}, expect='ok')
        after = self.mcp('publish_rfq', {'record': record('RC1-2', 'tenders-sa')})
        self.assertTrue(after.is_error)
        self.assertIn('approval_required', self.text(after))

    def test_05_editing_the_record_invalidates_the_publish_approval(self):
        self.mcp('create_rfq', {'record': record('RC1-3', 'made-eg')}, expect='ok')
        payload = self.payload_of('publish_rfq', 'RC1-3')
        self.approve('publish_rfq', 'RC1-3', payload)
        self.mcp('update_rfq', {'id': 'RC1-3', 'revision': 1,
                                'patch': {'title': {'ar': 'عنوان معدل', 'en': 'Edited title'}}},
                 expect='ok')
        refused = self.mcp('publish_rfq', {'record': record('RC1-3', 'made-eg')})
        self.assertTrue(refused.is_error)
        self.assertIn('approval_required', self.text(refused))

    # ---------- helpers ----------
    def edit_email(self, ident, **fields):
        import sqlite3
        db = sqlite3.connect(Path(self.tmp.name) / 'rfq.sqlite3')
        for column, value in fields.items():
            stored = json.dumps(value) if isinstance(value, list) else value
            db.execute(f'UPDATE emails SET {column}=? WHERE id=?', (stored, ident))
        db.commit()
        db.close()

    def payload_of(self, tool, ident):
        """Ask the bridge what it computed for this operation (the approval it wants)."""
        response = self.http.post('/api/ai/approvals', json={
            'tool': tool, 'target': ident, 'params': {'id': ident}, 'reason': 'rc1'},
            headers=self.bearer())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json().get('params') or {}

    def mcp(self, tool, args, expect=None):
        """Call one MCP tool and, when it fails unexpectedly, show what actually came back."""
        import asyncio
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with httpx2.AsyncClient(headers=self.bearer(), timeout=120) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, args)
        result = asyncio.run(run())
        if expect == 'ok' and result.is_error:
            self.fail(f'{tool} failed: isError=True content={result.content!r}')
        return result

    def text(self, result):
        return result.content[0].text if result.content else ''


if __name__ == '__main__':
    unittest.main()
