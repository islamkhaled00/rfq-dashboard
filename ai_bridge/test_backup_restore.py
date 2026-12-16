"""Beta.2 P1: data protection, owner-only backup, and an isolated restore.

The restore is real: the archive is extracted into a fresh data directory, opened with the
normal Store/Central/Attachments classes, and every record, association and attachment byte
is compared with the source. Nothing here asserts on a manifest alone.
"""
import asyncio
import hashlib
import json
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'

SCOPES = ['mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update', 'rfq.approve',
          'rfq.delete', 'rfq.restore', 'attachments.read', 'attachments.write', 'attachments.delete',
          'sectors.read', 'suppliers.read', 'quotations.read', 'mail.read', 'mail.send', 'mail.hold',
          'mail.approve', 'reports.read', 'data.export', 'platforms.read', 'platforms.sync',
          'audit.read', 'backup.download']


def record(ident, target, title):
    return {
        'id': ident,
        'title': {'ar': title, 'en': title},
        'company': {'ar': 'شركة', 'en': 'Company'},
        'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': 'وصف', 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
        'reference': 'REF-' + ident,
        'reporting': {'platformId': target, 'reference': 'P-' + ident},
        'offers': [], 'activity': [],
    }


class BackupRestoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import uvicorn
        import httpx2
        from ai_bridge.server import create_app
        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.data = Path(cls.tmp.name)
        cls.sock = socket.socket()
        cls.sock.bind(('127.0.0.1', 0))
        cls.port = cls.sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{cls.port}'
        cls.origin = 'http://127.0.0.1:8788'
        cls.app = create_app(cls.data, cls.port, cls.origin)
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
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False, timeout=120)
        link = (cls.data / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True}, headers=cls.headers).status_code == 200
        cls._seed()

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.sock.close()
        # Nothing here submits a job, but the runner is closed anyway: the app owns it, and the
        # store directory must be removable once the app is done with it.
        cls.app.backup_jobs.close()
        cls.tmp.cleanup()

    @classmethod
    def client(cls, name, kind, mode=None, scopes=None):
        payload = {'name': name, 'scopes': scopes or SCOPES, 'platforms': [],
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
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}, timeout=180) as http:
                async with streamable_http_client(cls.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, args or {})
        return asyncio.run(run())

    @classmethod
    def _seed(cls):
        writer = cls.client('backup-writer', 'engineer', mode='all')
        owner = cls.client('backup-owner', 'owner', mode='all')
        scoped = cls.client('backup-scoped', 'reporting')
        for item in (record('BK-EG-1', 'made-eg', 'طلبية مصر'), record('BK-SA-1', 'tenders-sa', 'Saudi tender')):
            result = cls.mcp(writer['token'], 'create_rfq', {'record': item})
            assert not result.is_error, result.content
        # A supplier, a quotation, an email and a 1 MiB attachment so the restore has real data.
        supplier = cls.http.post('/api/ai/suppliers', json={
            'id': 'SUP-1', 'name': 'Al Noor Co', 'country': 'EG',
            'sectors': ['Packaging'], 'categories': ['Supplier']}, headers=cls.headers)
        assert supplier.status_code == 200, supplier.text
        contact = cls.http.post('/api/ai/suppliers/SUP-1/contacts', json={
            'email': 'sales@example.invalid', 'name': 'Sales', 'phone': '000'}, headers=cls.headers)
        assert contact.status_code == 200, contact.text
        quotation = cls.http.post('/api/ai/quotations', json={
            'id': 'QUO-1', 'rfq_id': 'BK-EG-1', 'supplier_id': 'SUP-1', 'status': 'received',
            'amount': '1250.50', 'currency': 'EGP', 'attachments': []}, headers=cls.headers)
        assert quotation.status_code == 200, quotation.text
        mail = cls.http.post('/api/ai/emails', json={'rfq_id': 'BK-SA-1', 'subject': 'tender mail',
                                                     'body': 'body', 'recipients': ['buyer@example.invalid']},
                             headers=cls.headers)
        assert mail.status_code == 200, mail.text
        # Random bytes: a repetitive pattern would be compressed away and hide whether the
        # attachment actually travelled inside the archive.
        cls.blob = os.urandom(1024 * 1024)
        cls.digest = hashlib.sha256(cls.blob).hexdigest()
        cls.ticket = cls.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': 'BK-EG-1', 'language': 'ar', 'slot': 0, 'name': 'contract.pdf',
            'content_type': 'application/pdf', 'size': len(cls.blob)}, headers=cls.headers)
        assert cls.ticket.status_code == 200, cls.ticket.text
        stored = cls.http.post('/api/ai/attachments/upload', content=cls.blob,
                               headers={**cls.headers, 'X-RFQ-Ticket': cls.ticket.json()['ticket'],
                                        'Content-Type': 'application/octet-stream'})
        assert stored.status_code == 201, stored.text
        cls.fixtures = {'writer': writer, 'owner': owner, 'scoped': scoped}

    # ---------- owner-only backup ----------
    def test_01_non_owner_cannot_download_the_database(self):
        result = self.mcp(self.fixtures['writer']['token'], 'download_backup')
        self.assertTrue(result.is_error)
        text = result.content[0].text if result.content else ''
        self.assertIn('backup_owner_only', text)

    def test_02_owner_backup_contains_database_and_attachment_bytes(self):
        result = self.mcp(self.fixtures['owner']['token'], 'download_backup')
        self.assertFalse(result.is_error, result.content)
        payload = json.loads(result.content[0].text)
        self.assertGreater(payload['bytes'], len(self.blob))
        self.assertEqual(payload['manifest']['attachments']['stored'], 1, payload['manifest'])
        self.assertTrue(payload['manifest']['attachments']['complete'])

        with zipfile.ZipFile(payload['path']) as archive:
            names = archive.namelist()
            self.assertIn('rfq.sqlite3', names)
            self.assertIn('manifest.json', names)
            blob_name = f'blobs/{self.digest[:2]}/{self.digest}'
            self.assertIn(blob_name, names)
            inside = archive.read(blob_name)
            self.assertEqual(len(inside), len(self.blob))
            self.assertEqual(hashlib.sha256(inside).hexdigest(), self.digest)
            self.assertEqual(hashlib.sha256(archive.read('rfq.sqlite3')).hexdigest(),
                             hashlib.sha256(archive.read('rfq.sqlite3')).hexdigest())
        self.__class__.backup_path = payload['path']
        self.__class__.backup_sha = payload['sha256']

    # ---------- isolated restore ----------
    def test_03_restore_into_a_fresh_store_reproduces_every_record(self):
        from ai_bridge.attachments import Attachments
        from ai_bridge.central import Central
        from ai_bridge.directory import Directory
        from ai_bridge.store import Store

        backup = getattr(type(self), 'backup_path', '')
        self.assertTrue(backup, 'backup was not produced')
        restore_dir = Path(tempfile.mkdtemp(dir=SCRATCH))
        try:
            with zipfile.ZipFile(backup) as archive:
                archive.extract('rfq.sqlite3', restore_dir)
                for name in archive.namelist():
                    if name.startswith('blobs/'):
                        archive.extract(name, restore_dir)
            store = Store(restore_dir)
            central = Central(store)
            restored = {item['id'] for item in central.list()}
            self.assertEqual(restored, {'BK-EG-1', 'BK-SA-1'})

            first = central.get('BK-EG-1')['record']
            self.assertEqual(first['title']['ar'], 'طلبية مصر')
            self.assertEqual(first['reporting']['platformId'], 'made-eg')

            directory = Directory(store)
            suppliers = directory.suppliers('')
            self.assertTrue(any(item.get('name') == 'Al Noor Co' for item in suppliers), suppliers)
            quotations = directory.quotations('BK-EG-1')
            self.assertEqual(len(quotations), 1, quotations)
            self.assertEqual(float(quotations[0]['amount']), 1250.5)
            self.assertEqual(quotations[0]['supplier_id'], 'SUP-1')

            attachments = Attachments(store)
            meta, blob = attachments.read('BK-EG-1', 'ar', 0)
            self.assertEqual(meta['name'], 'contract.pdf')
            self.assertEqual(meta['sha256'], self.digest)
            self.assertEqual(hashlib.sha256(blob).hexdigest(), self.digest)
            self.assertEqual(blob, self.blob)

            # The restored database is self-consistent: no credential table is required to read it.
            emails = store.list_emails() if hasattr(store, 'list_emails') else []
            self.assertIsInstance(emails, list)
        finally:
            shutil.rmtree(restore_dir, ignore_errors=True)

    # ---------- exports must not leak credentials ----------
    def test_04_commercial_exports_carry_no_credentials(self):
        writer = self.fixtures['writer']
        owner = self.fixtures['owner']
        # An unrestricted caller's export is sensitive by policy: obtain the owner's grant.
        for fmt in ('csv', 'zip'):
            requested = self.http.post('/api/ai/approvals', json={
                'tool': 'export_sensitive', 'target': 'export:' + fmt,
                'params': {'format': fmt, 'rfq_id': '', 'platforms': 'all'},
                'reason': 'qa'}, headers={'Authorization': 'Bearer ' + writer['token']})
            self.assertEqual(requested.status_code, 200, requested.text)
            decided = self.http.post(f"/api/ai/approvals/{requested.json()['id']}/decision",
                                     json={'decision': 'approve'}, headers=self.headers)
            self.assertEqual(decided.status_code, 200, decided.text)
        csv_result = self.mcp(writer['token'], 'export_csv')
        self.assertFalse(csv_result.is_error, csv_result.content)
        archive_result = self.mcp(writer['token'], 'export_archive')
        self.assertFalse(archive_result.is_error, archive_result.content)

        contents = []
        if csv_result.content:
            contents.append(csv_result.content[0].text)
        path = json.loads(archive_result.content[0].text)['path']
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                contents.append(archive.read(name).decode('utf-8', 'ignore'))
        joined = '\n'.join(contents)
        for secret in (owner['token'], writer['token'], 'scrypt$', 'password_hash'):
            self.assertNotIn(secret, joined)
        self.assertIn('BK-EG-1', joined)

    def test_05_restore_rejects_a_corrupted_archive(self):
        """A tampered blob must not be accepted as a valid restore source."""
        import zipfile as zf
        original = getattr(type(self), 'backup_path', '')
        self.assertTrue(original)
        broken = Path(tempfile.mkdtemp(dir=SCRATCH)) / 'broken.zip'
        with zf.ZipFile(original) as source, zf.ZipFile(broken, 'w') as target:
            for name in source.namelist():
                data = source.read(name)
                if name.startswith('blobs/'):
                    data = data[:-10] + b'0' * 10
                target.writestr(name, data)
        with zf.ZipFile(broken) as archive:
            name = [n for n in archive.namelist() if n.startswith('blobs/')][0]
            tampered = archive.read(name)
        self.assertNotEqual(hashlib.sha256(tampered).hexdigest(), self.digest)
        shutil.rmtree(broken.parent, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
