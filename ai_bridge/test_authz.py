"""Beta.2 P0-1: platform authorization regression tests.

Every assertion here runs against a real bridge (HTTP + MCP over streamable HTTP),
with synthetic records and synthetic credentials. No production platform is contacted.

Covered (spec section 16): unauthorized platform access, cross-platform data leakage,
record identifier manipulation, cross-platform attachments, cross-platform reporting,
mixed-platform exports, scope/permission boundaries, revoked credentials, and audit of
refusals. Nothing is asserted that the server did not actually return.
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

ALL_SCOPES = [
    'mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update', 'rfq.approve',
    'rfq.delete', 'rfq.restore', 'attachments.read', 'attachments.write', 'attachments.delete',
    'sectors.read', 'suppliers.read', 'quotations.read', 'mail.read', 'mail.send', 'mail.hold',
    'mail.approve', 'reports.read', 'data.export', 'platforms.read', 'platforms.sync', 'audit.read',
]


def record(ident, target, title='Synthetic RFQ', sector_ar='قطاع', sector_en='Sector'):
    """A record that satisfies central.validate_record, with an explicit tenant."""
    return {
        'id': ident,
        'title': {'ar': title, 'en': title},
        'company': {'ar': 'شركة', 'en': 'Company'},
        'sector': {'ar': sector_ar, 'en': sector_en},
        'description': {'ar': 'وصف', 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
        'reference': 'REF-' + ident,
        'reporting': {'platformId': target, 'reference': 'P-' + ident},
        'offers': [], 'activity': [],
    }


def text(result):
    return result.content[0].text if result.content else ''


def payload(result):
    return result.structured_content or json.loads(result.content[0].text)


class CanonicalTargetTests(unittest.TestCase):
    """The grant vocabulary itself: one namespace, no ambiguity, no wildcard."""

    def test_aliases_resolve_to_publication_targets(self):
        from ai_bridge.authz import canonical_target
        for raw, expected in [
            ('made-eg', 'made-eg'), ('MADE-EG', 'made-eg'), (' made_eg ', 'made-eg'),
            ('made-in-egypt', 'made-eg'), ('made-egypt', 'made-eg'),
            ('tenders-saudi', 'tenders-sa'), ('tenders-sa', 'tenders-sa'),
            ('made-in-united-arab-emirates', 'made-ae'), ('tenders-oman', 'tenders-om'),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(canonical_target(raw), expected)
        for raw in ('shopify', 'made-eu', 'eg', '', None, 7, '*', 'all', 'made-eg/../x'):
            with self.subTest(raw=raw):
                self.assertIsNone(canonical_target(raw))

    def test_empty_grant_is_default_deny_for_every_kind(self):
        """Approved Beta.2 decision: kind is never authority, an empty grant is `none`."""
        from ai_bridge.authz import PlatformScope
        for kind in ('engineer', 'chatgpt', 'hermes', 'employee', 'reporting', 'platform', 'owner', None):
            with self.subTest(kind=kind):
                scope = PlatformScope.for_client({'id': 'c', 'kind': kind, 'platforms': []})
                self.assertTrue(scope.restricted)
                self.assertEqual(scope.mode, 'none')
                self.assertEqual(scope.note, 'no_platform_access')
                self.assertFalse(scope.allows('made-eg'))
        legacy = PlatformScope.for_client({'id': 'legacy-agent', 'scopes': []})
        self.assertTrue(legacy.restricted)

    def test_modes_are_distinct_and_all_is_explicit(self):
        from ai_bridge.authz import PlatformScope
        empty = PlatformScope.for_client({'id': 'c', 'kind': 'engineer', 'platforms': []})
        selected = PlatformScope.for_client({'id': 'c', 'kind': 'engineer', 'platforms': ['made-eg'],
                                            'platform_mode': 'selected'})
        everything = PlatformScope.for_client({'id': 'c', 'kind': 'engineer', 'platforms': [],
                                              'platform_mode': 'all'})
        self.assertTrue(empty.restricted)
        self.assertTrue(selected.restricted)
        self.assertEqual(selected.targets, frozenset({'made-eg'}))
        self.assertFalse(everything.restricted)
        self.assertEqual(everything.note, 'explicit_all_grant')
        # `all` is never inferred from a kind or an empty list - not even for `owner`.
        self.assertTrue(PlatformScope.for_client({'id': 'o', 'kind': 'owner', 'platforms': []}).restricted)

    def test_unresolvable_stored_entry_cannot_widen_authority(self):
        from ai_bridge.authz import PlatformScope
        scope = PlatformScope.for_client({'id': 'c', 'kind': 'chatgpt',
                                          'platforms': ['shopify', 'made-eg']})
        self.assertTrue(scope.restricted)
        self.assertEqual(scope.targets, frozenset({'made-eg'}))
        self.assertFalse(scope.allows('tenders-sa'))


class PlatformAuthorizationTests(unittest.TestCase):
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
            raise RuntimeError('Synthetic server failed to start')
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False)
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

    # ---------- helpers ----------
    def make_client(self, name, platforms, kind='chatgpt', scopes=None, mode=None):
        payload = {'name': name, 'scopes': scopes or ALL_SCOPES, 'platforms': platforms,
                   'expires_in_hours': None, 'kind': kind, 'rate_limit': 500}
        if mode is not None:
            payload['platform_mode'] = mode
        response = self.http.post('/api/ai/clients', json=payload, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def session(self, token, body):
        """Run ``body(session)`` inside one real MCP session."""
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await body(session)
        return asyncio.run(run())

    def call(self, token, tool, arguments=None):
        return self.session(token, lambda s: s.call_tool(tool, arguments or {}))

    # ---------- fixtures ----------
    def built(self):
        """Create the synthetic tenants once per test run (idempotent per name)."""
        cache = getattr(type(self), '_fixtures', None)
        if cache:
            return cache
        writer = self.make_client('p0-writer', [], kind='engineer', mode='all')
        eg_record = record('P0-EG-1', 'made-eg', title='Egypt packaging RFQ', sector_ar='التعبئة', sector_en='Packaging')
        sa_record = record('P0-SA-1', 'tenders-sa', title='Saudi tender RFQ', sector_ar='البناء', sector_en='Construction')

        async def seed(session):
            results = []
            for item in (eg_record, sa_record):
                results.append(await session.call_tool('create_rfq', {'record': item}))
            return results

        for result in self.session(writer['token'], seed):
            self.assertFalse(result.is_error, text(result))
        attachment = self.call(writer['token'], 'upload_attachment', {
            'rfq_id': 'P0-SA-1', 'language': 'ar', 'slot': 0, 'name': 'tender.pdf',
            'content_base64': 'JVBERi0xLjQK',
        })
        self.assertFalse(attachment.is_error, text(attachment))
        mail = self.http.post('/api/ai/emails', json={
            'rfq_id': 'P0-SA-1', 'subject': 'Saudi only', 'body': 'body',
            'recipients': ['supplier@example.invalid'],
        }, headers=self.headers)
        self.assertEqual(mail.status_code, 200, mail.text)
        cache = {
            'writer': writer,
            'eg': self.make_client('p0-eg', ['made-in-egypt']),
            'sa': self.make_client('p0-sa', ['tenders-sa']),
            'both': self.make_client('p0-both', ['made-eg', 'tenders-sa'], kind='employee'),
            'empty_external': self.make_client('p0-empty', [], kind='hermes', mode='none'),
            'mail_id': mail.json()['id'],
        }
        type(self)._fixtures = cache
        return cache

    # ---------- grant creation ----------
    def test_grants_are_validated_and_stored_canonically(self):
        created = self.make_client('p0-canonical', ['made-in-egypt', 'tenders-saudi'])
        self.assertEqual(created['platforms'], ['made-eg', 'tenders-sa'])
        self.assertEqual(created['platform_mode'], 'selected')
        rejected = self.http.post('/api/ai/clients', json={
            'name': 'p0-bad-grant', 'scopes': ALL_SCOPES, 'platforms': ['shopify'],
            'expires_in_hours': None, 'kind': 'chatgpt', 'rate_limit': 500,
        }, headers=self.headers)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertIn('Unknown platform', rejected.json()['error'])
        # Explicit modes are validated, not guessed.
        for payload, why in (
            ({'platform_mode': 'selected', 'platforms': []}, 'Selected mode needs'),
            ({'platform_mode': 'everything', 'platforms': []}, 'Unknown platform access mode'),
            ({'platform_mode': 'all', 'platforms': ['made-eg']}, None),
        ):
            body = {'name': 'p0-mode', 'scopes': ALL_SCOPES, 'platforms': payload['platforms'],
                    'expires_in_hours': None, 'kind': 'engineer', 'rate_limit': 500,
                    'platform_mode': payload['platform_mode']}
            response = self.http.post('/api/ai/clients', json=body, headers=self.headers)
            if why is None:
                # `all` is stored deliberately with an empty platform list.
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['platform_mode'], 'all')
                self.assertEqual(response.json()['platforms'], [])
            else:
                self.assertEqual(response.status_code, 422, response.text)
                self.assertIn(why, response.json()['error'])

    # ---------- reads ----------
    def test_cross_platform_reads_are_refused(self):
        f = self.built()
        listing = payload(self.call(f['eg']['token'], 'list_rfqs'))
        ids = [item['id'] for item in listing['items']]
        self.assertIn('P0-EG-1', ids)
        self.assertNotIn('P0-SA-1', ids)
        self.assertEqual(listing['scope']['targets'], ['made-eg'])

        denied = self.call(f['eg']['token'], 'get_rfq', {'id': 'P0-SA-1'})
        self.assertTrue(denied.is_error)
        self.assertIn('platform_denied', text(denied))

        drafts = payload(self.call(f['eg']['token'], 'rfq_list_drafts'))
        self.assertEqual([item['id'] for item in drafts['items']], ['P0-EG-1'])
        self.assertTrue(self.call(f['eg']['token'], 'rfq_get_draft', {'id': 'P0-SA-1'}).is_error)

        search = payload(self.call(f['eg']['token'], 'search_rfqs', {'query': 'P0-'}))
        self.assertEqual([item['id'] for item in search['items']], ['P0-EG-1'])

        # A caller-supplied platform id is a claim, not an authorization.
        wrong_filter = self.call(f['eg']['token'], 'list_rfqs', {'platform': 'tenders-sa'})
        self.assertTrue(wrong_filter.is_error)
        self.assertIn('platform_denied', text(wrong_filter))

        # Both platforms granted: both visible.
        both = payload(self.call(f['both']['token'], 'list_rfqs'))
        self.assertEqual(sorted(item['id'] for item in both['items']), ['P0-EG-1', 'P0-SA-1'])

    def test_exports_and_aggregates_do_not_leak(self):
        f = self.built()
        exported = payload(self.call(f['eg']['token'], 'export_json'))
        self.assertIn('P0-EG-1', exported['content'])
        self.assertNotIn('P0-SA-1', exported['content'])
        self.assertEqual(exported['count'], 1)

        csv_export = payload(self.call(f['eg']['token'], 'export_csv'))
        self.assertNotIn('P0-SA-1', csv_export['content'])
        self.assertEqual(csv_export['count'], 1)

        excel = payload(self.call(f['eg']['token'], 'export_excel'))
        self.assertEqual(excel['count'], 1)
        pdf = payload(self.call(f['eg']['token'], 'export_pdf', {'language': 'en'}))
        self.assertEqual(pdf['requests'], 1)

        archive = payload(self.call(f['eg']['token'], 'export_archive'))
        self.assertEqual(archive['count'], 1)
        import zipfile
        with zipfile.ZipFile(archive['path']) as bundle:
            manifest = json.loads(bundle.read('manifest.json').decode('utf-8'))
            names = bundle.namelist()
        self.assertEqual(manifest['requests'], 1)
        self.assertFalse([name for name in names if 'P0-SA-1' in name])
        self.assertFalse(any(entry['rfq_id'] == 'P0-SA-1' for entry in manifest['attachments']))

        report = payload(self.call(f['eg']['token'], 'generate_report'))
        self.assertEqual(report['requests']['total'], 1)
        stats = payload(self.call(f['eg']['token'], 'get_dashboard_stats'))
        self.assertEqual(stats['requests']['total'], 1)
        self.assertEqual(stats['requests']['by_tenant'], {'made-eg': 1})
        self.assertEqual(stats['quotations'], 0)
        self.assertEqual(stats['emails']['by_state'], {})
        self.assertTrue(self.call(f['eg']['token'], 'export_pdf', {'rfq_id': 'P0-SA-1'}).is_error)

        sectors = payload(self.call(f['eg']['token'], 'list_sectors'))
        self.assertEqual([item['en'] for item in sectors['items']], ['Packaging'])
        dashboard = payload(self.call(f['eg']['token'], 'get_dashboard'))
        self.assertEqual(dashboard['total'], 1)

    # ---------- writes ----------
    def test_writes_are_confined_to_the_grant(self):
        f = self.built()
        outside = record('P0-EG-OUT', 'tenders-sa')
        attempt = self.call(f['eg']['token'], 'create_rfq', {'record': outside})
        self.assertTrue(attempt.is_error)
        self.assertIn('platform_denied', text(attempt))

        unscoped = record('P0-EG-NOTENANT', 'made-eg')
        unscoped.pop('reporting')
        missing = self.call(f['eg']['token'], 'create_rfq', {'record': unscoped})
        self.assertTrue(missing.is_error)
        self.assertIn('platform_required', text(missing))

        inside = record('P0-EG-2', 'made-eg', title='Second Egypt RFQ')
        allowed = self.call(f['eg']['token'], 'create_rfq', {'record': inside})
        self.assertFalse(allowed.is_error, text(allowed))

        foreign_edit = self.call(f['eg']['token'], 'update_rfq', {
            'id': 'P0-SA-1', 'patch': {'title': {'ar': 'x', 'en': 'x'}}, 'revision': 1})
        self.assertTrue(foreign_edit.is_error)
        self.assertIn('platform_denied', text(foreign_edit))

        foreign_delete = self.call(f['eg']['token'], 'delete_rfq', {'id': 'P0-SA-1'})
        self.assertTrue(foreign_delete.is_error)

        # An edit may not move a record into another tenant.
        moved = record('P0-EG-2', 'tenders-sa', title='Moved')
        move = self.call(f['eg']['token'], 'update_rfq', {'id': 'P0-EG-2', 'patch': moved, 'revision': 2})
        self.assertTrue(move.is_error)
        self.assertIn('platform_change_denied', text(move))

        bad_targets = self.call(f['eg']['token'], 'approve_rfq', {
            'id': 'P0-EG-2', 'revision': 1, 'targets': ['tenders-sa']})
        self.assertTrue(bad_targets.is_error)
        self.assertIn('platform_denied', text(bad_targets))
        good = self.call(f['eg']['token'], 'approve_rfq', {
            'id': 'P0-EG-2', 'revision': 1, 'targets': ['made-eg']})
        self.assertFalse(good.is_error, text(good))

    # ---------- attachments, email, quotations ----------
    def test_cross_platform_attachments_and_mail_are_refused(self):
        f = self.built()
        self.assertTrue(self.call(f['eg']['token'], 'download_attachment',
                                  {'rfq_id': 'P0-SA-1', 'language': 'ar', 'slot': 0}).is_error)
        manifests = self.call(f['eg']['token'], 'get_attachments', {'id': 'P0-SA-1'})
        self.assertTrue(manifests.is_error)
        self.assertIn('platform_denied', text(manifests))
        upload = self.call(f['eg']['token'], 'upload_attachment', {
            'rfq_id': 'P0-SA-1', 'language': 'ar', 'slot': 1, 'name': 'x.pdf',
            'content_base64': 'JVBERi0xLjQK'})
        self.assertTrue(upload.is_error)

        own = self.call(f['eg']['token'], 'upload_attachment', {
            'rfq_id': 'P0-EG-1', 'language': 'ar', 'slot': 0, 'name': 'own.pdf',
            'content_base64': 'JVBERi0xLjQK'})
        self.assertFalse(own.is_error, text(own))

        self.assertTrue(self.call(f['eg']['token'], 'get_email_status', {'id': f['mail_id']}).is_error)
        self.assertTrue(self.call(f['eg']['token'], 'send_rfq_email', {'id': f['mail_id']}).is_error)
        delivery = payload(self.call(f['eg']['token'], 'get_email_delivery_report'))
        self.assertEqual(delivery['total'], 0)
        self.assertEqual(payload(self.call(f['sa']['token'], 'get_email_delivery_report'))['total'], 1)

        self.assertTrue(self.call(f['eg']['token'], 'list_quotations', {'rfq_id': 'P0-SA-1'}).is_error)
        self.assertTrue(self.call(f['eg']['token'], 'get_rfq_recipients', {'rfq_id': 'P0-SA-1'}).is_error)

    # ---------- external credential without a grant ----------
    def test_external_credential_without_grant_reaches_nothing(self):
        f = self.built()
        listing = payload(self.call(f['empty_external']['token'], 'list_rfqs'))
        self.assertEqual(listing['items'], [])
        self.assertTrue(listing['scope']['restricted'])
        self.assertEqual(listing['scope']['targets'], [])
        denied = self.call(f['empty_external']['token'], 'get_rfq', {'id': 'P0-EG-1'})
        self.assertTrue(denied.is_error)
        self.assertIn('platform_denied', text(denied))
        self.assertEqual(payload(self.call(f['empty_external']['token'], 'get_dashboard_stats'))['requests']['total'], 0)
        self.assertEqual(payload(self.call(f['empty_external']['token'], 'export_json'))['count'], 0)
        self.assertTrue(self.call(f['empty_external']['token'], 'create_rfq',
                                  {'record': record('P0-EXT-1', 'made-eg')}).is_error)
        # Audit visibility is own-rows-only for a restricted credential.
        logs = payload(self.call(f['empty_external']['token'], 'get_audit_logs'))
        self.assertTrue(all(row['client'] != f['sa']['id'] for row in logs['items']))

    # ---------- registry platform tools ----------
    def test_connector_registry_tools_are_gated(self):
        f = self.built()
        added = self.http.post('/api/ai/platforms', json={
            'id': 'made-in-egypt', 'name': 'Made in Egypt', 'api_base': 'https://made.example.com',
            'auth_method': 'oauth2', 'capabilities': ['list', 'sync'], 'site_url': None,
        }, headers=self.headers)
        self.assertEqual(added.status_code, 200, added.text)
        eg_names = [row['id'] for row in payload(self.call(f['eg']['token'], 'list_platforms'))['items']]
        self.assertIn('made-in-egypt', eg_names)
        sa_names = [row['id'] for row in payload(self.call(f['sa']['token'], 'list_platforms'))['items']]
        self.assertNotIn('made-in-egypt', sa_names)
        self.assertTrue(self.call(f['sa']['token'], 'test_platform_connection',
                                  {'id': 'made-in-egypt'}).is_error)
        self.assertTrue(self.call(f['sa']['token'], 'list_connector_operations',
                                  {'platform_id': 'made-in-egypt'}).is_error)
        self.assertTrue(self.call(f['sa']['token'], 'sync_platform', {'id': 'made-in-egypt'}).is_error)

    # ---------- approved Beta.2 modes ----------
    def test_every_non_owner_kind_is_default_deny(self):
        f = self.built()
        for kind in ('engineer', 'chatgpt', 'hermes', 'employee', 'reporting', 'platform'):
            with self.subTest(kind=kind):
                created = self.make_client(f'p0-deny-{kind}', [], kind=kind)
                self.assertEqual(created['platform_mode'], 'none')
                listing = payload(self.call(created['token'], 'list_rfqs'))
                self.assertEqual(listing['items'], [])
                self.assertTrue(listing['scope']['restricted'])
                self.assertTrue(self.call(created['token'], 'get_rfq', {'id': 'P0-EG-1'}).is_error)
                self.assertEqual(payload(self.call(created['token'], 'get_dashboard_stats'))['requests']['total'], 0)

    def test_legacy_agent_key_has_no_platform_access(self):
        self.built()
        agent = self.http.post('/api/ai/agent-key', json={}, headers=self.headers).json()['token']
        listing = payload(self.call(agent, 'list_rfqs'))
        self.assertEqual(listing['items'], [])
        self.assertTrue(listing['scope']['restricted'])
        self.assertTrue(self.call(agent, 'get_rfq', {'id': 'P0-EG-1'}).is_error)
        backup = self.call(agent, 'download_backup', {})
        self.assertTrue(backup.is_error)
        self.assertIn('backup_owner_only', text(backup))

    def test_all_grant_is_explicit_and_still_scope_limited(self):
        self.built()
        reader = self.make_client('p0-all-read', [], kind='engineer',
                                  scopes=['mcp.access', 'rfq.read'], mode='all')
        listing = payload(self.call(reader['token'], 'list_rfqs'))
        self.assertEqual(sorted(item['id'] for item in listing['items']), ['P0-EG-1', 'P0-SA-1'])
        self.assertFalse(listing['scope']['restricted'])
        self.assertEqual(listing['scope']['mode'], 'all')
        denied = self.call(reader['token'], 'create_rfq', {'record': record('P0-ALL-1', 'made-eg')})
        self.assertTrue(denied.is_error)
        self.assertIn('Missing scope', text(denied))

    def test_platform_grants_are_owner_only(self):
        self.built()
        target = self.make_client('p0-grant-target', [], kind='engineer')
        with self.http.__class__(base_url=self.base, headers={'Authorization': 'Bearer ' + target['token']}) as client_session:
            r = client_session.post(f"/api/ai/clients/{target['id']}/platforms",
                                    json={'platform_mode': 'all'},
                                    headers={'Origin': self.origin, 'X-RFQ-Review': '1'})
            self.assertEqual(r.status_code, 401)
        granted = self.http.post(f"/api/ai/clients/{target['id']}/platforms",
                                 json={'platform_mode': 'selected', 'platforms': ['tenders-sa']},
                                 headers=self.headers)
        self.assertEqual(granted.status_code, 200, granted.text)
        self.assertEqual(granted.json()['platform_mode'], 'selected')
        listing = payload(self.call(target['token'], 'list_rfqs'))
        self.assertEqual([item['id'] for item in listing['items']], ['P0-SA-1'])
        audit = self.http.get('/api/ai/audit', params={'limit': 300}, headers=self.headers).json()['items']
        rows = [row for row in audit if row['tool'] == 'set_platform_mode' and row['client'] == target['id']]
        self.assertTrue(rows)
        self.assertIn('before=none', rows[0]['detail'])
        self.assertIn('after=selected', rows[0]['detail'])

    # ---------- revocation and audit ----------
    def test_refusals_are_audited_and_revocation_is_immediate(self):
        f = self.built()
        self.call(f['eg']['token'], 'get_rfq', {'id': 'P0-SA-1'})
        audit = self.http.get('/api/ai/audit', params={'limit': 500}, headers=self.headers).json()['items']
        refusals = [row for row in audit if not row['ok'] and 'platform_denied' in (row['detail'] or '')]
        self.assertTrue(refusals, 'no audited platform refusal')
        self.assertTrue(any(row['client'] == f['eg']['id'] for row in refusals))

        victim = self.make_client('p0-revoked', ['made-eg'])
        self.assertFalse(self.call(victim['token'], 'list_rfqs').is_error)
        self.assertEqual(self.http.post(f"/api/ai/clients/{victim['id']}/revoke",
                                        json={}, headers=self.headers).status_code, 200)
        revoked = self.http.post('/mcp', json={}, headers={'Authorization': 'Bearer ' + victim['token']})
        self.assertEqual(revoked.status_code, 401)
        self.assertIn('credential', revoked.json()['error'].lower())



class MigrationTests(unittest.TestCase):
    """Beta.1.1 rows must be narrowed visibly, never silently widened."""

    def test_beta11_empty_grant_rows_become_none_with_an_audit_row(self):
        import tempfile
        from pathlib import Path
        from ai_bridge.gateway import Gateway
        from ai_bridge.store import Store
        scratch = Path(__file__).resolve().parents[2] / 'platform-qa-scratch'
        scratch.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=scratch)
        try:
            store = Store(Path(tmp.name))
            Gateway(store)  # schema only
            with store.tx() as db:
                for ident, platforms, kind in (('legacy-1', '[]', 'engineer'),
                                               ('legacy-2', '["made-eg"]', 'chatgpt')):
                    db.execute(
                        'INSERT INTO clients (id,name,token_hash,scopes,platforms,created_at,'
                        'expires_at,revoked,last_used,rotated_at,kind,enabled,rate_limit,platform_mode) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (ident, ident, 'hash-' + ident, '["mcp.access"]', platforms,
                         '2026-01-01T00:00:00+00:00', None, 0, None, None, kind, 1, 120, None),
                    )
            gateway = Gateway(store)  # constructor runs the migration
            modes = {row['id']: row['platform_mode'] for row in gateway.clients()}
            self.assertEqual(modes['legacy-1'], 'none')
            self.assertEqual(modes['legacy-2'], 'selected')
            with store.tx() as db:
                rows = db.execute("SELECT client, ok, detail FROM audit WHERE tool='platform_mode_migration'").fetchall()
            self.assertEqual({row[0] for row in rows}, {'legacy-1', 'legacy-2'})
            self.assertTrue(all(row[1] == 1 for row in rows))
            self.assertTrue(any('no longer means unrestricted' in row[2] for row in rows))
            # Idempotent: a second construction changes nothing and adds no rows.
            Gateway(store)
            with store.tx() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM audit WHERE tool='platform_mode_migration'").fetchone()[0], 2)
        finally:
            tmp.cleanup()


if __name__ == '__main__':
    unittest.main()
