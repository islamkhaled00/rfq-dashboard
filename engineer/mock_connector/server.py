"""MOCK CONNECTOR — development only. Never register this as a production platform.

It implements the RFQ Desk connector contract in memory so an engineer can see the exact
shapes and run `tests/test_connector_contract.py`. It deliberately has:

  * no persistence (state dies with the process),
  * no real platform (nothing is published anywhere),
  * no token verification beyond "a bearer value is present" — a production connector MUST
    verify the credential with the owner gateway (`POST /v1/verify`).

Both record families the bridge publishes are served: `/v1/rfqs` (the RFQ category) and
`/v1/supplier-requests` (a platform that declares the `supplier_requests` capability). They are
the same contract — list/create/read/update/approve/publish/unpublish/soft-delete/restore — so a
supplier request is never published as an RFQ and never needs a second client.

Publishing here returns an `https://mock.invalid/...` URL and is therefore *not* a real
publication; the contract test asserts the shape, not a live page. A publish answer always names
the platform's own status (`"published"`), so the bridge can copy it verbatim into the record's
`delivery[]`; switch the connector to `pending` behaviour and the same call answers
`202 {"status": "pending"}` with no url, which is the contract's asynchronous case.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

BANNER = '=' * 78
RESERVED = {'CON', 'PRN', 'AUX', 'NUL'}
UNSAFE = re.compile(r'[<>:"|?*\x00-\x1f]')

#: path segment -> (state key, the segment a public url uses, the id prefix this connector
#: assigns when the record carries none). One table for both families, so every verb below is
#: written once and neither category can drift into a second, weaker implementation.
COLLECTIONS = {
    'rfqs': ('rfqs', 'rfq', 'PLAT-'),
    'supplier-requests': ('supplier_requests', 'supplier-request', 'SR-PLAT-'),
}
STATE = {'rfqs': {}, 'supplier_requests': {}, 'sectors': [], 'suppliers': {}, 'quotations': {},
         'attachments': {}, 'publications': [],
         #: How a publish is answered: `published` (synchronous) or `pending` (asynchronous,
         #: the contract's `202 {"status": "pending"}`). Tests and connector developers flip it
         #: with `POST /v1/mock/behaviour`; the bridge never sets it.
         'behaviour': {'publish': 'published'}}


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def seed():
    STATE['sectors'] = [
        {'id': 'packaging', 'name': {'ar': 'التعبئة والتغليف', 'en': 'Packaging'}},
        {'id': 'metal', 'name': {'ar': 'المعادن', 'en': 'Metal working'}},
    ]
    STATE['behaviour'] = {'publish': 'published'}


def safe_name(name):
    if not isinstance(name, str) or not name.strip():
        return False
    if any(char in name for char in ('/', '\\')) or '..' in name or UNSAFE.search(name):
        return False
    if name.startswith('.') or name.endswith('.') or name != name.strip():
        return False
    return name.split('.')[0].upper() not in RESERVED


class Handler(BaseHTTPRequestHandler):
    server_version = 'rfq-mock-connector/1'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):  # keep the banner readable
        pass

    # --- plumbing ----------------------------------------------------------
    def send_json(self, status, body):
        payload = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('content-type', 'application/json; charset=utf-8')
        self.send_header('content-length', str(len(payload)))
        self.send_header('cache-control', 'no-store')
        self.end_headers()
        self.wfile.write(payload)

    def recorded(self, key, segment, operation, ident, data, status, payload):
        """Log the exact request a publication call carried, then answer.

        Every attempt is logged, including a refusal, because an attempt is what a transport
        binding test must be able to see; the accepted/refused distinction is in `status`. The
        log entry keeps the body verbatim under `request`, so a test can compare it
        field-for-field with the payload the owner approved.
        """
        STATE['publications'].append({
            'collection': key, 'path': segment, 'operation': operation, 'rfq_id': ident,
            'at': now(), 'status': status, 'request': data,
            'platform': (data or {}).get('platform'),
            'request_type': (data or {}).get('request_type'),
            'revision_sha256': (data or {}).get('revision_sha256'),
            'approval_id': (data or {}).get('approval_id'),
            'attachments': (data or {}).get('attachments'),
        })
        return self.send_json(status, payload)

    def body(self):
        length = int(self.headers.get('content-length') or 0)
        raw = self.rfile.read(length) if length else b'{}'
        try:
            return json.loads(raw or b'{}')
        except ValueError:
            return None

    def authorized(self):
        auth = self.headers.get('authorization') or ''
        return auth.startswith('Bearer ') and len(auth) > len('Bearer ')

    def route(self):
        parts = [p for p in urlsplit(self.path).path.split('/') if p]
        return parts, parse_qs(urlsplit(self.path).query)

    # --- dispatch ----------------------------------------------------------
    def do_GET(self):
        self.handle_any('GET')

    def do_POST(self):
        self.handle_any('POST')

    def do_PATCH(self):
        self.handle_any('PATCH')

    def do_DELETE(self):
        self.handle_any('DELETE')

    def handle_any(self, method):
        parts, query = self.route()
        if parts == ['health']:
            return self.send_json(200, {'ok': True, 'service': 'mock-connector', 'mock': True})
        if not self.authorized():
            return self.send_json(401, {'error': 'invalid_token', 'detail': 'mock expects any bearer value'})
        try:
            if not parts or parts[0] != 'v1':
                return self.send_json(404, {'error': 'not_found'})
            tail = parts[1:]
            if tail == ['sectors'] and method == 'GET':
                return self.send_json(200, {'items': STATE['sectors'], 'total': len(STATE['sectors'])})
            if tail == ['suppliers'] and method == 'GET':
                items = list(STATE['suppliers'].values())
                return self.send_json(200, {'items': items, 'total': len(items)})
            if tail == ['suppliers'] and method == 'POST':
                data = self.body() or {}
                ident = 'sup-' + str(len(STATE['suppliers']) + 1)
                STATE['suppliers'][ident] = {'id': ident, 'name': data.get('name', ''),
                                             'country': data.get('country', ''),
                                             'contacts': data.get('contacts', [])}
                return self.send_json(201, STATE['suppliers'][ident])
            if tail == ['quotations'] and method == 'GET':
                items = [q for q in STATE['quotations'].values()
                         if not query.get('rfq_id') or q['rfq_id'] == query['rfq_id'][0]]
                return self.send_json(200, {'items': items, 'total': len(items)})
            if tail == ['export'] and method == 'GET':
                return self.export(query)
            if tail == ['publications'] and method == 'GET':
                # Everything this connector was actually asked to publish, as it received it.
                # A binding test asserts the stored intent equals the approved one; an empty log
                # is the proof that a refused approval opened no connection at all.
                return self.send_json(200, {'items': list(STATE['publications']),
                                            'total': len(STATE['publications'])})
            if tail == ['mock', 'behaviour']:
                # Development control: make the connector answer asynchronously, or go back to a
                # synchronous publication. It changes only what this mock reports back.
                if method == 'GET':
                    return self.send_json(200, {'publishing': dict(STATE['behaviour'])})
                data = self.body() or {}
                wanted = data.get('publish')
                if wanted not in ('published', 'pending'):
                    return self.send_json(422, {'error': 'invalid_behaviour',
                                                'detail': "publish must be 'published' or 'pending'"})
                STATE['behaviour']['publish'] = wanted
                return self.send_json(200, {'publishing': dict(STATE['behaviour'])})
            if tail == ['sync'] and method == 'POST':
                return self.sync()
            if len(tail) >= 1 and tail[0] in COLLECTIONS:
                key, segment, prefix = COLLECTIONS[tail[0]]
                if len(tail) == 1:
                    if method == 'GET':
                        return self.list_records(query, key)
                    if method == 'POST':
                        return self.create_record(key, prefix)
                else:
                    return self.one_record(method, key, segment,
                                           tail[1], tail[2] if len(tail) > 2 else None)
            return self.send_json(404, {'error': 'not_found'})
        except Exception as error:  # noqa: BLE001 - mock must stay alive
            return self.send_json(500, {'error': 'gateway_error', 'detail': type(error).__name__})

    # --- records (both families) -------------------------------------------
    def list_records(self, query, key):
        items = [r for r in STATE[key].values() if r.get('collection', 'active') != 'deleted']
        if query.get('status'):
            items = [r for r in items if r['status'] == query['status'][0]]
        return self.send_json(200, {'items': items, 'total': len(items), 'next_cursor': None})

    def create_record(self, key, prefix):
        data = self.body()
        if not isinstance(data, dict) or not isinstance(data.get('record'), dict):
            return self.send_json(422, {'error': 'invalid_body', 'detail': 'record required'})
        record = dict(data['record'])
        ident = record.get('id') or prefix + str(len(STATE[key]) + 1)
        if ident in STATE[key]:
            return self.send_json(409, {'error': 'revision_conflict'})
        record.update(id=ident, revision=1, status='draft', collection='active',
                      reporting={'platformId': 'mock-eg', 'publishedAt': None})
        STATE[key][ident] = record
        return self.send_json(201, {'id': ident, 'revision': 1, 'status': 'draft'})

    def one_record(self, method, key, segment, ident, action):
        record = STATE[key].get(ident)
        if not record:
            return self.send_json(404, {'error': 'not_found'})
        if action is None and method == 'GET':
            return self.send_json(200, record)
        if action is None and method == 'PATCH':
            data = self.body() or {}
            if data.get('revision') != record['revision']:
                return self.send_json(409, {'error': 'revision_conflict'})
            update = data.get('record') or {}
            if not isinstance(update, dict):
                return self.send_json(422, {'error': 'invalid_body'})
            for field in ('title', 'company', 'sector', 'description', 'location', 'reference',
                          'expiry', 'platform', 'offers', 'activity', 'contact', 'email',
                          'phone', 'whatsapp', 'website', 'products', 'received_at'):
                if field in update:
                    record[field] = update[field]
            record['revision'] += 1
            record['status'] = 'draft'
            return self.send_json(200, {'id': ident, 'revision': record['revision']})
        if action is None and method == 'DELETE':
            record['collection'] = 'deleted'
            return self.send_json(200, {'id': ident, 'collection': 'deleted',
                                        'restorable_until': 'unbounded (mock)'})
        if action == 'approve' and method == 'POST':
            data = self.body() or {}
            if data.get('revision') != record['revision']:
                return self.send_json(409, {'error': 'revision_conflict'})
            record['status'] = 'approved'
            return self.send_json(200, {'id': ident, 'revision': record['revision'],
                                        'status': 'approved'})
        if action == 'publish' and method == 'POST':
            return self.publish(key, segment, ident, record)
        if action == 'unpublish' and method == 'POST':
            data = self.body() or {}
            record['status'] = 'approved'
            record['reporting']['publishedAt'] = None
            return self.recorded(key, segment, 'unpublish', ident, data, 200,
                                 {'id': ident, 'status': 'unpublished', 'published': False,
                                  'withdrawn_at': now()})
        if action == 'restore' and method == 'POST':
            record['collection'] = 'active'
            return self.send_json(200, {'id': ident, 'collection': 'active'})
        if action == 'attachments' and method == 'POST':
            return self.upload_attachment(ident)
        return self.send_json(404, {'error': 'not_found'})

    def publish(self, key, segment, ident, record):
        """Answer the contract's publish: a status verbatim, and a url only when it is live.

        An RFQ is published once its platform-side revision is approved (the RFQ contract's own
        rule). A record the bridge publishes carries the owner approval id it already spent, and
        that approval is the authority this mock is handed, so it is accepted instead — the bridge
        never calls `/approve` on the platform for a supplier request.
        """
        data = self.body() or {}
        if record['status'] != 'approved' and not data.get('approval_id'):
            return self.recorded(key, segment, 'publish', ident, data, 409,
                                 {'error': 'not_approved',
                                  'detail': 'approve the current revision first'})
        if STATE['behaviour'].get('publish') == 'pending':
            # Asynchronous platform: accepted for processing, nothing is public yet.
            return self.recorded(key, segment, 'publish', ident, data, 202,
                                 {'id': ident, 'status': 'pending', 'mock': True,
                                  'detail': 'queued; discovered later by sync'})
        record['status'] = 'published'
        record['reporting']['publishedAt'] = now()
        record['reporting']['reference'] = ident
        return self.recorded(key, segment, 'publish', ident, data, 202,
                             {'id': ident, 'url': f'https://mock.invalid/{segment}/{ident}',
                              'status': 'published', 'published_at': now(), 'mock': True})

    def upload_attachment(self, ident):
        data = self.body() or {}
        name = data.get('name')
        if not safe_name(name):
            return self.send_json(422, {'error': 'unsafe_attachment_name',
                                        'detail': 'plain filename required'})
        try:
            blob = base64.b64decode(data.get('content_base64') or '', validate=True)
        except (binascii.Error, ValueError):
            return self.send_json(422, {'error': 'invalid_base64_payload'})
        if not blob or len(blob) > 10 * 1024 * 1024:
            return self.send_json(413, {'error': 'payload_too_large'})
        digest = hashlib.sha256(blob).hexdigest()
        if data.get('sha256') and data['sha256'] != digest:
            return self.send_json(422, {'error': 'sha256_mismatch'})
        key = (ident, data.get('language', 'ar'), data.get('slot', 0))
        STATE['attachments'][key] = {'name': name, 'size': len(blob), 'sha256': digest}
        return self.send_json(201, {'id': ident, 'name': name, 'size': len(blob), 'sha256': digest})

    def sync(self):
        published = []
        for key, segment, _prefix in COLLECTIONS.values():
            published.extend({'id': ident, 'url': f'https://mock.invalid/{segment}/{ident}'}
                             for ident, record in STATE[key].items()
                             if record.get('status') == 'published')
        checked = sum(len(STATE[key]) for key, _segment, _prefix in COLLECTIONS.values())
        return self.send_json(200, {'platform_id': 'mock-eg', 'checked': checked,
                                    'updated': 0, 'published': published, 'errors': []})

    def export(self, query):
        items = list(STATE['rfqs'].values())
        if query.get('format') == ['csv']:
            header = 'id,name_ar,name_en,status,reference'
            lines = [header] + [f"{r['id']},\"{r['title']['ar']}\",\"{r['title']['en']}\",{r['status']},"
                                f"{r.get('reference', '')}" for r in items]
            return self.send_json(200, {'format': 'csv', 'content': '\r\n'.join(lines)})
        return self.send_json(200, {'format': 'json', 'content': json.dumps(items, ensure_ascii=False)})


def main():
    parser = argparse.ArgumentParser(description='MOCK RFQ Desk connector (development only)')
    parser.add_argument('--port', type=int, default=8899)
    parser.add_argument('--host', default='127.0.0.1')
    args = parser.parse_args()
    seed()
    print(BANNER)
    print('MOCK CONNECTOR — development only. Nothing here is persisted or really published.')
    print('Do not register this service as a production platform.')
    print(f'Listening on http://{args.host}:{args.port}')
    print(BANNER)
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == '__main__':
    main()
