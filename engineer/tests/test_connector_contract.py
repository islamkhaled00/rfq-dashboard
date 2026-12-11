"""Connector acceptance suite. Run it against the mock first, then against your connector.

    python mock_connector/server.py --port 8899 &
    MOCK_BASE=http://127.0.0.1:8899 python tests/test_connector_contract.py

The file is stdlib-only on purpose: an engineer should be able to run it with a bare Python.
Point MOCK_BASE at your service and it becomes your integration test; do not weaken it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import unittest
import uuid
import urllib.error
import urllib.request

BASE = os.environ.get('MOCK_BASE', 'http://127.0.0.1:8899').rstrip('/')
TOKEN = os.environ.get('MOCK_TOKEN', 'dev-token-not-a-secret')
# A connector may be long-lived, so every run uses fresh ids instead of assuming an empty store.
RUN = uuid.uuid4().hex[:6]


def new_id(name):
    return f'{name}-{RUN}'

RECORD = {
    'id': 'ENG-CT-1',
    'title': {'ar': 'طلب اختبار عقد', 'en': 'Contract test request'},
    'company': {'ar': 'شركة الاختبار', 'en': 'Contract Test Co'},
    'sector': {'ar': 'التعبئة والتغليف', 'en': 'Packaging'},
    'description': {'ar': 'وصف', 'en': 'Description'},
    'location': {'ar': 'مصر', 'en': 'Egypt'},
    'reference': 'ENG-CT-REF',
    'platform': 'supply',
    'expiry': '2027-09-01',
    'offers': [],
    'activity': [],
}


def call(path, method='GET', body=None, token=TOKEN):
    data = None if body is None else json.dumps(body).encode('utf-8')
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header('content-type', 'application/json')
    if token:
        request.add_header('authorization', 'Bearer ' + token)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
            return response.status, json.loads(raw or b'{}')
    except urllib.error.HTTPError as error:
        try:
            raw = error.read()
        finally:
            error.close()
        try:
            return error.code, json.loads(raw or b'{}')
        except ValueError:
            return error.code, {'error': 'non_json', 'raw': raw[:120].decode('utf-8', 'replace')}


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        status, health = call('/health')
        if status != 200:
            raise unittest.SkipTest(f'connector not reachable at {BASE}: {status} {health}')

    def test_01_authentication_fails_closed(self):
        status, body = call('/v1/rfqs', token='')
        self.assertEqual(status, 401, body)
        self.assertEqual(body.get('error'), 'invalid_token')
        status, body = call('/v1/rfqs', token='')
        self.assertEqual(status, 401)

    def test_02_sectors_and_capabilities(self):
        status, body = call('/v1/sectors')
        self.assertEqual(status, 200)
        self.assertGreaterEqual(body['total'], 1)
        self.assertIn('ar', body['items'][0]['name'])

    def test_03_create_read_update(self):
        status, created = call('/v1/rfqs', 'POST', {'record': {**RECORD, 'id': new_id('ENG-CT-1')}})
        self.assertIn(status, (200, 201), created)
        ident, revision = created['id'], created['revision']
        self.assertEqual(created['status'], 'draft')

        status, read = call(f'/v1/rfqs/{ident}')
        self.assertEqual(status, 200)
        self.assertEqual(read['title']['en'], RECORD['title']['en'])
        self.assertEqual(read['collection'], 'active')

        status, updated = call(f'/v1/rfqs/{ident}', 'PATCH',
                               {'revision': revision, 'record': {'description': {'ar': 'محدث', 'en': 'Updated'}}})
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated['revision'], revision + 1)

        stale = call(f'/v1/rfqs/{ident}', 'PATCH',
                     {'revision': revision, 'record': {'description': {'ar': '', 'en': ''}}})
        self.assertEqual(stale[0], 409)
        self.assertEqual(stale[1]['error'], 'revision_conflict')

    def test_04_publish_requires_approval_then_gives_a_public_url(self):
        ident = new_id('ENG-CT-PUB')
        call('/v1/rfqs', 'POST', {'record': {**RECORD, 'id': ident}})
        status, refused = call(f'/v1/rfqs/{ident}/publish', 'POST', {'revision': 1})
        self.assertEqual(status, 409, refused)
        self.assertEqual(refused['error'], 'not_approved')

        status, approved = call(f'/v1/rfqs/{ident}/approve', 'POST',
                                {'revision': 1, 'approved_by': 'owner', 'approved_at': '2026-12-11T00:00:00Z'})
        self.assertEqual(status, 200, approved)
        self.assertEqual(approved['status'], 'approved')

        status, published = call(f'/v1/rfqs/{ident}/publish', 'POST', {'revision': 1})
        self.assertIn(status, (200, 202), published)
        url = published.get('url')
        self.assertTrue(url and url.startswith('https://'), url)
        self.assertNotIn('@', url.split('/')[2])

        status, withdrawn = call(f'/v1/rfqs/{ident}/unpublish', 'POST', {'reason': 'contract test'})
        self.assertEqual(status, 200, withdrawn)
        self.assertFalse(withdrawn['published'])

    def test_05_soft_delete_and_restore(self):
        ident = new_id('ENG-CT-DEL')
        call('/v1/rfqs', 'POST', {'record': {**RECORD, 'id': ident}})
        status, deleted = call(f'/v1/rfqs/{ident}', 'DELETE')
        self.assertEqual(status, 200, deleted)
        self.assertEqual(deleted['collection'], 'deleted')
        status, restored = call(f'/v1/rfqs/{ident}/restore', 'POST', {})
        self.assertEqual(status, 200, restored)
        self.assertEqual(restored['collection'], 'active')

    def test_06_attachments_are_validated_and_hashed(self):
        ident = new_id('ENG-CT-ATT')
        call('/v1/rfqs', 'POST', {'record': {**RECORD, 'id': ident}})
        blob = b'%PDF-1.4 contract test payload'
        good = base64.b64encode(blob).decode()
        status, stored = call(f'/v1/rfqs/{ident}/attachments', 'POST', {
            'language': 'ar', 'slot': 0, 'name': 'spec.pdf', 'content_type': 'application/pdf',
            'content_base64': good, 'sha256': hashlib.sha256(blob).hexdigest()})
        self.assertEqual(status, 201, stored)
        self.assertEqual(stored['sha256'], hashlib.sha256(blob).hexdigest())

        for name, code in (('../evil.pdf', 'unsafe_attachment_name'), ('CON.pdf', 'unsafe_attachment_name')):
            with self.subTest(name=name):
                status, refused = call(f'/v1/rfqs/{ident}/attachments', 'POST', {
                    'language': 'ar', 'slot': 1, 'name': name, 'content_base64': good})
                self.assertEqual(status, 422, refused)
                self.assertEqual(refused['error'], code)

        status, mismatch = call(f'/v1/rfqs/{ident}/attachments', 'POST', {
            'language': 'ar', 'slot': 2, 'name': 'x.pdf', 'content_base64': good, 'sha256': '0' * 64})
        self.assertEqual(status, 422)
        self.assertEqual(mismatch['error'], 'sha256_mismatch')

    def test_07_sync_reports_real_publications_only(self):
        status, sync = call('/v1/sync', 'POST', {'since': '2026-01-01T00:00:00Z'})
        self.assertEqual(status, 200, sync)
        self.assertGreaterEqual(sync['checked'], 1)
        for item in sync['published']:
            self.assertTrue(item['url'].startswith('https://'))
        self.assertIsInstance(sync['errors'], list)

    def test_08_export_is_not_empty_contract_text(self):
        status, exported = call('/v1/export?format=csv')
        self.assertEqual(status, 200)
        self.assertEqual(exported['format'], 'csv')
        self.assertTrue(exported['content'].splitlines()[0].startswith('id,'))
        status, unknown = call('/v1/rfqs/THIS-DOES-NOT-EXIST')
        self.assertEqual(status, 404)
        self.assertEqual(unknown['error'], 'not_found')


if __name__ == '__main__':
    if not BASE:
        print('MOCK_BASE is required', file=sys.stderr)
        raise SystemExit(2)
    unittest.main(verbosity=2)
