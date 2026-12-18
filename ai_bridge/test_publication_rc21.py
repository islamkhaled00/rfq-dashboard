"""RC.2.1 S2: publication writes its provenance back, and a supplier approval names the record.

Three measured defects from the packaged acceptance, each closed at the bridge rather than worked
around in the harness:

* **G1 — provenance was never written back.** A successful publication left the stored record's
  ``delivery[]`` empty, so the acceptance had to seed the entry from the test to see a published
  link. Every publication (RFQ *and* supplier request) now records the per-platform entry the
  connector's own answer describes: ``platformId``, ``externalId``/``url``/``publishedAt`` only
  when the connector returned them, its ``status`` verbatim, the stored ``revision``, and the
  failure text on a failure. A pending (asynchronous) answer stays pending.
* **G2 — a supplier publication approval could not be filed.** ``supplier_request_publish`` and
  ``supplier_request_unpublish`` were sensitive operations with no normaliser, so the 428 the
  route answered described an intent the console could not approve anywhere: the tool was
  unreachable through the console. The approval is now built by the bridge from the **stored**
  record (id, category, platform, operation, content-revision digest, attachment digests), and
  the negative cases below show a changed content, a substituted platform, a substituted record
  and a replay each refuse *before* any transport, spending nothing.
* **G3 — the shipped mock connector served only ``/v1/rfqs``.** It now implements the same
  contract for ``/v1/supplier-requests``, records the payload it received, and the test compares
  it field-for-field with the payload the owner approved.

The app is the real one over loopback (``create_app`` on uvicorn), with two in-process instances
of the shipped mock connector registered as fixture platforms through the development switch that
``netguard`` refuses in production. All data is synthetic; the only network is loopback to the
connectors this test started.
"""
import json
import os
import socket
import sqlite3
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx2

from ai_bridge import backup_api
from ai_bridge.approvals import params_digest
from ai_bridge.backup_api import APPROVABLE_TOOLS, OwnerApprovals
from ai_bridge.connectors import PENDING_PUBLICATION_STATUSES
from ai_bridge.server import TOOLS, TOOL_SCOPES
from ai_bridge.test_rc1_binding import BridgeCase, load_module, record as rfq_record

ROOT = Path(__file__).resolve().parents[1]
MOCK_CONNECTOR = ROOT / 'engineer' / 'mock_connector' / 'server.py'
MOCK_TOKEN = 'dev-token-not-a-secret'
SERVICE_KEY = 'svc_' + os.urandom(18).hex()
APPROVAL_KEY = 'apr_' + os.urandom(18).hex()
ENV_KEYS = ('OWNER_SERVICE_KEY', 'OWNER_APPROVAL_KEY', 'APP_ENV', 'RFQ_ENV',
            'RFQ_PUBLICATION_DEV_PORTS', 'RFQ_PUBLICATION_DEV_TOKEN')


def pair(text):
    return {'ar': text, 'en': text}


def supplier_record(ident, target='made-eg', **overrides):
    """One complete supplier request: the RFQ skeleton plus the fields an offer carries."""
    value = {
        'id': ident, 'request_type': 'supplier_request',
        'title': pair('عرض توريد أسمنت'), 'company': pair('شركة النيل للمواد'),
        'contact': pair('أحمد فتحي'), 'sector': pair('إنشاءات'),
        'description': pair('عرض أسمنت بورتلاندي'), 'products': pair('أسمنت بورتلاندي'),
        'location': pair('مصر'), 'email': 'ahmed@nile.example', 'phone': '+20 100 123 4567',
        'whatsapp': '+20 100 123 4567', 'website': 'https://nile.example',
        'source_platform': 'made-eg', 'received_at': '2026-05-01', 'attachments': [],
        'collection': 'active',
    }
    if target:
        value['reporting'] = {'platformId': target}
    value.update(overrides)
    return value


def closed_port():
    """A port nothing listens on: the transport failure case, with no fixture behind it."""
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class PublicationContractCase(BridgeCase):
    """A live bridge with the shipped mock connector registered as two fixture platforms."""

    TARGETS = ('made-eg', 'made-sa')
    #: The third platform points at a closed port: an exchange that breaks after the approval is
    #: spent. It declares the subject capability, so the refusal is the transport's, not a
    #: capability's.
    BROKEN = 'made-ae'

    @classmethod
    def prepare(cls):
        cls.env = {key: os.environ.get(key) for key in ENV_KEYS}
        cls.mocks, cls.servers = {}, {}
        for target in cls.TARGETS:
            module = load_module('rc21_mock_' + target.replace('-', '_'), MOCK_CONNECTOR)
            module.seed()
            httpd = ThreadingHTTPServer(('127.0.0.1', 0), module.Handler)
            cls.mocks[target] = module
            cls.servers[target] = (httpd, threading.Thread(target=httpd.serve_forever,
                                                           daemon=True))
            cls.servers[target][1].start()
        cls.broken_port = closed_port()
        os.environ['RFQ_PUBLICATION_DEV_PORTS'] = ','.join(
            [str(httpd.server_address[1]) for httpd, _ in cls.servers.values()]
            + [str(cls.broken_port)])
        os.environ['RFQ_PUBLICATION_DEV_TOKEN'] = MOCK_TOKEN
        os.environ['OWNER_SERVICE_KEY'] = SERVICE_KEY
        os.environ['OWNER_APPROVAL_KEY'] = APPROVAL_KEY
        # The console's service identity: the ``rfq.*`` family the supplier-request routes
        # declare, plus ``rfq.approve`` so the record's own revision can be approved exactly as
        # the console does. Nothing beyond that family is granted.
        os.environ['OWNER_SERVICE_SCOPES'] = ' '.join((
            'mcp.access', 'platforms.read', 'rfq.read', 'rfq.create', 'rfq.update',
            'rfq.approve', 'rfq.delete', 'rfq.restore', 'rfq.publish', 'rfq.unpublish',
            'audit.read'))
        os.environ['APP_ENV'] = 'development'
        os.environ.pop('RFQ_ENV', None)

    @classmethod
    def ready(cls):
        """Register the fixture platforms: one accepts supplier requests, one does not yet."""
        with cls.store.tx() as db:
            for target in cls.TARGETS:
                port = cls.servers[target][0].server_address[1]
                capabilities = ['publish', 'unpublish', 'read', 'create', 'approve']
                if target == 'made-eg':
                    capabilities.append('supplier_requests')
                db.execute('INSERT OR REPLACE INTO platforms VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                           (target, target, None, f'http://127.0.0.1:{port}', 'api_key',
                            json.dumps(capabilities), 1, 'never_tested', None, None,
                            '2026-01-01T00:00:00Z'))
            db.execute('INSERT OR REPLACE INTO platforms VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (cls.BROKEN, cls.BROKEN, None,
                        f'http://127.0.0.1:{cls.broken_port}', 'api_key',
                        json.dumps(['publish', 'unpublish', 'supplier_requests', 'read',
                                    'create', 'approve']),
                        1, 'never_tested', None, None, '2026-01-01T00:00:00Z'))
        cls.anon = httpx2.Client(base_url=cls.base, timeout=90)

    @classmethod
    def tearDownClass(cls):
        cls.anon.close()
        for httpd, thread in cls.servers.values():
            httpd.shutdown()
            httpd.server_close()
            thread.join(5)
        for key, value in cls.env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDownClass()

    # ------------------------------------------------------------------ connectors
    def mock(self, target, path, method='GET', body=None):
        data = None if body is None else json.dumps(body).encode('utf-8')
        request = urllib.request.Request(
            f'http://127.0.0.1:{self.servers[target][0].server_address[1]}{path}',
            data=data, method=method)
        request.add_header('content-type', 'application/json')
        request.add_header('authorization', 'Bearer ' + MOCK_TOKEN)
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b'{}')

    def publications(self, target, ident=None):
        """The connector's own log: what it was actually asked to publish."""
        items = self.mock(target, '/v1/publications')[1]['items']
        return [item for item in items if ident is None or item['rfq_id'] == ident]

    def connector_has_supplier_request(self, target, ident):
        """Give the platform the record it would already hold before any publication."""
        return self.mock(target, '/v1/supplier-requests', 'POST',
                         {'record': supplier_record(ident, target)})

    def behaviour(self, target, publish):
        return self.mock(target, '/v1/mock/behaviour', 'POST', {'publish': publish})

    # ------------------------------------------------------------------ store views
    def db(self):
        """A short-lived handle: on Windows a leaked one keeps the tmpdir undeletable."""
        return sqlite3.connect(str(Path(self.tmp.name) / 'rfq.sqlite3'))

    def stored_item(self, ident):
        db = self.db()
        try:
            row = db.execute('SELECT payload FROM central_drafts WHERE id=?', (ident,)).fetchone()
        finally:
            db.close()
        self.assertIsNotNone(row, f'{ident} is not a stored draft')
        return json.loads(row[0])

    def delivery_of(self, ident):
        return self.stored_item(ident).get('delivery') or []

    def approval_row(self, ident):
        db = self.db()
        try:
            row = db.execute('SELECT id, client_id, tool, target, params_hash, consumed, '
                             'approved_at FROM approvals WHERE id=?', (ident,)).fetchone()
        finally:
            db.close()
        self.assertIsNotNone(row, f'approval {ident} is not in the store')
        return dict(id=row[0], client_id=row[1], tool=row[2], target=row[3], params_hash=row[4],
                    consumed=bool(row[5]), approved_at=row[6])

    def approvals_for(self, tool, target):
        db = self.db()
        try:
            rows = db.execute('SELECT id, consumed FROM approvals WHERE tool=? AND target=? '
                              'ORDER BY created', (tool, target)).fetchall()
        finally:
            db.close()
        return [dict(id=row[0], consumed=bool(row[1])) for row in rows]

    # ------------------------------------------------------------------ bridge calls
    def svc(self, path, method='GET', body=None):
        """One console/service call: the credential the owner gateway presents."""
        headers = {'x-owner-service-key': SERVICE_KEY}
        content = None
        if body is not None:
            headers['content-type'] = 'application/json'
            content = json.dumps(body).encode('utf-8')
        response = self.anon.request(method, path, headers=headers, content=content)
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {'_text': response.text[:200]}

    def file_approval(self, tool, target, params, digest=None):
        """File exactly what the console files: a signed assertion, no service credential."""
        claims = {'tool': tool, 'target': target, 'params': params, 'decision': 'approve',
                  'via': 'owner-session', 'actor': 'rc21-publication-console'}
        if digest is not None:
            claims['params_digest'] = digest
        assertion = OwnerApprovals(APPROVAL_KEY).issue(claims)
        response = self.anon.post('/api/ai/owner/approvals',
                                  headers={'x-owner-approval': assertion})
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {'_text': response.text[:200]}

    def engineer_approval(self, tool, target):
        """An approval for the engineer bearer client the MCP tools run as."""
        requested = self.request_approval(tool, target)
        decided = self.http.post(f"/api/ai/approvals/{requested['id']}/decision",
                                 json={'decision': 'approve'}, headers=self.headers)
        self.assertEqual(decided.status_code, 200, decided.text)
        return requested

    # ------------------------------------------------------------------ the record
    def create_supplier_request(self, ident, target='made-eg', **overrides):
        status, body = self.svc('/api/ai/supplier-requests', 'POST',
                                {'record': supplier_record(ident, target, **overrides),
                                 'revision': 0})
        self.assertEqual(status, 201, body)
        self.assertEqual(body['revision'], 1)
        return body

    def approve_on_platform(self, ident, target='made-eg'):
        status, body = self.svc(f'/api/ai/supplier-requests/{ident}/approve', 'POST',
                                {'revision': 1, 'targets': [target]})
        self.assertEqual(status, 200, body)
        return body

    def publish_supplier_request(self, ident):
        return self.svc(f'/api/ai/supplier-requests/{ident}/publish', 'POST', {})

    def approval_requirement(self, ident):
        """The structured 428 the console acts on: it names the intent, not a paraphrase."""
        status, body = self.publish_supplier_request(ident)
        self.assertEqual(status, 428, body)
        self.assertTrue(body.get('approval_required'), body)
        return body


class PublicationProvenanceTests(PublicationContractCase):
    """G1: the record itself says where it went, for both record types."""

    def test_01_a_supplier_publication_records_what_the_connector_answered(self):
        self.create_supplier_request('SRV-PROV-1')
        self.approve_on_platform('SRV-PROV-1')
        requirement = self.approval_requirement('SRV-PROV-1')
        self.assertEqual(requirement['tool'], 'supplier_request_publish')
        self.assertEqual(requirement['target'], 'SRV-PROV-1')
        self.assertEqual(requirement['params']['request_type'], 'supplier_request')
        self.assertEqual(requirement['params']['operation'], 'publish')
        self.assertEqual(requirement['params']['platform'], 'made-eg')
        self.assertEqual(requirement['params_digest'],
                         params_digest('supplier_request_publish', 'SRV-PROV-1',
                                       requirement['params']))
        self.assertTrue(requirement['approvable_from_console'])
        self.assertEqual(requirement['scope'], 'rfq.publish')
        # Nothing reached the connector while no approval existed.
        self.assertEqual(self.publications('made-eg', 'SRV-PROV-1'), [])

        filed = self.file_approval('supplier_request_publish', 'SRV-PROV-1',
                                   requirement['params'], requirement['params_digest'])
        self.assertEqual(filed[0], 201, filed[1])
        self.assertTrue(filed[1]['approved'], filed[1])
        self.connector_has_supplier_request('made-eg', 'SRV-PROV-1')

        status, result = self.publish_supplier_request('SRV-PROV-1')
        self.assertEqual(status, 200, result)
        self.assertEqual(result['platform'], 'made-eg')
        self.assertEqual(result['approval_id'], filed[1]['id'])
        self.assertEqual(result['intent'], requirement['params'])
        self.assertEqual(result['response_status'], 202)

        entries = self.delivery_of('SRV-PROV-1')
        self.assertEqual(len(entries), 1, entries)
        published_at = result['response']['published_at']
        self.assertEqual(entries[0], {
            'platformId': 'made-eg', 'status': 'published', 'revision': 1, 'published': True,
            'externalId': 'SRV-PROV-1',
            'url': 'https://mock.invalid/supplier-request/SRV-PROV-1',
            'publishedAt': published_at})
        # The approval was spent by the attempt, and the record still names its revision.
        self.assertTrue(self.approval_row(filed[1]['id'])['consumed'])
        self.assertEqual(self.approval_row(filed[1]['id'])['params_hash'],
                         requirement['params_digest'])
        self.assertEqual(self.stored_item('SRV-PROV-1')['revision'], 1)
        # The console now reads the link from the record, not from a test seed.
        listed = self.svc('/api/ai/supplier-requests/SRV-PROV-1')[1]
        self.assertEqual(listed['delivery'], entries)

    def test_02_an_rfq_publication_records_its_provenance_too(self):
        """The same write-back on the original record type: one code path, not a special case."""
        self.make_rfq('RC21-RFQ-PROV', 'made-eg')
        self.mock('made-eg', '/v1/rfqs', 'POST', {'record': rfq_record('RC21-RFQ-PROV', 'made-eg')})
        self.mock('made-eg', '/v1/rfqs/RC21-RFQ-PROV/approve', 'POST', {'revision': 1})
        approved = self.approve('publish_rfq', 'RC21-RFQ-PROV')
        self.assertEqual(approved['request_type'], 'rfq')
        result = self.mcp('publish_rfq', {'record': rfq_record('RC21-RFQ-PROV', 'made-eg')},
                          expect='ok')
        body = json.loads(self.text(result))
        self.assertEqual(body['outcome'], 'accepted', body)
        entries = self.delivery_of('RC21-RFQ-PROV')
        self.assertEqual(len(entries), 1, entries)
        self.assertEqual(entries[0], {
            'platformId': 'made-eg', 'status': 'published', 'revision': 1, 'published': True,
            'externalId': 'RC21-RFQ-PROV', 'url': 'https://mock.invalid/rfq/RC21-RFQ-PROV',
            'publishedAt': body['response']['published_at']})
        # The connector received the collection the record's category names.
        received = self.publications('made-eg', 'RC21-RFQ-PROV')
        self.assertEqual(len(received), 1, received)
        self.assertEqual(received[0]['collection'], 'rfqs')
        spent = self.approvals_for('publish_rfq', 'RC21-RFQ-PROV')
        self.assertEqual([row['consumed'] for row in spent], [True])

    def test_03_unpublishing_replaces_the_entry_and_keeps_the_status_verbatim(self):
        self.create_supplier_request('SRV-PROV-2')
        self.approve_on_platform('SRV-PROV-2')
        requirement = self.approval_requirement('SRV-PROV-2')
        self.file_approval('supplier_request_publish', 'SRV-PROV-2', requirement['params'],
                           requirement['params_digest'])
        self.connector_has_supplier_request('made-eg', 'SRV-PROV-2')
        self.assertEqual(self.publish_supplier_request('SRV-PROV-2')[0], 200)

        status, withdrawn = self.svc('/api/ai/supplier-requests/SRV-PROV-2/unpublish', 'POST', {})
        self.assertEqual(status, 428, withdrawn)
        self.assertEqual(withdrawn['tool'], 'supplier_request_unpublish')
        self.assertEqual(withdrawn['params']['operation'], 'unpublish')
        filed = self.file_approval('supplier_request_unpublish', 'SRV-PROV-2',
                                   withdrawn['params'], withdrawn['params_digest'])
        self.assertEqual(filed[0], 201, filed[1])
        status, result = self.svc('/api/ai/supplier-requests/SRV-PROV-2/unpublish', 'POST', {})
        self.assertEqual(status, 200, result)
        self.assertEqual(result['response_status'], 200)

        entries = self.delivery_of('SRV-PROV-2')
        self.assertEqual(len(entries), 1, 'one entry per platform, not one per attempt')
        self.assertTrue(self.approval_row(filed[1]['id'])['consumed'])
        # The platform's own word, and no url it did not return for the withdrawn state.
        self.assertEqual(entries[0], {'platformId': 'made-eg', 'status': 'unpublished',
                                      'revision': 1, 'published': False,
                                      'externalId': 'SRV-PROV-2'})
        self.assertNotIn('url', entries[0])
        self.assertNotIn('publishedAt', entries[0])

    def test_04_an_asynchronous_answer_stays_pending(self):
        self.create_supplier_request('SRV-PROV-3')
        self.approve_on_platform('SRV-PROV-3')
        requirement = self.approval_requirement('SRV-PROV-3')
        self.file_approval('supplier_request_publish', 'SRV-PROV-3', requirement['params'],
                           requirement['params_digest'])
        self.connector_has_supplier_request('made-eg', 'SRV-PROV-3')
        self.behaviour('made-eg', 'pending')
        try:
            status, result = self.publish_supplier_request('SRV-PROV-3')
        finally:
            self.behaviour('made-eg', 'published')
        self.assertEqual(status, 200, result)
        self.assertEqual(result['response_status'], 202)
        self.assertIn(result['response']['status'], PENDING_PUBLICATION_STATUSES)
        entries = self.delivery_of('SRV-PROV-3')
        self.assertEqual(entries[0]['status'], 'pending')
        self.assertFalse(entries[0]['published'])
        self.assertNotIn('url', entries[0], 'a pending answer has no public url to record')
        self.assertNotIn('publishedAt', entries[0])
        # And the record the console reads does not claim a link the platform never gave it.
        stored = self.svc('/api/ai/supplier-requests/SRV-PROV-3')[1]
        self.assertEqual(stored['delivery'], entries)
        self.assertFalse([entry for entry in stored['delivery'] if entry.get('published')])

    def test_05_a_refused_answer_is_recorded_with_the_connectors_error_text(self):
        # The connector never received this record, so its publish is a 404 - an attempt that
        # happened and was refused. The approval is spent, and the refusal is legible on the row.
        self.create_supplier_request('SRV-PROV-4')
        self.approve_on_platform('SRV-PROV-4')
        requirement = self.approval_requirement('SRV-PROV-4')
        filed = self.file_approval('supplier_request_publish', 'SRV-PROV-4',
                                   requirement['params'], requirement['params_digest'])
        self.assertEqual(filed[0], 201, filed[1])
        status, result = self.publish_supplier_request('SRV-PROV-4')
        self.assertEqual(status, 200, result)
        self.assertEqual(result['outcome'], 'refused')
        self.assertEqual(result['response_status'], 404)
        entry = self.delivery_of('SRV-PROV-4')[0]
        self.assertEqual(entry['status'], 'refused')
        self.assertFalse(entry['published'])
        self.assertEqual(entry['error'], 'not_found')
        self.assertNotIn('url', entry)
        self.assertTrue(self.approval_row(filed[1]['id'])['consumed'])

    def test_06_a_broken_exchange_is_recorded_as_failed(self):
        self.create_supplier_request('SRV-PROV-5', 'made-ae')
        self.approve_on_platform('SRV-PROV-5', 'made-ae')
        requirement = self.approval_requirement('SRV-PROV-5')
        filed = self.file_approval('supplier_request_publish', 'SRV-PROV-5',
                                   requirement['params'], requirement['params_digest'])
        self.assertEqual(filed[0], 201, filed[1])
        status, refused = self.publish_supplier_request('SRV-PROV-5')
        self.assertEqual(status, 502, refused)
        self.assertIn('outbound_failed', refused['error'])
        entry = self.delivery_of('SRV-PROV-5')[0]
        self.assertEqual(entry['status'], 'failed')
        self.assertFalse(entry['published'])
        self.assertIn('outbound_failed', entry['error'])
        self.assertNotIn('url', entry)
        self.assertTrue(self.approval_row(filed[1]['id'])['consumed'])


class SupplierApprovalBindingTests(PublicationContractCase):
    """G2/G3: a supplier publication approval names the stored record, and is spent once."""

    def test_10_a_capability_grant_changes_nothing_about_the_filed_approval(self):
        """Unsupported platform: explicit refusal, zero calls, approval intact - then the same id."""
        self.create_supplier_request('SRV-CAP-1', 'made-sa')
        self.approve_on_platform('SRV-CAP-1', 'made-sa')
        # The console can only name the record: the bridge builds the intent from the stored row,
        # which is what lets this approval be filed before the platform is even capable.
        filed = self.file_approval('supplier_request_publish', 'SRV-CAP-1', {})
        self.assertEqual(filed[0], 201, filed[1])
        approval_id = filed[1]['id']
        self.assertEqual(filed[1]['params']['platform'], 'made-sa')
        self.assertEqual(filed[1]['params']['request_type'], 'supplier_request')
        self.assertEqual(filed[1]['params']['operation'], 'publish')
        expected_digest = filed[1]['params_digest']

        status, refused = self.publish_supplier_request('SRV-CAP-1')
        self.assertEqual(status, 422, refused)
        self.assertIn('publish_capability_missing', refused['error'])
        self.assertIn('made-sa', refused['error'])
        self.assertIn('supplier_requests', refused['error'])
        self.assertEqual(self.publications('made-sa'), [], 'a capability refusal opened a socket')
        self.assertEqual(self.publications('made-eg'), [])
        self.assertFalse(self.approval_row(approval_id)['consumed'])

        # The owner grants the capability the refusal named. Nothing about the approval changes:
        # it is bound to the record, not to the registry's capability list.
        self.connector_has_supplier_request('made-sa', 'SRV-CAP-1')
        with self.store.tx() as db:
            db.execute('UPDATE platforms SET capabilities=? WHERE id=?',
                       (json.dumps(['publish', 'unpublish', 'supplier_requests', 'read',
                                    'create', 'approve']), 'made-sa'))
        status, result = self.publish_supplier_request('SRV-CAP-1')
        self.assertEqual(status, 200, result)
        self.assertEqual(result['approval_id'], approval_id)
        self.assertEqual(self.approval_row(approval_id)['params_hash'], expected_digest)
        self.assertTrue(self.approval_row(approval_id)['consumed'])
        self.assertEqual(len(self.publications('made-sa', 'SRV-CAP-1')), 1)
        self.assertEqual(self.delivery_of('SRV-CAP-1')[0]['platformId'], 'made-sa')
        # No second approval was filed to get there.
        self.assertEqual(len(self.approvals_for('supplier_request_publish', 'SRV-CAP-1')), 1)

    def test_11_a_content_change_refuses_before_the_transport(self):
        self.create_supplier_request('SRV-BIND-1')
        self.approve_on_platform('SRV-BIND-1')
        requirement = self.approval_requirement('SRV-BIND-1')
        filed = self.file_approval('supplier_request_publish', 'SRV-BIND-1',
                                   requirement['params'], requirement['params_digest'])
        self.assertEqual(filed[0], 201, filed[1])
        # An edit is a new content revision: revision 2, a new digest, and the same approval.
        status, edited = self.svc('/api/ai/supplier-requests', 'POST',
                                  {'record': {'id': 'SRV-BIND-1',
                                              'description': pair('عرض أسمنت معدّل')},
                                   'revision': 1})
        self.assertEqual(status, 200, edited)
        self.assertEqual(edited['revision'], 2)
        status, refused = self.publish_supplier_request('SRV-BIND-1')
        self.assertEqual(status, 428, refused)
        self.assertIn('approval_required', refused['error'])
        self.assertEqual(self.publications('made-eg', 'SRV-BIND-1'), [])
        self.assertFalse(self.approval_row(filed[1]['id'])['consumed'])

    def test_12_a_platform_substitution_refuses_before_the_transport(self):
        self.create_supplier_request('SRV-BIND-2', 'made-eg')
        self.approve_on_platform('SRV-BIND-2')
        requirement = self.approval_requirement('SRV-BIND-2')
        filed = self.file_approval('supplier_request_publish', 'SRV-BIND-2',
                                   requirement['params'], requirement['params_digest'])
        self.assertEqual(filed[0], 201, filed[1])
        # Rewrite the stored record's platform behind the API: the approval names made-eg, and
        # the intent is resolved from the record, so the stored platform is now made-sa.
        db = self.db()
        try:
            row = db.execute('SELECT payload FROM central_drafts WHERE id=?',
                             ('SRV-BIND-2',)).fetchone()
            item = json.loads(row[0])
            item['record']['reporting']['platformId'] = 'made-sa'
            db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                       (json.dumps(item, ensure_ascii=False), 'SRV-BIND-2'))
            db.commit()
        finally:
            db.close()
        with self.store.tx() as db:
            db.execute('UPDATE platforms SET capabilities=? WHERE id=?',
                       (json.dumps(['publish', 'unpublish', 'supplier_requests', 'read',
                                    'create', 'approve']), 'made-sa'))
        status, refused = self.publish_supplier_request('SRV-BIND-2')
        self.assertEqual(status, 428, refused)
        self.assertIn('approval_required', refused['error'])
        self.assertEqual(self.publications('made-sa', 'SRV-BIND-2'), [])
        self.assertEqual(self.publications('made-eg', 'SRV-BIND-2'), [])
        self.assertFalse(self.approval_row(filed[1]['id'])['consumed'])

    def test_13_a_record_substitution_refuses_and_leaves_the_approval_alone(self):
        for ident in ('SRV-BIND-3', 'SRV-BIND-4'):
            self.create_supplier_request(ident)
            self.approve_on_platform(ident)
        requirement = self.approval_requirement('SRV-BIND-3')
        filed = self.file_approval('supplier_request_publish', 'SRV-BIND-3',
                                   requirement['params'], requirement['params_digest'])
        self.assertEqual(filed[0], 201, filed[1])
        status, refused = self.publish_supplier_request('SRV-BIND-4')
        self.assertEqual(status, 428, refused)
        self.assertIn('approval_required', refused['error'])
        self.assertIn('SRV-BIND-4', refused['error'])
        self.assertEqual(self.publications('made-eg'), [])
        self.assertFalse(self.approval_row(filed[1]['id'])['consumed'])
        # And the record's category is part of the binding: the supplier tool refuses an RFQ.
        self.make_rfq('RC21-RFQ-BIND', 'made-eg')
        status, refused = self.file_approval('supplier_request_publish', 'RC21-RFQ-BIND', {})
        self.assertEqual(status, 404, refused)
        self.assertIn('record_type_mismatch', refused['error'])
        self.assertEqual(self.approvals_for('supplier_request_publish', 'RC21-RFQ-BIND'), [])

    def test_14_a_second_publish_replays_nothing(self):
        self.create_supplier_request('SRV-BIND-5')
        self.approve_on_platform('SRV-BIND-5')
        requirement = self.approval_requirement('SRV-BIND-5')
        filed = self.file_approval('supplier_request_publish', 'SRV-BIND-5',
                                   requirement['params'], requirement['params_digest'])
        self.assertEqual(filed[0], 201, filed[1])
        self.connector_has_supplier_request('made-eg', 'SRV-BIND-5')
        self.assertEqual(self.publish_supplier_request('SRV-BIND-5')[0], 200)
        self.assertEqual(len(self.publications('made-eg', 'SRV-BIND-5')), 1)
        status, refused = self.publish_supplier_request('SRV-BIND-5')
        self.assertEqual(status, 428, refused)
        self.assertIn('approval_required', refused['error'])
        self.assertEqual(len(self.publications('made-eg', 'SRV-BIND-5')), 1)
        self.assertTrue(self.approval_row(filed[1]['id'])['consumed'])

    def test_15_the_connector_received_the_approved_payload_field_for_field(self):
        self.create_supplier_request('SRV-PAY-1')
        self.approve_on_platform('SRV-PAY-1')
        requirement = self.approval_requirement('SRV-PAY-1')
        filed = self.file_approval('supplier_request_publish', 'SRV-PAY-1',
                                   requirement['params'], requirement['params_digest'])
        self.assertEqual(filed[0], 201, filed[1])
        self.connector_has_supplier_request('made-eg', 'SRV-PAY-1')
        status, result = self.publish_supplier_request('SRV-PAY-1')
        self.assertEqual(status, 200, result)
        received = self.publications('made-eg', 'SRV-PAY-1')
        self.assertEqual(len(received), 1, received)
        sent = dict(received[0]['request'])
        self.assertEqual(sent.pop('approval_id'), filed[1]['id'])
        self.assertEqual(sent, requirement['params'], 'the connector did not receive the '
                                                      'payload the owner approved')
        self.assertEqual(received[0]['collection'], 'supplier_requests')
        self.assertEqual(received[0]['path'], 'supplier-request')
        self.assertEqual(received[0]['request_type'], 'supplier_request')
        self.assertEqual(self.delivery_of('SRV-PAY-1')[0]['externalId'],
                         result['response']['id'])

    def test_16_the_registry_and_the_scopes_are_untouched(self):
        self.assertEqual(len(TOOLS), 72)
        self.assertEqual(set(TOOLS), set(TOOL_SCOPES))
        for tool, scope in (('supplier_request_publish', 'rfq.publish'),
                            ('supplier_request_unpublish', 'rfq.unpublish')):
            self.assertIn(tool, APPROVABLE_TOOLS)
            self.assertEqual(TOOL_SCOPES[tool], scope)
        # The supplier family keeps the scopes it already had; nothing was widened here.
        self.assertEqual(backup_api.SUPPLIER_REQUEST_ROUTE_SCOPES['supplier_request_publish'],
                         ('supplier_request_publish', 'rfq.publish'))


if __name__ == '__main__':
    unittest.main()
