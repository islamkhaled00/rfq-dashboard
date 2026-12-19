"""RC.2.1: the REST route family the dashboard and the owner console already call.

Measured gap, by both sessions that hit it: the engineer dashboard called
``/api/ai/central/supplier/{requests,draft,review,dispatch,history/{id}}`` and the Owner Gateway
console probed ``/api/ai/supplier-requests...``. Neither path existed in the bridge's explicit
route list, so Starlette answered ``404`` before any handler ran: the dashboard's supplier
register read as an empty list and every save stayed local, and the console fell back to the
shared ``/api/ai/central/...`` family where it could not filter by category server-side.

The nine ``supplier_request_*`` tools already existed (72 tools / 72 scopes, unchanged here).
This module proves the missing half is only transport: every route below is a thin delegation to
one of those tools, under the same ``rfq.*`` scope, the same platform grant and the same owner
approval, over real loopback HTTP against the real application (``create_app`` served by uvicorn
on 127.0.0.1, a real owner session over the bootstrap link, a real service credential, a real
SQLite store).

What is asserted:

* the service family lists one register, with an honest ``total`` and no row of the other
  category - and the RFQ path does not see supplier requests, or the reverse;
* create/update round trip with the supplier fields the record actually carries, including the
  server-allocated ``SR-`` reference;
* a missing mandatory field is the named 4xx the client also flags (``..._products_required``);
* a narrowed ``OWNER_SERVICE_SCOPES`` is a 403 that names the missing scope, and a platform
  outside ``OWNER_SERVICE_PLATFORMS`` is a 403 ``platform_denied``;
* a deletion owes the owner's single-use approval (428 -> approved -> 200), the service identity
  cannot file that approval itself, and the approval is spent;
* publishing to a platform whose registry entry does not declare ``supplier_requests`` is
  refused naming the platform, before any approval is peeked at;
* pagination pages do not overlap and filters narrow ``total``;
* the owner-session twin family answers the same shape, and refuses the other register by name;
* the events twin the dashboard polls beside its list is registered and answers only events of
  this register (a 404 there rejects the page's `Promise.all` and hides every supplier row);
* every route in the family is called once and its status is reported.

All data is synthetic and created here. The only network is loopback to the app this test
started; no provider, connector or platform is contacted.
"""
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

import httpx2
import uvicorn

from ai_bridge import backup_api
from ai_bridge.approvals import params_digest
from ai_bridge.backup_api import (DEFAULT_SCOPES, SERVICE_ID, OwnerApprovals,
                                 SUPPLIER_REQUEST_ROUTE_SCOPES)
from ai_bridge.central import request_type
from ai_bridge.server import TOOLS, TOOL_SCOPES, create_app

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
ORIGIN = 'http://127.0.0.1:8788'
SERVICE_KEY = 'svc_' + os.urandom(18).hex()
#: The secret the Owner Gateway signs an owner's decision with. Separate from the service key on
#: purpose: the bridge refuses the credential that needs an approval on the approval route.
APPROVAL_KEY = 'apr_' + os.urandom(18).hex()

ENV_KEYS = ('OWNER_SERVICE_KEY', 'OWNER_SERVICE_SCOPES', 'OWNER_SERVICE_PLATFORMS',
            'OWNER_GATEWAY_URL', 'OWNER_GATEWAY_VERIFY_SECRET', 'OWNER_GATEWAY_REQUIRED',
            'RFQ_REQUIRE_WORKER', 'APP_ENV', 'OWNER_TOKEN', 'OWNER_APPROVAL_KEY')

#: Every route this unit publishes, as (method, path, body). Used for the measured-status test.
SERVICE_ROUTE_TABLE = (
    ('GET', '/api/ai/supplier-requests', None),
    ('POST', '/api/ai/supplier-requests', None),
    ('GET', '/api/ai/supplier-requests/{id}', None),
    ('PATCH', '/api/ai/supplier-requests/{id}', None),
    ('DELETE', '/api/ai/supplier-requests/{id}', None),
    ('POST', '/api/ai/supplier-requests/{id}/approve', None),
    ('POST', '/api/ai/supplier-requests/{id}/restore', None),
    ('POST', '/api/ai/supplier-requests/{id}/publish', None),
    ('POST', '/api/ai/supplier-requests/{id}/unpublish', None),
)


def free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def pair(text):
    return {'ar': text, 'en': text}


def supplier_record(ident, target='made-eg', reference=None, **overrides):
    """One complete supplier request: the RFQ skeleton plus the fields an offer has."""
    value = {
        'id': ident, 'request_type': 'supplier_request',
        'title': pair('عرض توريد أسمنت'), 'company': pair('شركة النيل للمواد'),
        'contact': pair('أحمد فتحي'), 'sector': pair('إنشاءات'),
        'description': pair('عرض أسمنت بورتلاندي'), 'products': pair('أسمنت بورتلاندي'),
        'location': pair('مصر'),
        'email': 'ahmed@nile.example', 'phone': '+20 100 123 4567',
        'whatsapp': '+20 100 123 4567', 'website': 'https://nile.example',
        'source_platform': 'made-eg', 'received_at': '2026-05-01', 'attachments': [],
        'collection': 'active',
    }
    if reference is not None:
        value['reference'] = reference
    if target:
        value['reporting'] = {'platformId': target}
    value.update(overrides)
    return value


def rfq_record(ident, target='made-eg'):
    """One complete RFQ, the shape `central.validate_record` has always accepted."""
    return {
        'id': ident, 'title': pair('طلب ' + ident), 'company': pair('جهة الطلب'),
        'sector': pair('إنشاءات'), 'description': pair('وصف الطلب'), 'location': pair('مصر'),
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
        'offers': [], 'activity': [], 'collection': 'active',
        'reporting': {'platformId': target, 'reference': 'EXT-' + ident},
    }


class SupplierRequestRoutes(unittest.TestCase):
    """One bridge, one owner session, one service credential, two registers."""

    @classmethod
    def setUpClass(cls):
        cls._env_backup = {key: os.environ.get(key) for key in ENV_KEYS}
        for key in ('OWNER_SERVICE_SCOPES', 'OWNER_SERVICE_PLATFORMS', 'OWNER_GATEWAY_URL',
                    'OWNER_GATEWAY_VERIFY_SECRET', 'OWNER_GATEWAY_REQUIRED', 'RFQ_REQUIRE_WORKER',
                    'OWNER_TOKEN'):
            os.environ.pop(key, None)
        os.environ['OWNER_SERVICE_KEY'] = SERVICE_KEY
        os.environ['OWNER_APPROVAL_KEY'] = APPROVAL_KEY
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
        # A service call never carries a session cookie; probing from this client is the proof.
        cls.anon = httpx2.Client(base_url=cls.base, follow_redirects=False)
        link = (cls.data_dir / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.owner = {'Origin': ORIGIN, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True},
                             headers=cls.owner).status_code == 200
        for ident, capabilities in (
                # `made-eg` and `made-ae` take supplier requests; `made-sa` publishes RFQs only,
                # which is the registry state the capability refusal is measured against.
                ('made-eg', ['list', 'read', 'publish', 'unpublish', 'supplier_requests']),
                ('made-ae', ['list', 'read', 'publish', 'unpublish', 'supplier_requests']),
                ('made-sa', ['list', 'read', 'publish', 'unpublish'])):
            added = cls.http.post('/api/ai/platforms', headers=cls.owner, json={
                'id': ident, 'name': ident.upper(), 'api_base': f'https://{ident}.example/c',
                'auth_method': 'oauth2', 'capabilities': capabilities,
                'site_url': f'https://{ident}.example'})
            assert added.status_code == 200, added.text
        cls.seed()

    @classmethod
    def seed(cls):
        """Three supplier requests and two RFQs, each through the route it belongs to."""
        cls.seeded = {}
        cls.rfqs = {}
        for ident, target in (('R-RFQ-1', 'made-eg'), ('R-RFQ-2', 'made-sa')):
            created = cls.http.post('/api/ai/central/draft', headers=cls.owner,
                                    json={'record': rfq_record(ident, target), 'revision': 0})
            assert created.status_code == 200, created.text
            cls.rfqs[ident] = created.json()
        for ident, target in (('R-SRV-1', 'made-eg'), ('R-SRV-2', 'made-eg'),
                              ('R-SRV-3', 'made-ae')):
            created = cls.http.post('/api/ai/central/supplier/draft', headers=cls.owner,
                                    json={'record': supplier_record(ident, target), 'revision': 0})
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

    def setUp(self):
        """Start each test with a fresh rate-limit minute for the service identity."""
        with self.app.sectors.store.tx() as db:
            db.execute("DELETE FROM controls WHERE key LIKE 'rate:owner-service%'")

    # ------------------------------------------------------------------ helpers
    def grant(self, scopes=None, platforms=None):
        """Set the credential's allow-list and platform grant for one test, read at call time."""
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

    def call(self, path, method='GET', body=None, key=SERVICE_KEY):
        """One service call, from a client that holds no session cookie at all."""
        headers = {'x-owner-service-key': key}
        kwargs = {'headers': headers}
        if body is not None:
            kwargs['headers'] = {**headers, 'content-type': 'application/json'}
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

    def file_approval(self, tool, target, params, decision='approve', via='owner-session',
                      actor='test-session-1', key=None):
        """POST /api/ai/owner/approvals with a signed assertion, exactly as the console does."""
        minted = OwnerApprovals(key or APPROVAL_KEY)
        assertion = minted.issue({'tool': tool, 'target': target, 'params': params,
                                  'decision': decision, 'via': via, 'actor': actor})
        response = self.anon.post('/api/ai/owner/approvals',
                                  headers={'x-owner-approval': assertion})
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {'_text': response.text[:200]}

    def listed(self, path='/api/ai/supplier-requests?limit=200'):
        status, data = self.call(path)
        self.assertEqual(status, 200, data)
        return data

    def ids(self, path):
        return {item['id'] for item in self.listed(path)['items']}

    def stored(self, ident):
        status, data = self.owner_call('/api/ai/central/supplier/requests?limit=200')
        self.assertEqual(status, 200, data)
        for item in data['items']:
            if item.get('id') == ident:
                return item
        self.fail(f'{ident} is not in the supplier register')

    def audit_rows(self, tool=None):
        """Every audit row in the store, read directly: the route's window is only the newest."""
        with sqlite3.connect(str(self.data_dir / 'rfq.sqlite3')) as db:
            rows = [dict(tool=row[0], client=row[1], scope=row[2], ok=bool(row[3]),
                         detail=row[4])
                    for row in db.execute('SELECT tool, client, scope, ok, detail FROM audit')]
        return [row for row in rows if tool is None or row.get('tool') == tool]

    # ------------------------------------------------------------------ 0. the registry
    def test_00_no_tool_was_added_and_every_route_declares_its_scope(self):
        """The REST surface is transport: the registry and its scope map are untouched."""
        self.assertEqual(len(TOOLS), 72)
        self.assertEqual(set(TOOLS), set(TOOL_SCOPES))
        # Every supplier route registered in the table names its tool and its scope, and the
        # scope is the one the tool already requires - no second vocabulary.
        for verb, pattern, name in backup_api._ROUTES:
            if not name.startswith('supplier_request_'):
                continue
            self.assertIn(name, SUPPLIER_REQUEST_ROUTE_SCOPES, name)
            tool, scope = SUPPLIER_REQUEST_ROUTE_SCOPES[name]
            self.assertIn(tool, TOOLS)
            self.assertEqual(TOOL_SCOPES[tool], scope)
        self.assertEqual(len(SUPPLIER_REQUEST_ROUTE_SCOPES), 9)
        # Measured, and deliberately not changed here: `rfq.approve` is not part of the
        # console's default grant, so `.../approve` needs an explicit widening rather than
        # silently gaining the authority the rest of the family does not have.
        self.assertNotIn('rfq.approve', DEFAULT_SCOPES)
        self.assertIn('rfq.publish', DEFAULT_SCOPES)

    # ------------------------------------------------------------------ 1. one register
    def test_10_service_list_returns_only_supplier_requests_with_an_honest_total(self):
        data = self.listed()
        self.assertEqual(data['request_type'], 'supplier_request')
        self.assertEqual(data['filtered_by'], 'bridge')
        self.assertTrue(data['items'], 'the seeded supplier requests are listed')
        for item in data['items']:
            self.assertEqual(request_type(item['record']), 'supplier_request', item['id'])
            self.assertTrue(str(item['record'].get('reference') or '').startswith('SR-'))
        self.assertEqual(data['total'], len(data['items']))
        self.assertIn('R-SRV-1', {item['id'] for item in data['items']})
        # The probe the console makes first: a paged call still reports the whole total.
        probe = self.listed('/api/ai/supplier-requests?limit=1')
        self.assertEqual(len(probe['items']), 1)
        self.assertEqual(probe['total'], data['total'])

    def test_11_the_two_registers_do_not_see_each_other(self):
        supplier_ids = self.ids('/api/ai/supplier-requests?limit=200')
        rfq_ids = self.ids('/api/ai/central/requests?limit=200')
        self.assertEqual(rfq_ids, {item for item in rfq_ids if item.startswith('R-RFQ')})
        self.assertFalse(rfq_ids & supplier_ids)
        self.assertIn('R-RFQ-1', rfq_ids)

        # The owner session's twin family: same isolation, same shape.
        owner_supplier = {item['id'] for item in
                          self.owner_call('/api/ai/central/supplier/requests?limit=200')[1]['items']}
        self.assertEqual(owner_supplier, supplier_ids)
        owner_rfq = {item['id'] for item in
                     self.owner_call('/api/ai/central/requests?limit=200')[1]['items']}
        self.assertEqual(owner_rfq, rfq_ids)

        # Addressing one register through the other's route is refused, not answered.
        status, data = self.call('/api/ai/central/requests?request_type=supplier_request')
        self.assertEqual(status, 422, data)
        self.assertIn('invalid_request_type', data['error'])
        status, data = self.call('/api/ai/supplier-requests?request_type=rfq')
        self.assertEqual(status, 422, data)
        self.assertIn('invalid_request_type', data['error'])
        status, data = self.owner_call('/api/ai/central/supplier/requests?request_type=rfq')
        self.assertEqual(status, 422, data)
        status, data = self.owner_call('/api/ai/central/requests?request_type=supplier_request')
        self.assertEqual(status, 422, data)
        # The shared view is still available by name, and it holds both rows.
        both = self.listed('/api/ai/central/requests?request_type=all&limit=200')
        both_ids = {item['id'] for item in both['items']}
        self.assertIn('R-RFQ-1', both_ids)
        self.assertTrue(both_ids & supplier_ids)

        # A create cannot cross either: the supplier route forces the category ...
        forced = self.owner_call('/api/ai/central/supplier/draft',
                                 'POST', {'record': {**supplier_record('R-SRV-FORCED'),
                                                     'request_type': 'rfq'}, 'revision': 0})
        self.assertEqual(forced[0], 200, forced[1])
        self.assertEqual(request_type(forced[1]['record']), 'supplier_request')
        self.assertTrue(forced[1]['record']['reference'].startswith('SR-'))
        # ... and the RFQ route refuses a supplier record instead of storing one.
        status, data = self.owner_call('/api/ai/central/draft', 'POST',
                                       {'record': supplier_record('R-SRV-WRONGPATH'),
                                        'revision': 0})
        self.assertEqual(status, 422, data)
        self.assertIn('record_type_mismatch', data['error'])
        self.assertNotIn('R-SRV-WRONGPATH', self.ids('/api/ai/supplier-requests?limit=200'))
        # A detail/history read of the other register is a 404 naming the mismatch.
        status, data = self.owner_call('/api/ai/central/supplier/history/R-RFQ-1')
        self.assertEqual(status, 404, data)
        self.assertIn('record_type_mismatch', data['error'])
        status, data = self.call('/api/ai/supplier-requests/R-RFQ-1')
        self.assertEqual(status, 404, data)
        self.assertIn('record_type_mismatch', data['error'])

    # ------------------------------------------------------------------ 2. the round trip
    def test_20_create_update_round_trip_keeps_the_supplier_fields(self):
        record = supplier_record('R-SRV-TRIP', 'made-eg')
        status, created = self.call('/api/ai/supplier-requests', 'POST',
                                    {'record': record, 'revision': 0})
        self.assertEqual(status, 201, created)
        self.assertEqual(created['revision'], 1)
        self.assertEqual(created['status'], 'pending_review')
        self.assertEqual(created['record']['request_type'], 'supplier_request')
        self.assertTrue(created['record']['reference'].startswith('SR-'))
        for field in ('contact', 'email', 'phone', 'whatsapp', 'products', 'source_platform',
                      'received_at'):
            self.assertIn(field, created['record'])
        self.assertEqual(created['record']['contact']['en'], 'أحمد فتحي')

        status, edited = self.call('/api/ai/supplier-requests/R-SRV-TRIP', 'PATCH',
                                   {'record': {'contact': pair('منى سالم'),
                                               'phone': '+20 100 765 4321'},
                                    'revision': 1})
        self.assertEqual(status, 200, edited)
        self.assertEqual(edited['revision'], 2)
        self.assertEqual(edited['record']['contact']['en'], 'منى سالم')
        self.assertEqual(edited['record']['phone'], '+20 100 765 4321')
        # A patch is merged over the stored record: the fields it does not name survive.
        self.assertEqual(edited['record']['email'], 'ahmed@nile.example')
        self.assertEqual(edited['record']['products']['en'], 'أسمنت بورتلاندي')
        self.assertEqual(edited['record']['reference'], created['record']['reference'])

        status, detail = self.call('/api/ai/supplier-requests/R-SRV-TRIP')
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail['revision'], 2)
        self.assertEqual(detail['record']['contact']['en'], 'منى سالم')

        # The console's own save form posts `{record, revision}` to the collection.
        status, again = self.call('/api/ai/supplier-requests', 'POST',
                                  {'record': {**detail['record'], 'title': pair('عنوان محدث')},
                                   'revision': 2})
        self.assertEqual(status, 200, again)
        self.assertEqual(again['revision'], 3)
        self.assertEqual(again['record']['title']['en'], 'عنوان محدث')
        # Every mutation names the operation and the service identity in the audit trail.
        rows = [row for row in self.audit_rows('supplier_request.update')
                if row['client'] == SERVICE_ID and 'R-SRV-TRIP' in row['detail']]
        self.assertTrue(rows)
        self.assertEqual(rows[0]['scope'], 'rfq.update')
        self.assertTrue([row for row in self.audit_rows('supplier_request.create')
                         if row['client'] == SERVICE_ID and 'R-SRV-TRIP' in row['detail']])

    def test_21_a_missing_mandatory_field_is_the_named_4xx(self):
        # `products` is the field the dashboard also flags as products_required: an empty
        # pair is the "missing" case, and it is refused by its own name.
        record = supplier_record('R-SRV-NOPROD', products={'ar': '', 'en': ''})
        status, data = self.call('/api/ai/supplier-requests', 'POST',
                                 {'record': record, 'revision': 0})
        self.assertEqual(status, 422, data)
        self.assertIn('supplier_request_products_required', data['error'])
        # A field that is not even the right shape is refused as the pair it must be.
        record = supplier_record('R-SRV-NOPROD')
        record.pop('products')
        status, data = self.call('/api/ai/supplier-requests', 'POST',
                                 {'record': record, 'revision': 0})
        self.assertEqual(status, 422, data)
        self.assertIn('products', data['error'])
        # The contact person, and a malformed e-mail, are refused by their own names too.
        record = supplier_record('R-SRV-NOCONTACT', contact={'ar': '', 'en': ''})
        status, data = self.call('/api/ai/supplier-requests', 'POST',
                                 {'record': record, 'revision': 0})
        self.assertEqual(status, 422, data)
        self.assertIn('supplier_request_contact_required', data['error'])
        record = supplier_record('R-SRV-NOEMAIL', email='')
        status, data = self.call('/api/ai/supplier-requests', 'POST',
                                 {'record': record, 'revision': 0})
        self.assertEqual(status, 422, data)
        self.assertIn('supplier_request_email_required', data['error'])
        record = supplier_record('R-SRV-BADMAIL', email='not-an-address')
        status, data = self.call('/api/ai/supplier-requests', 'POST',
                                 {'record': record, 'revision': 0})
        self.assertEqual(status, 422, data)
        self.assertIn('invalid_supplier_request_email', data['error'])
        # Nothing was stored by any of the refused calls.
        listed = self.ids('/api/ai/supplier-requests?limit=200')
        for ident in ('R-SRV-NOPROD', 'R-SRV-NOCONTACT', 'R-SRV-NOEMAIL', 'R-SRV-BADMAIL'):
            self.assertNotIn(ident, listed)
        # A malformed envelope is refused before the record is looked at.
        self.assertEqual(self.call('/api/ai/supplier-requests', 'POST',
                                   {'record': 'not-an-object', 'revision': 0})[0], 422)
        self.assertEqual(self.call('/api/ai/supplier-requests', 'POST',
                                   {'record': supplier_record('R-SRV-NOREV'),
                                    'revision': -1})[0], 422)

    # ------------------------------------------------------------------ 3. authority
    def test_30_a_narrowed_credential_gets_403_naming_the_scope(self):
        self.grant(['rfq.read'])
        # Read is granted, so the listing answers ...
        self.assertEqual(self.call('/api/ai/supplier-requests')[0], 200)
        # ... and every write names exactly the scope it lacks.
        status, data = self.call('/api/ai/supplier-requests', 'POST',
                                 {'record': supplier_record('R-SRV-NOSCOPE'), 'revision': 0})
        self.assertEqual(status, 403, data)
        self.assertIn('Missing scope rfq.create', data['error'])
        status, data = self.call('/api/ai/supplier-requests/R-SRV-1', 'PATCH',
                                 {'record': {'contact': pair('x')}, 'revision': 1})
        self.assertEqual(status, 403, data)
        self.assertIn('Missing scope rfq.update', data['error'])
        status, data = self.call('/api/ai/supplier-requests/R-SRV-1', 'DELETE')
        self.assertEqual(status, 403, data)
        self.assertIn('Missing scope rfq.delete', data['error'])
        status, data = self.call('/api/ai/supplier-requests/R-SRV-1/publish', 'POST', {})
        self.assertEqual(status, 403, data)
        self.assertIn('Missing scope rfq.publish', data['error'])
        status, data = self.call('/api/ai/supplier-requests/R-SRV-1/approve', 'POST',
                                 {'revision': 1, 'targets': ['made-eg']})
        self.assertEqual(status, 403, data)
        self.assertIn('Missing scope rfq.approve', data['error'])

    def test_31_a_platform_outside_the_grant_is_403(self):
        self.grant(None, platforms=['made-ae'])
        status, data = self.call('/api/ai/supplier-requests?platform=made-eg')
        self.assertEqual(status, 403, data)
        self.assertIn('platform_denied', data['error'])
        self.assertIn('made-eg', data['error'])
        # A tenant-wide listing shows only the granted register and says nothing about the rest.
        data = self.listed('/api/ai/supplier-requests?limit=200')
        self.assertTrue(data['items'])
        for item in data['items']:
            self.assertEqual(item['record']['reporting']['platformId'], 'made-ae')
        status, data = self.call('/api/ai/supplier-requests/R-SRV-1')
        self.assertEqual(status, 403, data)
        self.assertIn('platform_denied', data['error'])
        # An unresolvable platform is the vocabulary's own 422, before any grant decision.
        self.assertEqual(self.call('/api/ai/supplier-requests?platform=not-a-platform')[0], 422)

    def test_32_delete_owes_an_approval_and_the_service_cannot_fill_it(self):
        status, created = self.call('/api/ai/supplier-requests', 'POST',
                                    {'record': supplier_record('R-SRV-DEL', 'made-eg'),
                                     'revision': 0})
        self.assertEqual(status, 201, created)
        status, data = self.call('/api/ai/supplier-requests/R-SRV-DEL', 'DELETE')
        self.assertEqual(status, 428, data)
        self.assertIn('approval_required', data['error'])
        self.assertTrue(data['approval_required'])
        self.assertEqual(data['tool'], 'supplier_request_delete')
        self.assertEqual(data['target'], 'R-SRV-DEL')
        self.assertEqual(data['scope'], 'rfq.delete')
        self.assertTrue(data['approvable_from_console'])
        # The binding is computed by the bridge, from the params the operation will use.
        self.assertEqual(data['params_digest'],
                         params_digest('supplier_request_delete', 'R-SRV-DEL',
                                       {'id': 'R-SRV-DEL'}))
        self.assertEqual(self.stored('R-SRV-DEL')['record']['collection'], 'active')

        # The identity that needs the approval can never file it.
        spent = self.file_approval('supplier_request_delete', 'R-SRV-DEL', {'id': 'R-SRV-DEL'})
        self.assertEqual(spent[0], 201, spent[1])
        self.assertTrue(spent[1]['approved'])
        refused = self.anon.post('/api/ai/owner/approvals',
                                 headers={'x-owner-service-key': SERVICE_KEY})
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertIn('owner_approval_service_refused', refused.json()['error'])

        status, data = self.call('/api/ai/supplier-requests/R-SRV-DEL', 'DELETE')
        self.assertEqual(status, 200, data)
        self.assertTrue(data['deleted'])
        self.assertEqual(data['collection'], 'archived')
        self.assertEqual(self.stored('R-SRV-DEL')['record']['collection'], 'archived')
        # The soft delete leaves the default register and stays findable under `archived`.
        self.assertNotIn('R-SRV-DEL', self.ids('/api/ai/supplier-requests?limit=200'))
        self.assertIn('R-SRV-DEL',
                      self.ids('/api/ai/supplier-requests?limit=200&collection=archived'))
        # The approval was spent: a replay is the same 428, not a second deletion.
        self.assertEqual(self.call('/api/ai/supplier-requests/R-SRV-DEL', 'DELETE')[0], 428)
        rows = [row for row in self.audit_rows('supplier_request.delete')
                if row['client'] == SERVICE_ID and 'R-SRV-DEL' in row['detail']]
        self.assertTrue(rows)
        self.assertEqual(rows[0]['scope'], 'rfq.delete')

        # Restoring is the counterpart, with its own approval.
        status, data = self.call('/api/ai/supplier-requests/R-SRV-DEL/restore', 'POST', {})
        self.assertEqual(status, 428, data)
        self.assertEqual(data['tool'], 'supplier_request_restore')
        filed = self.file_approval('supplier_request_restore', 'R-SRV-DEL', {'id': 'R-SRV-DEL'})
        self.assertEqual(filed[0], 201, filed[1])
        status, data = self.call('/api/ai/supplier-requests/R-SRV-DEL/restore', 'POST', {})
        self.assertEqual(status, 200, data)
        self.assertTrue(data['restored'])
        self.assertEqual(self.stored('R-SRV-DEL')['record']['collection'], 'active')
        self.assertTrue([row for row in self.audit_rows('supplier_request.restore')
                         if row['client'] == SERVICE_ID])

    def test_33_publishing_needs_the_platform_capability_and_names_it(self):
        # `made-sa` declares publish/unpublish but not `supplier_requests`.
        status, created = self.call('/api/ai/supplier-requests', 'POST',
                                    {'record': supplier_record('R-SRV-SA', 'made-sa'),
                                     'revision': 0})
        self.assertEqual(status, 201, created)
        self.grant(['rfq.read', 'rfq.approve', 'rfq.publish'])
        status, approved = self.call('/api/ai/supplier-requests/R-SRV-SA/approve', 'POST',
                                     {'revision': 1, 'targets': ['made-sa']})
        self.assertEqual(status, 200, approved)
        self.assertEqual(approved['status'], 'approved')
        status, data = self.call('/api/ai/supplier-requests/R-SRV-SA/publish', 'POST', {})
        self.assertEqual(status, 422, data)
        self.assertIn('publish_capability_missing', data['error'])
        self.assertIn('made-sa', data['error'])
        self.assertIn('supplier_requests', data['error'])
        # The refusal happens before the owner's approval is peeked at or spent: a supplier
        # request is never quietly published as an RFQ.
        self.assertFalse([row for row in self.audit_rows('supplier_request.publish')])

    def test_34_publish_on_a_capable_platform_owes_the_owner_approval(self):
        status, created = self.call('/api/ai/supplier-requests', 'POST',
                                    {'record': supplier_record('R-SRV-PUB', 'made-eg'),
                                     'revision': 0})
        self.assertEqual(status, 201, created)
        self.grant(['rfq.read', 'rfq.approve', 'rfq.publish', 'rfq.unpublish'])
        status, approved = self.call('/api/ai/supplier-requests/R-SRV-PUB/approve', 'POST',
                                     {'revision': 1, 'targets': ['made-eg']})
        self.assertEqual(status, 200, approved)
        status, data = self.call('/api/ai/supplier-requests/R-SRV-PUB/publish', 'POST', {})
        # The platform declares the capability, so the refusal is the missing owner approval -
        # and the message names the supplier publication, not the RFQ one.
        self.assertEqual(status, 428, data)
        self.assertIn('approval_required', data['error'])
        self.assertIn('supplier_request_publish', data['error'])
        self.assertIn('R-SRV-PUB', data['error'])
        # Unpublishing on a capable platform is the same gate.
        status, data = self.call('/api/ai/supplier-requests/R-SRV-PUB/unpublish', 'POST', {})
        self.assertEqual(status, 428, data)
        self.assertIn('supplier_request_unpublish', data['error'])

    # ------------------------------------------------------------------ 4. paging, filters
    def test_40_pages_do_not_overlap(self):
        for index in range(5):
            status, created = self.call('/api/ai/supplier-requests', 'POST',
                                        {'record': supplier_record(
                                            f'R-SRV-PAGE-{index}', 'made-eg',
                                            title=pair('PAGED supply offer'),
                                            sector=pair('Paging')),
                                         'revision': 0})
            self.assertEqual(status, 201, created)
        first = self.listed('/api/ai/supplier-requests?q=PAGED&limit=2&offset=0')
        second = self.listed('/api/ai/supplier-requests?q=PAGED&limit=2&offset=2')
        third = self.listed('/api/ai/supplier-requests?q=PAGED&limit=2&offset=4')
        beyond = self.listed('/api/ai/supplier-requests?q=PAGED&limit=2&offset=6')
        self.assertEqual(first['total'], 5)
        self.assertEqual(second['total'], 5)
        self.assertEqual(third['total'], 5)
        self.assertEqual(beyond['total'], 5)
        self.assertEqual((len(first['items']), len(second['items']), len(third['items'])),
                         (2, 2, 1))
        self.assertEqual(beyond['items'], [])
        self.assertFalse(first['items'] and second['items']
                         and ({i['id'] for i in first['items']}
                              & {i['id'] for i in second['items']}))
        self.assertFalse(({i['id'] for i in second['items']}
                          & {i['id'] for i in third['items']}))
        self.assertEqual(first['page'], 1)
        self.assertEqual(second['page'], 2)
        self.assertTrue(first['has_more'])
        self.assertFalse(third['has_more'])
        # The window is echoed, so a dashboard can page without guessing.
        self.assertEqual((second['limit'], second['offset']), (2, 2))
        self.assertEqual(self.call('/api/ai/supplier-requests?limit=abc')[0], 422)
        self.assertEqual(self.call('/api/ai/supplier-requests?limit=0')[0], 422)
        self.assertEqual(self.call('/api/ai/supplier-requests?offset=-1')[0], 422)
        self.assertEqual(self.listed('/api/ai/supplier-requests?limit=9999')['limit'], 200)

    def test_41_filters_narrow_the_total(self):
        baseline = self.listed('/api/ai/supplier-requests?q=PAGED&limit=200')
        self.assertEqual(baseline['total'], 5)
        by_platform = self.listed('/api/ai/supplier-requests?q=PAGED&platform=made-eg')
        self.assertEqual(by_platform['total'], 5)
        other = self.listed('/api/ai/supplier-requests?q=PAGED&platform=made-ae')
        self.assertEqual(other['total'], 0)
        by_sector = self.listed('/api/ai/supplier-requests?q=PAGED&sector=Paging')
        self.assertEqual(by_sector['total'], 5)
        none = self.listed('/api/ai/supplier-requests?q=PAGED&sector=Logistics')
        self.assertEqual(none['total'], 0)
        # The stored state, not a body field, decides `status`.
        self.assertEqual(self.listed('/api/ai/supplier-requests?q=PAGED&status=pending_review')
                         ['total'], 5)
        self.assertEqual(self.listed('/api/ai/supplier-requests?q=PAGED&status=approved')
                         ['total'], 0)
        # A phrase that only one record carries narrows to it, by a supplier field too.
        one = self.listed('/api/ai/supplier-requests?q=ahmed@nile.example&limit=200')
        self.assertGreaterEqual(one['total'], 1)
        self.assertTrue(all('R-SRV' in item['id'] for item in one['items']))
        self.assertEqual(self.listed('/api/ai/supplier-requests?q=nothing-matches-this')
                         ['total'], 0)
        # A date bound is the stored updated_at, and a malformed one is a named 422.
        self.assertEqual(self.call('/api/ai/supplier-requests?from=nonsense')[0], 422)
        self.assertEqual(self.call('/api/ai/supplier-requests?collection=nonsense')[0], 422)

    # ------------------------------------------------------------------ 5. the owner twin
    def test_50_owner_session_twin_answers_the_same_shape(self):
        record = supplier_record('R-SRV-OWNER', 'made-eg')
        status, created = self.owner_call('/api/ai/central/supplier/draft', 'POST',
                                          {'record': record, 'revision': 0})
        self.assertEqual(status, 200, created)
        self.assertEqual(created['revision'], 1)
        self.assertTrue(created['record']['reference'].startswith('SR-'))
        listed = self.owner_call('/api/ai/central/supplier/requests?q=OWNER&limit=50')
        self.assertEqual(listed[0], 200)
        self.assertEqual([item['id'] for item in listed[1]['items']], ['R-SRV-OWNER'])
        self.assertEqual(listed[1]['total'], 1)
        history = self.owner_call('/api/ai/central/supplier/history/R-SRV-OWNER')
        self.assertEqual(history[0], 200)
        self.assertTrue(history[1]['items'])
        status, before = self.owner_call('/api/ai/central/supplier/dispatch', 'POST',
                                          {'id': 'R-SRV-OWNER', 'revision': 1})
        self.assertEqual(status, 409, before)
        self.assertIn('owner-approved', before['error'])
        # Review is the RFQ review, on this register: the exact revision is approved.
        status, reviewed = self.owner_call('/api/ai/central/supplier/review', 'POST',
                                           {'items': [{'id': 'R-SRV-OWNER', 'revision': 1}],
                                            'targets': ['made-eg'], 'decision': 'approve'})
        self.assertEqual(status, 200, reviewed)
        self.assertEqual(reviewed['items'][0]['status'], 'approved')
        # Dispatch executes the stored, approved revision. No connector is registered in this
        # build, so the delivery record says so instead of inventing a publication.
        status, dispatched = self.owner_call('/api/ai/central/supplier/dispatch', 'POST',
                                             {'id': 'R-SRV-OWNER', 'revision': 1})
        self.assertEqual(status, 200, dispatched)
        self.assertEqual(dispatched['delivery'][0]['status'], 'not_connected')
        self.assertFalse(dispatched['delivery'][0]['published'])
        # The twin refuses the other register by name on every verb that names a record.
        status, data = self.owner_call('/api/ai/central/supplier/review', 'POST',
                                       {'items': [{'id': 'R-RFQ-1', 'revision': 1}],
                                        'targets': ['made-eg'], 'decision': 'approve'})
        self.assertEqual(status, 404, data)
        self.assertIn('record_type_mismatch', data['error'])

    def test_51_writes_require_the_review_origin_header(self):
        """The twin inherits the RFQ routes' transport protection, it does not relax it."""
        response = self.http.post('/api/ai/central/supplier/draft',
                                  json={'record': supplier_record('R-SRV-NOCSRF'), 'revision': 0})
        self.assertEqual(response.status_code, 403, response.text)
        self.assertIn('Owner Origin and review header required', response.text)
        self.assertNotIn('R-SRV-NOCSRF', self.ids('/api/ai/supplier-requests?limit=200'))
        # A service credential with no key is not a session either.
        self.assertEqual(self.anon.get('/api/ai/central/supplier/requests').status_code, 401)

    def test_52_events_twin_is_registered_and_register_scoped(self):
        """The supplier dashboard polls `/central/supplier/events` beside its list.

        A missing route answered 404, the page's paired Promise.all rejected, and the register
        rendered empty (and exported header-only workbooks) even though `/requests` returned
        rows. Measured on the real app: 200 with this register's events only; no anonymous read.
        """
        self.assertEqual(self.anon.get('/api/ai/central/supplier/events').status_code, 401)
        status, events = self.owner_call('/api/ai/central/supplier/events')
        self.assertEqual(status, 200, events)
        ids = {item['id'] for item in events['items']}
        self.assertIn('R-SRV-1', ids)
        self.assertNotIn('R-RFQ-1', ids)

    def test_53_ui_nested_supplier_block_is_lifted_and_updated(self):
        """The dashboard form posts a nested `supplier` block; the stored contract is flat.

        This is the actual save path of the supplier form: the block must be accepted and lifted
        (nested values win over the flat fields of the revision it was opened from), never stored
        as a block, and a second save through the same shape must update the flat fields.
        """
        record = supplier_record('R-SRV-UI', 'made-eg')
        record['company'] = pair('UI Co')
        record['supplier'] = {
            'company': 'UI Co', 'contactPerson': 'UI Person', 'email': 'ui@x.example',
            'phone': '+20 100 000 0000', 'whatsapp': '+20 100 000 0001', 'country': 'Egypt', 'website': '',
            'products': 'UI products', 'relatedRfq': 'R-RFQ-1'}
        # stale flat values as a loaded record would carry them: the form's nested values must win.
        record['contact'] = pair('Old Person')
        record['email'] = 'old@x.example'
        status, created = self.owner_call('/api/ai/central/supplier/draft', 'POST',
                                          {'record': record, 'revision': 0})
        self.assertEqual(status, 200, created)
        self.assertNotIn('supplier', created['record'])
        self.assertEqual(created['record']['contact'], pair('UI Person'))
        self.assertEqual(created['record']['email'], 'ui@x.example')
        self.assertEqual(created['record']['location'], pair('Egypt'))
        self.assertEqual(created['record']['products'], pair('UI products'))
        self.assertEqual(created['record']['related_rfq'], 'R-RFQ-1')
        # second save through the same UI shape (edit contact + email)
        edit = dict(created['record'])
        edit['supplier'] = {**record['supplier'], 'contactPerson': 'UI Person 2',
                            'email': 'ui2@x.example', 'products': 'UI products 2'}
        status, updated = self.owner_call('/api/ai/central/supplier/draft', 'POST',
                                          {'record': edit, 'revision': 1})
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(updated['record']['contact'], pair('UI Person 2'))
        self.assertEqual(updated['record']['email'], 'ui2@x.example')
        self.assertEqual(updated['record']['products'], pair('UI products 2'))
        listed = self.owner_call('/api/ai/central/supplier/requests?q=R-SRV-UI')
        self.assertEqual(listed[0], 200)
        self.assertEqual(listed[1]['items'][0]['record']['email'], 'ui2@x.example')

    # ------------------------------------------------------------------ 6. every route
    def test_60_every_route_is_answered(self):
        """One real call per route, with its measured status, so a 404 cannot hide here."""
        measured = {}
        denial = self.anon.get('/api/ai/supplier-requests')
        measured['GET /api/ai/supplier-requests (no credential)'] = denial.status_code
        # Without the service credential the path is not a service route at all: the owner
        # session gate refuses it, which is what "no second authority" means here.
        self.assertEqual(denial.status_code, 401)

        self.grant(['rfq.read', 'rfq.create', 'rfq.update', 'rfq.delete', 'rfq.restore',
                    'rfq.approve', 'rfq.publish', 'rfq.unpublish'])
        steps = (
            ('GET', '/api/ai/supplier-requests', None, 200),
            ('POST', '/api/ai/supplier-requests',
             {'record': supplier_record('R-SRV-EVERY', 'made-eg'), 'revision': 0}, 201),
            ('GET', '/api/ai/supplier-requests/R-SRV-EVERY', None, 200),
            ('PATCH', '/api/ai/supplier-requests/R-SRV-EVERY',
             {'record': {'contact': pair('قناة قياس')}, 'revision': 1}, 200),
            ('POST', '/api/ai/supplier-requests/R-SRV-EVERY/approve',
             {'revision': 2, 'targets': ['made-eg']}, 200),
            ('POST', '/api/ai/supplier-requests/R-SRV-EVERY/publish', {}, 428),
            ('POST', '/api/ai/supplier-requests/R-SRV-EVERY/unpublish', {}, 428),
            ('DELETE', '/api/ai/supplier-requests/R-SRV-EVERY', None, 428),
            ('POST', '/api/ai/supplier-requests/R-SRV-EVERY/restore', {}, 428),
        )
        for method, path, body, expected in steps:
            status, data = self.call(path, method, body)
            measured[f'{method} {path}'] = status
            self.assertEqual(status, expected, f'{method} {path}: {data}')
        # An action the family does not publish is a 404 from the route table, not a 405.
        self.assertEqual(self.call('/api/ai/supplier-requests/R-SRV-EVERY/cancel', 'POST', {})
                         [0], 404)
        # Every route in the table answered something other than "no route".
        for method, template, _ in SERVICE_ROUTE_TABLE:
            hit = [key for key in measured if key.startswith(f'{method} {template.split("{id}")[0]}')]
            self.assertTrue(hit, f'{method} {template} was never answered')
        self.assertIn('GET /api/ai/supplier-requests', measured)
        print('measured statuses:', json.dumps(measured, indent=2, sort_keys=True))

        # ---- the owner-session twin family, one real call per route ---------------------
        owner_measured = {}
        status, created = self.owner_call('/api/ai/central/supplier/draft', 'POST',
                                          {'record': supplier_record('R-SRV-MEASURE', 'made-eg'),
                                           'revision': 0})
        owner_measured['POST /api/ai/central/supplier/draft'] = status
        self.assertEqual(status, 200, created)
        status, listed = self.owner_call('/api/ai/central/supplier/requests?q=MEASURE')
        owner_measured['GET /api/ai/central/supplier/requests'] = status
        self.assertEqual(status, 200, listed)
        self.assertEqual([item['id'] for item in listed['items']], ['R-SRV-MEASURE'])
        status, history = self.owner_call('/api/ai/central/supplier/history/R-SRV-MEASURE')
        owner_measured['GET /api/ai/central/supplier/history/{id}'] = status
        self.assertEqual(status, 200, history)
        status, events = self.owner_call('/api/ai/central/supplier/events')
        owner_measured['GET /api/ai/central/supplier/events'] = status
        self.assertEqual(status, 200, events)
        self.assertIn('R-SRV-MEASURE', {item['id'] for item in events['items']})
        status, reviewed = self.owner_call('/api/ai/central/supplier/review', 'POST',
                                           {'items': [{'id': 'R-SRV-MEASURE', 'revision': 1}],
                                            'targets': ['made-eg'], 'decision': 'approve'})
        owner_measured['POST /api/ai/central/supplier/review'] = status
        self.assertEqual(status, 200, reviewed)
        status, dispatched = self.owner_call('/api/ai/central/supplier/dispatch', 'POST',
                                             {'id': 'R-SRV-MEASURE', 'revision': 1})
        owner_measured['POST /api/ai/central/supplier/dispatch'] = status
        self.assertEqual(status, 200, dispatched)
        print('measured owner-family statuses:', json.dumps(owner_measured, indent=2,
                                                           sort_keys=True))


if __name__ == '__main__':
    unittest.main()
