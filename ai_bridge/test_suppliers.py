"""Beta.2 P1: supplier directory isolation.

Shared public directory entries are visible to everyone who can read suppliers; anything else
is visible only to the platform that owns it (or to the owner). A NULL platform is never read
as "public": existing rows migrate to visibility='private' and stay owner-only until the owner
classifies them.
"""
import asyncio
import json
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
          'rfq.publish', 'rfq.unpublish', 'rfq.delete', 'rfq.restore', 'attachments.read',
          'attachments.write', 'attachments.delete', 'sectors.read', 'sectors.write',
          'suppliers.read', 'customers.read', 'quotations.read', 'mail.read', 'mail.send',
          'mail.hold', 'mail.approve', 'reports.read', 'reports.export', 'data.export',
          'backup.download', 'platforms.read', 'platforms.sync', 'audit.read']


def record(ident, target):
    return {
        'id': ident, 'title': {'ar': 'طلب', 'en': 'Request'},
        'company': {'ar': 'شركة', 'en': 'Company'}, 'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف', 'en': 'Description'}, 'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31', 'reference': 'REF-' + ident,
        'reporting': {'platformId': target, 'reference': 'P-' + ident},
        'offers': [], 'activity': [],
    }


class SupplierIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import uvicorn
        import httpx2
        from ai_bridge.server import create_app
        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.path = Path(cls.tmp.name)
        cls.sock = socket.socket()
        cls.sock.bind(('127.0.0.1', 0))
        cls.port = cls.sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{cls.port}'
        cls.origin = 'http://127.0.0.1:8788'
        cls.app = create_app(cls.path, cls.port, cls.origin)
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
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False, timeout=60)
        link = (cls.path / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True}, headers=cls.headers).status_code == 200
        cls.writer = cls.client('sup-writer', [], kind='engineer', mode='all')
        cls.eg = cls.client('sup-eg', ['made-in-egypt'])
        cls.sa = cls.client('sup-sa', ['tenders-sa'])
        cls.none = cls.client('sup-none', [], mode='none')
        for item in (record('SUP-EG', 'made-eg'), record('SUP-SA', 'tenders-sa')):
            assert not cls.mcp(cls.writer['token'], 'create_rfq', {'record': item}).is_error
        # Public shared entry (owner-created), plus one supplier per platform.
        for body in (
            {'id': 'SHARED-1', 'name': 'Public Packaging Co', 'country': 'EG',
             'sectors': ['Packaging'], 'categories': ['Supplier'], 'visibility': 'shared'},
            {'id': 'EG-1', 'name': 'Nile Print', 'country': 'EG', 'sectors': ['Printing'],
             'categories': ['Supplier'], 'platform': 'made-eg', 'visibility': 'private'},
            {'id': 'SA-1', 'name': 'Riyadh Tenders', 'country': 'SA', 'sectors': ['Construction'],
             'categories': ['Supplier'], 'platform': 'tenders-sa', 'visibility': 'private'},
        ):
            created = cls.http.post('/api/ai/suppliers', json=body, headers=cls.headers)
            assert created.status_code == 200, created.text
        for supplier in ('SHARED-1', 'EG-1', 'SA-1'):
            contact = cls.http.post(f'/api/ai/suppliers/{supplier}/contacts',
                                    json={'email': f'{supplier.lower()}@example.invalid',
                                          'name': 'Sales', 'phone': '000'}, headers=cls.headers)
            assert contact.status_code == 200, contact.text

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
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}, timeout=60) as http:
                async with streamable_http_client(cls.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, args or {})
        return asyncio.run(run())

    def listed(self, token):
        result = self.mcp(token, 'list_suppliers', {})
        self.assertFalse(result.is_error, result.content)
        body = result.structured_content or json.loads(result.content[0].text)
        return [item['id'] for item in body['items']]

    def bearer(self, token):
        """A cookie-free client: otherwise the owner session in self.http would answer."""
        import httpx2
        return httpx2.Client(base_url=self.base, follow_redirects=False, timeout=60,
                             headers={'Authorization': 'Bearer ' + token, 'Origin': self.origin})

    # ---------- read isolation ----------
    def test_01_shared_entries_are_visible_to_everyone(self):
        self.assertIn('SHARED-1', self.listed(self.writer['token']))
        self.assertIn('SHARED-1', self.listed(self.eg['token']))
        self.assertIn('SHARED-1', self.listed(self.sa['token']))

    def test_02_private_suppliers_stay_on_their_platform(self):
        eg = self.listed(self.eg['token'])
        sa = self.listed(self.sa['token'])
        self.assertIn('EG-1', eg)
        self.assertNotIn('SA-1', eg)
        self.assertIn('SA-1', sa)
        self.assertNotIn('EG-1', sa)

    def test_03_a_client_with_no_platform_sees_only_the_public_directory(self):
        none = self.listed(self.none['token'])
        self.assertEqual(none, ['SHARED-1'])

    def test_04_direct_lookup_does_not_disclose_a_foreign_supplier(self):
        result = self.mcp(self.eg['token'], 'get_supplier', {'id': 'SA-1'})
        self.assertTrue(result.is_error)
        text = result.content[0].text if result.content else ''
        self.assertIn('not found', text.lower())
        self.assertNotIn('Riyadh', text)

    def test_05_search_cannot_probe_another_platform(self):
        result = self.mcp(self.eg['token'], 'search_suppliers', {'query': 'Riyadh'})
        self.assertFalse(result.is_error, result.content)
        body = result.structured_content or json.loads(result.content[0].text)
        self.assertEqual(body['items'], [])

    # ---------- private data ----------
    def test_06_contacts_of_a_foreign_supplier_are_refused(self):
        # The REST supplier surface is owner-only; a client never gets here at all, which is
        # the strongest form of isolation for commercial contacts.
        refused = self.bearer(self.eg['token']).get('/api/ai/suppliers/SA-1/contacts')
        self.assertIn(refused.status_code, (401, 403), refused.text)
        allowed = self.http.get('/api/ai/suppliers/SA-1/contacts', headers=self.headers)
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertEqual(allowed.json()['items'][0]['email'], 'sa-1@example.invalid')

    def test_07_shared_entry_contacts_are_not_public(self):
        from ai_bridge.directory import Directory
        from ai_bridge.store import Store, BridgeError
        directory = Directory(Store(self.path))
        with self.assertRaises(BridgeError) as caught:
            directory.contacts('SHARED-1', {'made-eg'})
        self.assertIn('contacts_are_private', str(caught.exception))

    def test_08_shared_contacts_cannot_be_appended_by_a_client(self):
        refused = self.bearer(self.eg['token']).post(
            '/api/ai/suppliers/SHARED-1/contacts',
            json={'email': 'leak@example.invalid', 'name': 'x', 'phone': '0'},
            headers={'X-RFQ-Review': '1'})
        self.assertIn(refused.status_code, (401, 403), refused.text)

    # ---------- migration and classification ----------
    def test_09_legacy_rows_without_a_platform_are_owner_only(self):
        from ai_bridge.directory import Directory
        from ai_bridge.store import Store
        store = Store(self.path)
        with store.tx() as db:
            db.execute("INSERT INTO suppliers (id, name, country, sectors, categories, created_at) "
                       "VALUES ('LEGACY-1', 'Old Supplier', 'EG', '[]', '[]', '2026-01-01T00:00:00Z')")
        directory = Directory(store)
        legacy = directory.supplier('LEGACY-1', None)
        self.assertEqual(legacy['visibility'], 'private')
        self.assertIsNone(legacy['platform'])
        with self.assertRaises(Exception):
            directory.supplier('LEGACY-1', {'made-eg'})
        self.assertNotIn('LEGACY-1', self.listed(self.eg['token']))

    def test_10_owner_can_classify_an_existing_supplier(self):
        promoted = self.http.post('/api/ai/suppliers/EG-1/visibility',
                                  json={'visibility': 'shared'}, headers=self.headers)
        self.assertEqual(promoted.status_code, 200, promoted.text)
        self.assertEqual(promoted.json()['visibility'], 'shared')
        self.assertIn('EG-1', self.listed(self.sa['token']))
        # Contacts stay private even for a shared entry.
        refused = self.bearer(self.sa['token']).get('/api/ai/suppliers/EG-1/contacts')
        self.assertIn(refused.status_code, (401, 403), refused.text)
        back = self.http.post('/api/ai/suppliers/EG-1/visibility',
                              json={'visibility': 'private', 'platform': 'made-eg'}, headers=self.headers)
        self.assertEqual(back.status_code, 200, back.text)
        self.assertNotIn('EG-1', self.listed(self.sa['token']))

    def test_11_reclassification_requires_the_owner_session(self):
        refused = self.bearer(self.sa['token']).post('/api/ai/suppliers/EG-1/visibility',
                                                     json={'visibility': 'shared'},
                                                     headers={'X-RFQ-Review': '1'})
        self.assertIn(refused.status_code, (401, 403), refused.text)
        self.assertEqual(self.http.get('/api/ai/suppliers/EG-1/visibility',
                                       headers=self.headers).status_code, 405)

    # ---------- aggregates and exports ----------
    def test_12_reports_and_exports_only_count_visible_rows(self):
        eg = self.mcp(self.eg['token'], 'generate_report', {})
        self.assertFalse(eg.is_error, eg.content)
        body = eg.structured_content or json.loads(eg.content[0].text)
        self.assertEqual(body['requests']['total'], 1, body)

        archive = self.mcp(self.eg['token'], 'export_archive', {})
        self.assertFalse(archive.is_error, archive.content)
        payload = json.loads(archive.content[0].text)
        import zipfile
        with zipfile.ZipFile(payload['path']) as bundle:
            rows = bundle.read('requests.json').decode('utf-8')
        self.assertIn('SUP-EG', rows)
        self.assertNotIn('SUP-SA', rows)


if __name__ == '__main__':
    unittest.main()
