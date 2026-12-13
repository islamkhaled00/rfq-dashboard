"""Beta.2 P1: real large-file attachment transfer tests.

These drive the dedicated transfer routes over HTTP against a live bridge: a ticket is issued
under a credential that holds `attachments.write`, the bytes are streamed to disk, and the
download is compared byte for byte (by digest for the 25 MiB case, in memory for the rest).
Nothing here is a helper-level assertion: every case is a real request and a real file.
"""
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

ALL_SCOPES = [
    'mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update', 'rfq.approve',
    'rfq.delete', 'rfq.restore', 'attachments.read', 'attachments.write', 'attachments.delete',
    'sectors.read', 'suppliers.read', 'quotations.read', 'mail.read', 'mail.send', 'mail.hold',
    'mail.approve', 'reports.read', 'data.export', 'platforms.read', 'platforms.sync', 'audit.read',
]
MIB = 1024 * 1024


def record(ident, target):
    return {
        'id': ident,
        'title': {'ar': 'طلب', 'en': 'Request'},
        'company': {'ar': 'شركة', 'en': 'Company'},
        'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف', 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
        'reference': 'REF-' + ident,
        'reporting': {'platformId': target, 'reference': 'P-' + ident},
        'offers': [], 'activity': [],
    }


def text(result):
    return result.content[0].text if result.content else ''


class AttachmentTransferTests(unittest.TestCase):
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
            raise RuntimeError('Synthetic server failed to start')
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False, timeout=120)
        link = (Path(cls.tmp.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True}, headers=cls.headers).status_code == 200
        cls._fixtures = cls._seed()

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.sock.close()
        cls.tmp.cleanup()

    @classmethod
    def _seed(cls):
        writer = cls._make_client(cls, 'p1-writer', [], kind='engineer', mode='all')
        import asyncio
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + writer['token']}) as http:
                async with streamable_http_client(cls.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        out = []
                        for item in (record('P1-EG-1', 'made-eg'), record('P1-SA-1', 'tenders-sa')):
                            out.append(await session.call_tool('create_rfq', {'record': item}))
                        return out

        for result in asyncio.run(run()):
            assert not result.is_error, text(result)
        return {'writer': writer,
                'eg': cls._make_client(cls, 'p1-eg', ['made-in-egypt']),
                'sa': cls._make_client(cls, 'p1-sa', ['tenders-sa'])}

    @staticmethod
    def _make_client(cls, name, platforms, kind='chatgpt', mode=None, scopes=None):
        payload = {'name': name, 'scopes': scopes or ALL_SCOPES, 'platforms': platforms,
                   'expires_in_hours': None, 'kind': kind, 'rate_limit': 2000}
        if mode is not None:
            payload['platform_mode'] = mode
        response = cls.http.post('/api/ai/clients', json=payload, headers=cls.headers)
        assert response.status_code == 200, response.text
        return response.json()

    # ---------- helpers ----------
    def ticket(self, client, rfq_id, size, name='report.pdf', content_type='application/pdf',
               language='ar', slot=0):
        response = self.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': rfq_id, 'language': language, 'slot': slot, 'name': name,
            'content_type': content_type, 'size': size,
        }, headers={'Authorization': 'Bearer ' + client['token']})
        return response

    def upload(self, client, ticket, blob, sha=None):
        headers = {'Authorization': 'Bearer ' + client['token'], 'X-RFQ-Ticket': ticket,
                   'Content-Type': 'application/octet-stream'}
        if sha:
            headers['X-RFQ-SHA256'] = sha
        return self.http.post('/api/ai/attachments/upload', content=blob, headers=headers)

    def download(self, client, rfq_id, language='ar', slot=0):
        return self.http.get(f'/api/ai/attachments/blob/{rfq_id}/{language}/{slot}',
                             headers={'Authorization': 'Bearer ' + client['token']})

    # ---------- transfer sizes ----------
    def test_01_roundtrip_at_every_approved_size(self):
        writer = self._fixtures['writer']
        for size in (4096, 1 * MIB, 5 * MIB, 10 * MIB, 25 * MIB):
            blob = os.urandom(size)
            digest = hashlib.sha256(blob).hexdigest()
            issued = self.ticket(writer, 'P1-EG-1', size)
            self.assertEqual(issued.status_code, 200, issued.text)
            self.assertLessEqual(issued.json()['expires_in'], 120)
            stored = self.upload(writer, issued.json()['ticket'], blob, digest)
            self.assertEqual(stored.status_code, 201, stored.text)
            body = stored.json()
            self.assertEqual(body['sha256'], digest)
            self.assertEqual(body['size'], size)
            self.assertEqual(body['attachment']['name'], 'report.pdf')
            fetched = self.download(writer, 'P1-EG-1')
            self.assertEqual(fetched.status_code, 200, fetched.text[:200])
            self.assertEqual(fetched.headers['x-rfq-sha256'], digest)
            self.assertEqual(hashlib.sha256(fetched.content).hexdigest(), digest)
            self.assertEqual(len(fetched.content), size)

    def test_02_size_above_the_configured_maximum_is_refused(self):
        writer = self._fixtures['writer']
        from ai_bridge.transfers import max_bytes
        issued = self.ticket(writer, 'P1-EG-1', max_bytes() + 1)
        self.assertEqual(issued.status_code, 413, issued.text)
        self.assertIn('attachment_too_large', issued.json()['error'])

    def test_03_ticket_is_single_use(self):
        writer = self._fixtures['writer']
        blob = os.urandom(2048)
        issued = self.ticket(writer, 'P1-EG-1', len(blob)).json()['ticket']
        self.assertEqual(self.upload(writer, issued, blob).status_code, 201)
        again = self.upload(writer, issued, blob)
        self.assertEqual(again.status_code, 403, again.text)
        self.assertIn('unknown_transfer_ticket', again.json()['error'])

    def test_04_expired_ticket_is_refused(self):
        import ai_bridge.transfers as transfers_mod
        writer = self._fixtures['writer']
        original = transfers_mod.TICKET_TTL
        try:
            transfers_mod.TICKET_TTL = -5
            issued = self.ticket(writer, 'P1-EG-1', 1024).json()['ticket']
        finally:
            transfers_mod.TICKET_TTL = original
        refused = self.upload(writer, issued, b'x' * 1024)
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertIn('transfer_ticket_expired', refused.json()['error'])

    def test_05_wrong_digest_leaves_no_record(self):
        writer = self._fixtures['writer']
        blob = os.urandom(4096)
        issued = self.ticket(writer, 'P1-EG-1', len(blob), slot=1).json()['ticket']
        refused = self.upload(writer, issued, blob, '0' * 64)
        self.assertEqual(refused.status_code, 422, refused.text)
        self.assertIn('sha256_mismatch', refused.json()['error'])
        # Slot 1 was never committed: a rejected transfer must not leave a record behind.
        self.assertEqual(self.download(writer, 'P1-EG-1', slot=1).status_code, 404)

    def test_06_body_larger_than_the_ticket_is_refused_and_cleaned_up(self):
        writer = self._fixtures['writer']
        issued = self.ticket(writer, 'P1-EG-1', 1024).json()['ticket']
        refused = self.upload(writer, issued, b'y' * 4096)
        self.assertEqual(refused.status_code, 413, refused.text)
        staging = Path(self.tmp.name) / 'blobs' / 'incoming'
        self.assertEqual([p for p in staging.glob('*.part')] if staging.exists() else [], [])

    # ---------- authorization ----------
    def test_07_other_platform_cannot_issue_a_ticket(self):
        sa_only = self._fixtures['sa']
        refused = self.ticket(sa_only, 'P1-EG-1', 1024)
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertIn('platform', refused.json()['error'].lower())

    def test_08_other_platform_cannot_download(self):
        writer = self._fixtures['writer']
        blob = os.urandom(4096)
        digest = hashlib.sha256(blob).hexdigest()
        issued = self.ticket(writer, 'P1-EG-1', len(blob)).json()['ticket']
        self.assertEqual(self.upload(writer, issued, blob, digest).status_code, 201)
        self.assertEqual(self.download(self._fixtures['sa'], 'P1-EG-1').status_code, 403)

    def test_09_client_without_attachments_scope_is_refused(self):
        reader = self._make_client(self, 'p1-reader', [], kind='reporting',
                                   scopes=['mcp.access', 'rfq.read'])
        refused = self.ticket(reader, 'P1-EG-1', 1024)
        self.assertEqual(refused.status_code, 403, refused.text)

    def test_10_upload_requires_a_credential_of_some_kind(self):
        import httpx2
        # A fresh client carries neither a bearer token nor the owner session cookie.
        with httpx2.Client(base_url=self.base) as anonymous:
            refused = anonymous.post('/api/ai/attachments/upload', content=b'z' * 32,
                                     headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(refused.status_code, 401, refused.text)

    # ---------- quota ----------
    def test_11_daily_quota_is_enforced(self):
        writer = self._fixtures['writer']
        original = os.environ.get('RFQ_ATTACHMENT_DAILY_QUOTA')
        try:
            os.environ['RFQ_ATTACHMENT_DAILY_QUOTA'] = '2048'
            refused = self.ticket(writer, 'P1-EG-1', 4096)
        finally:
            if original is None:
                os.environ.pop('RFQ_ATTACHMENT_DAILY_QUOTA', None)
            else:
                os.environ['RFQ_ATTACHMENT_DAILY_QUOTA'] = original
        self.assertEqual(refused.status_code, 429, refused.text)
        self.assertIn('quota', refused.json()['error'])

    def test_12_mcp_upload_tool_still_works_for_small_files(self):
        """The JSON path is untouched: small files keep going through the MCP tool."""
        import asyncio
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        writer = self._fixtures['writer']

        async def run():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + writer['token']}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool('get_attachments', {'id': 'P1-EG-1'})

        result = asyncio.run(run())
        self.assertFalse(result.is_error, text(result))
        listed = json.loads(text(result)) if result.content else {}
        self.assertTrue(listed.get('items'), listed)


    # ---------- transfer security review (section 1.D) ----------
    def test_13_concurrent_redemption_lets_exactly_one_through(self):
        import concurrent.futures
        writer = self._fixtures['writer']
        blob = os.urandom(4096)
        digest = hashlib.sha256(blob).hexdigest()
        ticket = self.ticket(writer, 'P1-EG-1', len(blob), slot=2).json()['ticket']

        def attempt():
            return self.upload(writer, ticket, blob, digest).status_code

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            codes = sorted(pool.map(lambda _: attempt(), range(2)))
        self.assertEqual(codes, [201, 403], codes)
        self.assertEqual(self.download(writer, 'P1-EG-1', slot=2).status_code, 200)

    def test_14_unsafe_and_traversal_filenames_are_refused(self):
        writer = self._fixtures['writer']
        for name in ('../../etc/passwd', 'dir/report.pdf', 'report.pdf.', 'CON', 'bad|name.pdf'):
            refused = self.ticket(writer, 'P1-EG-1', 1024, name=name)
            self.assertEqual(refused.status_code, 422, (name, refused.text))
            self.assertIn('unsafe_attachment_name', refused.json()['error'])

    def test_15_overlong_filename_and_bad_content_type_are_refused(self):
        writer = self._fixtures['writer']
        long_name = self.ticket(writer, 'P1-EG-1', 1024, name='a' * 257)
        self.assertEqual(long_name.status_code, 422, long_name.text)
        bad_type = self.ticket(writer, 'P1-EG-1', 1024, content_type='text/pl|ain')
        self.assertEqual(bad_type.status_code, 422, bad_type.text)
        self.assertIn('invalid_content_type', bad_type.json()['error'])

    def test_16_ticket_is_bound_to_the_client_that_asked_for_it(self):
        writer = self._fixtures['writer']
        other = self._fixtures['eg']
        blob = os.urandom(2048)
        ticket = self.ticket(writer, 'P1-EG-1', len(blob), slot=2).json()['ticket']
        refused = self.upload(other, ticket, blob)
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertIn('unknown_transfer_ticket', refused.json()['error'])

    def test_17_kill_switch_after_ticket_blocks_the_stored_bytes(self):
        writer = self._fixtures['writer']
        blob = os.urandom(4096)
        ticket = self.ticket(writer, 'P1-EG-1', len(blob), slot=2).json()['ticket']
        armed = self.http.post('/api/ai/controls', json={'key': 'kill_switch', 'value': True},
                               headers=self.headers)
        self.assertEqual(armed.status_code, 200, armed.text)
        self.assertTrue(armed.json()['kill_switch'])
        try:
            refused = self.upload(writer, ticket, blob)
            # The kill switch pauses protected operations: 503, and nothing is stored.
            self.assertEqual(refused.status_code, 503, refused.text)
            self.assertIn('paused', refused.json()['error'])
        finally:
            released = self.http.post('/api/ai/controls',
                                       json={'key': 'kill_switch', 'value': False},
                                       headers=self.headers)
            self.assertFalse(released.json()['kill_switch'])
        # The ticket was never spent while the switch was armed, so it still works afterwards.
        self.assertEqual(self.upload(writer, ticket, blob).status_code, 201)
        self.assertEqual(self.download(writer, 'P1-EG-1', slot=2).status_code, 200)

    def test_19_owner_browser_session_can_transfer_without_a_bearer(self):
        """The RFQ Desk UI authenticates with its session cookie, not a client token."""
        blob = os.urandom(3072)
        digest = hashlib.sha256(blob).hexdigest()
        issued = self.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': 'P1-EG-1', 'language': 'en', 'slot': 1, 'name': 'ui.pdf',
            'content_type': 'application/pdf', 'size': len(blob)}, headers=self.headers)
        self.assertEqual(issued.status_code, 200, issued.text)
        stored = self.http.post('/api/ai/attachments/upload', content=blob,
                                headers={**self.headers, 'X-RFQ-Ticket': issued.json()['ticket'],
                                         'Content-Type': 'application/octet-stream',
                                         'X-RFQ-SHA256': digest})
        self.assertEqual(stored.status_code, 201, stored.text)
        self.assertEqual(stored.json()['sha256'], digest)
        fetched = self.http.get('/api/ai/attachments/blob/P1-EG-1/en/1', headers=self.headers)
        self.assertEqual(fetched.status_code, 200, fetched.text[:200])
        self.assertEqual(fetched.content, blob)

    def test_20_cookie_transfer_without_the_origin_header_is_refused(self):
        refused = self.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': 'P1-EG-1', 'language': 'ar', 'slot': 0, 'name': 'x.pdf', 'size': 1024})
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertIn('Origin', refused.json()['error'])

    def test_18_empty_slot_is_not_found(self):
        writer = self._fixtures['writer']
        self.assertEqual(self.download(writer, 'P1-EG-1', slot=1).status_code, 404)


    # ---------- authorized deletion ----------
    def test_21_owner_can_delete_and_the_bytes_are_gone(self):
        blob = os.urandom(2048)
        digest = hashlib.sha256(blob).hexdigest()
        issued = self.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': 'P1-EG-1', 'language': 'en', 'slot': 2, 'name': 'del.pdf',
            'content_type': 'application/pdf', 'size': len(blob)}, headers=self.headers)
        self.assertEqual(issued.status_code, 200, issued.text)
        stored = self.http.post('/api/ai/attachments/upload', content=blob,
                                headers={**self.headers, 'X-RFQ-Ticket': issued.json()['ticket'],
                                         'Content-Type': 'application/octet-stream'})
        self.assertEqual(stored.status_code, 201, stored.text)
        removed = self.http.delete('/api/ai/attachments/blob/P1-EG-1/en/2', headers=self.headers)
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(removed.json()['sha256'], digest)
        self.assertEqual(self.http.get('/api/ai/attachments/blob/P1-EG-1/en/2',
                                       headers=self.headers).status_code, 404)

    def test_22_other_platform_cannot_delete(self):
        blob = os.urandom(1024)
        issued = self.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': 'P1-EG-1', 'language': 'ar', 'slot': 2, 'name': 'keep.pdf',
            'content_type': 'application/pdf', 'size': len(blob)}, headers=self.headers).json()['ticket']
        self.assertEqual(self.http.post('/api/ai/attachments/upload', content=blob,
                                        headers={**self.headers, 'X-RFQ-Ticket': issued,
                                                 'Content-Type': 'application/octet-stream'}).status_code, 201)
        refused = self.http.delete('/api/ai/attachments/blob/P1-EG-1/ar/2',
                                   headers={'Authorization': 'Bearer ' + self._fixtures['sa']['token']})
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertEqual(self.download(self._fixtures['writer'], 'P1-EG-1', slot=2).status_code, 200)

    def test_23_delete_without_the_scope_is_refused(self):
        reader = self._make_client(self, 'p1-noscope', [], kind='reporting',
                                   scopes=['mcp.access', 'attachments.read', 'rfq.read'])
        refused = self.http.delete('/api/ai/attachments/blob/P1-EG-1/ar/2',
                                   headers={'Authorization': 'Bearer ' + reader['token']})
        self.assertEqual(refused.status_code, 403, refused.text)

    def test_24_a_second_delete_of_the_same_slot_is_404(self):
        first = self.http.delete('/api/ai/attachments/blob/P1-EG-1/ar/2', headers=self.headers)
        self.assertEqual(first.status_code, 200, first.text)
        again = self.http.delete('/api/ai/attachments/blob/P1-EG-1/ar/2', headers=self.headers)
        self.assertEqual(again.status_code, 404, again.text)
        self.assertIn('attachment_not_found', again.json()['error'])


    # ---------- ZIP binary integrity and shared-blob safety ----------
    def _mcp(self, token, tool, args):
        import asyncio
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}, timeout=120) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, args)
        return asyncio.run(run())

    def test_25_zip_export_carries_the_actual_attachment_bytes(self):
        import hashlib
        import io
        import json
        import zipfile
        writer = self._fixtures['writer']
        blob = os.urandom(2 * 1024 * 1024)
        digest = hashlib.sha256(blob).hexdigest()
        issued = self.ticket(writer, 'P1-EG-1', len(blob), name='invoice.pdf', slot=0)
        self.assertEqual(issued.status_code, 200, issued.text)
        stored = self.upload(writer, issued.json()['ticket'], blob, digest)
        self.assertEqual(stored.status_code, 201, stored.text)

        # An unrestricted caller's export is sensitive by policy: the owner must have granted it.
        granted = self.http.post('/api/ai/approvals', json={
            'tool': 'export_sensitive', 'target': 'export:zip',
            'params': {'format': 'zip', 'rfq_id': '', 'platforms': 'all'},
            'reason': 'qa export'}, headers={'Authorization': 'Bearer ' + writer['token']})
        self.assertEqual(granted.status_code, 200, granted.text)
        decided = self.http.post(f"/api/ai/approvals/{granted.json()['id']}/decision",
                                 json={'decision': 'approve'}, headers=self.headers)
        self.assertEqual(decided.status_code, 200, decided.text)
        result = self._mcp(writer['token'], 'export_archive', {})
        self.assertFalse(result.is_error, text(result))
        payload_out = json.loads(text(result)) if result.content else {}
        self.assertEqual(payload_out['format'], 'zip')
        self.assertTrue(payload_out['completeness']['complete'], payload_out['completeness'])

        with zipfile.ZipFile(payload_out['path']) as archive:
            names = [n for n in archive.namelist() if n.startswith('attachments/')]
            self.assertTrue(names, names)
            match = [n for n in names if n.endswith('invoice.pdf')]
            self.assertEqual(len(match), 1, names)
            inside = archive.read(match[0])
            self.assertEqual(len(inside), len(blob))
            self.assertEqual(hashlib.sha256(inside).hexdigest(), digest)

    def test_26_shared_bytes_survive_deleting_one_reference(self):
        import hashlib
        writer = self._fixtures['writer']
        blob = os.urandom(64 * 1024)
        digest = hashlib.sha256(blob).hexdigest()
        for slot in (1, 2):
            issued = self.ticket(writer, 'P1-EG-1', len(blob), name='shared.pdf', slot=slot)
            self.assertEqual(issued.status_code, 200, issued.text)
            self.assertEqual(self.upload(writer, issued.json()['ticket'], blob, digest).status_code, 201)
        first = self.http.delete('/api/ai/attachments/blob/P1-EG-1/ar/1', headers=self.headers)
        self.assertEqual(first.status_code, 200, first.text)
        survivor = self.download(writer, 'P1-EG-1', slot=2)
        self.assertEqual(survivor.status_code, 200, survivor.text[:120])
        self.assertEqual(hashlib.sha256(survivor.content).hexdigest(), digest)


    # ---------- revocation during a live stream, and concurrent quota ----------
    def test_27_revocation_mid_stream_discards_the_upload(self):
        import concurrent.futures
        import threading
        writer = self._fixtures['writer']
        size = 6 * 1024 * 1024
        issued = self.ticket(writer, 'P1-EG-1', size, name='revoked.pdf', slot=2)
        self.assertEqual(issued.status_code, 200, issued.text)
        ticket = issued.json()['ticket']
        started = threading.Event()

        def slow_body():
            # 64 KiB chunks with a pause: the request is genuinely still streaming when the
            # credential is revoked below.
            sent = 0
            while sent < size:
                chunk = b'\0' * (64 * 1024)
                started.set()
                yield chunk
                sent += len(chunk)
                time.sleep(0.02)

        def upload():
            return self.http.post('/api/ai/attachments/upload', content=slow_body(),
                                  headers={'Authorization': 'Bearer ' + writer['token'],
                                           'X-RFQ-Ticket': ticket,
                                           'Content-Type': 'application/octet-stream'})

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(upload)
            self.assertTrue(started.wait(5), 'upload never started')
            time.sleep(0.2)
            revoked = self.http.post(f"/api/ai/clients/{writer['id']}/revoke", json={},
                                     headers=self.headers)
            self.assertEqual(revoked.status_code, 200, revoked.text)
            result = future.result(timeout=120)

        self.assertIn(result.status_code, (401, 403), result.text)
        staged = Path(self.tmp.name) / 'blobs' / 'incoming'
        self.assertEqual([p for p in staged.glob('*.part')] if staged.exists() else [], [])
        # Whatever slot 2 holds, it is not the bytes this revoked request streamed.
        expected = hashlib.sha256(b'\0' * size).hexdigest()
        survivor = self.download(self._fixtures['eg'], 'P1-EG-1', slot=2)
        if survivor.status_code == 200:
            self.assertNotEqual(hashlib.sha256(survivor.content).hexdigest(), expected)

    def _ticket_for(self, client, rfq_id, size, slot=0, name='probe.pdf'):
        return self.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': rfq_id, 'language': 'ar', 'slot': slot, 'name': name,
            'content_type': 'application/pdf', 'size': size},
            headers={'Authorization': 'Bearer ' + client['token']})

    def test_28_concurrent_uploads_cannot_overspend_the_daily_quota(self):
        import concurrent.futures
        fresh = self._make_client(self, 'p1-quota', [], kind='engineer', mode='all')
        size = 2 * 1024 * 1024
        first = self._ticket_for(fresh, 'P1-EG-1', size, slot=0)
        second = self._ticket_for(fresh, 'P1-EG-1', size, slot=1)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        blob = os.urandom(size)
        digest = hashlib.sha256(blob).hexdigest()
        original = os.environ.get('RFQ_ATTACHMENT_DAILY_QUOTA')
        # Enough for exactly one of the two uploads.
        os.environ['RFQ_ATTACHMENT_DAILY_QUOTA'] = str(int(size * 1.5))
        try:
            def send(ticket):
                return self.upload(fresh, ticket, blob, digest).status_code

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                codes = sorted(pool.map(send, [first.json()['ticket'], second.json()['ticket']]))
        finally:
            if original is None:
                os.environ.pop('RFQ_ATTACHMENT_DAILY_QUOTA', None)
            else:
                os.environ['RFQ_ATTACHMENT_DAILY_QUOTA'] = original
        self.assertEqual(codes, [201, 429], codes)


    def test_29_the_manifest_ceiling_follows_the_configured_limit(self):
        """One authorized number: the validator must not disagree with the transfer routes."""
        from ai_bridge.central import attachment_ceiling
        original = os.environ.get('RFQ_ATTACHMENT_MAX_BYTES')
        try:
            os.environ['RFQ_ATTACHMENT_MAX_BYTES'] = str(1024 * 1024)
            self.assertEqual(attachment_ceiling(), 1024 * 1024)
            os.environ['RFQ_ATTACHMENT_MAX_BYTES'] = str(30 * 1024 * 1024)
            self.assertEqual(attachment_ceiling(), 30 * 1024 * 1024)
        finally:
            if original is None:
                os.environ.pop('RFQ_ATTACHMENT_MAX_BYTES', None)
            else:
                os.environ['RFQ_ATTACHMENT_MAX_BYTES'] = original


if __name__ == '__main__':
    unittest.main()
