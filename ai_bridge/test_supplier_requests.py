"""RC.2.1: a supplier request is a first-class record on the existing RFQ pipeline.

The unit this suite proves is a negative one: there is **no** supplier-request subsystem. The
record is the same versioned draft in the same table, it is validated by the same
``central.validate_record`` (extended, not duplicated), it moves through the same revisions,
approvals, platform isolation and publication executor, and it travels in the same backup and
restore. What is genuinely new is one discriminator (``request_type``), one independent reference
series (``SR-000001``), one capability a platform must declare, and nine tools that are thin
delegations to the RFQ code path.

Everything here runs against the real application: ``create_app`` served by uvicorn on
127.0.0.1, a real owner session over the bootstrap link, real bearer clients, a real SQLite
store, a real archive ZIP and a real restore into a second store. No connector, provider or
platform is contacted - the publication cases are refused *before* any socket exists, which is
the behaviour under test.
"""
import asyncio
import csv
import hashlib
import io
import json
import re
import socket
import tempfile
import threading
import time
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

import httpx2
import uvicorn

from ai_bridge.attachments import Attachments
from ai_bridge import backup_intake
from ai_bridge.backup import BackupService
from ai_bridge.central import Central, request_type
from ai_bridge.connectors import (COLLECTIONS, Connectors, PUBLICATION_TOOLS,
                                  publication_capability, publication_payload)
from ai_bridge.platforms import Platforms
from ai_bridge.restore import Restore
from ai_bridge.server import TOOLS, TOOL_SCOPES, create_app
from ai_bridge.store import BridgeError, Store

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
ORIGIN = 'http://127.0.0.1:8788'

#: Everything a bearer client needs to reach the supplier-request surface. The nine tools reuse
#: these scopes on purpose, so this list is the RFQ list - there is no new scope to grant.
ALL_SCOPES = [
    'mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update', 'rfq.approve',
    'rfq.publish', 'rfq.unpublish', 'rfq.delete', 'rfq.restore', 'attachments.read',
    'attachments.write', 'attachments.delete', 'sectors.read', 'suppliers.read',
    'quotations.read', 'mail.read', 'mail.send', 'mail.hold', 'mail.approve', 'reports.read',
    'data.export', 'platforms.read', 'platforms.sync', 'audit.read',
]


def free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def pair(text):
    return {'ar': text, 'en': text}


def rfq(ident, target, reference=None, title=None):
    """One complete RFQ record, the shape `central.validate_record` has always accepted."""
    value = {
        'id': ident, 'title': {'ar': title or 'طلب ' + ident, 'en': 'Request ' + ident},
        'company': {'ar': 'جهة الطلب', 'en': 'Issuing body'},
        'sector': {'ar': 'إنشاءات', 'en': 'Construction'},
        'description': {'ar': 'وصف الطلب', 'en': 'Request description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
        'offers': [], 'activity': [], 'collection': 'active',
    }
    if reference:
        value['reference'] = reference
    if target:
        value['reporting'] = {'platformId': target, 'reference': 'EXT-' + ident}
    return value


def supplier_request(ident, target='made-eg', reference=None, **overrides):
    """One complete supplier request: the RFQ skeleton plus the fields an offer actually has."""
    value = {
        'id': ident, 'request_type': 'supplier_request',
        'title': {'ar': 'عرض توريد أسمنت', 'en': 'Cement supply offer'},
        'company': {'ar': 'شركة النيل للمواد', 'en': 'Nile Materials'},
        'contact': {'ar': 'أحمد فتحي', 'en': 'Ahmed Fathy'},
        'sector': {'ar': 'إنشاءات', 'en': 'Construction'},
        'description': {'ar': 'عرض أسمنت بورتلاندي', 'en': 'Portland cement offer'},
        'products': {'ar': 'أسمنت بورتلاندي', 'en': 'Portland cement'},
        'location': {'ar': 'مصر', 'en': 'Egypt'},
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


class SupplierRequestTests(unittest.TestCase):
    """The whole surface, over one real bridge."""

    @classmethod
    def setUpClass(cls):
        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.data_dir = Path(cls.tmp.name)
        cls.port = free_port()
        cls.base = f'http://127.0.0.1:{cls.port}'
        cls.app = create_app(cls.data_dir, cls.port, ORIGIN)
        cls.server = uvicorn.Server(uvicorn.Config(cls.app, host='127.0.0.1', port=cls.port,
                                                   access_log=False, log_level='critical'))
        cls.sock = socket.socket()
        cls.sock.bind(('127.0.0.1', cls.port))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets': [cls.sock]},
                                      daemon=True)
        cls.thread.start()
        for _ in range(200):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('the bridge did not start on ' + cls.base)
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False)
        link = (cls.data_dir / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.owner_headers = {'Origin': ORIGIN, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True},
                             headers=cls.owner_headers).status_code == 200
        for ident, capabilities in (
                # `made-eg` accepts supplier requests; `made-sa` publishes RFQs only, which is
                # the registry state the capability refusal is measured against.
                ('made-eg', ['list', 'read', 'publish', 'unpublish', 'supplier_requests']),
                ('made-sa', ['list', 'read', 'publish', 'unpublish']),
                ('made-ae', ['list', 'read', 'publish', 'supplier_requests']),
                ('tenders-sa', ['list', 'read'])):
            added = cls.http.post('/api/ai/platforms', headers=cls.owner_headers, json={
                'id': ident, 'name': ident.upper(),
                'api_base': f'https://{ident}.example/connector', 'auth_method': 'oauth2',
                'capabilities': capabilities, 'site_url': f'https://{ident}.example'})
            assert added.status_code == 200, added.text
        cls.tokens = {
            'owner': cls.client('qa-supplier-owner', [], 'owner', mode='all'),
            'engineer': cls.client('qa-supplier-engineer', [], 'engineer', mode='all'),
            'eg': cls.client('qa-supplier-eg', ['made-eg'], 'chatgpt', mode='selected'),
        }
        cls.counter = 0

    @classmethod
    def tearDownClass(cls):
        try:
            cls.http.close()
        except Exception:
            pass
        try:
            cls.server.should_exit = True
            cls.thread.join(timeout=15)
        except Exception:
            pass
        try:
            cls.sock.close()
        except Exception:
            pass
        try:
            cls.tmp.cleanup()
        except Exception:
            pass

    # ------------------------------------------------------------------ helpers
    @classmethod
    def client(cls, name, platforms, kind, mode=None, scopes=None):
        payload = {'name': name, 'scopes': scopes or ALL_SCOPES, 'platforms': platforms,
                   'expires_in_hours': None, 'kind': kind, 'rate_limit': 500}
        if mode is not None:
            payload['platform_mode'] = mode
        response = cls.http.post('/api/ai/clients', json=payload, headers=cls.owner_headers)
        assert response.status_code == 200, response.text
        return response.json()['token']

    @classmethod
    def ident(cls, prefix):
        cls.counter += 1
        return f'{prefix}-{cls.counter:03d}'

    def session(self, token, body):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            # Same generous bound the other loopback suites use: a full-suite run puts enough
            # load on this machine that the 5 s default read timeout is not a scheduling
            # guarantee, and a transport timeout is not a supplier-request failure.
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token},
                                          timeout=httpx2.Timeout(30, read=300)) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as client:
                        await client.initialize()
                        return await body(client)
        return asyncio.run(run())

    def central(self):
        """The same store the running bridge owns, read for its own state (no MCP needed)."""
        return Central(Store(self.data_dir))

    def call(self, token, tool, arguments=None):
        return self.session(token, lambda client: client.call_tool(tool, arguments or {}))

    @staticmethod
    def payload(result):
        return result.structured_content or json.loads(result.content[0].text)

    @staticmethod
    def text(result):
        return ' '.join(getattr(part, 'text', '') for part in (result.content or []))

    def tool(self, token, tool, arguments=None):
        """Call a tool that must succeed, and return its structured answer."""
        result = self.call(token, tool, arguments)
        self.assertFalse(result.is_error, self.text(result))
        return self.payload(result)

    def refused(self, token, tool, arguments=None):
        """Call a tool that must refuse, and return the refusal text."""
        result = self.call(token, tool, arguments)
        self.assertTrue(result.is_error, f'{tool} was expected to refuse: {self.text(result)}')
        return self.text(result)

    def approve(self, token, tool, target, params=None):
        """File the caller's request and let the owner session decide it (single use)."""
        requested = self.http.post('/api/ai/approvals',
                                   json={'tool': tool, 'target': target,
                                         'params': params if params is not None else {'id': target},
                                         'reason': 'rc2.1 supplier request'},
                                   headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(requested.status_code, 200, requested.text)
        decided = self.http.post(f"/api/ai/approvals/{requested.json()['id']}/decision",
                                 json={'decision': 'approve'}, headers=self.owner_headers)
        self.assertEqual(decided.status_code, 200, decided.text)
        return requested.json()['id']

    # ------------------------------------------------------- the mirrored surface
    def test_01_create_get_update_list_with_the_type_filter(self):
        ident = self.ident('SRT-CREATE')
        created = self.tool(self.tokens['owner'], 'supplier_request_create',
                            {'record': supplier_request(ident)})
        self.assertEqual(created['status'], 'pending_review')
        self.assertEqual(created['revision'], 1)
        record = created['record']
        self.assertEqual(request_type(record), 'supplier_request')
        self.assertEqual(record['contact']['en'], 'Ahmed Fathy')
        self.assertEqual(record['source_platform'], 'made-eg')

        fetched = self.tool(self.tokens['owner'], 'supplier_request_get', {'id': ident})
        self.assertEqual(fetched['record'], record)

        edited = self.tool(self.tokens['owner'], 'supplier_request_update',
                           {'id': ident, 'revision': 1,
                            'patch': {'contact': {'ar': 'سارة', 'en': 'Sara'}}})
        self.assertEqual(edited['revision'], 2)
        self.assertEqual(edited['record']['contact']['en'], 'Sara')
        # An edit revokes the previous approval, exactly like an RFQ edit.
        self.assertIsNone(edited['approved_hash'])
        self.assertEqual(edited['targets'], [])
        self.assertEqual(edited['record']['reference'], record['reference'])

        listed = self.tool(self.tokens['owner'], 'supplier_request_list', {'limit': 200})
        self.assertEqual(listed['request_type'], 'supplier_request')
        self.assertIn(ident, [item['id'] for item in listed['items']])
        self.assertTrue(all(request_type(item['record']) == 'supplier_request'
                            for item in listed['items']))
        # The RFQ list is generic over the shared table, so a first-class supplier request is
        # visible there too - that is what "first-class" means; the category filter is explicit.
        every = self.tool(self.tokens['owner'], 'rfq_list_drafts')
        self.assertIn(ident, [item['id'] for item in every['items']])
        # ...and the strict supplier-request names never act on an RFQ.
        rfq_ident = self.ident('SRT-CREATE-RFQ')
        self.tool(self.tokens['owner'], 'create_rfq', {'record': rfq(rfq_ident, 'made-eg')})
        refusal = self.refused(self.tokens['owner'], 'supplier_request_get', {'id': rfq_ident})
        self.assertIn('record_type_mismatch', refusal)
        # The same list can be opened to the whole table or narrowed to the other category, and
        # it refuses a category it does not know instead of returning everything.
        both = self.tool(self.tokens['owner'], 'supplier_request_list',
                         {'request_type': 'all', 'limit': 200})
        self.assertEqual(both['request_type'], 'all')
        both_types = {request_type(item['record']) for item in both['items']}
        self.assertEqual(both_types, {'rfq', 'supplier_request'})
        rfqs_only = self.tool(self.tokens['owner'], 'supplier_request_list',
                              {'request_type': 'rfq', 'limit': 200})
        self.assertTrue(all(request_type(item['record']) == 'rfq' for item in rfqs_only['items']))
        refusal = self.refused(self.tokens['owner'], 'supplier_request_list',
                               {'request_type': 'anything'})
        self.assertIn('invalid_request_type', refusal)

    def test_02_a_missing_mandatory_field_is_refused_by_its_own_name(self):
        mandatory = (
            ('email', '', 'supplier_request_email_required'),
            ('phone', '', 'supplier_request_phone_required'),
            ('whatsapp', '', 'supplier_request_whatsapp_required'),
            ('source_platform', '', 'supplier_request_source_platform_required'),
            ('received_at', '', 'supplier_request_received_at_required'),
            ('contact', {'ar': '', 'en': ''}, 'supplier_request_contact_required'),
            ('company', {'ar': '', 'en': ''}, 'supplier_request_supplier_required'),
            ('title', {'ar': '', 'en': ''}, 'supplier_request_title_required'),
            ('description', {'ar': '', 'en': ''}, 'supplier_request_description_required'),
            ('products', {'ar': '', 'en': ''}, 'supplier_request_products_required'),
            ('location', {'ar': '', 'en': ''}, 'supplier_request_country_required'),
            ('sector', {'ar': '', 'en': ''}, 'supplier_request_sector_required'),
            ('attachments', None, 'supplier_request_attachments_required'),
        )
        for field, value, message in mandatory:
            with self.subTest(field=field):
                ident = self.ident('SRT-EMPTY')
                refusal = self.refused(self.tokens['owner'], 'supplier_request_create',
                                       {'record': supplier_request(ident, **{field: value})})
                self.assertIn(message, refusal, refusal)
                # Nothing was stored: the refusal happens before the row exists.
                self.assertTrue(self.call(self.tokens['owner'], 'supplier_request_get',
                                          {'id': ident}).is_error)
        # An optional field stays optional, and a malformed value is refused by name.
        ident = self.ident('SRT-OPTIONAL')
        created = self.tool(self.tokens['owner'], 'supplier_request_create',
                            {'record': supplier_request(ident, website='', related_rfq=None)})
        self.assertEqual(created['record']['website'], '')
        for field, value, message in (('website', 'ftp:/nile', 'invalid_supplier_request_website'),
                                      ('email', 'ahmed@', 'invalid_supplier_request_email'),
                                      ('received_at', '2026-13-01',
                                       'invalid_supplier_request_received_at')):
            with self.subTest(field=field):
                other = self.ident('SRT-INVALID')
                refusal = self.refused(self.tokens['owner'], 'supplier_request_create',
                                       {'record': supplier_request(other, **{field: value})})
                self.assertIn(message, refusal, refusal)

    def test_03_the_reference_series_is_independent_and_collision_free(self):
        # The number the series is about to hand out is occupied by an *RFQ* reference. The
        # allocator has to skip it: two records in one table must never share a reference.
        series = self.central().reference_series()['supplier_request']
        blocked = f"SR-{series['next']:06d}"
        taken = self.ident('SRT-SERIES')
        self.tool(self.tokens['owner'], 'create_rfq',
                  {'record': rfq(taken, 'made-eg', reference=blocked)})
        first = self.tool(self.tokens['owner'], 'supplier_request_create',
                          {'record': supplier_request(self.ident('SRT-SERIES'))})
        second = self.tool(self.tokens['owner'], 'supplier_request_create',
                           {'record': supplier_request(self.ident('SRT-SERIES'))})
        for item in (first, second):
            self.assertRegex(item['record']['reference'], r'^SR-\d{6}$')
        self.assertGreater(first['record']['reference'], blocked, blocked)
        self.assertLess(first['record']['reference'], second['record']['reference'])
        # An RFQ keeps whatever reference its caller supplied and is never numbered by the store.
        plain = self.ident('SRT-SERIES-RFQ')
        unnumbered = self.tool(self.tokens['owner'], 'create_rfq',
                               {'record': rfq(plain, 'made-eg')})
        self.assertNotIn('reference', unnumbered['record'])
        self.assertEqual(request_type(unnumbered['record']), 'rfq')
        # The two series cannot collide: no supplier request repeats the blocked number.
        listed = self.tool(self.tokens['owner'], 'supplier_request_list', {'limit': 200})
        references = [item['record'].get('reference') for item in listed['items']]
        self.assertNotIn(blocked, references, blocked)
        self.assertEqual(len(references), len(set(references)))
        # An explicit reference is accepted when it is free and refused when it is not.
        explicit = self.ident('SRT-SERIES-X')
        self.tool(self.tokens['owner'], 'supplier_request_create',
                  {'record': supplier_request(explicit, reference='SR-000900')})
        refusal = self.refused(self.tokens['owner'], 'supplier_request_create',
                               {'record': supplier_request(self.ident('SRT-SERIES-Y'),
                                                           reference='SR-000900')})
        self.assertIn('duplicate_supplier_reference', refusal)
        # The counter is the store's own state, readable and monotonic.
        series = self.central().reference_series()['supplier_request']
        self.assertEqual(series['prefix'], 'SR-')
        self.assertGreaterEqual(series['next'], 2)

    def test_04_the_related_rfq_is_optional_and_validated_when_given(self):
        # Optional: no related RFQ at all is a valid supplier request.
        ident = self.ident('SRT-REL')
        created = self.tool(self.tokens['owner'], 'supplier_request_create',
                            {'record': supplier_request(ident)})
        self.assertNotIn('related_rfq', created['record'])
        # Resolvable by record id...
        rfq_ident = self.ident('SRT-REL-RFQ')
        self.tool(self.tokens['owner'], 'create_rfq',
                  {'record': rfq(rfq_ident, 'made-eg', reference='REF-REL-1')})
        by_id = self.tool(self.tokens['owner'], 'supplier_request_create',
                          {'record': supplier_request(self.ident('SRT-REL'),
                                                      related_rfq=rfq_ident)})
        self.assertEqual(by_id['record']['related_rfq'], rfq_ident)
        # ...and by the platform-independent reference.
        by_reference = self.tool(self.tokens['owner'], 'supplier_request_update',
                                 {'id': by_id['id'], 'revision': 1,
                                  'patch': {'related_rfq': 'REF-REL-1'}})
        self.assertEqual(by_reference['record']['related_rfq'], 'REF-REL-1')
        # A dangler is refused, and the refusal names the value.
        refusal = self.refused(self.tokens['owner'], 'supplier_request_create',
                               {'record': supplier_request(self.ident('SRT-REL'),
                                                           related_rfq='REF-not-here')})
        self.assertIn('unknown_related_rfq', refusal)
        self.assertIn('REF-not-here', refusal)
        # A related RFQ must be an RFQ, not another supplier request.
        refusal = self.refused(self.tokens['owner'], 'supplier_request_create',
                               {'record': supplier_request(self.ident('SRT-REL'),
                                                           related_rfq=ident)})
        self.assertIn('unknown_related_rfq', refusal)

    def test_05_platform_isolation_and_approval_enforcement(self):
        # A restricted credential only ever sees its own tenant.
        foreign = self.ident('SRT-ISO-SA')
        created = self.tool(self.tokens['owner'], 'supplier_request_create',
                            {'record': supplier_request(foreign, target='made-sa')})
        self.assertEqual(request_type(created['record']), 'supplier_request')
        refusal = self.refused(self.tokens['eg'], 'supplier_request_get', {'id': foreign})
        self.assertIn('platform_denied', refusal)
        refusal = self.refused(self.tokens['eg'], 'supplier_request_list',
                               {'platform': 'made-sa'})
        self.assertIn('platform_denied', refusal)
        listed = self.tool(self.tokens['eg'], 'supplier_request_list', {'limit': 200})
        self.assertTrue(all(item['record']['reporting']['platformId'] == 'made-eg'
                            for item in listed['items']))
        self.assertNotIn(foreign, [item['id'] for item in listed['items']])
        # Creating outside the grant, or with no platform at all, is refused.
        refusal = self.refused(self.tokens['eg'], 'supplier_request_create',
                               {'record': supplier_request(self.ident('SRT-ISO'),
                                                           target='made-sa')})
        self.assertIn('platform_denied', refusal)
        refusal = self.refused(self.tokens['eg'], 'supplier_request_create',
                               {'record': supplier_request(self.ident('SRT-ISO'), target=None)})
        self.assertIn('platform_required', refusal)
        # The deletion owes the owner's single-use approval, precisely like delete_rfq.
        mine = self.ident('SRT-APPROVAL')
        self.tool(self.tokens['engineer'], 'supplier_request_create',
                  {'record': supplier_request(mine)})
        refusal = self.refused(self.tokens['engineer'], 'supplier_request_delete', {'id': mine})
        self.assertIn('approval_required', refusal)
        self.approve(self.tokens['engineer'], 'supplier_request_delete', mine)
        deleted = self.tool(self.tokens['engineer'], 'supplier_request_delete', {'id': mine})
        self.assertEqual(deleted['record']['collection'], 'archived')
        # ...and so does the restore.
        refusal = self.refused(self.tokens['engineer'], 'supplier_request_restore', {'id': mine})
        self.assertIn('approval_required', refusal)
        self.approve(self.tokens['engineer'], 'supplier_request_restore', mine)
        restored = self.tool(self.tokens['engineer'], 'supplier_request_restore', {'id': mine})
        self.assertEqual(restored['record']['collection'], 'active')

    def test_06_publishing_needs_the_supplier_request_capability(self):
        # `made-sa` publishes RFQs and does NOT declare supplier requests.
        ident = self.ident('SRT-PUB')
        created = self.tool(self.tokens['owner'], 'supplier_request_create',
                            {'record': supplier_request(ident, target='made-sa')})
        approved = self.tool(self.tokens['owner'], 'supplier_request_approve',
                             {'id': ident, 'revision': created['revision'],
                              'targets': ['made-sa']})
        self.assertEqual(approved['status'], 'approved')
        refusal = self.refused(self.tokens['owner'], 'supplier_request_publish',
                               {'record': {'id': ident}})
        self.assertIn('publish_capability_missing', refusal)
        self.assertIn('made-sa', refusal)
        self.assertIn('supplier_requests', refusal)
        # Never a silent fallback into the RFQ category, and never a generic "no connector".
        self.assertNotIn('integration_unavailable', refusal)
        refusal = self.refused(self.tokens['owner'], 'supplier_request_unpublish', {'id': ident})
        self.assertIn('publish_capability_missing', refusal)
        self.assertIn('made-sa', refusal)
        # The RFQ category on the same registry entry asks for its own capability - and that
        # capability is declared, so the RFQ contract is satisfied while the supplier-request
        # one is not. This is the "never a silent fallback" statement, measured on the real
        # registry rows without opening a socket.
        self.assertEqual(publication_capability('rfq', 'publish'), 'publish')
        self.assertEqual(publication_capability('rfq', 'unpublish'), 'unpublish')
        self.assertEqual(publication_capability('supplier_request', 'publish'),
                         'supplier_requests')
        self.assertEqual(publication_capability('supplier_request', 'unpublish'),
                         'supplier_requests')
        self.assertEqual(COLLECTIONS['supplier_request'], 'supplier-requests')
        self.assertEqual(COLLECTIONS['rfq'], 'rfqs')
        self.assertEqual(PUBLICATION_TOOLS['supplier_request_publish'], 'publish')
        payload = publication_payload(
            {'id': ident, 'request_type': 'supplier_request',
             'reporting': {'platformId': 'made-sa'}}, 'publish')
        self.assertEqual(payload['request_type'], 'supplier_request')
        self.assertEqual(payload['platform'], 'made-sa')
        bridge = Store(self.data_dir)
        connectors = Connectors(Platforms(bridge), bridge)
        self.assertEqual(connectors.require_capability('made-sa', 'publish', 'rfq')['id'],
                         'made-sa')
        with self.assertRaises(BridgeError) as refused_capability:
            connectors.require_capability('made-sa', 'supplier_requests', 'supplier_request')
        self.assertEqual(refused_capability.exception.status, 422)
        self.assertIn('made-sa', str(refused_capability.exception))
        # On a platform that does declare it and is disabled, the same record gets past the
        # capability gate to the connector gate: the honest 503, and no invented success.
        capable = self.ident('SRT-PUB-AE')
        capable_created = self.tool(self.tokens['owner'], 'supplier_request_create',
                                    {'record': supplier_request(capable, target='made-ae')})
        self.tool(self.tokens['owner'], 'supplier_request_approve',
                  {'id': capable, 'revision': capable_created['revision'],
                   'targets': ['made-ae']})
        disabled = self.http.post('/api/ai/platforms/made-ae/enable', headers=self.owner_headers,
                                  json={'enabled': False})
        self.assertEqual(disabled.status_code, 200, disabled.text)
        refusal = self.refused(self.tokens['owner'], 'supplier_request_publish',
                               {'record': {'id': capable}})
        self.assertIn('integration_unavailable', refusal)
        self.assertIn('made-ae', refusal)
        self.assertNotIn('publish_capability_missing', refusal)

    def test_07_excel_export_includes_supplier_requests(self):
        from openpyxl import load_workbook
        ident = self.ident('SRT-EXCEL')
        created = self.tool(self.tokens['owner'], 'supplier_request_create',
                            {'record': supplier_request(ident, target='made-eg')})
        reference = created['record']['reference']
        exported = self.tool(self.tokens['owner'], 'export_excel', {'language': 'ar'})
        sheet = load_workbook(BytesIO(Path(exported['path']).read_bytes())).active
        header = [cell.value for cell in sheet[1]]
        self.assertEqual(exported['count'], sheet.max_row - 1)
        rows = [{header[index]: cell.value for index, cell in enumerate(row)}
                for row in sheet.iter_rows(min_row=2)]
        matches = [row for row in rows if row['RFQ-number'] == reference]
        self.assertEqual(len(matches), 1, reference)
        self.assertEqual(matches[0]['Sector'], 'إنشاءات')
        self.assertEqual(matches[0]['Country'], 'مصر')
        # The CSV export of the same table states the category of every row it carries.
        csv_export = self.tool(self.tokens['owner'], 'export_csv')
        self.assertTrue(csv_export['content'].startswith('id,revision,status'))
        header = next(csv.reader(io.StringIO(csv_export['content'])))
        self.assertEqual(header[-1], 'request_type')
        exported_rows = list(csv.DictReader(io.StringIO(csv_export['content'])))
        self.assertEqual(next(row for row in exported_rows if row['id'] == ident)['request_type'],
                         'supplier_request')

    def test_08_backup_selects_by_category_and_restore_keeps_both_types(self):
        root = self.data_dir / 'archive'
        store = Store(root)
        platforms = Platforms(store)
        platforms.add('made-eg', 'Made in Egypt', 'https://made-eg.example/connector', 'oauth2',
                      ['list', 'read', 'publish', 'supplier_requests'])
        central = Central(store)
        central.save(rfq('ARC-RFQ-1', 'made-eg', reference='REF-ARC-1'), 0, 'owner')
        stored = central.save(supplier_request('ARC-SR-1', target='made-eg'), 0, 'owner')
        sr_reference = stored['record']['reference']
        self.assertRegex(sr_reference, r'^SR-\d{6}$')
        service = BackupService(store, platforms=platforms, attachments=Attachments(store))

        everything = service.create(kind='full', request_type='all')
        manifest, rows, names = self.archive(everything)
        self.assertEqual(manifest['request_type'], 'all')
        self.assertEqual(sorted(row['request_type'] for row in rows), ['rfq', 'supplier_request'])
        self.assertEqual(manifest['counts']['rfqs'], 1)
        self.assertEqual(manifest['counts']['supplier_requests'], 1)
        self.assertIn('RFQ_Master_Report.xlsx', names)

        only_supplier = service.create(kind='full', request_type='supplier_request')
        manifest_sr, rows_sr, _ = self.archive(only_supplier)
        self.assertEqual(manifest_sr['request_type'], 'supplier_request')
        self.assertEqual([row['id'] for row in rows_sr], ['ARC-SR-1'])
        self.assertEqual(manifest_sr['counts']['supplier_requests'], 1)
        self.assertEqual(manifest_sr['counts']['rfqs'], 0)

        only_rfq = service.create(kind='selective', platforms=['made-eg'],
                                  request_type='rfq')
        manifest_rfq, rows_rfq, _ = self.archive(only_rfq)
        self.assertEqual(manifest_rfq['request_type'], 'rfq')
        self.assertEqual([row['id'] for row in rows_rfq], ['ARC-RFQ-1'])

        # A mixed archive restores with both categories and their own references intact, and
        # with the same prohibitions any restore carries.
        fresh = Store(self.data_dir / 'restored')
        with backup_intake.prepare(Path(everything['path']), workdir=fresh.directory) as prepared:
            # The RC.2-A archive is re-shaped into the intake layout before restore reads it,
            # which is the same conversion the restore_preview/restore_apply tools perform.
            self.assertTrue(prepared.converted)
            result = Restore(fresh).execute(prepared.path, confirm=prepared.sha256)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['counts']['requests'], 2)
        self.assertEqual(result['prohibitions']['external_publish'], False)
        self.assertEqual(result['prohibitions']['email_dispatch'], False)
        self.assertEqual(result['prohibitions']['credential_restore'], False)
        restored_central = Central(fresh)
        back = restored_central.get('ARC-SR-1')
        self.assertEqual(request_type(back['record']), 'supplier_request')
        self.assertEqual(back['record']['reference'], sr_reference)
        self.assertEqual(back['record']['email'], 'ahmed@nile.example')
        self.assertEqual(request_type(restored_central.get('ARC-RFQ-1')['record']), 'rfq')
        # A restored row is pending, never pre-approved and never carrying a delivery attempt.
        self.assertEqual(back['status'], 'pending_review')
        self.assertEqual(back['targets'], [])
        self.assertIsNone(back['approved_hash'])
        self.assertEqual(back['delivery'], [])

    def test_09_the_registry_carries_the_surface_and_reuses_the_rfq_scopes(self):
        expected = {'supplier_request_create': 'rfq.create',
                    'supplier_request_update': 'rfq.update',
                    'supplier_request_get': 'rfq.read',
                    'supplier_request_list': 'rfq.read',
                    'supplier_request_delete': 'rfq.delete',
                    'supplier_request_restore': 'rfq.restore',
                    'supplier_request_approve': 'rfq.approve',
                    'supplier_request_publish': 'rfq.publish',
                    'supplier_request_unpublish': 'rfq.unpublish'}
        for name, scope in expected.items():
            self.assertIn(name, TOOLS)
            self.assertEqual(TOOL_SCOPES[name], scope)
        self.assertEqual(set(TOOLS), set(TOOL_SCOPES))
        # Nothing destructive is auto-granted: the scopes are the RFQ ones, so a credential that
        # could not delete an RFQ holds no new authority.
        self.assertEqual({scope for scope in expected.values()},
                         {'rfq.create', 'rfq.update', 'rfq.read', 'rfq.delete', 'rfq.restore',
                          'rfq.approve', 'rfq.publish', 'rfq.unpublish'})
        # A credential without the scope is refused, per tool name.
        limited = self.client('qa-supplier-readonly', [], 'chatgpt', mode='all',
                              scopes=['mcp.access', 'rfq.read'])
        refusal = self.refused(limited, 'supplier_request_create',
                               {'record': supplier_request(self.ident('SRT-SCOPE'))})
        self.assertIn('rfq.create', refusal)

    # ------------------------------------------------------------------- plumbing
    def archive(self, built):
        """(manifest, requests.json rows, member names) for one built artifact."""
        with zipfile.ZipFile(built['path']) as handle:
            names = handle.namelist()
            manifest = json.loads(handle.read('manifest.json').decode('utf-8'))
            rows = json.loads(handle.read('requests.json').decode('utf-8'))
            # The archived CSV states the category of every row it carries, and its checksum is
            # the one the manifest declares: the two types ride one export, not two.
            csv_text = handle.read('requests.csv').decode('utf-8')
            self.assertEqual(hashlib.sha256(handle.read('requests.json')).hexdigest(),
                             manifest['checksums']['requests.json'])
        self.assertIn('request_type', csv_text.splitlines()[0])
        return manifest, rows, names


if __name__ == '__main__':
    unittest.main()
