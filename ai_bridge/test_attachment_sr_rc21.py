"""RC.2.1 S3: a supplier request's attachments behave exactly like an RFQ's, bytes included.

Measured defect this module pins: ``get_attachments`` answered a supplier request from the
record's own ``attachments[]`` metadata and reported ``bytes_stored: false`` for every item,
because the tool had a second branch that never consulted the byte store - while
``upload_attachment`` was happy to write the bytes under the record id. So the bytes existed and
the register denied them: a download was impossible, backup carried rows nothing listed, and a
publication intent was built from an empty attachment set. Supplier requests were half-wired,
not unwired.

What is asserted here, against the real application (``create_app`` served by uvicorn on
127.0.0.1, a real owner session over the bootstrap link, real bearer and service credentials, a
real SQLite store, a real archive ZIP, a real restore into a clean second installation, and a
real loopback platform connector answering a real POST):

* **upload / list / download parity** - one code path for both registers: the bytes go in through
  ``upload_attachment``, the listing measures what is stored (``stored_total``), and
  ``download_attachment`` returns the same bytes with the same digest an RFQ round trip returns.
* **the key is the record's own manifest** - an RFQ addresses a document slot; a supplier request
  carries one flat, ordered list, so its items are addressed by position in the register tag
  ``sr`` (a namespace, not a language claim) and the listing reports that key back.
* **association and isolation** - bytes are only ever readable through the record that declared
  them, a second record's identical id subspace cannot reach them, and a credential granted one
  platform cannot list, upload or download another platform's supplier attachment.
* **integrity** - the digest is verified on write and recomputed on every read: tampered bytes are
  a 500, absent bytes a 410, and a caller-supplied digest that does not match is a 422.
* **console preview** - the service route the console already uses (``GET /api/ai/attachments/
  {id}``) lists the supplier attachment and mints a single-use link that serves exactly those
  bytes once, then answers 410.
* **backup and restore** - the archive carries the supplier request's bytes under its own path,
  the restore engine accepts that key, and a clean replacement installation serves the same
  bytes with the same SHA-256 after restoring.
* **natural generation** - the record this drill recovers is created, uploaded to, approved,
  published (through a real loopback connector, with a real POST) and dispatched through the
  application's own interfaces. Its ``delivery[]`` is written by ``Central.dispatch`` from the
  record's own approved targets; no test fixture injects a delivery list, and no record in this
  module carries a hand-written one.

Fixture-based recovery suites stay separate and untouched: ``test_backup_restore.py`` (a stored
RFQ with a hand-built record), ``test_recovery_integrity.py`` (a hand-written three-platform
``DELIVERY`` list) and ``test_restore_rc2.py`` keep covering the restore engine's own contracts.
This module is the *natural* counterpart: it proves the same facts about a record the
application produced, not one a fixture wrote. See ``qa/rc21/s3/`` for the run evidence and for
the one dependency this tree does not yet hold (persisting a live publisher's answer into the
stored record's ``delivery[]``).

All data is synthetic. The only network is loopback to the two bridges this test starts and the
loopback connector it registers as an isolated fixture platform; no provider, no Cloudflare and
no production system is contacted.
"""
import asyncio
import base64
import hashlib
import json
import os
import re
import socket
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx2
import uvicorn

from ai_bridge import backup_intake
from ai_bridge.attachments import (Attachments, LANGUAGES, SLOTS, SUPPLIER_LANGUAGE,
                                   SUPPLIER_SLOTS, check_key, valid_key)
from ai_bridge.backup import BackupService
from ai_bridge.central import Central, MAX_SUPPLIER_ATTACHMENTS, request_type
from ai_bridge.connectors import DELIVERY_SEMANTICS, publication_payload
from ai_bridge.platforms import Platforms
from ai_bridge.restore import Restore
from ai_bridge.store import BridgeError, Store

#: ``ai_bridge.server`` is imported inside ``start_bridge`` rather than here: importing it widens
#: ``gateway.SCOPES`` in place (server.py adds the backup/restore scopes deliberately, because
#: gateway.py belongs to another session). Keeping the import local means this module participates
#: in the same sequence the rest of the suite already lives in - it does not widen the vocabulary
#: earlier than the suites that build a bridge already do.


ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
ORIGIN = 'http://127.0.0.1:8788'
#: The secret the Owner Gateway signs an owner's decision with, and the service credential the
#: console presents. Both are per-run synthetic values.
APPROVAL_KEY = 'apr_' + os.urandom(18).hex()
SERVICE_KEY = 'svc_' + os.urandom(18).hex()
#: The development credential a fixture connector expects on a publication call.
DEV_TOKEN = 'dev-fixture-' + os.urandom(8).hex()

ENV_KEYS = ('OWNER_SERVICE_KEY', 'OWNER_SERVICE_SCOPES', 'OWNER_SERVICE_PLATFORMS',
            'OWNER_GATEWAY_URL', 'OWNER_GATEWAY_VERIFY_SECRET', 'OWNER_GATEWAY_REQUIRED',
            'RFQ_REQUIRE_WORKER', 'APP_ENV', 'RFQ_ENV', 'OWNER_TOKEN', 'OWNER_APPROVAL_KEY',
            'RFQ_PUBLICATION_DEV_PORTS', 'RFQ_PUBLICATION_DEV_TOKEN', 'RFQ_ALLOW_HTTPS_ORIGIN')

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


def digest_of(blob):
    return hashlib.sha256(blob).hexdigest()


def declared(name, blob, content_type='application/pdf'):
    """One attachment as the *record* declares it: the shape a supplier request carries."""
    return {'name': name, 'size': len(blob), 'type': content_type, 'sha256': digest_of(blob)}


def supplier_record(ident, target='made-eg', attachments=None):
    """One complete supplier request, the shape `central.validate_record` accepts."""
    return {
        'id': ident, 'request_type': 'supplier_request',
        'title': pair('عرض توريد أسمنت'), 'company': pair('شركة النيل للمواد'),
        'contact': pair('أحمد فتحي'), 'sector': pair('إنشاءات'),
        'description': pair('عرض أسمنت بورتلاندي'), 'products': pair('أسمنت بورتلاندي'),
        'location': pair('مصر'),
        'email': 'ahmed@nile.example', 'phone': '+20 100 123 4567',
        'whatsapp': '+20 100 123 4567', 'website': 'https://nile.example',
        'source_platform': 'made-eg', 'received_at': '2026-05-01',
        'attachments': list(attachments or []), 'collection': 'active',
        'reporting': {'platformId': target},
    }


def rfq_record(ident, target='made-eg', attachments=None):
    """One RFQ whose own manifest declares the same metadata an SR list does."""
    manifest = [dict(slot=index, **entry)
                for index, entry in enumerate(attachments or [])]
    document = {
        'fields': {'title': ident, 'company': 'Issuing body', 'phone': '+20 100 000 0000',
                   'email': 'rfq@made.example', 'expiry': '2027-12-31', 'reference': 'REF-'
                   + ident, 'status': 'draft', 'publication': 'supply',
                   'delivery-location': 'Egypt', 'delivery-terms': 'FOB'},
        'sectors': ['Construction'], 'html': f'<p>{ident}</p>',
        'attachmentManifest': manifest,
    }
    return {
        'id': ident, 'title': pair('طلب ' + ident), 'company': pair('جهة الطلب'),
        'sector': pair('إنشاءات'), 'description': pair('وصف الطلب'), 'location': pair('مصر'),
        'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
        'offers': [], 'activity': [], 'collection': 'active',
        'documents': {'ar': document},
        'reporting': {'platformId': target, 'reference': 'EXT-' + ident},
    }


class ConnectorFixture:
    """An isolated platform connector on loopback: records the POST it is given, answers one.

    This is the fixture transport the binding tests use, promoted to a real socket so a publish
    through the application interface is a real HTTP request. It answers *every* publish with the
    same shape a platform connector returns; nothing about the intent is pre-seeded.
    """

    def __init__(self):
        self.requests = []
        self.lock = threading.Lock()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def do_POST(self):  # noqa: N802 - http.server's own naming
                length = int(self.headers.get('content-length') or 0)
                body = self.rfile.read(length)
                with fixture.lock:
                    fixture.requests.append({
                        'path': self.path, 'method': 'POST',
                        'authorization': self.headers.get('authorization') or '',
                        'content_type': self.headers.get('content-type') or '',
                        'body': json.loads(body or b'{}'),
                        'bytes': len(body),
                    })
                ident = str(json.loads(body or b'{}').get('rfq_id') or 'unknown')
                answer = json.dumps({
                    'external_id': 'MADE-EG-' + ident, 'status': 'published',
                    'url': f'https://made-eg.example/supplier-requests/{ident}',
                    'published_at': '2026-05-02T09:15:00Z',
                }).encode('utf-8')
                self.send_response(200)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *_args):
                pass

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)

    def take(self):
        """The requests recorded so far, and forget them (so a later call is provably new)."""
        with self.lock:
            collected, self.requests = self.requests, []
        return collected


def start_bridge(data_dir, origin=ORIGIN):
    """One real bridge on its own port, serving ``data_dir``."""
    # Imported here, not at module load: importing the bridge widens ``gateway.SCOPES`` in place
    # (server.py adds the backup/restore scopes deliberately, because gateway.py belongs to
    # another session). A module-level import in *this* file would run before `test_gateway` is
    # even loaded and change the vocabulary it measures; a local one keeps that sequence exactly
    # as the rest of the suite already has it.
    from ai_bridge.server import create_app

    port = free_port()
    app = create_app(data_dir, port, origin)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port,
                                           access_log=False, log_level='critical'))
    sock = socket.socket()
    sock.bind(('127.0.0.1', port))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(.05)
    if not server.started:
        raise RuntimeError(f'the bridge did not start on 127.0.0.1:{port}')
    return {'base': f'http://127.0.0.1:{port}', 'port': port, 'server': server,
            'thread': thread, 'sock': sock}


def stop_bridge(running, http=None):
    if http is not None:
        try:
            http.close()
        except Exception:
            pass
    try:
        running['server'].should_exit = True
        running['thread'].join(timeout=15)
    except Exception:
        pass
    try:
        running['sock'].close()
    except Exception:
        pass


def owner_session(http, data_dir):
    """Open the single-use bootstrap link the installation wrote for its owner."""
    link = (data_dir / 'owner-access.html').read_text(encoding='utf-8')
    code = re.search(r'code=([^"&]+)', link).group(1)
    response = http.get('/api/ai/bootstrap', params={'code': code})
    if response.status_code != 303:
        raise RuntimeError(f'bootstrap refused: {response.status_code} {response.text[:200]}')
    return {'Origin': ORIGIN, 'X-RFQ-Review': '1'}


class SupplierRequestAttachmentParity(unittest.TestCase):
    """One bridge, one isolated connector fixture, one service credential, two registers."""

    @classmethod
    def setUpClass(cls):
        SCRATCH.mkdir(exist_ok=True)
        cls._env_backup = {key: os.environ.get(key) for key in ENV_KEYS}
        for key in ENV_KEYS:
            os.environ.pop(key, None)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.root = Path(cls.tmp.name)
        cls.data_dir = cls.root / 'primary'
        cls.data_dir.mkdir()
        # The isolated connector fixture: a real loopback listener, opened the only way this
        # build allows it (named port + development credential, never in production).
        cls.connector = ConnectorFixture().start()
        os.environ['OWNER_SERVICE_KEY'] = SERVICE_KEY
        os.environ['OWNER_APPROVAL_KEY'] = APPROVAL_KEY
        os.environ['APP_ENV'] = 'development'
        os.environ['RFQ_PUBLICATION_DEV_PORTS'] = str(cls.connector.port)
        os.environ['RFQ_PUBLICATION_DEV_TOKEN'] = DEV_TOKEN

        cls.running = start_bridge(cls.data_dir)
        cls.base = cls.running['base']
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False)
        cls.owner = owner_session(cls.http, cls.data_dir)
        assert cls.http.post('/api/ai/config', json={'enabled': True},
                             headers=cls.owner).status_code == 200

        # A second platform, registered the way an operator registers one: public HTTPS only.
        assert cls.http.post('/api/ai/platforms', headers=cls.owner, json={
            'id': 'tenders-sa', 'name': 'Tenders SA',
            'api_base': 'https://tenders-sa.example/connector', 'auth_method': 'oauth2',
            'capabilities': ['list', 'read', 'publish', 'supplier_requests'],
            'site_url': 'https://tenders-sa.example'}).status_code == 200
        # The isolated connector cannot be registered over the API on purpose (a loopback base
        # URL is refused by `platforms.validate_base_url`), so the fixture platform is written
        # into this test's own store exactly as the RC.1 binding suite does - a fixture row, not
        # a production-configured platform, and the only row whose base is loopback.
        store = Store(cls.data_dir)
        with store.tx() as db:
            db.execute('INSERT OR REPLACE INTO platforms VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       ('made-eg', 'Made in Egypt', 'https://made-eg.example',
                        f'http://127.0.0.1:{cls.connector.port}', 'api_key',
                        json.dumps(sorted(['list', 'read', 'publish', 'unpublish',
                                           'supplier_requests'])),
                        1, 'never_tested', None, None, '2026-01-01T00:00:00Z'))

        cls.tokens = {
            'owner': cls.client('qa-s3-owner', [], 'owner', mode='all'),
            'eg': cls.client('qa-s3-eg', ['made-eg'], 'chatgpt', mode='selected'),
            'sa': cls.client('qa-s3-sa', ['tenders-sa'], 'chatgpt', mode='selected'),
        }
        cls.counter = 0

    @classmethod
    def tearDownClass(cls):
        stop_bridge(cls.running, cls.http)
        try:
            cls.connector.stop()
        except Exception:
            pass
        for key, value in cls._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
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
        response = cls.http.post('/api/ai/clients', json=payload, headers=cls.owner)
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
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token},
                                          timeout=httpx2.Timeout(30, read=300)) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as client:
                        await client.initialize()
                        return await body(client)
        return asyncio.run(run())

    @staticmethod
    def payload(result):
        return result.structured_content or json.loads(result.content[0].text)

    @staticmethod
    def text(result):
        return ' '.join(getattr(part, 'text', '') for part in (result.content or []))

    def calls(self, token, calls):
        """Run several tool calls over ONE session; the results come back in order."""
        async def run(client):
            return [await client.call_tool(tool, arguments or {}) for tool, arguments in calls]
        return self.session(token, run)

    def tool(self, token, tool, arguments=None):
        result = self.calls(token, [(tool, arguments)])[0]
        self.assertFalse(result.is_error, self.text(result))
        return self.payload(result)

    def refused(self, token, tool, arguments=None):
        result = self.calls(token, [(tool, arguments)])[0]
        self.assertTrue(result.is_error, f'{tool} was expected to refuse: {self.text(result)}')
        return self.text(result)

    def store(self):
        """The same store the running bridge owns, for a fixture or a byte-level check."""
        return Store(self.data_dir)

    def attachments(self, root=None):
        return Attachments(Store(root or self.data_dir))

    def service(self, path, method='GET', body=None):
        """One console service call, from a client holding no session cookie at all."""
        headers = {'x-owner-service-key': SERVICE_KEY}
        kwargs = {'headers': headers}
        if body is not None:
            kwargs['headers'] = {**headers, 'content-type': 'application/json'}
            kwargs['content'] = json.dumps(body).encode('utf-8')
        response = self.http.request(method, path, **kwargs)
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {'_text': response.text[:200]}

    def owner_call(self, path, method='GET', body=None):
        kwargs = {'headers': dict(self.owner)}
        if body is not None:
            kwargs['json'] = body
        response = self.http.request(method, path, **kwargs)
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {'_text': response.text[:200]}

    def create_supplier_request(self, ident, target='made-eg', attachments=None):
        return self.tool(self.tokens['owner'], 'supplier_request_create',
                         {'record': supplier_record(ident, target, attachments)})

    def upload(self, ident, slot, name, blob, language=SUPPLIER_LANGUAGE, content_type=None,
               sha256=None, token=None):
        arguments = {'rfq_id': ident, 'language': language, 'slot': slot, 'name': name,
                     'content_base64': base64.b64encode(blob).decode('ascii')}
        if content_type:
            arguments['content_type'] = content_type
        if sha256:
            arguments['sha256'] = sha256
        return self.calls(token or self.tokens['owner'], [('upload_attachment', arguments)])[0]

    def upload_ok(self, *args, **kwargs):
        result = self.upload(*args, **kwargs)
        self.assertFalse(result.is_error, self.text(result))
        return self.payload(result)

    def download(self, ident, slot, language=SUPPLIER_LANGUAGE, token=None):
        arguments = {'rfq_id': ident, 'language': language, 'slot': slot}
        return self.calls(token or self.tokens['owner'],
                          [('download_attachment', arguments)])[0]

    def download_ok(self, ident, slot, language=SUPPLIER_LANGUAGE, token=None):
        result = self.download(ident, slot, language=language, token=token)
        self.assertFalse(result.is_error, self.text(result))
        body = self.payload(result)
        return base64.b64decode(body['content_base64']), body

    def manifest(self, ident, token=None):
        return self.tool(token or self.tokens['owner'], 'get_attachments', {'id': ident})

    # ------------------------------------------------------------ the key itself
    def test_01_the_supplier_namespace_is_the_records_own_ordered_list(self):
        """One bound, one predicate, and an RFQ namespace that does not move."""
        self.assertEqual(len(SUPPLIER_SLOTS), MAX_SUPPLIER_ATTACHMENTS,
                         'the byte store and the record layer must agree on the supplier bound')
        self.assertEqual(tuple(SLOTS), (0, 1, 2))
        self.assertEqual(SUPPLIER_LANGUAGE, 'sr')
        self.assertNotIn(SUPPLIER_LANGUAGE, LANGUAGES,
                         'the register tag is its own namespace, never an RFQ language')
        for slot in SUPPLIER_SLOTS:
            self.assertTrue(valid_key(SUPPLIER_LANGUAGE, slot))
        for language, slot in (('ar', 0), ('en', 2)):
            self.assertTrue(valid_key(language, slot))
            # An RFQ slot is not widened by the supplier register, and an ordinal beyond the
            # document manifest is not a document slot.
            self.assertFalse(valid_key(language, 3))
            with self.assertRaises(BridgeError) as refused:
                check_key(language, 3)
            self.assertEqual(refused.exception.status, 422)
            self.assertIn('invalid_slot', str(refused.exception))
        self.assertFalse(valid_key(SUPPLIER_LANGUAGE, len(SUPPLIER_SLOTS)))
        with self.assertRaises(BridgeError) as refused:
            check_key('xx', 0)
        self.assertIn('invalid_language', str(refused.exception))
        # The byte store refuses the same two things the predicate refuses, not fewer.
        with tempfile.TemporaryDirectory() as folder:
            local = Attachments(Store(Path(folder)))
            for language, slot in (('xx', 0), ('ar', 3), ('sr', len(SUPPLIER_SLOTS))):
                with self.assertRaises(BridgeError):
                    local.save('SR-1', language, slot, 'a.pdf', b'x')

    # ------------------------------------------------------- upload/list/download
    def test_02_upload_list_download_matches_the_rfq_round_trip(self):
        """The same three calls, the same answers, on both registers - measured side by side."""
        sr_ident = self.ident('S3-PARITY-SR')
        rfq_ident = self.ident('S3-PARITY-RFQ')
        first = b'%PDF-1.7 synthetic offer, byte for byte'
        second = b'\x00\x01\x02synthetic bill of quantities\xff'
        sr = self.create_supplier_request(sr_ident, attachments=[declared('offer.pdf', first),
                                                                 declared('boq.bin', second)])
        rfq = self.tool(self.tokens['owner'], 'create_rfq',
                        {'record': rfq_record(rfq_ident, attachments=[declared('spec.pdf', first)])})
        self.assertEqual(request_type(sr['record']), 'supplier_request')
        self.assertEqual(request_type(rfq['record']), 'rfq')

        uploaded = self.calls(self.tokens['owner'], [
            ('upload_attachment', {'rfq_id': sr_ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0,
                                   'name': 'offer.pdf', 'content_base64':
                                   base64.b64encode(first).decode('ascii'),
                                   'content_type': 'application/pdf'}),
            ('upload_attachment', {'rfq_id': sr_ident, 'language': SUPPLIER_LANGUAGE, 'slot': 1,
                                   'name': 'boq.bin', 'content_base64':
                                   base64.b64encode(second).decode('ascii'),
                                   'content_type': 'application/octet-stream'}),
            # The RFQ half of the comparison uses its own document slot, unchanged by this unit.
            ('upload_attachment', {'rfq_id': rfq_ident, 'language': 'ar', 'slot': 0,
                                   'name': 'spec.pdf', 'content_base64':
                                   base64.b64encode(first).decode('ascii'),
                                   'content_type': 'application/pdf'}),
        ])
        for result in uploaded:
            self.assertFalse(result.is_error, self.text(result))
        for result, blob in zip(uploaded, (first, second, first)):
            body = self.payload(result)
            self.assertEqual(body['bytes'], len(blob))
            self.assertEqual(body['sha256'], digest_of(blob))
            self.assertTrue(body['bytes_stored'])
            self.assertEqual(body['format'], 'binary')

        listing = self.manifest(sr_ident)
        self.assertEqual(listing['request_type'], 'supplier_request')
        self.assertEqual(listing['total'], 2)
        self.assertEqual(listing['stored_total'], 2, 'the stored bytes must be counted, not denied')
        self.assertEqual([item['slot'] for item in listing['items']], [0, 1])
        self.assertEqual([item['language'] for item in listing['items']],
                         [SUPPLIER_LANGUAGE] * 2)
        self.assertTrue(all(item['manifest'] for item in listing['items']))
        self.assertEqual([item['sha256'] for item in listing['items']],
                         [digest_of(first), digest_of(second)])
        for item in listing['items']:
            self.assertTrue(item['bytes_stored'])
            self.assertIsNotNone(item['stored'])
            self.assertEqual(item['stored']['rfq_id'], sr_ident)
            self.assertEqual(item['stored']['language'], SUPPLIER_LANGUAGE)

        # The RFQ listing keeps exactly the shape it had; only `request_type` was added.
        rfq_listing = self.manifest(rfq_ident)
        self.assertEqual(rfq_listing['request_type'], 'rfq')
        self.assertEqual(rfq_listing['stored_total'], 1)
        self.assertEqual(set(rfq_listing['items'][0]),
                         {'rfq_id', 'language', 'slot', 'name', 'size', 'type', 'sha256',
                          'bytes_stored', 'stored', 'manifest'})

        downloads = self.calls(self.tokens['owner'], [
            ('download_attachment', {'rfq_id': sr_ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0}),
            ('download_attachment', {'rfq_id': sr_ident, 'language': SUPPLIER_LANGUAGE, 'slot': 1}),
            ('download_attachment', {'rfq_id': rfq_ident, 'language': 'ar', 'slot': 0}),
        ])
        for result in downloads:
            self.assertFalse(result.is_error, self.text(result))
        sr_first = self.payload(downloads[0])
        self.assertEqual(base64.b64decode(sr_first['content_base64']), first)
        self.assertEqual(sr_first['sha256'], digest_of(first))
        self.assertEqual(sr_first['attachment']['name'], 'offer.pdf')
        self.assertEqual(sr_first['bytes'], len(first))
        self.assertEqual(sr_first['request_type'], 'supplier_request')
        self.assertEqual(base64.b64decode(self.payload(downloads[1])['content_base64']), second)
        # ...and the identical payload served from the RFQ is the same bytes under its own key.
        rfq_download = self.payload(downloads[2])
        self.assertEqual(base64.b64decode(rfq_download['content_base64']), first)
        self.assertEqual(rfq_download['sha256'], sr_first['sha256'])
        self.assertEqual(rfq_download['request_type'], 'rfq')
        self.assertEqual(set(sr_first), set(rfq_download))
        # The language label a client may have copied from the RFQ pattern addresses the same
        # ordinal on a supplier request, because the ordinal is the identity of the item.
        legacy = self.download(sr_ident, 0, language='ar')
        self.assertFalse(legacy.is_error, self.text(legacy))
        self.assertEqual(base64.b64decode(self.payload(legacy)['content_base64']), first)
        refusal = self.refused(self.tokens['owner'], 'download_attachment',
                              {'rfq_id': sr_ident, 'language': 'zz', 'slot': 0})
        self.assertIn("invalid_language: a supplier request's attachments are addressed as "
                      "language='sr' and slot=<position in the record>", refusal)

    def test_03_the_listing_is_a_measurement_not_a_category_claim(self):
        """A declared-but-unstored item, and a stored-but-undeclared one, are told apart."""
        ident = self.ident('S3-MEASURE')
        blob = b'declared bytes that were never uploaded'
        self.create_supplier_request(ident, attachments=[declared('missing.pdf', blob)])
        listing = self.manifest(ident)
        self.assertEqual(listing['stored_total'], 0)
        self.assertEqual(listing['items'][0]['bytes_stored'], False)
        self.assertIsNone(listing['items'][0]['stored'])
        self.assertTrue(listing['items'][0]['manifest'])
        self.assertEqual(listing['items'][0]['sha256'], digest_of(blob))
        # The record's own list is the source of the item; the byte store is the source of the
        # stored row, and the two are reported separately rather than conflated.
        refused = self.refused(self.tokens['owner'], 'download_attachment',
                              {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0})
        self.assertIn('attachment_not_found', refused)

        # Bytes may arrive before the record declares them - the RFQ path allows exactly that -
        # and the listing then says `manifest: false` instead of pretending the record named it.
        late = b'bytes uploaded ahead of the manifest entry'
        self.upload_ok(ident, 3, 'late.pdf', late, content_type='application/pdf')
        listing = self.manifest(ident)
        self.assertEqual(listing['total'], 2)
        self.assertEqual(listing['stored_total'], 1)
        stored_only = [item for item in listing['items'] if not item['manifest']]
        self.assertEqual(len(stored_only), 1)
        self.assertEqual((stored_only[0]['slot'], stored_only[0]['name']), (3, 'late.pdf'))
        self.assertEqual(stored_only[0]['sha256'], digest_of(late))
        self.assertTrue(stored_only[0]['bytes_stored'])
        # Uploading bytes is not an edit of the record: the declared list is unchanged, so the
        # revision does not move and no approval is revoked behind the owner's back.
        fetched = self.tool(self.tokens['owner'], 'supplier_request_get', {'id': ident})
        self.assertEqual(fetched['revision'], 1)
        self.assertEqual(len(fetched['record']['attachments']), 1)
        self.assertEqual(fetched['record']['attachments'][0]['name'], 'missing.pdf')

    def test_04_a_record_cannot_read_another_records_bytes(self):
        """Same ordinal, two records, disjoint bytes - and no way to cross the boundary."""
        first_ident = self.ident('S3-SCOPE-A')
        second_ident = self.ident('S3-SCOPE-B')
        first = b'record A confidential offer'
        second = b'record B confidential offer'
        for ident, blob, name in ((first_ident, first, 'a.pdf'), (second_ident, second, 'b.pdf')):
            self.create_supplier_request(ident, attachments=[declared(name, blob)])
            self.upload_ok(ident, 0, name, blob)
        # Slot 0 exists under both ids and means two different files.
        a_bytes, a_body = self.download_ok(first_ident, 0)
        b_bytes, b_body = self.download_ok(second_ident, 0)
        self.assertEqual(a_bytes, first)
        self.assertEqual(b_bytes, second)
        self.assertNotEqual(a_body['sha256'], b_body['sha256'])
        for listing in (self.manifest(first_ident), self.manifest(second_ident)):
            self.assertEqual(listing['stored_total'], 1)
        self.assertNotIn(digest_of(first), [item['sha256']
                                           for item in self.manifest(second_ident)['items']])
        # An ordinal one record declares and the other does not is absent, not borrowed.
        self.create_supplier_request(self.ident('S3-SCOPE-C'))  # a third record, no attachments
        refused = self.refused(self.tokens['owner'], 'download_attachment',
                              {'rfq_id': first_ident, 'language': SUPPLIER_LANGUAGE, 'slot': 1})
        self.assertIn('attachment_not_found', refused)
        # At the byte store itself the record id is part of the key, so the same digest stored
        # under one record is not addressable through another.
        store = self.store()
        local = Attachments(store)
        local.save('S3-UNIT-A', SUPPLIER_LANGUAGE, 0, 'once.pdf', b'only under A')
        with self.assertRaises(BridgeError) as missing:
            local.get('S3-UNIT-B', SUPPLIER_LANGUAGE, 0)
        self.assertEqual(missing.exception.status, 404)
        # The blob is shared by digest, but the *rows* are not: deleting A's row may not remove
        # the bytes another record still holds.
        local.save('S3-UNIT-C', SUPPLIER_LANGUAGE, 0, 'copy.pdf', b'shared bytes')
        local.save('S3-UNIT-D', SUPPLIER_LANGUAGE, 0, 'copy.pdf', b'shared bytes')
        local.delete('S3-UNIT-C', SUPPLIER_LANGUAGE, 0)
        still = local.read('S3-UNIT-D', SUPPLIER_LANGUAGE, 0)[1]
        self.assertEqual(still, b'shared bytes')

    def test_05_a_restricted_credential_cannot_reach_the_other_platform(self):
        """Cross-platform isolation is the same refusal the RFQ attachment path gives."""
        ident = self.ident('S3-TENANT')
        blob = b'only the platform that owns the record may read this'
        self.create_supplier_request(ident, target='tenders-sa', attachments=[declared('t.pdf', blob)])
        self.upload_ok(ident, 0, 't.pdf', blob)
        refusal = self.refused(self.tokens['eg'], 'download_attachment',
                              {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0})
        self.assertIn('platform_denied', refusal)
        self.assertIn('tenders-sa', refusal)
        refusal = self.refused(self.tokens['eg'], 'get_attachments', {'id': ident})
        self.assertIn('platform_denied', refusal)
        refusal = self.refused(self.tokens['eg'], 'upload_attachment',
                              {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 1,
                               'name': 'x.pdf',
                               'content_base64': base64.b64encode(blob).decode('ascii')})
        self.assertIn('platform_denied', refusal)
        # The credential that holds the platform reads the same bytes, and nothing was lost.
        served, body = self.download_ok(ident, 0, token=self.tokens['sa'])
        self.assertEqual(served, blob)
        self.assertEqual(body['sha256'], digest_of(blob))
        self.assertEqual(self.manifest(ident, token=self.tokens['sa'])['stored_total'], 1)

    def test_06_integrity_is_verified_on_write_and_reverified_on_read(self):
        """A digest is a check on both sides of the store, not a label written once."""
        ident = self.ident('S3-INTEGRITY')
        blob = b'the bytes the owner approved'
        self.create_supplier_request(ident, attachments=[declared('i.pdf', blob)])
        # A caller-supplied digest that does not match the payload is refused, nothing stored.
        refusal = self.refused(self.tokens['owner'], 'upload_attachment',
                              {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0,
                               'name': 'i.pdf',
                               'content_base64': base64.b64encode(blob).decode('ascii'),
                               'sha256': '0' * 64})
        self.assertIn('sha256_mismatch', refusal)
        self.assertEqual(self.manifest(ident)['stored_total'], 0)
        self.upload_ok(ident, 0, 'i.pdf', blob, sha256=digest_of(blob))
        self.assertEqual(self.download_ok(ident, 0)[0], blob)

        # Tampered bytes of the same length are a 500 that names the corruption, not the payload.
        store = self.store()
        local = Attachments(store)
        row = local.get(ident, SUPPLIER_LANGUAGE, 0)
        path = local.path_for(row['sha256'])
        original = path.read_bytes()
        path.write_bytes(b'X' * len(original))
        try:
            refusal = self.refused(self.tokens['owner'], 'download_attachment',
                                  {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0})
            self.assertIn('attachment_corrupt', refusal)
        finally:
            path.write_bytes(original)
        self.assertEqual(self.download_ok(ident, 0)[0], blob)
        # Missing bytes are a 410, so "we have the row" is never reported as "we have the file".
        path.unlink()
        try:
            refusal = self.refused(self.tokens['owner'], 'download_attachment',
                                  {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0})
            self.assertIn('attachment_bytes_missing', refusal)
            self.assertEqual(self.manifest(ident)['stored_total'], 1,
                             'the row survives; the listing says the bytes are gone on read')
        finally:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(original)
        # Bounds: an ordinal beyond the register, an empty payload, a hostile name.
        for slot, expected in ((len(SUPPLIER_SLOTS), 'invalid_slot'), (-1, 'invalid_slot')):
            refusal = self.refused(self.tokens['owner'], 'upload_attachment',
                                  {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': slot,
                                   'name': 'x.pdf',
                                   'content_base64': base64.b64encode(blob).decode('ascii')})
            self.assertIn(expected, refusal)
        refusal = self.refused(self.tokens['owner'], 'upload_attachment',
                              {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 1,
                               'name': 'x.pdf', 'content_base64': ''})
        self.assertIn('empty_payload', refusal)
        refusal = self.refused(self.tokens['owner'], 'upload_attachment',
                              {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 1,
                               'name': '../escape.pdf',
                               'content_base64': base64.b64encode(blob).decode('ascii')})
        self.assertIn('unsafe_attachment_name', refusal)

    def test_07_the_console_preview_serves_the_supplier_bytes_once(self):
        """The service route the console already calls lists an SR and mints a real link."""
        ident = self.ident('S3-PREVIEW')
        blob = b'%PDF-1.7 previewable supplier offer'
        self.create_supplier_request(ident, attachments=[declared('preview.pdf', blob)])
        self.upload_ok(ident, 0, 'preview.pdf', blob, content_type='application/pdf')
        status, manifest = self.service(f'/api/ai/attachments/{ident}')
        self.assertEqual(status, 200, manifest)
        self.assertEqual(manifest['request_type'], 'supplier_request')
        self.assertEqual(manifest['stored_total'], 1)
        link = manifest['downloads'][0]
        self.assertEqual((link['language'], link['slot']), (SUPPLIER_LANGUAGE, 0))
        self.assertEqual(link['sha256'], digest_of(blob))
        self.assertEqual(link['bytes'], len(blob))
        self.assertTrue(link['single_use'])
        path = link['url'].split(self.base, 1)[1]
        served = self.http.get(path)
        self.assertEqual(served.status_code, 200, served.text[:200])
        self.assertEqual(served.content, blob)
        self.assertEqual(served.headers['x-rfq-sha256'], digest_of(blob))
        self.assertEqual(served.headers['content-type'], 'application/pdf')
        self.assertIn('no-store', served.headers['cache-control'])
        self.assertEqual(self.http.get(path).status_code, 410, 'a link is spent once')
        # A freshly minted link for the same byte range is issued from the record's own key.
        status, fresh = self.service(f'/api/ai/attachments/{ident}/links', 'POST',
                                     {'language': SUPPLIER_LANGUAGE, 'slot': 0})
        self.assertEqual(status, 200, fresh)
        self.assertEqual(fresh['bytes'], len(blob))
        self.assertTrue(fresh['single_use'])
        self.assertEqual(self.http.get(fresh['url'].split(self.base, 1)[1]).content, blob)
        # The console route refuses a slot the record does not hold instead of guessing one.
        status, refused = self.service(f'/api/ai/attachments/{ident}/links', 'POST',
                                       {'language': SUPPLIER_LANGUAGE, 'slot': 9})
        self.assertEqual(status, 404, refused)
        self.assertIn('attachment_not_found', refused['error'])

    # ------------------------------------------------------------ backup / restore
    def test_07b_deleting_a_supplier_attachment_owes_the_same_approval(self):
        """Deletion is the destructive verb, so it is bound to the exact digest - on both
        registers: a supplier attachment is not deletable just because it is not an RFQ."""
        ident = self.ident('S3-DELETE')
        blob = b'attachment to be deleted under approval'
        self.create_supplier_request(ident, attachments=[declared('gone.pdf', blob)])
        self.upload_ok(ident, 0, 'gone.pdf', blob)
        arguments = {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0}
        # The credential that needs an approval cannot act without one.
        refusal = self.refused(self.tokens['eg'], 'delete_attachment', arguments)
        self.assertIn('approval_required', refusal)
        # The approval names the digest that is stored right now, so a replacement uploaded
        # after the approval was filed cannot ride it.
        stale = self.file_approval('delete_attachment', ident,
                                  {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0,
                                   'sha256': '0' * 64})
        self.assertTrue(stale['approved'])
        refusal = self.refused(self.tokens['eg'], 'delete_attachment', arguments)
        self.assertIn('approval_required', refusal)
        approved = self.file_approval('delete_attachment', ident,
                                     {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0,
                                      'sha256': digest_of(blob)})
        self.assertTrue(approved['approved'])
        result = self.calls(self.tokens['eg'], [('delete_attachment', arguments)])[0]
        self.assertFalse(result.is_error, self.text(result))
        deleted = self.payload(result)
        self.assertEqual(deleted['deleted']['sha256'], digest_of(blob))
        self.assertTrue(deleted['bytes_removed'])
        # The row, the bytes and the file are gone, and a second delete is not a success.
        self.assertEqual(self.manifest(ident)['stored_total'], 0)
        self.assertFalse(Attachments(self.store()).path_for(digest_of(blob)).is_file())
        refusal = self.refused(self.tokens['owner'], 'download_attachment',
                              {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0})
        self.assertIn('attachment_not_found', refusal)
        refusal = self.refused(self.tokens['owner'], 'delete_attachment', arguments)
        self.assertIn('attachment_not_found', refusal)

    def file_approval(self, tool, target, params):
        """File this caller's own request and let the owner session decide it (single use)."""
        requested = self.http.post('/api/ai/approvals', headers={
            'Authorization': 'Bearer ' + self.tokens['eg'], 'content-type': 'application/json'},
            content=json.dumps({'tool': tool, 'target': target, 'params': params,
                                'reason': 'rc21 s3 supplier attachment'}).encode('utf-8'))
        self.assertEqual(requested.status_code, 200, requested.text)
        decided = self.http.post(f"/api/ai/approvals/{requested.json()['id']}/decision",
                                 json={'decision': 'approve'}, headers=self.owner)
        self.assertEqual(decided.status_code, 200, decided.text)
        return decided.json()

    def test_08_backup_carries_the_supplier_bytes_under_their_own_path(self):
        """The archive is the whole truth: the row, the bytes and their digest."""
        ident = self.ident('S3-BACKUP')
        blob = b'supplier attachment that must survive a disaster'
        self.create_supplier_request(ident, attachments=[declared('survive.pdf', blob)])
        self.upload_ok(ident, 0, 'survive.pdf', blob, content_type='application/pdf')
        store = self.store()
        service = BackupService(store, platforms=Platforms(store),
                               attachments=Attachments(store))
        archive = service.create(kind='full', request_type='all')
        with zipfile.ZipFile(archive['path']) as bundle:
            names = set(bundle.namelist())
            items = json.loads(bundle.read('attachments.json'))['items']
            mine = [item for item in items if item['rfq_id'] == ident]
            self.assertEqual(len(mine), 1, 'the supplier row must travel in the archive')
            self.assertEqual((mine[0]['language'], mine[0]['slot']), (SUPPLIER_LANGUAGE, 0))
            self.assertEqual(mine[0]['sha256'], digest_of(blob))
            self.assertEqual(mine[0]['state'], 'stored')
            self.assertEqual(mine[0]['size'], len(blob))
            member = f"attachments/{ident}/{SUPPLIER_LANGUAGE}-0-survive.pdf"
            self.assertIn(member, names)
            self.assertEqual(bundle.read(member), blob)
            self.assertEqual(digest_of(bundle.read(member)), mine[0]['sha256'])
            # The record travels with the same declared manifest the bytes belong to.
            record = json.loads(bundle.read(f'records/{ident}.json'))
            self.assertEqual(record['record']['attachments'], [declared('survive.pdf', blob)])
            # ...and the archive's own completeness claim counts it as stored, not missing.
            completeness = json.loads(bundle.read('manifest.json'))['completeness']
            self.assertTrue(completeness['complete'], completeness)
            self.assertEqual(completeness['missing'], [])
            self.assertGreaterEqual(completeness['attachments'], 1)
            self.assertEqual(completeness['stored'], completeness['attachments'])

    def test_09_restore_builds_a_clean_server_that_serves_the_same_bytes(self):
        """A clean replacement installation, started from the archive, answers with the bytes."""
        ident = self.ident('S3-RESTORE')
        blob = b'bytes that must be identical on the other machine'
        self.create_supplier_request(ident, attachments=[declared('same.pdf', blob)])
        self.upload_ok(ident, 0, 'same.pdf', blob, content_type='application/pdf')
        before, before_row = self.download_ok(ident, 0)
        store = self.store()
        archive = BackupService(store, platforms=Platforms(store),
                               attachments=Attachments(store)).create(kind='full')
        # The SHA-256 of the bytes on disk, before the archive is even opened.
        before_path = Attachments(store).path_for(before_row['sha256'])
        before_disk = digest_of(before_path.read_bytes())

        clean = self.root / 'replacement'
        clean.mkdir()
        fresh = Store(clean)
        with backup_intake.prepare(Path(archive['path']), workdir=fresh.directory) as prepared:
            result = Restore(fresh).execute(prepared.path, confirm=prepared.sha256)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['prohibitions']['credential_restore'], False)
        restored = Attachments(fresh)
        after_disk = digest_of(restored.path_for(before_row['sha256']).read_bytes())
        self.assertEqual(after_disk, before_disk, 'the bytes must survive the round trip')
        row, bytes_after_restore = restored.read(ident, SUPPLIER_LANGUAGE, 0)
        self.assertEqual(bytes_after_restore, blob)
        self.assertEqual(row['sha256'], digest_of(blob))
        self.assertEqual(row['name'], 'same.pdf')
        self.assertEqual(row['type'], 'application/pdf')
        self.assertEqual(row['size'], len(blob))

        # A *server* on the restored installation, not just a readable store: mint a fresh
        # owner link, then download the attachment over the same MCP contract.
        running = start_bridge(clean)
        http = httpx2.Client(base_url=running['base'], follow_redirects=False)
        try:
            owner = owner_session(http, clean)
            assert http.post('/api/ai/config', json={'enabled': True},
                             headers=owner).status_code == 200
            created = http.post('/api/ai/clients', headers=owner, json={
                'name': 'qa-s3-replacement', 'scopes': ALL_SCOPES, 'platforms': [],
                'expires_in_hours': None, 'kind': 'owner', 'rate_limit': 100,
                'platform_mode': 'all'})
            self.assertEqual(created.status_code, 200, created.text)
            token = created.json()['token']

            async def fetch():
                from mcp import ClientSession
                from mcp.client.streamable_http import streamable_http_client
                async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token},
                                              timeout=httpx2.Timeout(30, read=300)) as client:
                    async with streamable_http_client(running['base'] + '/mcp',
                                                      http_client=client) as streams:
                        async with ClientSession(streams[0], streams[1]) as mcp:
                            await mcp.initialize()
                            listing = await mcp.call_tool('get_attachments', {'id': ident})
                            download = await mcp.call_tool('download_attachment', {
                                'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0})
                            return listing, download
            listing, download = asyncio.run(fetch())
            self.assertFalse(listing.is_error, self.text(listing))
            self.assertFalse(download.is_error, self.text(download))
            listing_body = listing.structured_content or json.loads(listing.content[0].text)
            download_body = download.structured_content or json.loads(download.content[0].text)
            self.assertEqual(listing_body['stored_total'], 1)
            self.assertEqual(listing_body['request_type'], 'supplier_request')
            self.assertEqual(listing_body['items'][0]['language'], SUPPLIER_LANGUAGE)
            self.assertEqual(base64.b64decode(download_body['content_base64']), blob)
            self.assertEqual(download_body['sha256'], digest_of(blob))
            self.assertEqual(download_body['bytes'], len(blob))
        finally:
            stop_bridge(running, http)
        self.assertEqual(before, blob)

    # -------------------------------------------------- natural generation + recovery
    def test_10_a_live_publish_carries_the_stored_attachment_set(self):
        """One real POST to a real connector, with the attachment set read from the store."""
        ident = self.ident('S3-LIVE')
        first = b'%PDF-1.7 first published supplier file'
        second = b'%PDF-1.7 second published supplier file'
        self.create_supplier_request(ident, attachments=[declared('one.pdf', first),
                                                         declared('two.pdf', second)])
        self.calls(self.tokens['owner'], [
            ('upload_attachment', {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0,
                                   'name': 'one.pdf',
                                   'content_base64': base64.b64encode(first).decode('ascii'),
                                   'content_type': 'application/pdf'}),
            ('upload_attachment', {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 1,
                                   'name': 'two.pdf',
                                   'content_base64': base64.b64encode(second).decode('ascii'),
                                   'content_type': 'application/pdf'}),
        ])
        approved = self.tool(self.tokens['owner'], 'supplier_request_approve',
                            {'id': ident, 'revision': 1, 'targets': ['made-eg']})
        self.assertEqual(approved['status'], 'approved')
        self.assertEqual(approved['targets'], ['made-eg'])
        self.connector.take()  # nothing before this call can count as the live publish
        result = self.tool(self.tokens['owner'], 'supplier_request_publish',
                          {'record': {'id': ident}})
        received = self.connector.take()
        self.assertEqual(len(received), 1, 'at most one attempt per approval, and this is one')
        call = received[0]
        self.assertEqual(call['method'], 'POST')
        self.assertEqual(call['path'], f'/v1/supplier-requests/{ident}/publish')
        self.assertEqual(call['authorization'], 'Bearer ' + DEV_TOKEN)
        self.assertEqual(call['content_type'], 'application/json')
        body = call['body']
        self.assertEqual(body['operation'], 'publish')
        self.assertEqual(body['platform'], 'made-eg')
        self.assertEqual(body['request_type'], 'supplier_request')
        self.assertEqual(body['rfq_id'], ident)
        self.assertEqual(
            body['attachments'],
            [{'language': SUPPLIER_LANGUAGE, 'slot': 0, 'name': 'one.pdf',
              'sha256': digest_of(first)},
             {'language': SUPPLIER_LANGUAGE, 'slot': 1, 'name': 'two.pdf',
              'sha256': digest_of(second)}])
        # The revision digest is the stored record's, recomputed here rather than trusted.
        stored = self.tool(self.tokens['owner'], 'supplier_request_get', {'id': ident})
        canonical = json.dumps(stored['record'], sort_keys=True, separators=(',', ':'),
                              ensure_ascii=False)
        self.assertEqual(body['revision_sha256'],
                         hashlib.sha256(canonical.encode('utf-8')).hexdigest())
        self.assertEqual(body['revision_sha256'],
                         publication_payload(stored['record'], 'publish')['revision_sha256'])
        self.assertEqual(result['outcome'], 'accepted')
        self.assertEqual(result['platform'], 'made-eg')
        self.assertEqual(result['attachments'], 2)
        self.assertEqual(result['response_status'], 200)
        self.assertEqual(result['response']['external_id'], 'MADE-EG-' + ident)
        self.assertEqual(result['response']['url'],
                         f'https://made-eg.example/supplier-requests/{ident}')
        self.assertEqual(result['delivery'], dict(DELIVERY_SEMANTICS))
        # An owner-kind credential is the bridge's existing exemption, so the executor reports
        # no approval id; the receipt above is the proof the intent came from stored data.
        self.assertIsNone(result['approval_id'])
        # Nothing is published twice: the single attempt is all the owner approved.
        self.assertEqual(self.connector.take(), [])

    def test_11_delivery_is_generated_by_the_application_not_by_the_test(self):
        """``delivery[]`` comes from the record's own targets, written by the application.

        The live publish persists the connector's natural answer into the stored item's
        ``delivery[]`` (RC.2.1 correction); no fixture seeded that entry. The legacy owner-session
        dispatch route still writes its ``not_connected`` placeholder when it is called, and the
        expectation for it is computed from the record's targets, never written by this test.
        """
        ident = self.ident('S3-DELIVERY')
        blob = b'delivery provenance drill'
        created = self.create_supplier_request(ident, attachments=[declared('d.pdf', blob)])
        self.assertEqual(created['delivery'], [],
                         'a freshly created record carries no publication provenance')
        self.upload_ok(ident, 0, 'd.pdf', blob)
        stored = self.stored_item(ident)
        self.assertEqual(stored['delivery'], [])
        status, reviewed = self.owner_call('/api/ai/central/supplier/review', 'POST',
                                           {'items': [{'id': ident, 'revision': 1}],
                                            'targets': ['made-eg', 'tenders-sa'],
                                            'decision': 'approve'})
        self.assertEqual(status, 200, reviewed)
        self.assertEqual(self.stored_item(ident)['delivery'], [],
                         'an approval records targets; it does not invent a delivery')
        published = self.tool(self.tokens['owner'], 'supplier_request_publish',
                              {'record': {'id': ident}})
        self.assertEqual(published['outcome'], 'accepted')
        self.assertEqual(self.connector.take()[0]['body']['platform'], 'made-eg')
        # The publish dispatched and persisted the connector's natural answer into provenance.
        after_publish = self.stored_item(ident)
        self.assertEqual(len(after_publish['delivery']), 1)
        persisted = after_publish['delivery'][0]
        self.assertEqual(persisted['platformId'], 'made-eg')
        self.assertTrue(persisted['published'])
        self.assertEqual(persisted['status'], 'published')
        self.assertTrue(persisted.get('externalId'))
        self.assertTrue(str(persisted.get('url', '')).startswith('https://'))
        status, dispatched = self.owner_call('/api/ai/central/supplier/dispatch', 'POST',
                                             {'id': ident, 'revision': 1})
        self.assertEqual(status, 200, dispatched)
        # Generated by `central.dispatch` from the record's own targets - the expectation is
        # computed from those targets, never written out by this test.
        expected = [{'platformId': target, 'status': 'not_connected', 'published': False,
                     'error': 'Engineer connector and platform permission not configured'}
                    for target in self.stored_item(ident)['targets']]
        self.assertEqual(dispatched['delivery'], expected)
        self.assertEqual([entry['platformId'] for entry in dispatched['delivery']],
                         ['made-eg', 'tenders-sa'])
        self.assertTrue(all(entry['published'] is False for entry in dispatched['delivery']))
        self.assertEqual(self.stored_item(ident)['delivery'], expected,
                         'the written list is the one the application derived')

    def test_12_a_naturally_generated_record_recovers_with_delivery_and_bytes(self):
        """Backup -> clean restore of a record the application produced, not a fixture wrote."""
        ident = self.ident('S3-NATURAL')
        blob = b'naturally generated record: attachment bytes'
        other = b'naturally generated record: second attachment'
        self.create_supplier_request(ident, attachments=[declared('n1.pdf', blob),
                                                         declared('n2.pdf', other)])
        self.calls(self.tokens['owner'], [
            ('upload_attachment', {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 0,
                                   'name': 'n1.pdf',
                                   'content_base64': base64.b64encode(blob).decode('ascii')}),
            ('upload_attachment', {'rfq_id': ident, 'language': SUPPLIER_LANGUAGE, 'slot': 1,
                                   'name': 'n2.pdf',
                                   'content_base64': base64.b64encode(other).decode('ascii')}),
        ])
        status, reviewed = self.owner_call('/api/ai/central/supplier/review', 'POST',
                                           {'items': [{'id': ident, 'revision': 1}],
                                            'targets': ['made-eg'], 'decision': 'approve'})
        self.assertEqual(status, 200, reviewed)
        self.tool(self.tokens['owner'], 'supplier_request_publish', {'record': {'id': ident}})
        self.connector.take()
        status, dispatched = self.owner_call('/api/ai/central/supplier/dispatch', 'POST',
                                             {'id': ident, 'revision': 1})
        self.assertEqual(status, 200, dispatched)
        natural = self.stored_item(ident)
        self.assertEqual(len(natural['delivery']), 1)
        before = {index: self.download_ok(ident, index)[1] for index in (0, 1)}
        store = self.store()
        archive = BackupService(store, platforms=Platforms(store),
                               attachments=Attachments(store)).create(kind='full',
                                                                      request_type='all')
        clean = self.root / 'natural-replacement'
        clean.mkdir()
        fresh = Store(clean)
        with backup_intake.prepare(Path(archive['path']), workdir=fresh.directory) as prepared:
            result = Restore(fresh).execute(prepared.path, confirm=prepared.sha256)
        self.assertEqual(result['status'], 'complete')
        restored = Central(fresh).get(ident)
        # The provenance list is carried verbatim, and it is the list the application wrote.
        self.assertEqual(restored['delivery'], natural['delivery'])
        self.assertEqual(request_type(restored['record']), 'supplier_request')
        self.assertEqual(restored['record']['attachments'], natural['record']['attachments'])
        self.assertEqual(restored['record']['reference'], natural['record']['reference'])
        # ...and so are the bytes, digest for digest.
        local = Attachments(fresh)
        for index, entry in enumerate(restored['record']['attachments']):
            row, payload = local.read(ident, SUPPLIER_LANGUAGE, index)
            self.assertEqual(payload, blob if index == 0 else other)
            self.assertEqual(row['sha256'], entry['sha256'])
            self.assertEqual(row['sha256'], before[index]['sha256'])
            self.assertEqual(row['size'], entry['size'])
        self.assertEqual(local.list(ident)[0]['language'], SUPPLIER_LANGUAGE)

    # ------------------------------------------------------------------ utilities
    def stored_item(self, ident):
        """The stored central item (revision, targets, delivery) as the application wrote it."""
        return Central(Store(self.data_dir)).get(ident)


if __name__ == '__main__':
    unittest.main()
