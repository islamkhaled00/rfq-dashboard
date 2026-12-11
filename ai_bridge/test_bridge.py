"""Synthetic acceptance tests; never use the real user's store."""
import copy
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'


def submission(external_id='synthetic-001'):
    return dict(external_id=external_id, source_label='Synthetic caller (unverified)',
                title={'ar': 'طلب تجريبي', 'en': 'Synthetic request'},
                company={'ar': '', 'en': ''}, sector={'ar': '', 'en': ''},
                location={'ar': '', 'en': ''},
                description={'ar': '', 'en': '<script>alert(1)</script>\nPlain description'},
                expiry='2027-01-31', platform='supply')


class StoreTests(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        from ai_bridge.store import Store
        self.store = Store(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_submit_idempotent_escaped_and_review_state_machine(self):
        from ai_bridge.store import BridgeError
        data = submission()
        first = self.store.submit(data)
        self.assertEqual(first['status'], 'pending_review')
        self.assertEqual(first['data']['phone'], '')
        self.assertNotIn('<script>', first['html'])
        self.assertIn('&lt;script&gt;', first['html'])
        self.assertEqual(self.store.submit(data)['id'], first['id'])
        changed = copy.deepcopy(data)
        changed['title']['en'] = 'Changed'
        with self.assertRaises(BridgeError):
            self.store.submit(changed)
        with self.assertRaises(BridgeError):
            self.store.update(first['id'], 999, changed, 'agent')
        approved = self.store.review(first['id'], 1, 'approve', '')
        self.assertEqual(approved['status'], 'approved')
        with self.assertRaises(BridgeError):
            self.store.update(first['id'], 2, changed, 'agent')
        edited = self.store.update(first['id'], 2, changed, 'owner')
        self.assertEqual(edited['status'], 'pending_review')
        self.assertIsNone(edited['reviewed_at'])
        rejected = self.store.review(first['id'], 3, 'reject', 'Not suitable')
        self.assertEqual(rejected['status'], 'rejected')
        with self.assertRaises(BridgeError):
            self.store.update(first['id'], 4, changed, 'agent')
        self.assertEqual(len(self.store.list()), 1)


class ValidationTests(StoreTests):
    def test_invalid_schema_and_private_path(self):
        from ai_bridge.store import BridgeError, Store
        variants = []
        for key, value in [('status', 'approved'), ('html', '<b>bad</b>'), ('expiry', '2027-02-30'), ('external_id', '../bad'), ('platform', 'other'), ('phone', None), ('source_label', 'x' * 81)]:
            data = submission()
            data[key] = value
            variants.append(data)
        for field in ('title', 'description'):
            data = submission()
            data[field] = {'ar': ' ', 'en': ''}
            variants.append(data)
        for field, length in [('title', 301), ('description', 20001)]:
            data = submission()
            data[field]['en'] = 'x' * length
            variants.append(data)
        data = submission()
        data['description']['en'] = '&' * 20000
        variants.append(data)
        for data in variants:
            with self.subTest(keys=list(data)):
                with self.assertRaises(BridgeError) as caught:
                    self.store.submit(data)
                self.assertEqual(caught.exception.status, 422)
        with self.assertRaises(ValueError):
            Store(ROOT / 'public' / 'must-not-create')
        self.assertFalse((ROOT / 'public' / 'must-not-create').exists())
        p = self.store.submit(submission())
        with self.assertRaises(BridgeError) as caught:
            self.store.review(p['id'], True, 'approve', '')
        self.assertEqual(caught.exception.status, 422)

    def test_transactions_concurrency_restart_and_key_revocation(self):
        from concurrent.futures import ThreadPoolExecutor
        from ai_bridge.store import BridgeError, Store
        with ThreadPoolExecutor(max_workers=8) as pool:
            records = list(pool.map(lambda _: self.store.submit(submission()), range(12)))
        self.assertEqual(len({p['id'] for p in records}), 1)
        ident = records[0]['id']
        def edit(_):
            try:
                self.store.update(ident, 1, submission(), 'agent')
                return 'ok'
            except BridgeError as exc:
                return exc.status
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(edit, range(8)))
        self.assertEqual(results.count('ok'), 1)
        self.assertEqual(results.count(409), 7)
        token = self.store.rotate_key()
        self.assertTrue(self.store.agent_valid(token))
        self.store.rotate_key()
        self.assertFalse(self.store.agent_valid(token))
        approved = self.store.review(ident, 2, 'approve', '')
        restarted = Store(self.tmp.name)
        self.assertEqual(restarted.get(ident), approved)
        with self.assertRaises(BridgeError):
            restarted.update(ident, 3, submission(), 'agent')


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import socket
        import threading
        import time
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
        cls.server = uvicorn.Server(uvicorn.Config(cls.app, host='127.0.0.1', port=cls.port, access_log=False, log_level='critical'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets': [cls.sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('Synthetic server failed to start')
        cls.client = httpx2.Client(base_url=cls.base, follow_redirects=False)
        import re
        link = (Path(cls.tmp.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        response = cls.client.get('/api/ai/bootstrap', params={'code': code})
        assert response.status_code == 303
        cookie = response.headers['set-cookie'].lower()
        assert 'httponly' in cookie and 'samesite=strict' in cookie and 'path=/api/ai' in cookie
        assert response.headers['location'] == cls.origin + '/rfq?view=ai'
        cls.bootstrap_code = code
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.sock.close()
        cls.tmp.cleanup()

    def test_streamed_body_limit_cookie_and_disabled_state(self):
        import httpx2
        c = self.client
        # PUT is not an owner mutation route; a streamed POST is still bounded.
        response = c.post('/api/ai/config', content=iter([b'x' * 131072, b'x' * 131073]), headers={**self.headers, 'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(c.post('/api/ai/config', json={'enabled': 'true'}, headers=self.headers).status_code, 422)
        self.assertEqual(c.post('/api/ai/config', content='{broken', headers={**self.headers, 'Content-Type': 'application/json'}).status_code, 422)
        self.assertEqual(c.get('/api/ai/config', headers={'Host': 'localhost:' + str(self.port)}).status_code, 403)
        self.assertEqual(c.options('/api/ai/config', headers={'Host': 'evil.example', 'Origin': self.origin, 'Access-Control-Request-Method': 'POST'}).status_code, 403)
        self.assertEqual(c.get('/api/ai/config').headers['cache-control'], 'no-store')
        self.assertEqual(c.get('/api/ai/config').json()['private_owner_file'], str(Path(self.tmp.name) / 'owner-access.html'))
        self.assertNotIn('code=', (Path(self.tmp.name) / 'owner-access.html').read_text())
        token = c.post('/api/ai/agent-key', json={}, headers=self.headers).json()['token']
        self.assertEqual(c.post('/api/ai/config', json={'enabled': False}, headers=self.headers).status_code, 200)
        self.assertEqual(c.post('/mcp', json={}, headers={'Authorization': 'Bearer ' + token}).status_code, 403)
        status = c.get('/api/ai/status').json()
        self.assertFalse(status['publish_connected'])
        self.assertTrue(status['authenticated'])

    def test_owner_security_and_real_mcp_protocol(self):
        import asyncio
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        c = self.client
        self.assertFalse(c.get('/api/ai/status').json()['enabled'])
        self.assertEqual(c.get('/api/ai/bootstrap', params={'code': self.bootstrap_code}).status_code, 401)
        self.assertEqual(c.get('/api/ai/config', headers={'Host': 'evil.example'}).status_code, 403)
        self.assertEqual(c.get('/api/ai/config', headers={'Origin': 'http://evil.example'}).status_code, 403)
        with httpx2.Client(base_url=self.base) as outsider:
            self.assertEqual(outsider.get('/api/ai/config').status_code, 401)
            self.assertEqual(outsider.post('/api/ai/config', json={'enabled': True}, headers=self.headers).status_code, 401)
        self.assertEqual(c.post('/api/ai/config', json={'enabled': True}).status_code, 403)
        self.assertEqual(c.post('/api/ai/config', json={'enabled': True}, headers={'Origin': self.origin}).status_code, 403)
        self.assertEqual(c.post('/api/ai/config', json={'enabled': True}, headers={**self.headers, 'Origin': 'http://evil.example'}).status_code, 403)
        token = c.post('/api/ai/agent-key', json={}, headers=self.headers).json()['token']
        self.assertEqual(c.post('/mcp', json={}).status_code, 401)
        self.assertEqual(c.post('/mcp', json={}, headers={'Authorization': 'Bearer ' + token}).status_code, 403)
        self.assertEqual(c.post('/api/ai/config', json={'enabled': True}, headers=self.headers).status_code, 200)
        cors = c.options('/api/ai/config', headers={'Origin': self.origin, 'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'content-type,x-rfq-review'})
        self.assertEqual(cors.headers['access-control-allow-origin'], self.origin)
        self.assertEqual(cors.headers['access-control-allow-credentials'], 'true')
        self.assertNotIn('access-control-allow-origin', c.options('/api/ai/config', headers={'Origin': 'http://evil.example', 'Access-Control-Request-Method': 'POST'}).headers)
        self.assertEqual(c.post('/api/ai/config', content='x' * (256 * 1024 + 1), headers={**self.headers, 'Content-Type': 'application/json'}).status_code, 413)
        self.assertEqual(c.post('/api/ai/config', json={'enabled': True, 'status': 'approved'}, headers=self.headers).status_code, 422)
        async def protocol():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        initialized = await session.initialize()
                        self.assertEqual(initialized.server_info.name, 'rfq-ai-bridge')
                        tools = await session.list_tools()
                        names = {t.name for t in tools.tools}
                        legacy = {'rfq_get_request', 'rfq_list_requests', 'rfq_submit_request', 'rfq_update_request', 'rfq_list_drafts', 'rfq_get_draft', 'rfq_update_draft'}
                        self.assertTrue(legacy <= names)
                        v18 = {'get_dashboard', 'list_rfqs', 'get_rfq', 'search_rfqs', 'get_audit_logs', 'get_published_links', 'get_platform_status'}
                        self.assertTrue(v18 <= names)
                        self.assertFalse(any(word in name for name in names for word in ('shell', 'sql', 'exec')))
                        result = await session.call_tool('rfq_submit_request', {'data': submission('http-001')})
                        self.assertFalse(result.is_error, str(result))
                        import json
                        proposal = result.structured_content or json.loads(result.content[0].text)
                        if 'result' in proposal:
                            proposal = proposal['result']
                        self.assertEqual(proposal['status'], 'pending_review')
                        again = await session.call_tool('rfq_submit_request', {'data': submission('http-001')})
                        self.assertEqual(again.structured_content or json.loads(again.content[0].text), result.structured_content or json.loads(result.content[0].text))
                        different = submission('http-001')
                        different['title']['en'] = 'Different idempotency payload'
                        self.assertTrue((await session.call_tool('rfq_submit_request', {'data': different})).is_error)
                        success_update = await session.call_tool('rfq_update_request', {'id': proposal['id'], 'revision': 1, 'data': submission('http-001')})
                        self.assertFalse(success_update.is_error)
                        proposal = success_update.structured_content or json.loads(success_update.content[0].text)
                        self.assertEqual(proposal['revision'], 2)
                        bad = submission('http-bad')
                        bad['status'] = 'approved'
                        invalid = await session.call_tool('rfq_submit_request', {'data': bad})
                        self.assertTrue(invalid.is_error)
                        listing = await session.call_tool('rfq_list_requests', {})
                        self.assertFalse(listing.is_error)
                        get = await session.call_tool('rfq_get_request', {'id': proposal['id']})
                        self.assertFalse(get.is_error)
                        forbidden = await session.call_tool('rfq_approve_request', {'id': proposal['id']})
                        self.assertTrue(forbidden.is_error)
                        update = await session.call_tool('rfq_update_request', {'id': proposal['id'], 'revision': 999, 'data': submission('http-001')})
                        self.assertTrue(update.is_error)
                        return proposal
        proposal = asyncio.run(protocol())
        ident = proposal['id']
        route = '/api/ai/proposals/' + ident
        self.assertEqual(c.get(route).json()['id'], ident)
        self.assertEqual(c.post(route + '/review', json={'revision': 1, 'decision': 'approve', 'reason': ''}, headers={'Authorization': 'Bearer ' + token, 'Origin': self.origin}).status_code, 403)
        revision = proposal['revision']
        with httpx2.Client(base_url=self.base, headers={**self.headers, 'Authorization': 'Bearer ' + token}) as agent_only:
            self.assertEqual(agent_only.post(route + '/review', json={'revision': revision, 'decision': 'approve', 'reason': ''}).status_code, 401)
            self.assertEqual(agent_only.get(route).status_code, 401)
        approved = c.post(route + '/review', json={'revision': revision, 'decision': 'approve', 'reason': ''}, headers=self.headers)
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.json()['status'], 'approved')
        self.assertEqual(c.patch(route, json={'revision': revision, 'data': submission('http-001')}, headers=self.headers).status_code, 409)
        edited = c.patch(route, json={'revision': revision + 1, 'data': submission('http-001')}, headers=self.headers)
        self.assertEqual(edited.json()['status'], 'pending_review')
        self.assertIsNone(edited.json()['reviewed_at'])
        self.assertEqual(c.post(route + '/review', json={'revision': revision + 2, 'decision': 'reject', 'reason': ''}, headers=self.headers).status_code, 422)
        self.assertEqual(c.post(route + '/review', json={'revision': revision + 2, 'decision': 'reject', 'reason': 'Synthetic rejection'}, headers=self.headers).json()['status'], 'rejected')
        async def rejected_edit():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        attempt = await session.call_tool('rfq_update_request', {'id': ident, 'revision': revision + 3, 'data': submission('http-001')})
                        self.assertTrue(attempt.is_error)
        asyncio.run(rejected_edit())
        self.assertEqual(c.get(route).json()['status'], 'rejected')
        rotated = c.post('/api/ai/agent-key', json={}, headers=self.headers)
        self.assertEqual(rotated.status_code, 200)
        self.assertEqual(c.post('/mcp', json={}, headers={'Authorization': 'Bearer ' + token}).status_code, 401)
        self.assertNotIn('token', c.get('/api/ai/config').json())


    def test_task2_tool_coverage_is_real(self):
        """Every Task 2 tool either reads/writes real rows or fails with integration_unavailable."""
        import asyncio
        import json
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        c = self.client
        self.assertEqual(c.post('/api/ai/config', json={'enabled': True}, headers=self.headers).status_code, 200)
        token = c.post('/api/ai/agent-key', json={}, headers=self.headers).json()['token']
        expected = {
            'approve_rfq', 'unpublish_rfq', 'list_sectors', 'get_attachments', 'upload_attachment',
            'download_attachment', 'delete_attachment', 'export_json', 'export_csv', 'export_archive',
            'export_excel', 'export_pdf', 'download_backup', 'generate_report', 'get_dashboard_stats',
            'search_suppliers', 'get_quotation', 'get_email_delivery_report', 'sync_all_platforms',
        }
        record = {
            'id': 'QA-T2-1', 'title': {'ar': 'طلب اختبار', 'en': 'Task 2 test'},
            'company': {'ar': '', 'en': ''}, 'sector': {'ar': 'قطاع الاختبار', 'en': 'Test sector'},
            'description': {'ar': '', 'en': ''}, 'location': {'ar': '', 'en': ''},
            'platform': 'supply', 'status': 'draft', 'expiry': '2027-01-01',
            'offers': [], 'activity': [],
        }

        async def protocol():
            raw = c.post('/mcp', json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                'params': {'protocolVersion': '2025-06-18', 'capabilities': {},
                           'clientInfo': {'name': 'qa', 'version': '1'}},
            }, headers={'Authorization': 'Bearer ' + token})
            self.assertEqual(raw.status_code, 200, raw.text[:400])
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()

                        def payload(result):
                            return result.structured_content or json.loads(result.content[0].text)

                        def text(result):
                            return ' '.join(getattr(part, 'text', '') for part in result.content)

                        names = {tool.name for tool in (await session.list_tools()).tools}
                        self.assertTrue(expected <= names, 'missing: ' + ', '.join(sorted(expected - names)))

                        created = await session.call_tool('create_rfq', {'record': record})
                        self.assertFalse(created.is_error, str(created))
                        item = payload(created)

                        approved = await session.call_tool('approve_rfq', {'id': item['id'], 'revision': item['revision'], 'targets': ['made-eg']})
                        self.assertFalse(approved.is_error, text(approved))
                        self.assertEqual(payload(approved)['status'], 'approved')

                        manifests = payload(await session.call_tool('get_attachments', {'id': item['id']}))
                        self.assertEqual(manifests['total'], 0)
                        upload = await session.call_tool('upload_attachment', {'rfq_id': item['id'], 'language': 'ar', 'slot': 0})
                        self.assertTrue(upload.is_error)
                        download = await session.call_tool('download_attachment', {'rfq_id': item['id'], 'language': 'ar', 'slot': 0})
                        self.assertTrue(download.is_error)
                        delete = await session.call_tool('delete_attachment', {'rfq_id': item['id'], 'language': 'ar', 'slot': 0})
                        self.assertTrue(delete.is_error)

                        exported = payload(await session.call_tool('export_json', {}))
                        self.assertIn(item['id'], exported['content'])
                        rows = json.loads(exported['content'])
                        self.assertTrue(all(set(row) == set(rows[0]) for row in rows))
                        csv_body = payload(await session.call_tool('export_csv', {}))
                        self.assertTrue(csv_body['content'].startswith('id,revision,status'))
                        archive = payload(await session.call_tool('export_archive', {}))
                        self.assertEqual(len(archive['sha256']), 64)
                        self.assertTrue(Path(archive['path']).is_file())
                        backup = payload(await session.call_tool('download_backup', {}))
                        self.assertTrue(Path(backup['path']).is_file())
                        self.assertEqual(len(backup['sha256']), 64)
                        workbook = payload(await session.call_tool('export_excel', {}))
                        self.assertTrue(Path(workbook['path']).is_file())
                        self.assertEqual(len(workbook['sha256']), 64)
                        pdf = payload(await session.call_tool('export_pdf', {}))
                        self.assertTrue(pdf['path'].endswith('.pdf'))
                        self.assertEqual(len(pdf['sha256']), 64)
                        self.assertTrue((await session.call_tool('unpublish_rfq', {'id': item['id']})).is_error)

                        report = payload(await session.call_tool('generate_report', {}))
                        self.assertGreaterEqual(report['requests']['total'], 1)
                        stats = payload(await session.call_tool('get_dashboard_stats', {}))
                        self.assertGreaterEqual(stats['requests']['total'], 1)

                        await session.call_tool('add_supplier', {'id': 'qa-supplier-1', 'name': 'Qa Supplier'})
                        found = payload(await session.call_tool('search_suppliers', {'query': 'Qa'}))
                        self.assertEqual(found['total'], 1)
                        await session.call_tool('add_quotation', {'id': 'qa-quote-1', 'rfq_id': 'QA-RFQ', 'supplier_id': 'qa-supplier-1', 'amount': '10'})
                        quote = payload(await session.call_tool('get_quotation', {'id': 'qa-quote-1'}))
                        self.assertEqual(quote['id'], 'qa-quote-1')
                        per_rfq = payload(await session.call_tool('generate_report', {'rfq_id': 'QA-RFQ'}))
                        self.assertEqual(per_rfq['rfq']['quotations']['lowest'], 10.0)

                        delivery = payload(await session.call_tool('get_email_delivery_report', {}))
                        self.assertEqual(delivery['total'], 0)
                        sectors = payload(await session.call_tool('list_sectors', {}))
                        self.assertEqual(sectors['total'], 1)
                        sync = payload(await session.call_tool('sync_all_platforms', {}))
                        self.assertEqual(sync['connected'], 0)

        asyncio.run(protocol())

    def test_unified_email_tools_are_real(self):
        """send_rfq_email / resume_email_sending / cancel_email drive the real Mailer engine."""
        import asyncio
        import json
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        c = self.client
        self.assertEqual(c.post('/api/ai/config', json={'enabled': True}, headers=self.headers).status_code, 200)
        scoped = c.post('/api/ai/clients', json={
            'name': 'email-qa', 'scopes': ['mcp.access', 'mail.send', 'mail.read'],
            'platforms': [], 'expires_in_hours': None, 'kind': 'engineer', 'rate_limit': 500,
        }, headers=self.headers)
        self.assertEqual(scoped.status_code, 200, scoped.text[:300])
        token = scoped.json()['token']

        def draft(subject):
            response = c.post('/api/ai/emails', json={
                'rfq_id': 'QA-MAIL-1', 'subject': subject,
                'body': 'Synthetic body', 'recipients': ['qa@example.test'],
            }, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text[:300])
            return response.json()['id']

        def owner(ident, action):
            response = c.post(f'/api/ai/emails/{ident}/{action}', json={}, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text[:300])
            return response.json()

        def approved_email(subject):
            ident = draft(subject)
            self.assertEqual(owner(ident, 'submit')['state'], 'pending_approval')
            self.assertEqual(owner(ident, 'approve')['state'], 'approved')
            return ident

        async def protocol():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()

                        def payload(result):
                            return result.structured_content or json.loads(result.content[0].text)

                        def text(result):
                            return ' '.join(getattr(part, 'text', '') for part in result.content)

                        names = {tool.name for tool in (await session.list_tools()).tools}
                        self.assertTrue({'send_rfq_email', 'resume_email_sending', 'cancel_email'} <= names,
                                        'missing: ' + ', '.join(sorted({'send_rfq_email', 'resume_email_sending', 'cancel_email'} - names)))

                        # rejected: a draft was never submitted, so there is nothing to send
                        unsubmitted = draft('QA draft must not send')
                        refused = await session.call_tool('send_rfq_email', {'id': unsubmitted})
                        self.assertTrue(refused.is_error)
                        self.assertIn('email_not_submitted', text(refused))
                        self.assertEqual(c.get(f'/api/ai/emails/{unsubmitted}', headers=self.headers).json()['state'], 'draft')

                        # rejected: submitted but not owner-approved
                        pending = draft('QA pending must not send')
                        owner(pending, 'submit')
                        not_approved = await session.call_tool('send_rfq_email', {'id': pending})
                        self.assertTrue(not_approved.is_error)
                        self.assertIn('email_not_approved', text(not_approved))
                        self.assertEqual(c.get(f'/api/ai/emails/{pending}', headers=self.headers).json()['state'], 'pending_approval')

                        # cancel from pending_approval is allowed and terminal for that row
                        self.assertEqual(payload(await session.call_tool('cancel_email', {'id': pending}))['state'], 'cancelled')

                        # rejected: mail.send does not imply mail.approve
                        cannot_approve = await session.call_tool('approve_email', {'id': pending})
                        self.assertTrue(cannot_approve.is_error)
                        self.assertIn('mail.approve', text(cannot_approve))

                        # permitted: approved email is dispatched by the engine
                        first = approved_email('QA send through engine')
                        sent = payload(await session.call_tool('send_rfq_email', {'id': first}))
                        self.assertEqual(sent['state'], 'sent')
                        self.assertEqual(sent['provider'], 'test')
                        self.assertTrue(sent['provider_id'].startswith('test-'))
                        self.assertIn('sending', [event['event'] for event in sent['events']])

                        # rejected: the same email is never delivered twice
                        again = await session.call_tool('send_rfq_email', {'id': first})
                        self.assertTrue(again.is_error)
                        self.assertIn('email_already_sent', text(again))

                        # resume: held -> queued -> sent
                        held = draft('QA resume from held')
                        owner(held, 'submit')
                        self.assertEqual(owner(held, 'hold')['state'], 'held')
                        self.assertEqual(payload(await session.call_tool('resume_email_sending', {'id': held}))['state'], 'sent')

                        # resume: approved -> queued -> sent
                        third = approved_email('QA resume from approved')
                        self.assertEqual(payload(await session.call_tool('resume_email_sending', {'id': third}))['state'], 'sent')

                        # cancel: terminal, and a cancelled email cannot be resumed
                        doomed = approved_email('QA cancel')
                        cancelled = payload(await session.call_tool('cancel_email', {'id': doomed}))
                        self.assertEqual(cancelled['state'], 'cancelled')
                        self.assertIn('cancelled', [event['event'] for event in cancelled['events']])
                        self.assertTrue((await session.call_tool('cancel_email', {'id': doomed})).is_error)
                        resumed = await session.call_tool('resume_email_sending', {'id': doomed})
                        self.assertTrue(resumed.is_error)
                        self.assertIn('email_cancelled', text(resumed))
                        self.assertEqual(c.get(f'/api/ai/emails/{doomed}', headers=self.headers).json()['state'], 'cancelled')

                        # audit rows carry the real tool name, not an alias
                        audit = json.dumps(c.get('/api/ai/audit', headers=self.headers).json())
                        for name in ('send_rfq_email', 'resume_email_sending', 'cancel_email'):
                            self.assertIn(name, audit)

        asyncio.run(protocol())


    def test_workbook_master_export_is_real(self):
        """export_excel writes a real .xlsx the owner can reopen: 12 columns, live counts, no guesses."""
        import io
        import asyncio
        import json
        import httpx2
        from openpyxl import load_workbook
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from ai_bridge.spreadsheet import MASTER_COLUMNS
        c = self.client
        self.assertEqual(c.post('/api/ai/config', json={'enabled': True}, headers=self.headers).status_code, 200)
        scoped = c.post('/api/ai/clients', json={
            'name': 'excel-qa',
            'scopes': ['mcp.access', 'rfq.create', 'rfq.read', 'rfq.update', 'data.export',
                       'suppliers.read', 'quotations.read', 'mail.read'],
            'platforms': [], 'expires_in_hours': None, 'kind': 'engineer', 'rate_limit': 500,
        }, headers=self.headers)
        self.assertEqual(scoped.status_code, 200, scoped.text[:300])
        token = scoped.json()['token']
        record = {
            'id': 'QA-XLSX-1', 'reference': 'QA-EXCEL-1',
            'title': {'ar': '=SUM(A1:A2)', 'en': 'Injection guard probe'},
            'company': {'ar': 'شركة الاختبار', 'en': 'QA company'},
            'sector': {'ar': 'قطاع الاختبار', 'en': 'Test sector'},
            'description': {'ar': 'سطر أول\nسطر ثان', 'en': 'First line\nSecond line'},
            'location': {'ar': 'مصر', 'en': 'Egypt'},
            'platform': 'supply', 'status': 'draft', 'expiry': '2027-03-01',
            'offers': [], 'activity': [],
        }
        provisioned = {}

        async def protocol():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()

                        def payload(result):
                            return result.structured_content or json.loads(result.content[0].text)

                        created = await session.call_tool('create_rfq', {'record': record})
                        self.assertFalse(created.is_error, str(created))
                        provisioned['rfq'] = payload(created)
                        await session.call_tool('add_supplier', {'id': 'QA-XLSX-SUP-1', 'name': 'Workbook Supplier'})
                        quote = await session.call_tool('add_quotation', {
                            'id': 'QA-XLSX-QUOTE-1', 'rfq_id': 'QA-XLSX-1',
                            'supplier_id': 'QA-XLSX-SUP-1', 'amount': '9000'})
                        self.assertFalse(quote.is_error, str(quote))
                        exported = await session.call_tool('export_excel', {'language': 'ar'})
                        self.assertFalse(exported.is_error, str(exported))
                        provisioned['export'] = payload(exported)
                        self.assertEqual(provisioned['export']['language'], 'ar')
                        self.assertEqual(provisioned['export']['columns'], list(MASTER_COLUMNS))
                        self.assertGreaterEqual(provisioned['export']['count'], 1)
                        provisioned['counts'] = payload(await session.call_tool('get_rfq_recipients', {'rfq_id': 'QA-XLSX-1'}))

        asyncio.run(protocol())

        # a dispatched supplier is the only thing that raises Suppliers Count
        dispatch = c.post('/api/ai/dispatches', json={'rfq_id': 'QA-XLSX-1', 'supplier_ids': ['QA-XLSX-SUP-1']}, headers=self.headers)
        self.assertEqual(dispatch.status_code, 200, dispatch.text[:300])
        mail = c.post('/api/ai/emails', json={'rfq_id': 'QA-XLSX-1', 'subject': 'QA workbook mail',
                                              'body': 'body', 'recipients': ['qa@example.test']}, headers=self.headers)
        self.assertEqual(mail.status_code, 200, mail.text[:300])

        # re-export after the counts/email change so the file reflects stored rows, not a snapshot
        token2 = c.post('/api/ai/clients', json={
            'name': 'excel-qa-2', 'scopes': ['mcp.access', 'data.export'], 'platforms': [],
            'expires_in_hours': None, 'kind': 'reporting', 'rate_limit': 500}, headers=self.headers).json()['token']

        async def reexport():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token2}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        result = await session.call_tool('export_excel', {'language': 'en'})
                        self.assertFalse(result.is_error, str(result))
                        return result.structured_content or json.loads(result.content[0].text)

        exported = asyncio.run(reexport())
        path = Path(exported['path'])
        self.assertEqual(path.name, 'RFQ_Master_Report.xlsx')
        self.assertTrue(path.is_file())
        self.assertEqual(exported['bytes'], path.stat().st_size)
        import hashlib
        self.assertEqual(exported['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())

        book = load_workbook(io.BytesIO(path.read_bytes()))
        sheet = book.active
        self.assertEqual([cell.value for cell in sheet[1]], list(MASTER_COLUMNS))
        self.assertEqual(sheet.max_column, 12)
        self.assertEqual(sheet.freeze_panes, 'A2')
        self.assertTrue(sheet.auto_filter.ref.startswith('A1:L'))
        self.assertEqual(sheet.sheet_view.rightToLeft, False)
        self.assertEqual(book.properties.creator, 'RFQ Desk')

        header = [cell.value for cell in sheet[1]]
        found = None
        for row in sheet.iter_rows(min_row=2, values_only=False):
            if row[2].value == 'QA-EXCEL-1':
                found = {header[index]: cell for index, cell in enumerate(row)}
        self.assertIsNotNone(found, 'QA-EXCEL-1 row missing from the workbook')
        self.assertEqual(found['Name'].value, 'Injection guard probe')
        self.assertEqual(found['Link'].value, 'Not provided')
        self.assertEqual(found['RFQ last date'].value, '2027-03-01')
        self.assertEqual(found['Country'].value, 'Egypt')
        self.assertEqual(found['Sector'].value, 'Test sector')
        self.assertEqual(found['Description'].value, 'First line\nSecond line')
        self.assertRegex(found['Received Date'].value, r'^\d{4}-\d{2}-\d{2}T')
        self.assertEqual(found['Email Status'].value, 'draft')
        self.assertEqual(found['Suppliers Count'].value, 1)
        self.assertEqual(found['Quotations Count'].value, 1)
        self.assertEqual(found['Attachments'].value, 'Not provided')

    def test_master_workbook_columns_and_injection_guard(self):
        """The writer itself: hyperlinks are clickable, formulas are neutralised, ar sheet is RTL."""
        import io
        from openpyxl import load_workbook
        from ai_bridge.spreadsheet import MASTER_COLUMNS, build_master_workbook, safe_cell
        self.assertEqual(safe_cell('=1+1'), "'=1+1")
        self.assertEqual(safe_cell('@cmd'), "'@cmd")
        self.assertEqual(safe_cell('-5'), "'-5")
        self.assertEqual(safe_cell('plain'), 'plain')
        rows = [[
            'طلب اختبار', 'https://made-in-egypt.example/rfq/QA-1', 'QA-1', '2027-01-01',
            'مصر', 'قطاع', 'وصف', '2026-12-11T10:00:00Z', 'sent', 2, 3, 'spec.pdf',
        ]]
        book = load_workbook(io.BytesIO(build_master_workbook(rows, 'ar')))
        sheet = book.active
        self.assertEqual([cell.value for cell in sheet[1]], list(MASTER_COLUMNS))
        self.assertTrue(sheet.sheet_view.rightToLeft)
        link = sheet.cell(row=2, column=2)
        self.assertEqual(link.value, 'https://made-in-egypt.example/rfq/QA-1')
        self.assertEqual(link.hyperlink.target, 'https://made-in-egypt.example/rfq/QA-1')
        self.assertEqual(link.hyperlink.ref, 'B2')
        self.assertEqual(str(link.font.underline), 'single')
        self.assertTrue(sheet.cell(row=2, column=7).alignment.wrap_text)
        self.assertEqual(sheet.freeze_panes, 'A2')


    def test_verification_pdf_report_is_a_real_document(self):
        """export_pdf writes a PDF a reader can open: embedded Arabic font, real numbers, no fake links."""
        import asyncio
        import hashlib
        import io
        import json
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from pypdf import PdfReader
        c = self.client
        self.assertEqual(c.post('/api/ai/config', json={'enabled': True}, headers=self.headers).status_code, 200)
        token = c.post('/api/ai/clients', json={
            'name': 'pdf-qa', 'scopes': ['mcp.access', 'rfq.create', 'rfq.read', 'rfq.update', 'data.export'],
            'platforms': [], 'expires_in_hours': None, 'kind': 'reporting', 'rate_limit': 500,
        }, headers=self.headers).json()['token']
        record = {
            'id': 'QA-PDF-1', 'reference': 'QA-PDF-REF-1',
            'title': {'ar': 'طلب عروض أسعار لخامات التعبئة', 'en': 'Packaging materials RFQ'},
            'company': {'ar': 'شركة صنع في مصر', 'en': 'Made in Egypt Co'},
            'sector': {'ar': 'التعبئة والتغليف', 'en': 'Packaging'},
            'description': {'ar': 'توريد كراتين\nبمواصفات فنية', 'en': 'Cartons supply\nwith specs'},
            'location': {'ar': 'مصر', 'en': 'Egypt'},
            'platform': 'supply', 'status': 'draft', 'expiry': '2027-04-01',
            'offers': [], 'activity': [],
        }
        out = {}

        async def protocol():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()

                        def payload(result):
                            return result.structured_content or json.loads(result.content[0].text)

                        created = await session.call_tool('create_rfq', {'record': record})
                        self.assertFalse(created.is_error, str(created))
                        supplier = await session.call_tool('add_supplier', {'id': 'QA-PDF-SUP-1', 'name': 'PDF Supplier'})
                        self.assertFalse(supplier.is_error, str(supplier))
                        quote = await session.call_tool('add_quotation', {'id': 'QA-PDF-QUOTE-1', 'rfq_id': 'QA-PDF-1',
                                                                          'supplier_id': 'QA-PDF-SUP-1', 'amount': '4200'})
                        self.assertFalse(quote.is_error, str(quote))
                        arabic = await session.call_tool('export_pdf', {'language': 'ar'})
                        self.assertFalse(arabic.is_error, str(arabic))
                        out['ar'] = payload(arabic)
                        english = await session.call_tool('export_pdf', {'language': 'en', 'rfq_id': 'QA-PDF-1'})
                        self.assertFalse(english.is_error, str(english))
                        out['en'] = payload(english)
                        missing = await session.call_tool('export_pdf', {'rfq_id': 'NOT-A-DRAFT'})
                        self.assertTrue(missing.is_error)

        asyncio.run(protocol())

        arabic_path = Path(out['ar']['path'])
        english_path = Path(out['en']['path'])
        for path, info in ((arabic_path, out['ar']), (english_path, out['en'])):
            self.assertTrue(path.is_file())
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b'%PDF'))
            self.assertEqual(info['bytes'], len(raw))
            self.assertEqual(info['sha256'], hashlib.sha256(raw).hexdigest())
            reader = PdfReader(io.BytesIO(raw))
            self.assertGreaterEqual(len(reader.pages), 1)

        arabic_text = '\n'.join(page.extract_text() or '' for page in PdfReader(io.BytesIO(arabic_path.read_bytes())).pages)
        english_text = '\n'.join(page.extract_text() or '' for page in PdfReader(io.BytesIO(english_path.read_bytes())).pages)
        self.assertIn('QA-PDF-REF-1', arabic_text)   # real stored reference, not a guess
        self.assertIn('Packaging materials RFQ', english_text)
        self.assertIn('Egypt', english_text)
        self.assertIn('No published link exists', english_text)  # never invents a URL
        self.assertEqual(out['en']['rfq_id'], 'QA-PDF-1')
        self.assertGreaterEqual(out['ar']['requests'], 1)
        # the face is embedded, so the file renders without any Arabic system font
        self.assertIn(b'Amiri', arabic_path.read_bytes())

    def test_pdf_shaping_is_applied_only_to_arabic(self):
        """Arabic cells are reshaped and reordered; Latin strings pass through unchanged."""
        from ai_bridge.pdf_report import LABELS, shape_text
        shaped = shape_text('طلب عروض أسعار', 'ar')
        self.assertNotEqual(shaped, 'طلب عروض أسعار')
        self.assertTrue(shaped.strip())
        self.assertEqual(shape_text('QA-PDF-REF-1', 'ar'), 'QA-PDF-REF-1')
        self.assertEqual(shape_text('طلب', 'en'), 'طلب')
        self.assertIn('تقرير', LABELS['ar']['title'])


if __name__ == '__main__':
    unittest.main()
