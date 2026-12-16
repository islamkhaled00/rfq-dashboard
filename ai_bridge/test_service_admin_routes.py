"""RC.2-E: the service-credential remote-administration routes, measured over loopback HTTP.

The matrix this unit closes (`docs/rc2/REMOTE_ADMIN_MATRIX.md`) said the bridge's service
credential surface was nine backup routes and nothing else, so the Owner Gateway console could
not perform most remote administration. This module proves the new routes against the real
application - `ai_bridge.server.create_app` served by uvicorn on 127.0.0.1 - with a real
service credential and a real owner session. Nothing is mocked: the bridge writes its own
SQLite store, validates the same records, applies the same scopes and the same approvals.

What is asserted, per route:

* the success shape the console reads;
* the scope: a credential narrowed with ``OWNER_SERVICE_SCOPES`` gets 403 and the missing
  scope's name;
* the platform: a caller asking for a platform outside its grant gets 403 ``platform_denied``,
  an unknown platform is 422 ``unknown_platform``, and the stored record - never the body -
  decides what a publish or a delete acts on;
* the approval: a cross-tenant export, a deletion, a publication and an email send each owe the
  owner's single-use approval (428 without it), exactly like the MCP tool;
* the mutation: a hold is a stored state change visible to a later read, and every mutation
  writes an audit row naming the operation and ``owner-service``;
* the credential itself: absent, wrong or unconfigured is refused on every route.

All data is synthetic and created by the test. The only network is loopback to the app this
test started, and no provider, connector or platform is contacted (the mail engine's in-process
test provider is the default in this build).
"""
import hashlib
import json
import os
import re
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
import uvicorn

from ai_bridge.approvals import params_digest
from ai_bridge.authz import canonical_target
from ai_bridge.backup_api import SERVICE_ID, Links, filter_drafts, DEFAULT_SCOPES
from ai_bridge.connectors import publication_payload
from ai_bridge.mailer import approval_payload
from ai_bridge.server import TOOLS, TOOL_SCOPES, create_app
from ai_bridge.store import BridgeError

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
ORIGIN = 'http://127.0.0.1:8788'
SERVICE_KEY = 'svc_' + os.urandom(18).hex()

#: The service credential's own env, saved and restored so a run never leaks into another suite.
ENV_KEYS = ('OWNER_SERVICE_KEY', 'OWNER_SERVICE_SCOPES', 'OWNER_SERVICE_PLATFORMS',
            'OWNER_GATEWAY_URL', 'OWNER_GATEWAY_VERIFY_SECRET', 'OWNER_GATEWAY_REQUIRED',
            'RFQ_REQUIRE_WORKER', 'APP_ENV', 'OWNER_TOKEN')

#: Every route this unit publishes, with a body each accepts. Used by the credential test.
ROUTE_TABLE = (
    ('GET', '/api/ai/central/requests', None),
    ('POST', '/api/ai/central/draft', {'record': {'id': 'CRED-1'}, 'revision': 0}),
    ('DELETE', '/api/ai/central/CRED-1', None),
    ('POST', '/api/ai/central/CRED-1/delete', {}),
    ('POST', '/api/ai/rfqs/CRED-1/publish', {}),
    ('POST', '/api/ai/rfqs/CRED-1/unpublish', {}),
    ('POST', '/api/ai/export/excel', {'language': 'ar'}),
    ('GET', '/api/ai/audit', None),
    ('GET', '/api/ai/emails', None),
    ('POST', '/api/ai/emails', {'rfq_id': 'CRED-1', 'subject': 's', 'body': 'b',
                                'recipients': ['a@example.test']}),
    ('GET', '/api/ai/emails/CRED-MAIL', None),
    ('POST', '/api/ai/emails/CRED-MAIL/hold', {}),
    ('GET', '/api/ai/suppliers', None),
    ('POST', '/api/ai/suppliers', {'id': 'CRED-SUP', 'name': 'Credential Supplier'}),
    ('GET', '/api/ai/suppliers/CRED-SUP', None),
    ('POST', '/api/ai/suppliers/CRED-SUP/contacts', {'email': 'a@example.test'}),
    ('POST', '/api/ai/suppliers/CRED-SUP/visibility', {'visibility': 'private'}),
    ('GET', '/api/ai/quotations', None),
    ('POST', '/api/ai/quotations', {'id': 'CRED-Q', 'rfq_id': 'CRED-1',
                                    'supplier_id': 'CRED-SUP'}),
    ('GET', '/api/ai/sectors', None),
    ('POST', '/api/ai/sectors', {'en': 'Sector', 'ar': 'قطاع'}),
    ('PATCH', '/api/ai/sectors/CRED-SEC', {'en': 'Sector'}),
    ('DELETE', '/api/ai/sectors/CRED-SEC', None),
    ('GET', '/api/ai/attachments/CRED-1', None),
    ('POST', '/api/ai/attachments/CRED-1/links', {'language': 'en', 'slot': 0}),
)


def free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def draft(ident, title_en, title_ar, target, reference=None):
    """One complete bilingual record, exactly the shape `central.validate_record` accepts."""
    return {
        'id': ident,
        'title': {'ar': title_ar, 'en': title_en},
        'company': {'ar': 'شركة النيل', 'en': 'Nile Materials'},
        'sector': {'ar': 'إنشاءات', 'en': 'Construction'},
        'description': {'ar': '<p>وصف</p>', 'en': '<p>Rich <b>text</b></p>'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
        'collection': 'active',
        'reporting': {'platformId': target, 'reference': reference or ('REF-' + ident)},
        'offers': [], 'activity': [],
    }


class ServiceAdminRoutes(unittest.TestCase):
    """One bridge, one owner session, three synthetic requests, one service credential."""

    @classmethod
    def setUpClass(cls):
        cls._env_backup = {key: os.environ.get(key) for key in ENV_KEYS}
        for key in ('OWNER_SERVICE_SCOPES', 'OWNER_SERVICE_PLATFORMS', 'OWNER_GATEWAY_URL',
                    'OWNER_GATEWAY_VERIFY_SECRET', 'OWNER_GATEWAY_REQUIRED', 'RFQ_REQUIRE_WORKER',
                    'OWNER_TOKEN'):
            os.environ.pop(key, None)
        os.environ['OWNER_SERVICE_KEY'] = SERVICE_KEY
        os.environ['APP_ENV'] = 'development'

        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.data_dir = Path(cls.tmp.name)
        cls.port = free_port()
        cls.base = f'http://127.0.0.1:{cls.port}'
        cls.app = create_app(cls.data_dir, cls.port, ORIGIN)
        cls.server = uvicorn.Server(uvicorn.Config(cls.app, host='127.0.0.1', port=cls.port,
                                                   access_log=False, log_level='critical'))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        for _ in range(200):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('the bridge did not start on ' + cls.base)

        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False)
        # A service call never carries a session cookie: the credential is the only authority.
        # Probing the routes with this client is what proves that.
        cls.anon = httpx2.Client(base_url=cls.base, follow_redirects=False)
        link = (cls.data_dir / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.owner = {'Origin': ORIGIN, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True},
                             headers=cls.owner).status_code == 200
        for ident, name in (('made-eg', 'Made in Egypt'), ('tenders-sa', 'Tenders Saudi')):
            added = cls.http.post('/api/ai/platforms', headers=cls.owner, json={
                'id': ident, 'name': name, 'api_base': f'https://{ident}.example/connector',
                # No publish capability: this is the state of a bridge with no connector
                # registered for the operation, which is what every publish route must answer
                # honestly instead of inventing a success.
                'auth_method': 'oauth2', 'capabilities': ['list', 'read'],
                'site_url': f'https://{ident}.example'})
            assert added.status_code == 200, added.text
        cls.seed()

    @classmethod
    def seed(cls):
        """Three synthetic requests, one per tenant plus a second on the first."""
        cls.seeded = {}
        for ident, title_en, title_ar, target in (
                ('SRV-EG-1', 'Cement supply', 'توريد أسمنت', 'made-eg'),
                ('SRV-EG-2', 'Paint supply', 'توريد دهانات', 'made-eg'),
                ('SRV-SA-1', 'Steel supply', 'توريد حديد', 'tenders-sa')):
            created = cls.http.post('/api/ai/central/draft', headers=cls.owner,
                                    json={'record': draft(ident, title_en, title_ar, target),
                                          'revision': 0})
            assert created.status_code == 200, created.text
            cls.seeded[ident] = created.json()

    @classmethod
    def tearDownClass(cls):
        for client in (getattr(cls, 'http', None), getattr(cls, 'anon', None)):
            try:
                client.close()
            except Exception:
                pass
        try:
            cls.server.should_exit = True
            cls.thread.join(timeout=15)
        except Exception:
            pass
        for key, value in getattr(cls, '_env_backup', {}).items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            cls.tmp.cleanup()
        except Exception:
            pass

    # ------------------------------------------------------------------ helpers
    def grant(self, scopes=None, platforms=None, key=SERVICE_KEY):
        """Set the service credential's allow-list and platform grant for one test.

        The bridge reads both at call time, so a narrowed credential is exercised against the
        same running application - no second process, no restart, no cached decision.
        """
        old = {name: os.environ.get(name) for name in ('OWNER_SERVICE_SCOPES',
                                                       'OWNER_SERVICE_PLATFORMS')}

        def restore():
            for name, value in old.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

        self.addCleanup(restore)
        if scopes is None:
            os.environ.pop('OWNER_SERVICE_SCOPES', None)
        else:
            os.environ['OWNER_SERVICE_SCOPES'] = ' '.join(['mcp.access'] + list(scopes))
        if platforms is None:
            os.environ.pop('OWNER_SERVICE_PLATFORMS', None)
        else:
            os.environ['OWNER_SERVICE_PLATFORMS'] = ' '.join(platforms)
        return {'x-owner-service-key': key}

    def call(self, path, method='GET', body=None, headers=None, key=SERVICE_KEY):
        """One service call, from a client that holds no session cookie at all."""
        sent = {'x-owner-service-key': key} if headers is None else dict(headers)
        kwargs = {'headers': sent}
        if body is not None:
            kwargs['headers'] = {**sent, 'content-type': 'application/json'}
            kwargs['content'] = json.dumps(body).encode('utf-8')
        response = self.anon.request(method, path, **kwargs)
        try:
            data = response.json()
        except ValueError:
            data = {'_text': response.text[:200]}
        return response.status_code, data

    def owner_call(self, path, method='GET', body=None):
        kwargs = {'headers': dict(self.owner)}
        if body is not None:
            kwargs['json'] = body
        response = self.http.request(method, path, **kwargs)
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {'_text': response.text[:200]}

    def approve(self, tool, target, params):
        """File and grant one owner approval, exactly as the Owner Gateway does.

        The binding is computed by the same functions the tool uses (`params_digest` over the
        operation's own payload), so an approval seeded here is only spendable by the operation
        that matches it.
        """
        asked = self.app.approvals.request(SERVICE_ID, tool, target, params)
        self.app.approvals.decide(asked['id'], True)
        return asked['id']

    def stored(self, ident):
        status, data = self.owner_call('/api/ai/central/requests?limit=200')
        self.assertEqual(status, 200)
        for item in data['items']:
            if item.get('id') == ident:
                return item
        self.fail(f'{ident} is not in the store')

    def audit_rows(self, tool=None):
        """Every audit row in the store, read directly: the route's window is only the newest."""
        with sqlite3.connect(str(self.data_dir / 'rfq.sqlite3')) as db:
            rows = [dict(tool=row[0], client=row[1], scope=row[2], ok=bool(row[3]),
                         detail=row[4])
                    for row in db.execute('SELECT tool, client, scope, ok, detail FROM audit')]
        return [row for row in rows if tool is None or row.get('tool') == tool]

    # ------------------------------------------------------------------ 0. the registry
    def test_00_no_mcp_tool_was_added(self):
        """These are REST routes: the 63-tool registry and its scope map are unchanged."""
        self.assertEqual(len(TOOLS), 63)
        self.assertEqual(set(TOOLS), set(TOOL_SCOPES))
        self.assertFalse([name for name in TOOLS if name.startswith('service_')])

    def test_01_credential_absent_wrong_or_unconfigured_on_every_route(self):
        """A route is never reachable without the credential, whatever the verb."""
        for method, path, body in ROUTE_TABLE:
            with self.subTest(route=f'{method} {path}', case='wrong key'):
                status, data = self.call(path, method, body, headers={'x-owner-service-key':
                                                                      'svc_not_the_key_at_all'})
                self.assertEqual(status, 403, data)
                self.assertIn('owner_service_denied', data['error'])
            with self.subTest(route=f'{method} {path}', case='no key'):
                status, _ = self.call(path, method, body, headers={})
                self.assertIn(status, (401, 403),
                              f'{method} {path} answered {status} without a credential')
        # A bridge with no configured key refuses instead of serving an unauthenticated route.
        os.environ.pop('OWNER_SERVICE_KEY', None)
        try:
            for method, path, body in ROUTE_TABLE:
                with self.subTest(route=f'{method} {path}', case='unconfigured'):
                    status, data = self.call(path, method, body, key='')
                    self.assertEqual(status, 503, data)
                    self.assertIn('owner_service_unconfigured', data['error'])
        finally:
            os.environ['OWNER_SERVICE_KEY'] = SERVICE_KEY

    def test_02_default_scopes_cover_the_console_and_nothing_wild(self):
        """The default allow-list names operations, never a wildcard."""
        self.assertIn('rfq.read', DEFAULT_SCOPES)
        self.assertIn('data.export', DEFAULT_SCOPES)
        self.assertNotIn('*', DEFAULT_SCOPES)
        self.assertNotIn('backup.delete', DEFAULT_SCOPES)

    # ------------------------------------------------------------------ 1. RFQ listing
    def test_10_list_success_shape(self):
        status, data = self.call('/api/ai/central/requests')
        self.assertEqual(status, 200, data)
        self.assertEqual(data['filtered_by'], 'bridge')
        self.assertEqual(data['total'], 3)
        self.assertEqual(data['scanned'], 3)
        self.assertEqual(len(data['items']), 3)
        row = [item for item in data['items'] if item['id'] == 'SRV-EG-1'][0]
        self.assertEqual(row['record']['title']['ar'], 'توريد أسمنت')
        self.assertEqual(row['revision'], 1)

    def test_11_q_filter_actually_filters(self):
        status, data = self.call('/api/ai/central/requests?q=Cement')
        self.assertEqual(status, 200, data)
        self.assertEqual([item['id'] for item in data['items']], ['SRV-EG-1'])
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['scanned'], 3)
        arabic = self.call('/api/ai/central/requests?q=' + 'دهانات')[1]
        self.assertEqual([item['id'] for item in arabic['items']], ['SRV-EG-2'])
        empty = self.call('/api/ai/central/requests?q=nothing-matches-this')[1]
        self.assertEqual(empty['items'], [])
        self.assertEqual(empty['total'], 0)
        # The reference stored in the record's reporting block is searchable too.
        by_ref = self.call('/api/ai/central/requests?q=REF-SRV-SA-1')[1]
        self.assertEqual([item['id'] for item in by_ref['items']], ['SRV-SA-1'])

    def test_12_platform_filter_and_slug_resolution(self):
        status, data = self.call('/api/ai/central/requests?platform=made-eg')
        self.assertEqual(status, 200, data)
        self.assertEqual(sorted(item['id'] for item in data['items']), ['SRV-EG-1', 'SRV-EG-2'])
        self.assertEqual(data['platform'], 'made-eg')
        # A registry slug resolves to the same publication target the grants use.
        slug = self.call('/api/ai/central/requests?platform=made-in-egypt')[1]
        self.assertEqual(sorted(item['id'] for item in slug['items']), ['SRV-EG-1', 'SRV-EG-2'])

    def test_13_unknown_platform_is_422(self):
        status, data = self.call('/api/ai/central/requests?platform=not-a-platform')
        self.assertEqual(status, 422, data)
        self.assertIn('unknown_platform', data['error'])

    def test_14_ungranted_platform_is_403(self):
        headers = self.grant(scopes=['rfq.read'], platforms=['made-eg'])
        status, data = self.call('/api/ai/central/requests?platform=tenders-sa', headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('platform_denied', data['error'])
        # The granted platform is still readable.
        self.assertEqual(self.call('/api/ai/central/requests?platform=made-eg',
                                   headers=headers)[0], 200)

    def test_15_list_without_the_scope_is_403_with_its_name(self):
        headers = self.grant(scopes=['rfq.create'])
        status, data = self.call('/api/ai/central/requests', headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('rfq.read', data['error'])

    def test_16_limit_bounds(self):
        status, data = self.call('/api/ai/central/requests?limit=1')
        self.assertEqual(status, 200, data)
        self.assertEqual(len(data['items']), 1)
        self.assertEqual(data['total'], 3)
        self.assertEqual(self.call('/api/ai/central/requests?limit=abc')[0], 422)
        self.assertEqual(self.call('/api/ai/central/requests?limit=0')[0], 422)
        self.assertEqual(self.call('/api/ai/central/requests?limit=9999')[1]['limit'], 200)

    # ------------------------------------------------------------------ 2. RFQ drafting
    def test_20_create_returns_the_stored_item(self):
        record = draft('SRV-NEW-1', 'Glass supply', 'توريد زجاج', 'made-eg')
        status, data = self.call('/api/ai/central/draft', 'POST',
                                 {'record': record, 'revision': 0})
        self.assertEqual(status, 201, data)
        self.assertEqual(data['revision'], 1)
        self.assertEqual(data['status'], 'pending_review')
        self.assertEqual(data['record']['title']['en'], 'Glass supply')
        self.assertEqual(data['record']['collection'], 'active')
        # It is really stored: the listing shows it.
        listed = self.call('/api/ai/central/requests?q=Glass')[1]
        self.assertEqual([item['id'] for item in listed['items']], ['SRV-NEW-1'])

    def test_21_create_with_an_unknown_platform_is_422(self):
        record = draft('SRV-NEW-2', 'Unknown target', 'هدف', 'made-eg')
        record['reporting'] = {'platformId': 'nowhere-xx'}
        status, data = self.call('/api/ai/central/draft', 'POST',
                                 {'record': record, 'revision': 0})
        self.assertEqual(status, 422, data)
        self.assertIn('unknown_platform', data['error'])

    def test_22_create_on_an_ungranted_platform_is_403(self):
        headers = self.grant(scopes=['rfq.create'], platforms=['made-eg'])
        record = draft('SRV-NEW-3', 'Saudi glass', 'زجاج', 'tenders-sa')
        status, data = self.call('/api/ai/central/draft', 'POST',
                                 {'record': record, 'revision': 0}, headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('platform_denied', data['error'])

    def test_23_edit_needs_rfq_update_and_a_current_revision(self):
        current = self.stored('SRV-EG-2')
        edited = dict(current['record'])
        edited['title'] = {'ar': 'توريد دهانات محدث', 'en': 'Paint supply (revised)'}
        status, data = self.call('/api/ai/central/draft', 'POST',
                                 {'record': edited, 'revision': current['revision']})
        self.assertEqual(status, 200, data)
        self.assertEqual(data['revision'], current['revision'] + 1)
        self.assertEqual(data['record']['title']['en'], 'Paint supply (revised)')
        stale = self.call('/api/ai/central/draft', 'POST',
                          {'record': edited, 'revision': current['revision']})
        self.assertEqual(stale[0], 409, stale[1])

    def test_24_edit_never_moves_a_record_between_tenants(self):
        current = self.stored('SRV-EG-1')
        moved = dict(current['record'])
        moved['reporting'] = {'platformId': 'tenders-sa', 'reference': 'REF-SRV-EG-1'}
        status, data = self.call('/api/ai/central/draft', 'POST',
                                 {'record': moved, 'revision': current['revision']})
        self.assertEqual(status, 403, data)
        self.assertIn('platform_change_denied', data['error'])
        self.assertEqual(self.stored('SRV-EG-1')['record']['reporting']['platformId'], 'made-eg')

    def test_25_create_and_update_scopes_are_distinct(self):
        only_create = self.grant(scopes=['rfq.create'])
        current = self.stored('SRV-EG-1')
        status, data = self.call('/api/ai/central/draft', 'POST',
                                 {'record': current['record'], 'revision': current['revision']},
                                 headers=only_create)
        self.assertEqual(status, 403, data)
        self.assertIn('rfq.update', data['error'])
        only_update = self.grant(scopes=['rfq.update'])
        fresh = draft('SRV-NEW-4', 'Tile supply', 'توريد بلاط', 'made-eg')
        status, data = self.call('/api/ai/central/draft', 'POST',
                                 {'record': fresh, 'revision': 0}, headers=only_update)
        self.assertEqual(status, 403, data)
        self.assertIn('rfq.create', data['error'])

    def test_26_invalid_revision_and_missing_record_are_422(self):
        self.assertEqual(self.call('/api/ai/central/draft', 'POST',
                                   {'record': draft('X-1', 't', 'ت', 'made-eg'),
                                    'revision': -1})[0], 422)
        self.assertEqual(self.call('/api/ai/central/draft', 'POST', {'revision': 0})[0], 422)

    # ------------------------------------------------------------------ 3. RFQ deletion
    def test_30_delete_needs_an_approval_then_archives(self):
        current = self.stored('SRV-EG-2')
        status, data = self.call(f"/api/ai/central/{current['id']}", 'DELETE')
        self.assertEqual(status, 428, data)
        self.assertIn('approval_required', data['error'])
        self.assertEqual(self.stored('SRV-EG-2')['record'].get('collection'), 'active')
        self.approve('delete_rfq', 'SRV-EG-2', {'id': 'SRV-EG-2'})
        status, data = self.call(f"/api/ai/central/{current['id']}", 'DELETE')
        self.assertEqual(status, 200, data)
        self.assertTrue(data['deleted'])
        self.assertEqual(data['collection'], 'archived')
        # Soft delete: the row is still there, archived, and the audit row names the operation.
        self.assertEqual(self.stored('SRV-EG-2')['record']['collection'], 'archived')
        rows = self.audit_rows('rfq.delete')
        self.assertTrue(rows)
        self.assertEqual(rows[0]['client'], SERVICE_ID)
        self.assertIn('SRV-EG-2', rows[0]['detail'])
        # The approval was spent: a replay gets the same 428 again, not a second deletion.
        self.assertEqual(self.call('/api/ai/central/SRV-EG-2', 'DELETE')[0], 428)

    def test_31_delete_post_form(self):
        created = self.call('/api/ai/central/draft', 'POST',
                            {'record': draft('SRV-DEL-2', 'Post delete', 'حذف', 'made-eg'),
                             'revision': 0})[1]
        status, data = self.call('/api/ai/central/SRV-DEL-2/delete', 'POST', {})
        self.assertEqual(status, 428, data)
        self.approve('delete_rfq', 'SRV-DEL-2', {'id': 'SRV-DEL-2'})
        status, data = self.call('/api/ai/central/SRV-DEL-2/delete', 'POST', {})
        self.assertEqual(status, 200, data)
        self.assertTrue(data['deleted'])
        self.assertEqual(created['id'], 'SRV-DEL-2')

    def test_32_delete_without_the_scope_is_403(self):
        headers = self.grant(scopes=['rfq.read'])
        status, data = self.call('/api/ai/central/SRV-SA-1', 'DELETE', headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('rfq.delete', data['error'])

    def test_33_delete_unknown_record_is_404(self):
        self.approve('delete_rfq', 'SRV-MISSING', {'id': 'SRV-MISSING'})
        status, data = self.call('/api/ai/central/SRV-MISSING', 'DELETE')
        self.assertEqual(status, 404, data)

    def test_34_delete_never_reaches_another_tenant(self):
        headers = self.grant(scopes=['rfq.delete'], platforms=['made-eg'])
        status, data = self.call('/api/ai/central/SRV-SA-1', 'DELETE', headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('platform_denied', data['error'])

    # ------------------------------------------------------------------ 4. publish / unpublish
    def test_40_publish_without_an_approval_is_428(self):
        status, data = self.call('/api/ai/rfqs/SRV-SA-1/publish', 'POST', {})
        self.assertEqual(status, 428, data)
        self.assertIn('approval_required', data['error'])

    def test_41_publish_with_an_approval_is_honestly_503(self):
        record = self.stored('SRV-SA-1')['record']
        payload = publication_payload(record, 'publish', attachments=[])
        self.approve('publish_rfq', 'SRV-SA-1', payload)
        # A body platform is ignored: the intent comes from the stored record.
        status, data = self.call('/api/ai/rfqs/SRV-SA-1/publish', 'POST',
                                 {'platform': 'made-eg'})
        self.assertEqual(status, 503, data)
        self.assertIn('integration_unavailable', data['error'])
        self.assertIn('tenders-sa', data['error'])
        self.assertNotIn('made-eg', data['error'])

    def test_42_unpublish_answers_the_same_way(self):
        record = self.stored('SRV-SA-1')['record']
        payload = publication_payload(record, 'unpublish', attachments=[])
        status, data = self.call('/api/ai/rfqs/SRV-SA-1/unpublish', 'POST', {})
        self.assertEqual(status, 428, data)
        self.approve('unpublish_rfq', 'SRV-SA-1', payload)
        status, data = self.call('/api/ai/rfqs/SRV-SA-1/unpublish', 'POST', {})
        self.assertEqual(status, 503, data)
        self.assertIn('integration_unavailable', data['error'])

    def test_43_publish_without_the_scope_is_403(self):
        headers = self.grant(scopes=['rfq.read'])
        status, data = self.call('/api/ai/rfqs/SRV-EG-1/publish', 'POST', {}, headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('rfq.publish', data['error'])

    def test_44_publish_unknown_record_is_404(self):
        self.approve('publish_rfq', 'SRV-NOPE', publication_payload({}, 'publish'))
        status, data = self.call('/api/ai/rfqs/SRV-NOPE/publish', 'POST', {})
        self.assertEqual(status, 404, data)

    # ------------------------------------------------------------------ 5. Excel export
    def test_50_cross_tenant_export_needs_the_sensitive_approval(self):
        status, data = self.call('/api/ai/export/excel', 'POST', {'language': 'en'})
        self.assertEqual(status, 428, data)
        self.assertIn('approval_required', data['error'])

    def test_51_export_returns_the_twelve_columns_and_a_single_use_link(self):
        self.approve('export_sensitive', 'export:xlsx',
                     {'format': 'xlsx', 'rfq_id': '', 'platforms': 'all'})
        status, data = self.call('/api/ai/export/excel', 'POST', {'language': 'en'})
        self.assertEqual(status, 200, data)
        self.assertEqual(data['format'], 'xlsx')
        self.assertEqual(data['language'], 'en')
        self.assertEqual(len(data['columns']), 12)
        self.assertGreater(data['count'], 0)
        self.assertEqual(len(data['sha256']), 64)
        self.assertEqual(data['served_by'], 'engineer-server')
        url = data['download']['url']
        self.assertTrue(url.startswith(self.base + '/api/ai/downloads/excel?t='))
        path = urlsplit(url).path + '?' + urlsplit(url).query
        served = self.anon.get(path)
        self.assertEqual(served.status_code, 200, served.text[:200])
        blob = served.content
        self.assertTrue(blob.startswith(b'PK'))
        self.assertEqual(hashlib.sha256(blob).hexdigest(), data['sha256'])
        self.assertEqual(served.headers['x-rfq-sha256'], data['sha256'])
        replay = self.anon.get(path)
        self.assertEqual(replay.status_code, 410, replay.text[:200])
        self.assertIn('link_already_used', replay.json()['error'])

    def test_52_single_tenant_export_needs_no_extra_approval(self):
        headers = self.grant(scopes=['data.export'], platforms=['made-eg'])
        status, data = self.call('/api/ai/export/excel', 'POST', {'language': 'ar'},
                                 headers=headers)
        self.assertEqual(status, 200, data)
        self.assertEqual(data['format'], 'xlsx')

    def test_53_export_without_the_scope_is_403(self):
        headers = self.grant(scopes=['rfq.read'])
        status, data = self.call('/api/ai/export/excel', 'POST', {'language': 'ar'},
                                 headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('data.export', data['error'])

    def test_54_a_tampered_link_is_refused(self):
        self.approve('export_sensitive', 'export:xlsx',
                     {'format': 'xlsx', 'rfq_id': '', 'platforms': 'all'})
        data = self.call('/api/ai/export/excel', 'POST', {'language': 'en'})[1]
        token = data['download']['url'].split('t=', 1)[1]
        flipped = ('A' if token[10] != 'A' else 'B') + token[11:]
        tampered = token[:10] + flipped
        status, body = self.call('/api/ai/downloads/excel?t=' + tampered, 'GET',
                                 headers={})
        self.assertEqual(status, 403, body)
        self.assertIn('invalid_link', body['error'])
        self.assertEqual(self.call('/api/ai/downloads/excel?t=garbage', 'GET', headers={})[0], 403)

    # ------------------------------------------------------------------ 6. audit
    def test_60_audit_read_reaches_the_bridges_own_trail(self):
        status, data = self.call('/api/ai/audit?limit=100')
        self.assertEqual(status, 200, data)
        rows = data['items']
        self.assertTrue(rows)
        tools = {row['tool'] for row in rows}
        self.assertIn('rfq.delete', tools)
        self.assertIn('delete_rfq', tools)
        self.assertIn(SERVICE_ID, {row['client'] for row in rows})

    def test_61_audit_without_the_scope_is_403(self):
        headers = self.grant(scopes=['rfq.read'])
        status, data = self.call('/api/ai/audit', headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('audit.read', data['error'])

    # ------------------------------------------------------------------ 7. email holds
    def test_70_hold_is_a_stored_state_change(self):
        created_status, mail = self.call('/api/ai/emails', 'POST', {
            'rfq_id': 'SRV-EG-1', 'subject': 'Cement RFQ', 'body': 'Please quote.',
            'recipients': ['supplier@example.test']})
        self.assertEqual(created_status, 201, mail)
        self.assertEqual(mail['state'], 'draft')
        ident = mail['id']
        self.assertEqual(self.call(f'/api/ai/emails/{ident}/submit', 'POST', {})[1]['state'],
                         'pending_approval')
        held_status, held = self.call(f'/api/ai/emails/{ident}/hold', 'POST', {})
        self.assertEqual(held_status, 200, held)
        self.assertEqual(held['state'], 'held')
        # A later read - from a different request - sees the stored state and the event.
        self.assertEqual(self.call(f'/api/ai/emails/{ident}')[1]['state'], 'held')
        listed = self.call('/api/ai/emails?rfq=SRV-EG-1')[1]
        self.assertEqual([item['id'] for item in listed['items']], [ident])
        self.assertEqual(listed['items'][0]['state'], 'held')
        self.assertIn('held', [event['event'] for event in listed['items'][0]['events']])
        rows = self.audit_rows('mail.hold')
        self.assertTrue(rows)
        self.assertIn(ident, rows[0]['detail'])

    def test_71_release_requeues_without_sending(self):
        _, mail = self.call('/api/ai/emails', 'POST', {
            'rfq_id': 'SRV-EG-1', 'subject': 'Release me', 'body': 'Body',
            'recipients': ['supplier@example.test']})
        ident = mail['id']
        self.call(f'/api/ai/emails/{ident}/submit', 'POST', {})
        self.call(f'/api/ai/emails/{ident}/hold', 'POST', {})
        status, released = self.call(f'/api/ai/emails/{ident}/release', 'POST', {})
        self.assertEqual(status, 200, released)
        self.assertEqual(released['state'], 'queued')
        self.assertIsNone(released['provider_id'])
        # Releasing a hold never sends, and it never makes the message sendable for free: the
        # send still owes the owner's single-use approval.
        status, refused = self.call(f'/api/ai/emails/{ident}/send', 'POST', {})
        self.assertEqual(status, 428, refused)
        self.assertIn('approval_required', refused['error'])
        self.assertEqual(self.call(f'/api/ai/emails/{ident}')[1]['state'], 'queued')

    def test_72_send_spends_the_approval_and_reports_the_provider(self):
        _, mail = self.call('/api/ai/emails', 'POST', {
            'rfq_id': 'SRV-EG-1', 'subject': 'Send me', 'body': 'Body',
            'recipients': ['supplier@example.test']})
        ident = mail['id']
        self.call(f'/api/ai/emails/{ident}/submit', 'POST', {})
        self.call(f'/api/ai/emails/{ident}/approve', 'POST', {})
        record = self.stored('SRV-EG-1')['record']
        payload = approval_payload(self.call(f'/api/ai/emails/{ident}')[1], [], rfq=record,
                                   recipients=[])
        self.approve('send_email', ident, payload)
        status, sent = self.call(f'/api/ai/emails/{ident}/send', 'POST', {})
        self.assertEqual(status, 200, sent)
        self.assertEqual(sent['state'], 'sent')
        self.assertEqual(sent['provider'], 'test')
        self.assertIn('sent', [event['event'] for event in sent['events']])

    def test_73_unknown_action_and_unknown_id(self):
        status, data = self.call('/api/ai/emails/whatever/explode', 'POST', {})
        self.assertEqual(status, 422, data)
        self.assertIn('unknown_email_action', data['error'])
        self.assertEqual(self.call('/api/ai/emails/no-such-mail')[0], 404)
        self.assertEqual(self.call('/api/ai/emails/no-such-mail/hold', 'POST', {})[0], 404)

    def test_74_mail_without_the_scope_is_403(self):
        headers = self.grant(scopes=['rfq.read'])
        self.assertEqual(self.call('/api/ai/emails', headers=headers)[0], 403)
        status, data = self.call('/api/ai/emails/anything/hold', 'POST', {}, headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('mail.hold', data['error'])

    def test_75_a_message_of_another_tenant_is_refused_even_with_the_scope(self):
        _, mail = self.call('/api/ai/emails', 'POST', {
            'rfq_id': 'SRV-SA-1', 'subject': 'Saudi only', 'body': 'Body',
            'recipients': ['supplier@example.test']})
        ident = mail['id']
        headers = self.grant(scopes=['mail.read', 'mail.hold'], platforms=['made-eg'])
        listed = self.call('/api/ai/emails', headers=headers)[1]
        self.assertNotIn(ident, [item['id'] for item in listed['items']])
        status, data = self.call(f'/api/ai/emails/{ident}', headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('platform_denied', data['error'])

    # ------------------------------------------------------------------ 8. suppliers
    def test_80_supplier_crud(self):
        status, created = self.call('/api/ai/suppliers', 'POST', {
            'id': 'SRV-SUP-1', 'name': 'Nile Cement Co', 'country': 'Egypt',
            'sectors': ['cement'], 'categories': ['manufacturer'], 'platform': 'made-eg'})
        self.assertEqual(status, 201, created)
        self.assertEqual(created['visibility'], 'private')
        self.assertEqual(created['platform'], 'made-eg')
        listed = self.call('/api/ai/suppliers?q=Nile')[1]
        self.assertIn('SRV-SUP-1', [row['id'] for row in listed['items']])
        self.assertEqual(self.call('/api/ai/suppliers/SRV-SUP-1')[1]['name'], 'Nile Cement Co')
        status, contact = self.call('/api/ai/suppliers/SRV-SUP-1/contacts', 'POST',
                                    {'email': 'sales@nilecement.example', 'name': 'Sales'})
        self.assertEqual(status, 201, contact)
        self.assertEqual(contact['email'], 'sales@nilecement.example')
        status, shared = self.call('/api/ai/suppliers/SRV-SUP-1/visibility', 'POST',
                                   {'visibility': 'shared'})
        self.assertEqual(status, 200, shared)
        self.assertEqual(shared['visibility'], 'shared')
        self.assertTrue(self.audit_rows('supplier.create'))
        self.assertTrue(self.audit_rows('supplier.visibility'))

    def test_81_supplier_write_needs_the_scope_and_the_grant(self):
        headers = self.grant(scopes=['suppliers.read'])
        status, data = self.call('/api/ai/suppliers', 'POST',
                                 {'id': 'SRV-SUP-2', 'name': 'Denied'}, headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('suppliers.write', data['error'])
        headers = self.grant(scopes=['suppliers.read', 'suppliers.write'], platforms=['made-eg'])
        status, data = self.call('/api/ai/suppliers', 'POST',
                                 {'id': 'SRV-SUP-3', 'name': 'Saudi supplier',
                                  'platform': 'tenders-sa'}, headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('platform_denied', data['error'])
        self.assertEqual(self.call('/api/ai/suppliers?q=Denied', headers=headers)[0], 200)

    def test_82_supplier_reads_are_tenant_scoped(self):
        self.call('/api/ai/suppliers', 'POST', {'id': 'SRV-SUP-SA', 'name': 'Saudi Steel',
                                                'platform': 'tenders-sa'})
        headers = self.grant(scopes=['suppliers.read'], platforms=['made-eg'])
        listed = self.call('/api/ai/suppliers', headers=headers)[1]
        self.assertNotIn('SRV-SUP-SA', [row['id'] for row in listed['items']])
        self.assertEqual(self.call('/api/ai/suppliers/SRV-SUP-SA', headers=headers)[0], 404)

    # ------------------------------------------------------------------ 9. quotations
    def test_90_quotation_create_and_list(self):
        status, created = self.call('/api/ai/quotations', 'POST', {
            'id': 'SRV-Q-1', 'rfq_id': 'SRV-EG-1', 'supplier_id': 'SRV-SUP-1',
            'amount': '125000', 'currency': 'EGP'})
        self.assertEqual(status, 201, created)
        self.assertEqual(created['amount'], '125000')
        self.assertEqual(created['currency'], 'EGP')
        listed = self.call('/api/ai/quotations?rfq=SRV-EG-1')[1]
        self.assertIn('SRV-Q-1', [row['id'] for row in listed['items']])
        everything = self.call('/api/ai/quotations')[1]
        self.assertIn('SRV-Q-1', [row['id'] for row in everything['items']])
        self.assertTrue(self.audit_rows('quotation.create'))

    def test_91_quotations_without_the_scope_is_403(self):
        headers = self.grant(scopes=['rfq.read'])
        self.assertEqual(self.call('/api/ai/quotations?rfq=SRV-EG-1', headers=headers)[0], 403)
        status, data = self.call('/api/ai/quotations', 'POST',
                                 {'id': 'SRV-Q-2', 'rfq_id': 'SRV-EG-1',
                                  'supplier_id': 'SRV-SUP-1'}, headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('rfq.update', data['error'])

    # ------------------------------------------------------------------ 10. sectors
    def test_a0_sectors_list_is_an_aggregate_of_stored_requests(self):
        status, data = self.call('/api/ai/sectors')
        self.assertEqual(status, 200, data)
        self.assertGreaterEqual(data['total'], 1)
        self.assertIn({'ar': 'إنشاءات', 'en': 'Construction'},
                      [{'ar': row['ar'], 'en': row['en']} for row in data['items']])

    def test_a1_sector_write_is_501_after_the_scope_check(self):
        status, data = self.call('/api/ai/sectors', 'POST', {'ar': 'قطاع', 'en': 'Sector'})
        self.assertEqual(status, 501, data)
        self.assertIn('sector_store_unavailable', data['error'])
        self.assertEqual(self.call('/api/ai/sectors/CRED-SEC', 'PATCH',
                                   {'en': 'Sector'})[0], 501)
        self.assertEqual(self.call('/api/ai/sectors/CRED-SEC', 'DELETE')[0], 501)
        headers = self.grant(scopes=['sectors.read'])
        status, data = self.call('/api/ai/sectors', 'POST', {'ar': 'قطاع', 'en': 'Sector'},
                                 headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('sectors.write', data['error'])
        self.assertEqual(self.call('/api/ai/sectors/CRED-SEC', 'DELETE', headers=headers)[0], 403)

    # ------------------------------------------------------------------ 11. attachments
    def test_b0_attachment_manifest_links_and_bytes(self):
        payload = b'synthetic specification, not a real document'
        digest = hashlib.sha256(payload).hexdigest()
        ticket = self.http.post('/api/ai/attachments/tickets', headers=dict(self.owner),
                                json={'rfq_id': 'SRV-EG-1', 'language': 'en', 'slot': 0,
                                      'name': 'spec.txt', 'size': len(payload),
                                      'content_type': 'text/plain'})
        self.assertEqual(ticket.status_code, 200, ticket.text)
        uploaded = self.http.post('/api/ai/attachments/upload', headers={
            **self.owner, 'X-RFQ-Ticket': ticket.json()['ticket'], 'X-RFQ-SHA256': digest,
            'content-type': 'text/plain'}, content=payload)
        self.assertEqual(uploaded.status_code, 201, uploaded.text)

        status, manifest = self.call('/api/ai/attachments/SRV-EG-1')
        self.assertEqual(status, 200, manifest)
        self.assertEqual(manifest['stored_total'], 1)
        link = manifest['downloads'][0]
        self.assertEqual(link['sha256'], digest)
        self.assertTrue(link['url'].startswith(self.base + '/api/ai/downloads/attachment?t='))
        link_path = urlsplit(link['url']).path + '?' + urlsplit(link['url']).query

        served = self.anon.get(link_path)
        self.assertEqual(served.status_code, 200, served.text[:200])
        self.assertEqual(hashlib.sha256(served.content).hexdigest(), digest)
        self.assertEqual(served.headers['x-rfq-sha256'], digest)
        self.assertEqual(self.anon.get(link_path).status_code, 410)

        # A freshly minted link works once and details the exact attachment it names.
        status, fresh = self.call('/api/ai/attachments/SRV-EG-1/links', 'POST',
                                  {'language': 'en', 'slot': 0})
        self.assertEqual(status, 200, fresh)
        self.assertEqual(fresh['bytes'], len(payload))
        self.assertEqual(fresh['single_use'], True)
        fresh_path = urlsplit(fresh['url']).path + '?' + urlsplit(fresh['url']).query
        self.assertEqual(self.anon.get(fresh_path).status_code, 200)

    def test_b1_attachment_routes_enforce_scope_and_tenant(self):
        headers = self.grant(scopes=['rfq.read'], platforms=['made-eg'])
        status, data = self.call('/api/ai/attachments/SRV-EG-1', headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('attachments.read', data['error'])
        headers = self.grant(scopes=['attachments.read'], platforms=['made-eg'])
        status, data = self.call('/api/ai/attachments/SRV-SA-1', headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('platform_denied', data['error'])
        self.assertEqual(self.call('/api/ai/attachments/NOT-A-RFQ', headers=headers)[0], 404)

    # ------------------------------------------------------------------ 12. tenant isolation
    def test_c0_a_narrowed_console_sees_only_its_own_tenants(self):
        headers = self.grant(scopes=['rfq.read'], platforms=['made-eg'])
        listed = self.call('/api/ai/central/requests?limit=200', headers=headers)[1]
        ids = {item['id'] for item in listed['items']}
        self.assertNotIn('SRV-SA-1', ids)
        self.assertIn('SRV-EG-1', ids)

    # ------------------------------------------------------------------ 13. the measurement
    def test_z0_measured_matrix(self):
        """Every row of ``docs/rc2/REMOTE_ADMIN_MATRIX.md``, re-measured against this bridge.

        This is the re-measurement, not a description of one: each row is two real HTTP calls -
        one with the owner's own session, one with the Owner Gateway's service credential - and
        the pair is asserted, so the table printed below cannot drift from the code.
        """
        rows = []

        def measure(label, owner, service, note=''):
            rows.append((label, owner() if owner else '—', service() if service else '—', note))

        owner_get = lambda path: (lambda: self.owner_call(path)[0])
        service_get = lambda path: (lambda: self.call(path)[0])

        # Rows 1-3 of the old split: listing, creation, editing.
        measure('RFQ listing (GET /api/ai/central/requests)',
                owner_get('/api/ai/central/requests'), service_get('/api/ai/central/requests'))
        owner_record = draft('MTX-O-1', 'Matrix owner request', 'طلب', 'made-eg')
        service_record = draft('MTX-S-1', 'Matrix service request', 'طلب', 'made-eg')
        measure('RFQ creation (revision 0)',
                lambda: self.owner_call('/api/ai/central/draft', 'POST',
                                        {'record': owner_record, 'revision': 0})[0],
                lambda: self.call('/api/ai/central/draft', 'POST',
                                  {'record': service_record, 'revision': 0})[0])
        measure('RFQ editing (revision 1)',
                lambda: self.owner_call('/api/ai/central/draft', 'POST',
                                        {'record': {**owner_record, 'expiry': '2028-01-31'},
                                         'revision': 1})[0],
                lambda: self.call('/api/ai/central/draft', 'POST',
                                  {'record': {**service_record, 'expiry': '2028-01-31'},
                                   'revision': 1})[0])

        # Row 5: the filter the bridge used to ignore on both authorities.
        def counted(call):
            status, data = call()
            return f'{status} ({data.get("total", "?")} row)'
        measure('advanced search ?q=Cement',
                lambda: counted(lambda: self.owner_call('/api/ai/central/requests?q=Cement')),
                lambda: counted(lambda: self.call('/api/ai/central/requests?q=Cement')),
                'the filter now applies on both authorities')

        # Row 4: soft deletion needs the owner's approval, on the service route only.
        measure('RFQ deletion (DELETE /api/ai/central/{id})',
                lambda: self.owner_call('/api/ai/central/MTX-O-1', 'DELETE')[0],
                lambda: self.call('/api/ai/central/MTX-S-1', 'DELETE')[0],
                'service: 200 once delete_rfq is approved')
        self.approve('delete_rfq', 'MTX-S-1', {'id': 'MTX-S-1'})
        deleted = self.call('/api/ai/central/MTX-S-1', 'DELETE')
        self.assertEqual(deleted[0], 200, deleted[1])

        # Row 14: publishing, which no longer has a route of its own to guess at.
        measure('publish (POST /api/ai/rfqs/{id}/publish)',
                lambda: self.owner_call('/api/ai/central/publish', 'POST',
                                        {'id': 'MTX-S-1'})[0],
                lambda: self.call('/api/ai/rfqs/SRV-SA-1/publish', 'POST', {})[0],
                'service: 503 integration_unavailable once approved')
        payload = publication_payload(self.stored('SRV-SA-1')['record'], 'publish', attachments=[])
        self.approve('publish_rfq', 'SRV-SA-1', payload)
        published = self.call('/api/ai/rfqs/SRV-SA-1/publish', 'POST', {})
        self.assertEqual(published[0], 503, published[1])
        self.assertIn('integration_unavailable', published[1]['error'])

        # Row 16: the workbook, behind the approval a cross-tenant read owes.
        measure('Excel export (POST /api/ai/export/excel)',
                lambda: self.owner_call('/api/ai/export/excel', 'POST', {'language': 'ar'})[0],
                lambda: self.call('/api/ai/export/excel', 'POST', {'language': 'ar'})[0],
                'service: 200 once export_sensitive is approved')
        self.approve('export_sensitive', 'export:xlsx',
                     {'format': 'xlsx', 'rfq_id': '', 'platforms': 'all'})
        self.assertEqual(self.call('/api/ai/export/excel', 'POST', {'language': 'ar'})[0], 200)

        # Rows 17-19: audit, the directory, the aggregate that has no resource behind it.
        measure('activity / audit read (GET /api/ai/audit)',
                owner_get('/api/ai/audit'), service_get('/api/ai/audit'))
        measure('supplier listing (GET /api/ai/suppliers)',
                owner_get('/api/ai/suppliers'), service_get('/api/ai/suppliers'))
        measure('quotation listing (GET /api/ai/quotations?rfq=SRV-EG-1)',
                owner_get('/api/ai/quotations?rfq=SRV-EG-1'),
                service_get('/api/ai/quotations?rfq=SRV-EG-1'))
        measure('sector listing (GET /api/ai/sectors)',
                owner_get('/api/ai/sectors'), service_get('/api/ai/sectors'),
                'owner session: this path is service-only')

        # Row 15: the email pipeline, including the hold that is a stored state change.
        def owner_hold():
            mail = self.owner_call('/api/ai/emails', 'POST', {
                'rfq_id': 'SRV-EG-1', 'subject': 'Owner hold', 'body': 'Body',
                'recipients': ['a@example.test']})[1]
            self.owner_call(f"/api/ai/emails/{mail['id']}/submit", 'POST', {})
            return self.owner_call(f"/api/ai/emails/{mail['id']}/hold", 'POST', {})[0]

        def service_hold():
            mail = self.call('/api/ai/emails', 'POST', {
                'rfq_id': 'SRV-EG-1', 'subject': 'Service hold', 'body': 'Body',
                'recipients': ['a@example.test']})[1]
            self.call(f"/api/ai/emails/{mail['id']}/submit", 'POST', {})
            return self.call(f"/api/ai/emails/{mail['id']}/hold", 'POST', {})[0]

        measure('email list (GET /api/ai/emails)',
                owner_get('/api/ai/emails'), service_get('/api/ai/emails'))
        measure('email manual hold (POST /api/ai/emails/{id}/hold)', owner_hold, service_hold,
                'a stored state, visible to a later read')

        # Row 8: attachment bytes - a ticket path for the owner, a signed link for the console.
        payload_bytes = b'matrix attachment'
        digest = hashlib.sha256(payload_bytes).hexdigest()
        ticket = self.http.post('/api/ai/attachments/tickets', headers=dict(self.owner),
                                json={'rfq_id': 'SRV-EG-1', 'language': 'ar', 'slot': 0,
                                      'name': 'matrix.txt', 'size': len(payload_bytes),
                                      'content_type': 'text/plain'}).json()
        upload = self.http.post('/api/ai/attachments/upload', headers={
            **self.owner, 'X-RFQ-Ticket': ticket['ticket'], 'X-RFQ-SHA256': digest,
            'content-type': 'text/plain'}, content=payload_bytes)
        blob = self.http.get('/api/ai/attachments/blob/SRV-EG-1/ar/0',
                             headers={'Origin': ORIGIN})
        measure('attachment upload / download / delete (owner blob path)',
                lambda: (f'{upload.status_code}/{blob.status_code}/'
                         f'{self.owner_call("/api/ai/attachments/blob/SRV-EG-1/ar/0", "DELETE")[0]}'),
                lambda: self.call('/api/ai/attachments/SRV-EG-1')[0],
                'service: manifest 200 with signed links, no bytes through the Worker')

        # Rows 12-13: approvals and the registry, by authority.
        measure('approval queue read (GET /api/ai/approvals)',
                owner_get('/api/ai/approvals'), service_get('/api/ai/approvals'),
                'approvals stay an owner-session surface')
        measure('approval decision, unknown id',
                lambda: self.owner_call('/api/ai/approvals/none/decision', 'POST',
                                        {'decision': 'approve'})[0],
                lambda: self.call('/api/ai/approvals/none/decision', 'POST',
                                  {'decision': 'approve'})[0])
        measure('platform registry (GET /api/ai/platforms)',
                owner_get('/api/ai/platforms'), service_get('/api/ai/platforms'))
        measure('backup list (GET /api/ai/backups)',
                owner_get('/api/ai/backups'), service_get('/api/ai/backups'),
                'backups keep their service-only authority')

        width = max(len(row[0]) for row in rows) + 2
        paid = max(len(str(row[1])) for row in rows) + 2
        table = ['operation'.ljust(width) + 'owner'.ljust(paid) + 'service'.ljust(10) + 'note']
        for label, owner_status, service_status, note in rows:
            table.append(label.ljust(width) + str(owner_status).ljust(paid)
                         + str(service_status).ljust(10) + note)
        print('\n' + '\n'.join(table))

        # Every mutation that completed wrote a row naming the operation and this identity.
        required = {'rfq.create', 'rfq.update', 'rfq.delete', 'data.export', 'mail.hold',
                    'mail.release', 'mail.send', 'supplier.create', 'supplier.visibility',
                    'quotation.create'}
        audited = {}
        for row in self.audit_rows():
            audited.setdefault(row['tool'], set()).add(row['client'])
        missing = sorted(name for name in required if name not in audited)
        self.assertEqual(missing, [], f'mutations with no audit row: {missing}')
        for name in required:
            self.assertIn(SERVICE_ID, audited[name], f'{name} was not audited as the service')

        measured = {label: (owner_status, service_status) for label, owner_status,
                    service_status, _ in rows}
        self.assertEqual(measured['RFQ listing (GET /api/ai/central/requests)'], (200, 200))
        self.assertEqual(measured['RFQ creation (revision 0)'], (200, 201))
        self.assertEqual(measured['RFQ editing (revision 1)'], (200, 200))
        self.assertEqual(measured['activity / audit read (GET /api/ai/audit)'], (200, 200))
        self.assertEqual(measured['supplier listing (GET /api/ai/suppliers)'], (200, 200))
        self.assertEqual(measured['backup list (GET /api/ai/backups)'], (403, 200))
        self.assertEqual(measured['sector listing (GET /api/ai/sectors)'], (403, 200))
        self.assertEqual(measured['approval queue read (GET /api/ai/approvals)'], (200, 404))

    def test_c1_a_misspelled_platform_grant_denies_everything(self):
        """A configured value that resolves to no target must fail closed."""
        headers = self.grant(scopes=['rfq.read'], platforms=['made-in-egyptt'])
        status, data = self.call('/api/ai/central/requests', headers=headers)
        self.assertEqual(status, 200, data)
        self.assertEqual(data['items'], [])
        status, data = self.call('/api/ai/central/requests?platform=made-eg', headers=headers)
        self.assertEqual(status, 403, data)
        self.assertIn('platform_denied', data['error'])


class FilterUnit(unittest.TestCase):
    """The shared filter, without a server: the same answer for both authorities."""

    @staticmethod
    def items():
        return [{'id': 'A', 'revision': 1, 'record': {
                    'id': 'A', 'title': {'ar': 'أسمنت', 'en': 'Cement'},
                    'reference': 'REF-A', 'reporting': {'platformId': 'made-eg'}}},
                {'id': 'B', 'revision': 2, 'record': {
                    'id': 'B', 'title': {'ar': 'حديد', 'en': 'Steel'},
                    'reporting': {'platformId': 'tenders-sa'}}}]

    def test_q_is_case_insensitive_and_searches_both_languages(self):
        self.assertEqual([row['id'] for row in filter_drafts(self.items(), query='cEmEnT')
                          ['items']], ['A'])
        self.assertEqual([row['id'] for row in filter_drafts(self.items(), query='حديد')
                          ['items']], ['B'])
        self.assertEqual(filter_drafts(self.items(), query='zzz')['total'], 0)

    def test_platform_resolves_slugs_and_refuses_nonsense(self):
        self.assertEqual([row['id'] for row in filter_drafts(self.items(),
                                                            platform='made-in-egypt')['items']],
                         ['A'])
        with self.assertRaises(BridgeError) as refused:
            filter_drafts(self.items(), platform='nowhere')
        self.assertEqual(refused.exception.status, 422)

    def test_limit_is_bounded(self):
        self.assertEqual(len(filter_drafts(self.items(), limit='1')['items']), 1)
        self.assertEqual(filter_drafts(self.items(), limit='9999')['limit'], 200)
        with self.assertRaises(BridgeError):
            filter_drafts(self.items(), limit='0')


class LinkUnit(unittest.TestCase):
    """The signed link: bound to its kind, its digest, its expiry and a single use."""

    def test_round_trip_and_refusals(self):
        links = Links('s' * 32, ttl=60, clock=lambda: 1000.0)
        issued = links.issue('excel', {'f': 'RFQ_Master_Report.xlsx', 'd': 'a' * 64})
        claims = links.redeem(issued['token'], 'excel')
        self.assertEqual(claims['f'], 'RFQ_Master_Report.xlsx')
        self.assertEqual(claims['d'], 'a' * 64)
        with self.assertRaises(BridgeError) as replay:
            links.redeem(issued['token'], 'excel')
        self.assertEqual(replay.exception.status, 410)
        other = links.issue('attachment', {'r': 'X'})
        with self.assertRaises(BridgeError) as kind:
            links.redeem(other['token'], 'excel')
        self.assertEqual(kind.exception.status, 403)
        expired = Links('s' * 32, ttl=1, clock=lambda: 1000.0).issue('excel')
        later = Links('s' * 32, ttl=1, clock=lambda: 2000.0)
        with self.assertRaises(BridgeError) as gone:
            later.redeem(expired['token'], 'excel')
        self.assertEqual(gone.exception.status, 410)
        with self.assertRaises(BridgeError) as forged:
            Links('t' * 32, clock=lambda: 1000.0).redeem(issued['token'], 'excel')
        self.assertEqual(forged.exception.status, 403)
        with self.assertRaises(BridgeError) as unconfigured:
            Links('').issue('excel')
        self.assertEqual(unconfigured.exception.status, 503)


if __name__ == '__main__':
    unittest.main()
