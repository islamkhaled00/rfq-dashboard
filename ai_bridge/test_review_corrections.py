"""Beta.2.1: regression tests for the independent review's P0 findings.

Each case is the exact bypass the review described, driven through the real REST/MCP paths:
an MCP attachment deletion without an approval, an approval reused for a different attachment
or for a replaced one, sensitive exports that do not enforce or that can be replayed, and PDF
statistics that used to aggregate the whole database.
"""
import asyncio
import hashlib
import json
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

SCOPES = ['mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update', 'rfq.approve',
          'rfq.delete', 'rfq.restore', 'rfq.publish', 'rfq.unpublish', 'attachments.read',
          'attachments.write', 'attachments.delete', 'sectors.read', 'suppliers.read',
          'quotations.read', 'mail.read', 'mail.send', 'reports.read', 'reports.export',
          'data.export', 'platforms.read', 'audit.read']


def record(ident, target, title='طلب'):
    return {
        'id': ident, 'title': {'ar': title, 'en': title},
        'company': {'ar': 'شركة', 'en': 'Company'}, 'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف', 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'}, 'platform': 'supply', 'status': 'draft',
        'expiry': '2027-12-31', 'reference': 'REF-' + ident,
        'reporting': {'platformId': target, 'reference': 'P-' + ident},
        'offers': [], 'activity': [],
    }


class ReviewCorrectionTests(unittest.TestCase):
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
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False, timeout=90)
        link = (Path(cls.tmp.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True}, headers=cls.headers).status_code == 200
        cls.writer = cls.client('rev-writer', [], kind='engineer', mode='all')
        cls.eg = cls.client('rev-eg', ['made-in-egypt'], kind='reporting')
        for item in (record('REV-EG', 'made-eg'), record('REV-SA', 'tenders-sa')):
            assert not cls.mcp(cls.writer['token'], 'create_rfq', {'record': item}).is_error
        # Distinct, known counts per platform so a leak is unambiguous.
        for rfq, supplier in (('REV-EG', 'REV-SUP-EG'), ('REV-SA', 'REV-SUP-SA')):
            assert cls.http.post('/api/ai/emails', json={
                'rfq_id': rfq, 'subject': 's', 'body': 'b', 'recipients': ['a@example.invalid']},
                headers=cls.headers).status_code == 200
        for ident, rfq in (('REV-Q-EG-1', 'REV-EG'), ('REV-Q-EG-2', 'REV-EG'), ('REV-Q-SA-1', 'REV-SA')):
            assert cls.http.post('/api/ai/quotations', json={
                'id': ident, 'rfq_id': rfq, 'supplier_id': 'REV-SUP', 'status': 'received',
                'amount': '10.0', 'currency': 'EGP', 'attachments': []},
                headers=cls.headers).status_code == 200

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.sock.close()
        cls.tmp.cleanup()

    @classmethod
    def client(cls, name, platforms, kind='chatgpt', mode=None):
        payload = {'name': name, 'scopes': SCOPES, 'platforms': platforms,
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
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}, timeout=120) as http:
                async with streamable_http_client(cls.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, args or {})
        return asyncio.run(run())

    def text(self, result):
        return result.content[0].text if result.content else ''

    def payload(self, result):
        return result.structured_content or json.loads(result.content[0].text)

    def upload(self, rfq_id, slot, blob, language='ar'):
        ticket = self.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': rfq_id, 'language': language, 'slot': slot, 'name': 'f.pdf',
            'content_type': 'application/pdf', 'size': len(blob)}, headers=self.headers)
        self.assertEqual(ticket.status_code, 200, ticket.text)
        stored = self.http.post('/api/ai/attachments/upload', content=blob,
                                headers={**self.headers, 'X-RFQ-Ticket': ticket.json()['ticket'],
                                         'Content-Type': 'application/octet-stream'})
        self.assertEqual(stored.status_code, 201, stored.text)
        return stored.json()['sha256']

    def approve(self, token, tool, target, params):
        requested = self.http.post('/api/ai/approvals', json={
            'tool': tool, 'target': target, 'params': params, 'reason': 'review'},
            headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(requested.status_code, 200, requested.text)
        decided = self.http.post(f"/api/ai/approvals/{requested.json()['id']}/decision",
                                 json={'decision': 'approve'}, headers=self.headers)
        self.assertEqual(decided.status_code, 200, decided.text)

    # ---------- 1. MCP deletion bypass ----------
    def test_01_mcp_delete_without_approval_is_refused(self):
        self.upload('REV-EG', 0, b'mcp-bypass-check')
        refused = self.mcp(self.writer['token'], 'delete_attachment',
                           {'rfq_id': 'REV-EG', 'language': 'ar', 'slot': 0})
        self.assertTrue(refused.is_error)
        self.assertIn('approval_required', self.text(refused))
        # The bytes are still there.
        fetched = self.http.get('/api/ai/attachments/blob/REV-EG/ar/0', headers=self.headers)
        self.assertEqual(fetched.status_code, 200, fetched.status_code)

    def test_02_mcp_delete_with_exact_approval_succeeds(self):
        digest = self.upload('REV-EG', 0, b'mcp-approved-check')
        params = {'rfq_id': 'REV-EG', 'language': 'ar', 'slot': 0, 'sha256': digest}
        self.approve(self.writer['token'], 'delete_attachment', 'REV-EG', params)
        done = self.mcp(self.writer['token'], 'delete_attachment',
                        {'rfq_id': 'REV-EG', 'language': 'ar', 'slot': 0})
        self.assertFalse(done.is_error, self.text(done))
        self.assertEqual(self.http.get('/api/ai/attachments/blob/REV-EG/ar/0',
                                       headers=self.headers).status_code, 404)

    # ---------- 2. binding to the exact attachment ----------
    def test_03_approval_for_one_attachment_cannot_delete_another(self):
        digest_a = self.upload('REV-EG', 0, b'attachment-A')
        self.upload('REV-EG', 1, b'attachment-B')
        self.approve(self.writer['token'], 'delete_attachment', 'REV-EG',
                     {'rfq_id': 'REV-EG', 'language': 'ar', 'slot': 0, 'sha256': digest_a})
        other = self.mcp(self.writer['token'], 'delete_attachment',
                         {'rfq_id': 'REV-EG', 'language': 'ar', 'slot': 1})
        self.assertTrue(other.is_error)
        self.assertIn('approval_required', self.text(other))

    def test_04_replacing_the_file_invalidates_the_approval(self):
        old_digest = self.upload('REV-EG', 0, b'original-bytes')
        self.approve(self.writer['token'], 'delete_attachment', 'REV-EG',
                     {'rfq_id': 'REV-EG', 'language': 'ar', 'slot': 0, 'sha256': old_digest})
        new_digest = self.upload('REV-EG', 0, b'replacement-bytes')
        self.assertNotEqual(old_digest, new_digest)
        refused = self.mcp(self.writer['token'], 'delete_attachment',
                           {'rfq_id': 'REV-EG', 'language': 'ar', 'slot': 0})
        self.assertTrue(refused.is_error)
        self.assertIn('approval_required', self.text(refused))

    # ---------- 3. export policy ----------
    def test_05_every_export_format_enforces_the_policy(self):
        for tool, args in (('export_csv', {}), ('export_json', {}), ('export_excel', {'language': 'ar'}),
                           ('export_pdf', {'language': 'ar'}), ('export_archive', {})):
            result = self.mcp(self.writer['token'], tool, args)
            self.assertTrue(result.is_error, f'{tool} ran without an approval')
            self.assertIn('approval_required', self.text(result), tool)

    def test_06_a_sensitive_export_approval_cannot_be_replayed(self):
        self.approve(self.writer['token'], 'export_sensitive', 'export:csv',
                     {'format': 'csv', 'rfq_id': '', 'platforms': 'all'})
        first = self.mcp(self.writer['token'], 'export_csv', {})
        self.assertFalse(first.is_error, self.text(first))
        second = self.mcp(self.writer['token'], 'export_csv', {})
        self.assertTrue(second.is_error)
        self.assertIn('approval_required', self.text(second))

    def test_07_an_approval_for_one_format_does_not_authorise_another(self):
        self.approve(self.writer['token'], 'export_sensitive', 'export:json',
                     {'format': 'json', 'rfq_id': '', 'platforms': 'all'})
        other = self.mcp(self.writer['token'], 'export_csv', {})
        self.assertTrue(other.is_error)
        self.assertIn('approval_required', self.text(other))
        allowed = self.mcp(self.writer['token'], 'export_json', {})
        self.assertFalse(allowed.is_error, self.text(allowed))

    def test_08_single_platform_export_needs_no_extra_approval(self):
        result = self.mcp(self.eg['token'], 'export_csv', {})
        self.assertFalse(result.is_error, self.text(result))
        self.assertNotIn('SUP-SA', self.payload(result)['content'])

    # ---------- 4. PDF statistics scope ----------
    def test_09_pdf_statistics_cover_only_authorized_records(self):
        wide = self.mcp(self.writer['token'], 'export_pdf', {'language': 'en'})
        self.assertTrue(wide.is_error)  # still needs the approval
        self.approve(self.writer['token'], 'export_sensitive', 'export:pdf',
                     {'format': 'pdf', 'rfq_id': '', 'platforms': 'all'})
        wide = self.mcp(self.writer['token'], 'export_pdf', {'language': 'en'})
        self.assertFalse(wide.is_error, self.text(wide))
        narrow = self.mcp(self.eg['token'], 'export_pdf', {'language': 'en'})
        self.assertFalse(narrow.is_error, self.text(narrow))
        self.assertEqual(self.payload(wide)['requests'], 2)
        self.assertEqual(self.payload(narrow)['requests'], 1)
        single = self.mcp(self.eg['token'], 'export_pdf', {'language': 'en', 'rfq_id': 'REV-EG'})
        self.assertFalse(single.is_error, self.text(single))
        self.assertEqual(self.payload(single)['requests'], 1)


if __name__ == '__main__':
    unittest.main()
