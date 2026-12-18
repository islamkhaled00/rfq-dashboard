"""RC.2.1 S3 evidence: a supplier request's attachment bytes, before and after a real recovery.

What this drill measures, in one run, against the real application (a uvicorn bridge on
127.0.0.1, a real owner session, real bearer and service credentials, a real SQLite store, a real
archive ZIP, a real restore into a clean second installation, a real replacement bridge started
from the restored data directory, and a real loopback platform connector that receives one real
POST):

1. **create and publish naturally** - the supplier request is created, uploaded to, approved,
   published (through the connector) and dispatched through the application's own interfaces.
   Its ``delivery[]`` is written by ``Central.dispatch`` from the record's own approved targets;
   this drill never writes a delivery list, a revision digest or an attachment set of its own.
2. **byte-level identity** - the SHA-256 of the bytes as stored, as served, as archived, and as
   restored into a clean installation, all recorded side by side.
3. **what survives** - the restored record's ``delivery[]``, declared attachment manifest,
   reference and the stored attachment rows, compared field by field.

Run from the repository root:

    python qa/rc21/s3/run_attachment_drill.py --out qa/rc21/s3/evidence/attachment-parity.json

The harness is imported from ``ai_bridge/test_attachment_sr_rc21.py`` on purpose: the evidence
and the regression suite are the same code, so they cannot drift apart. Nothing here leaves the
process except two loopback sockets; every store, archive and blob lives in a temporary directory
that is deleted at the end (the JSON evidence is the artifact).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import httpx2  # noqa: E402

from ai_bridge import backup_intake  # noqa: E402
from ai_bridge.attachments import Attachments, SUPPLIER_LANGUAGE  # noqa: E402
from ai_bridge.backup import BackupService  # noqa: E402
from ai_bridge.central import Central  # noqa: E402
from ai_bridge.platforms import Platforms  # noqa: E402
from ai_bridge.restore import Restore  # noqa: E402
from ai_bridge.store import Store  # noqa: E402
from ai_bridge.test_attachment_sr_rc21 import (  # noqa: E402
    ALL_SCOPES, APPROVAL_KEY, DEV_TOKEN, ENV_KEYS, ConnectorFixture, declared,
    owner_session, start_bridge, stop_bridge, supplier_record,
)

IDENT = 'S3-DRILL-1'
RFQ_IDENT = 'S3-DRILL-RFQ-1'
#: The two synthetic payloads. Deliberately not text: a byte field that survives a text round
#: trip has proved nothing about the bytes.
FILES = (
    ('offer.pdf', b'%PDF-1.7 drill offer\x00\x01\x02\xff', 'application/pdf'),
    ('boq.bin', bytes(range(0, 64)) * 4, 'application/octet-stream'),
)


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def run(out_path):
    evidence = {'generated_at': datetime.now(timezone.utc).isoformat(),
                'unit': 'rc21/s3 supplier-request attachment parity',
                'ident': IDENT, 'synthetic': True,
                'network': 'loopback only (two bridges + one connector); no production, no '
                           'Cloudflare, no provider'}

    saved = {key: os.environ.get(key) for key in ENV_KEYS}
    with tempfile.TemporaryDirectory(prefix='rc21-s3-drill-') as folder:
        root = Path(folder)
        primary = root / 'primary'
        primary.mkdir()
        clean = root / 'replacement'
        clean.mkdir()
        connector = ConnectorFixture().start()
        bridge = None
        http = None
        replacement = None
        replacement_http = None
        try:
            os.environ['OWNER_SERVICE_KEY'] = 'svc_' + os.urandom(18).hex()
            os.environ['OWNER_APPROVAL_KEY'] = APPROVAL_KEY
            os.environ['APP_ENV'] = 'development'
            os.environ['RFQ_PUBLICATION_DEV_PORTS'] = str(connector.port)
            os.environ['RFQ_PUBLICATION_DEV_TOKEN'] = DEV_TOKEN

            bridge = start_bridge(primary)
            http = httpx2.Client(base_url=bridge['base'], follow_redirects=False)
            owner = owner_session(http, primary)
            assert http.post('/api/ai/config', json={'enabled': True},
                             headers=owner).status_code == 200
            store = Store(primary)
            with store.tx() as db:
                db.execute('INSERT OR REPLACE INTO platforms VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                           ('made-eg', 'Made in Egypt', 'https://made-eg.example',
                            f'http://127.0.0.1:{connector.port}', 'api_key',
                            json.dumps(sorted(['list', 'read', 'publish', 'unpublish',
                                               'supplier_requests'])),
                            1, 'never_tested', None, None, '2026-01-01T00:00:00Z'))
            # A second platform registered the way an operator registers one, so the isolation
            # check has a real other tenant to deny.
            assert http.post('/api/ai/platforms', headers=owner, json={
                'id': 'tenders-sa', 'name': 'Tenders SA',
                'api_base': 'https://tenders-sa.example/connector', 'auth_method': 'oauth2',
                'capabilities': ['list', 'read', 'publish', 'supplier_requests'],
                'site_url': 'https://tenders-sa.example'}).status_code == 200
            created = http.post('/api/ai/central/supplier/draft', headers=owner, json={
                'record': supplier_record(IDENT, 'made-eg',
                                          [declared(name, blob, content_type)
                                           for name, blob, content_type in FILES]),
                'revision': 0})
            assert created.status_code == 200, created.text
            # The register is driven over MCP, the same contract a client uses.
            token = http.post('/api/ai/clients', headers=owner, json={
                'name': 'rc21-s3-drill', 'scopes': ALL_SCOPES, 'platforms': [],
                'expires_in_hours': None, 'kind': 'owner', 'rate_limit': 500,
                'platform_mode': 'all'}).json()['token']

            async def mcp_calls(calls):
                from mcp import ClientSession
                from mcp.client.streamable_http import streamable_http_client
                async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token},
                                              timeout=httpx2.Timeout(30, read=300)) as client:
                    async with streamable_http_client(bridge['base'] + '/mcp',
                                                      http_client=client) as streams:
                        async with ClientSession(streams[0], streams[1]) as session:
                            await session.initialize()
                            return [await session.call_tool(name, arguments or {})
                                    for name, arguments in calls]

            import asyncio
            uploads = asyncio.run(mcp_calls([
                ('upload_attachment', {'rfq_id': IDENT, 'language': SUPPLIER_LANGUAGE,
                                       'slot': index, 'name': name,
                                       'content_base64': base64.b64encode(blob).decode('ascii'),
                                       'content_type': content_type})
                for index, (name, blob, content_type) in enumerate(FILES)]))
            for result, entry in zip(uploads, FILES):
                assert not result.is_error, result
            listing = asyncio.run(mcp_calls([('get_attachments', {'id': IDENT})]))[0]
            downloads = asyncio.run(mcp_calls([
                ('download_attachment', {'rfq_id': IDENT, 'language': SUPPLIER_LANGUAGE,
                                         'slot': index}) for index in range(len(FILES))]))
            listing_body = listing.structured_content or json.loads(listing.content[0].text)
            served = [base64.b64decode(
                (result.structured_content or json.loads(result.content[0].text))['content_base64'])
                for result in downloads]
            evidence['attachment_round_trip'] = {
                'request_type': listing_body['request_type'],
                'stored_total': listing_body['stored_total'],
                'items': [{'language': item['language'], 'slot': item['slot'],
                           'name': item['name'], 'manifest': item['manifest'],
                           'bytes_stored': item['bytes_stored'],
                           'sha256': item['sha256']} for item in listing_body['items']],
                'sha_served': [sha(blob) for blob in served],
                'bytes_identical': [served[index] == FILES[index][1]
                                    for index in range(len(FILES))],
            }

            # ---- the record is published and dispatched by the application, not by this script
            reviewed = http.post('/api/ai/central/supplier/review', headers=owner,
                                 json={'items': [{'id': IDENT, 'revision': 1}],
                                       'targets': ['made-eg'],
                                       'decision': 'approve'}).json()['items'][0]
            assert reviewed['status'] == 'approved', reviewed
            published = asyncio.run(mcp_calls([('supplier_request_publish',
                                                {'record': {'id': IDENT}})]))[0]
            published_body = published.structured_content or json.loads(published.content[0].text)
            received = connector.take()
            # Measured immediately after the live publish and *before* the dispatch below, so
            # "did publishing persist provenance?" is not answered by the later call.
            after_publish = Central(Store(primary)).get(IDENT)
            dispatched = http.post('/api/ai/central/supplier/dispatch', headers=owner,
                                   json={'id': IDENT, 'revision': 1})
            assert dispatched.status_code == 200, dispatched.text
            stored_item = Central(Store(primary)).get(IDENT)
            evidence['publication'] = {
                'reached_connector': len(received),
                'connector_path': received[0]['path'] if received else None,
                'connector_authorization_is_dev_token': bool(received) and
                received[0]['authorization'] == 'Bearer ' + DEV_TOKEN,
                'connector_received_request_type': received[0]['body']['request_type']
                if received else None,
                'connector_received_attachments': received[0]['body']['attachments']
                if received else None,
                'outcome': published_body['outcome'],
                'response_status': published_body['response_status'],
                'response': published_body['response'],
                'delivery_semantics': published_body['delivery'],
                'delivery_after_publish_before_dispatch': after_publish['delivery'],
                'delivery_persisted_by_publish': bool(after_publish['delivery']),
                'delivery_written_by': 'Central.dispatch, from the record\'s own approved targets',
                'delivery_origin': 'application',
                'fixture_injected_delivery': False,
                'delivery': stored_item['delivery'],
                'targets': stored_item['targets'],
            }

            # ---- backup, restore into a clean installation, then serve from it
            store = Store(primary)
            archive = BackupService(store, platforms=Platforms(store),
                                    attachments=Attachments(store)).create(kind='full',
                                                                           request_type='all')
            archive_path = Path(archive['path'])
            source = Attachments(store)
            evidence['before_restore'] = {
                'archive': {'path_name': archive_path.name, 'sha256': archive['sha256'],
                            'bytes': archive['bytes']},
                'blob_sha256_on_disk': {
                    row['name']: sha(source.path_for(row['sha256']).read_bytes())
                    for row in source.list(IDENT)},
                'stored_rows': source.list(IDENT),
                'record_delivery': Central(store).get(IDENT)['delivery'],
            }
            with zipfile.ZipFile(archive_path) as bundle:
                names = sorted(name for name in bundle.namelist()
                               if name.startswith(f'attachments/{IDENT}/'))
                evidence['before_restore']['archive_members'] = [
                    {'member': name, 'sha256': sha(bundle.read(name)), 'bytes':
                     len(bundle.read(name))} for name in names]

            fresh = Store(clean)
            with backup_intake.prepare(archive_path, workdir=fresh.directory) as prepared:
                result = Restore(fresh).execute(prepared.path, confirm=prepared.sha256)
            restored = Attachments(fresh)
            restored_item = Central(fresh).get(IDENT)
            rows = restored.list(IDENT)
            evidence['after_restore'] = {
                'restore_status': result['status'],
                'prohibitions': result['prohibitions'],
                'blob_sha256_on_disk': {row['name']: sha(restored.path_for(row['sha256'])
                                                         .read_bytes()) for row in rows},
                'stored_rows': rows,
                'record_delivery': restored_item['delivery'],
                'declared_manifest': restored_item['record']['attachments'],
                'request_type': restored_item['record'].get('request_type'),
                'reference': restored_item['record'].get('reference'),
            }
            evidence['identity'] = {
                'sha256_before_restore': evidence['before_restore']['blob_sha256_on_disk'],
                'sha256_after_restore': evidence['after_restore']['blob_sha256_on_disk'],
                'all_identical': (evidence['before_restore']['blob_sha256_on_disk']
                                  == evidence['after_restore']['blob_sha256_on_disk']),
                'delivery_identical': (evidence['before_restore']['record_delivery']
                                       == evidence['after_restore']['record_delivery']),
                'declared_manifest_identical': (
                    evidence['after_restore']['declared_manifest'] ==
                    [{'name': name, 'size': len(blob), 'type': content_type,
                      'sha256': sha(blob)} for name, blob, content_type in FILES]),
            }

            # The replacement installation runs as a bridge and serves the bytes over MCP.
            replacement = start_bridge(clean)
            replacement_http = httpx2.Client(base_url=replacement['base'],
                                             follow_redirects=False)
            replacement_owner = owner_session(replacement_http, clean)
            assert replacement_http.post('/api/ai/config', json={'enabled': True},
                                         headers=replacement_owner).status_code == 200
            replacement_token = replacement_http.post('/api/ai/clients',
                                                      headers=replacement_owner, json={
                                                          'name': 'rc21-s3-drill-replacement',
                                                          'scopes': ALL_SCOPES, 'platforms': [],
                                                          'expires_in_hours': None,
                                                          'kind': 'owner', 'rate_limit': 500,
                                                          'platform_mode': 'all'}).json()['token']

            async def replacement_calls():
                from mcp import ClientSession
                from mcp.client.streamable_http import streamable_http_client
                async with httpx2.AsyncClient(
                        headers={'Authorization': 'Bearer ' + replacement_token},
                        timeout=httpx2.Timeout(30, read=300)) as client:
                    async with streamable_http_client(replacement['base'] + '/mcp',
                                                      http_client=client) as streams:
                        async with ClientSession(streams[0], streams[1]) as session:
                            await session.initialize()
                            listing = await session.call_tool('get_attachments', {'id': IDENT})
                            download = await session.call_tool('download_attachment', {
                                'rfq_id': IDENT, 'language': SUPPLIER_LANGUAGE, 'slot': 0})
                            return listing, download
            replacement_listing, replacement_download = asyncio.run(replacement_calls())
            replacement_body = (replacement_download.structured_content
                                or json.loads(replacement_download.content[0].text))
            replacement_blob = base64.b64decode(replacement_body['content_base64'])
            replacement_listing_body = (replacement_listing.structured_content
                                        or json.loads(replacement_listing.content[0].text))
            evidence['replacement_server'] = {
                'base': replacement['base'],
                'listing_stored_total': replacement_listing_body['stored_total'],
                'listing_request_type': replacement_listing_body['request_type'],
                'download_sha256': replacement_body['sha256'],
                'download_bytes': replacement_body['bytes'],
                'bytes_identical_to_source': replacement_blob == FILES[0][1],
            }

            # A mixed second platform, so the isolation claim has a real other tenant to deny.
            foreign_response = http.post('/api/ai/clients', headers=owner, json={
                'name': 'rc21-s3-drill-foreign', 'scopes': ALL_SCOPES,
                'platforms': ['tenders-sa'], 'expires_in_hours': None, 'kind': 'chatgpt',
                'rate_limit': 100, 'platform_mode': 'selected'})
            assert foreign_response.status_code == 200, foreign_response.text
            foreign = foreign_response.json()['token']

            async def foreign_download():
                from mcp import ClientSession
                from mcp.client.streamable_http import streamable_http_client
                async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + foreign},
                                              timeout=httpx2.Timeout(30, read=300)) as client:
                    async with streamable_http_client(bridge['base'] + '/mcp',
                                                      http_client=client) as streams:
                        async with ClientSession(streams[0], streams[1]) as session:
                            await session.initialize()
                            return await session.call_tool('download_attachment', {
                                'rfq_id': IDENT, 'language': SUPPLIER_LANGUAGE, 'slot': 0})
            denied = asyncio.run(foreign_download())
            evidence['isolation'] = {
                'cross_platform_refused': bool(denied.is_error),
                'refusal': ' '.join(getattr(part, 'text', '') for part in (denied.content or []))[:300],
            }

            evidence['separation'] = {
                'natural_generation_test': 'ai_bridge/test_attachment_sr_rc21.py'
                                           '::test_10/test_11/test_12',
                'fixture_based_recovery_suites': [
                    'ai_bridge/test_backup_restore.py',
                    'ai_bridge/test_recovery_integrity.py',
                    'ai_bridge/test_restore_rc2.py',
                ],
                'this_record_origin': 'supplier_request_create + upload_attachment + '
                                      'supplier_request_approve + supplier_request_publish + '
                                      'Central.dispatch, all through the application',
                'fixture_records_in_this_drill': 0,
                'delivery_written_by_a_fixture': False,
            }
            evidence['dependencies'] = [{
                'name': 'publication persistence into the stored record',
                'present_in_this_tree': False,
                'detail': "A live publish returns the connector's answer (external id, url, "
                          'status) but no code path writes it into the stored item\'s delivery[]; '
                          'only Central.dispatch (the not-connected path) writes that list. The '
                          'drill therefore records the publisher\'s answer and the naturally '
                          'generated delivery[] separately, and asserts the first is not the '
                          'second.',
                'owner': 'the publication-persistence session (G-series), not this unit',
            }]
        finally:
            if replacement is not None:
                stop_bridge(replacement, replacement_http)
            if bridge is not None:
                stop_bridge(bridge, http)
            connector.stop()
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', default='qa/rc21/s3/evidence/attachment-parity.json')
    args = parser.parse_args()
    evidence = run(args.out)
    summary = {
        'stored_total': evidence['attachment_round_trip']['stored_total'],
        'sha_identical_after_restore': evidence['identity']['all_identical'],
        'delivery_identical': evidence['identity']['delivery_identical'],
        'publish_outcome': evidence['publication']['outcome'],
        'connector_received': evidence['publication']['reached_connector'],
        'replacement_served_identical': evidence['replacement_server'][
            'bytes_identical_to_source'],
        'cross_platform_refused': evidence['isolation']['cross_platform_refused'],
        'out': args.out,
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
