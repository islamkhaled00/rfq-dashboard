#!/usr/bin/env python3
"""Drive one RC.2 packaged backup/restore drill against a *running* extracted bridge.

Every step here is something the shipped surface exposes — an owner-console route, a client
credential, an MCP tool. Nothing reaches into the database except the read-only `counts` and
`verify` subcommands, which exist to compare two environments after a restore.

    python drill_api.py bootstrap   --base http://127.0.0.1:8811 --data-dir <A/data> --out cookie.txt
    python drill_api.py client      --base ... --cookie cookie.txt --out token.txt
    python drill_api.py approve-backup --base ... --token token.txt --cookie cookie.txt
    python drill_api.py call backup_status --base ... --token ... --json '{"id":"..."}'
    python drill_api.py counts      --data-dir <dir> --out counts.json
    python drill_api.py verify      --data-dir A --data-dir-b B --seed <A-seed.json> --out verify.json
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

UI_ORIGIN = 'http://127.0.0.1:8788'


def http(method, url, body=None, headers=None, timeout=60):
    data = None if body is None else json.dumps(body).encode('utf-8')
    hdrs = {'Content-Type': 'application/json'} if data else {}
    hdrs.update(headers or {})
    request = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            payload = json.loads(raw.decode('utf-8')) if raw else None
            return response.status, payload, dict(response.headers)
    except urllib.error.HTTPError as failure:
        raw = failure.read().decode('utf-8', 'replace')
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {'raw': raw[:500]}
        return failure.code, payload, dict(failure.headers)


def mcp(base, token, tool, arguments):
    """One MCP tools/call, the same handshake the shipped owner-backup tool performs."""
    endpoint = base.rstrip('/') + '/mcp'
    session = {}

    def post(payload):
        headers = {'Content-Type': 'application/json',
                   'Accept': 'application/json, text/event-stream',
                   'Authorization': f'Bearer {token}',
                   'User-Agent': 'rc2-drill/1',
                   'MCP-Protocol-Version': '2025-06-18'}
        if session.get('id'):
            headers['Mcp-Session-Id'] = session['id']
        request = urllib.request.Request(endpoint, data=json.dumps(payload).encode('utf-8'),
                                         headers=headers, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                raw = response.read()
                ctype = response.headers.get('content-type', '')
                if response.headers.get('mcp-session-id'):
                    session['id'] = response.headers['mcp-session-id']
        except urllib.error.HTTPError as failure:
            detail = failure.read().decode('utf-8', 'replace')
            raise SystemExit(f'http_{failure.code}: {detail[:600]}')
        if 'text/event-stream' in ctype:
            for line in raw.decode('utf-8').splitlines():
                if line.startswith('data:'):
                    raw = line[5:].strip().encode('utf-8')
        return json.loads(raw.decode('utf-8'))

    post({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
          'params': {'protocolVersion': '2025-06-18', 'capabilities': {},
                     'clientInfo': {'name': 'rc2-drill', 'version': '1'}}})
    reply = post({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                  'params': {'name': tool, 'arguments': arguments}})
    if 'error' in reply:
        raise SystemExit(f'tool_error: {json.dumps(reply["error"])[:600]}')
    result = reply['result']
    if result.get('isError'):
        raise SystemExit(f'tool_refused: {json.dumps(result)[:800]}')
    content = result.get('content') or []
    for block in content:
        if block.get('type') == 'text':
            try:
                return json.loads(block['text'])
            except ValueError:
                return {'text': block['text']}
    return result


def owner_cookie(base, data_dir, out):
    """Redeem the single-use bootstrap link the bridge writes on start (owner-access.html).

    The route answers 303 to the UI origin and carries the owner cookie on that response, so
    the redirect must not be followed: there is no UI server in this drill, and following it
    would discard the Set-Cookie header that *is* the result.
    """
    page = (Path(data_dir) / 'owner-access.html').read_text(encoding='utf-8')
    match = re.search(r'href="([^"]*?code=([^"&]+))"', page)
    if not match:
        raise SystemExit('bootstrap_link_not_found: owner-access.html carries no code')
    url = html.unescape(match.group(1))

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(urllib.request.Request(url), timeout=10) as response:
            status, headers = response.status, dict(response.headers)
    except urllib.error.HTTPError as failure:
        status, headers = failure.code, dict(failure.headers)
    cookie = ''
    raw_cookie = headers.get('Set-Cookie') or headers.get('set-cookie') or ''
    for value in raw_cookie.split(','):
        if value.strip().startswith('rfq_owner='):
            cookie = value.strip().split(';')[0]
    if not cookie:
        raise SystemExit(f'bootstrap_failed: HTTP {status} {headers}')
    Path(out).write_text(cookie.split('=', 1)[1], encoding='utf-8')
    print(json.dumps({'step': 'bootstrap', 'status': status,
                      'cookie': cookie.split('=', 1)[0] + '=<redacted>',
                      'redirected_to': headers.get('Location') or headers.get('location')},
                     indent=2))


def bearer(token):
    return {'Authorization': f'Bearer {token}'}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('bootstrap')
    p.add_argument('--base', required=True)
    p.add_argument('--data-dir', required=True)
    p.add_argument('--out', required=True)

    p = sub.add_parser('client')
    p.add_argument('--base', required=True)
    p.add_argument('--cookie', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--name', default='owner-backup (drill)')
    p.add_argument('--scopes', default='mcp.access,backup.create,backup.read,backup.verify,'
                                       'backup.download,restore.preview,restore.execute')
    p.add_argument('--kind', default='owner')
    p.add_argument('--platform-mode', default='all')

    p = sub.add_parser('approve-backup')
    p.add_argument('--base', required=True)
    p.add_argument('--token', required=True)
    p.add_argument('--cookie', required=True)
    p.add_argument('--kind', default='full')

    p = sub.add_parser('call')
    p.add_argument('tool')
    p.add_argument('--base', required=True)
    p.add_argument('--token', required=True)
    p.add_argument('--json', default='{}')

    p = sub.add_parser('http')
    p.add_argument('method')
    p.add_argument('path')
    p.add_argument('--base', required=True)
    p.add_argument('--cookie', default='')
    p.add_argument('--token', default='')
    p.add_argument('--json', default='')

    p = sub.add_parser('counts')
    p.add_argument('--data-dir', required=True)
    p.add_argument('--out', default='')

    p = sub.add_parser('verify')
    p.add_argument('--data-dir', required=True)
    p.add_argument('--data-dir-b', required=True)
    p.add_argument('--seed', required=True)
    p.add_argument('--archive', required=True)
    p.add_argument('--out', default='')

    args = parser.parse_args()
    out = {}

    if args.cmd == 'bootstrap':
        owner_cookie(args.base, args.data_dir, args.out)
        return 0

    if args.cmd == 'client':
        cookie = Path(args.cookie).read_text(encoding='utf-8').strip()
        status, payload, _ = http('POST', args.base + '/api/ai/clients',
                                  {'name': args.name, 'scopes': args.scopes.split(','),
                                   'platforms': [], 'expires_in_hours': None,
                                   'kind': args.kind, 'rate_limit': 600,
                                   'platform_mode': args.platform_mode},
                                  {'Cookie': f'rfq_owner={cookie}', 'Origin': UI_ORIGIN,
                                   'X-RFQ-Review': '1'})
        if status != 200:
            raise SystemExit(f'client_create_failed: HTTP {status} {payload}')
        Path(args.out).write_text(payload['token'], encoding='utf-8')
        out = {k: v for k, v in payload.items() if k != 'token'}
        out['token'] = '<redacted>'
        print(json.dumps({'step': 'create_client', 'status': status, 'client': out}, indent=2))
        return 0

    if args.cmd == 'approve-backup':
        token = Path(args.token).read_text(encoding='utf-8').strip()
        cookie = Path(args.cookie).read_text(encoding='utf-8').strip()
        filed_status, filed, _ = http(
            'POST', args.base + '/api/ai/approvals',
            {'tool': 'backup_create', 'target': 'database',
             'params': {'kind': args.kind, 'attachments': True},
             'reason': 'RC.2 packaged disaster-recovery drill'},
            bearer(token))
        if filed_status != 200:
            raise SystemExit(f'approval_filing_failed: HTTP {filed_status} {filed}')
        ident = filed['id']
        decided_status, decided, _ = http(
            'POST', args.base + f'/api/ai/approvals/{ident}/decision',
            {'decision': 'approve'},
            {'Cookie': f'rfq_owner={cookie}', 'Origin': UI_ORIGIN, 'X-RFQ-Review': '1'})
        print(json.dumps({'step': 'approval', 'filed': filed, 'filed_http': filed_status,
                          'decision_http': decided_status, 'decided': decided}, indent=2))
        return 0 if decided_status == 200 else 2

    if args.cmd == 'call':
        token = Path(args.token).read_text(encoding='utf-8').strip()
        out = mcp(args.base, token, args.tool, json.loads(args.json))
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == 'http':
        headers = {'Origin': UI_ORIGIN, 'X-RFQ-Review': '1'}
        if args.cookie:
            headers['Cookie'] = f'rfq_owner={Path(args.cookie).read_text().strip()}'
        if args.token:
            headers['Authorization'] = f"Bearer {Path(args.token).read_text().strip()}"
        status, payload, _ = http(args.method, args.base + args.path,
                                  json.loads(args.json) if args.json else None, headers)
        print(json.dumps({'status': status, 'payload': payload}, indent=2))
        return 0 if status < 400 else 2

    if args.cmd == 'counts':
        out = table_counts(Path(args.data_dir))
        if args.out:
            Path(args.out).write_text(json.dumps(out, indent=2), encoding='utf-8')
        print(json.dumps(out, indent=2))
        return 0

    if args.cmd == 'verify':
        context = archive_context(Path(args.archive))
        out = compare(Path(args.data_dir), Path(args.data_dir_b), json.loads(
            Path(args.seed).read_text(encoding='utf-8')), context)
        if args.out:
            Path(args.out).write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding='utf-8')
        print(json.dumps(out, indent=2, ensure_ascii=False)[:8000])
        return 0 if out['ok'] else 2

    return 1


TABLES = ('central_drafts', 'central_versions', 'central_events', 'suppliers',
          'supplier_contacts', 'dispatches', 'quotations', 'emails', 'attachments',
          'audit', 'publications', 'platforms', 'clients', 'approvals', 'settings')


def table_counts(directory: Path):
    import sqlite3
    path = directory / 'rfq.sqlite3'
    db = sqlite3.connect(f'file:{path.as_posix()}?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    counts = {name: (db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]
                     if name in present else None) for name in TABLES}
    if 'restore_journal' in present:
        counts['restore_journal'] = db.execute('SELECT COUNT(*) FROM restore_journal').fetchone()[0]
    soft = db.execute("SELECT COUNT(*) FROM central_drafts WHERE payload LIKE "
                      "'%\"collection\":\"deleted\"%'").fetchone()[0]
    emails = dict(db.execute('SELECT state, COUNT(*) FROM emails GROUP BY state').fetchall())
    audit = [dict(row) for row in db.execute(
        'SELECT client, tool, ok, detail FROM audit ORDER BY seq DESC LIMIT 12')]
    db.close()
    return {'data_dir': str(directory), 'counts': counts, 'soft_deleted': soft,
            'emails_by_state': emails, 'audit_tail': audit}


def payloads(directory: Path):
    import sqlite3
    db = sqlite3.connect(f'file:{(directory / "rfq.sqlite3").as_posix()}?mode=ro', uri=True)
    rows = db.execute('SELECT id, payload FROM central_drafts ORDER BY id').fetchall()
    db.close()
    return {ident: json.loads(payload) for ident, payload in rows}


def rel(directory: Path, sql: str):
    import sqlite3
    db = sqlite3.connect(f'file:{(directory / "rfq.sqlite3").as_posix()}?mode=ro', uri=True)
    rows = [tuple(row) for row in db.execute(sql).fetchall()]
    db.close()
    return rows


def archive_context(archive: Path):
    """What the decrypted archive itself says it carries: manifest counts, ids, soft deletes."""
    import zipfile
    with zipfile.ZipFile(archive) as bundle:
        manifest = json.loads(bundle.read('manifest.json'))
        requests = json.loads(bundle.read(manifest.get('requests_file') or 'requests.json'))
        ids = [item.get('id') for item in requests if isinstance(item, dict)]
        try:
            deleted = json.loads(bundle.read('deleted.json'))
        except KeyError:
            deleted = []
    return {'counts': manifest.get('counts'), 'carried_ids': ids,
            'deleted_ids': [item.get('id') for item in deleted if isinstance(item, dict)]}


def compare(a: Path, b: Path, seed: dict, manifest: dict | None = None):
    ca, cb = table_counts(a), table_counts(b)
    pa, pb = payloads(a), payloads(b)
    manifest_counts = (manifest or {}).get('counts') or {}
    carried = set(manifest.get('carried_ids') or []) or set(pb)

    # 1. records: ids as the archive carries them; the record *body* preserved; and the
    #    documented normalisations (pending review, no targets, no approval hash, no delivery).
    def body(record):
        return {k: v for k, v in (record or {}).items() if k != 'status'}

    rec = {'ids_equal': set(pb) == carried, 'count_a': len(pa), 'count_b': len(pb),
           'archive_carried': len(carried),
           'body_mismatches': [], 'revision_mismatches': [], 'reporting_missing': [],
           'collection_mismatches': [],
           'status_forced_pending': [], 'status_values_on_b': {},
           'targets_cleared': 0, 'approval_hash_cleared': 0, 'delivery_cleared': 0}
    for ident in sorted(set(pa) & set(pb)):
        if body(pa[ident]['record']) != body(pb[ident]['record']):
            rec['body_mismatches'].append(ident)
        if pa[ident].get('revision') != pb[ident].get('revision'):
            rec['revision_mismatches'].append(ident)
        ra = (pa[ident]['record'].get('reporting') or {})
        rb = (pb[ident]['record'].get('reporting') or {})
        if ra.get('platformId') != rb.get('platformId') or ra.get('reference') != rb.get('reference'):
            rec['reporting_missing'].append({'id': ident, 'a': ra, 'b': rb})
        if pa[ident]['record'].get('collection') != pb[ident]['record'].get('collection'):
            rec['collection_mismatches'].append(ident)
        if pb[ident]['record'].get('status') != 'pending':
            rec['status_forced_pending'].append(
                {'id': ident, 'status_a': pa[ident]['record'].get('status'),
                 'status_b': pb[ident]['record'].get('status')})
        rec['status_values_on_b'][pb[ident]['record'].get('status')] = \
            rec['status_values_on_b'].get(pb[ident]['record'].get('status'), 0) + 1
        rec['targets_cleared'] += 1 if pb[ident].get('targets') == [] else 0
        rec['approval_hash_cleared'] += 1 if pb[ident].get('approved_hash') is None else 0
        rec['delivery_cleared'] += 1 if pb[ident].get('delivery') == [] else 0
    rec['status_downgraded'] = [{'id': ident,
                                 'a': pa[ident]['record'].get('status'),
                                 'b': pb[ident]['record'].get('status')}
                                for ident in sorted(set(pa) & set(pb))
                                if pa[ident]['record'].get('status') != pb[ident]['record'].get('status')]

    # 2. relationships, compared on the records the archive actually carries
    known = set(pb)
    rels = {}
    for label, sql in (
        ('dispatch_supplier_to_rfq', 'SELECT id, rfq_id, supplier_id FROM dispatches ORDER BY id'),
        ('quotations_rfq_supplier', 'SELECT id, rfq_id, supplier_id FROM quotations ORDER BY id'),
        ('supplier_contacts', 'SELECT id, supplier_id, email FROM supplier_contacts ORDER BY id'),
        ('emails', 'SELECT id, rfq_id, state FROM emails ORDER BY id'),
    ):
        ra = [row for row in rel(a, sql) if label == 'supplier_contacts' or row[1] in known]
        rb = rel(b, sql)
        if label == 'emails':
            # state is deliberately coerced on restore; compare ids and rfq binding only
            ra = [(row[0], row[1]) for row in ra]
            rb = [(row[0], row[1]) for row in rb]
        else:
            rb = [row for row in rb if label == 'supplier_contacts' or row[1] in known]
        rels[label] = {'rows_a_in_scope': len(ra), 'rows_b': len(rb), 'identical': ra == rb,
                       'only_in_a': [x for x in ra if x not in rb][:5],
                       'only_in_b': [x for x in rb if x not in ra][:5]}

    # 3. publications. Two separate things, and they behave differently:
    #    (a) the record's reporting metadata (platformId, reference) is part of the record body
    #        and must survive the round trip;
    #    (b) the `delivery` list (external publication id, url, publishedAt) is cleared on
    #        restore by design ("restored records land pending review ... no delivery"), so the
    #        external ids exist only in the archive's publications.json.
    def provenance(item):
        delivery = [entry for entry in (item.get('delivery') or []) if isinstance(entry, dict)]
        return {'reporting': (item['record'].get('reporting') or {}),
                'delivery_external_ids': [entry.get('externalId') or entry.get('external_id')
                                          for entry in delivery],
                'delivery_count': len(delivery)}

    prov_a = {ident: provenance(item) for ident, item in pa.items()}
    prov_b = {ident: provenance(item) for ident, item in pb.items()}
    reporting_a = {ident: value['reporting'] for ident, value in prov_a.items()
                   if value['reporting'] and ident in set(pb)}
    reporting_b = {ident: value['reporting'] for ident, value in prov_b.items()
                   if value['reporting']}
    source_delivery = {ident: value['delivery_external_ids'] for ident, value in prov_a.items()
                       if value['delivery_external_ids']}
    restored_delivery = {ident: value['delivery_external_ids'] for ident, value in prov_b.items()
                         if value['delivery_external_ids']}
    pubs = {'reporting_platform_and_reference': {'a': reporting_a, 'b': reporting_b,
                                                 'identical': reporting_a == reporting_b},
            'delivery_external_ids_in_source': source_delivery,
            'delivery_external_ids_on_b': restored_delivery,
            'delivery_provenance_restored': source_delivery == restored_delivery,
            'manifest_publications': manifest_counts.get('publications')}

    findings = []
    if source_delivery and not restored_delivery:
        findings.append({
            'severity': 'documentation-gap',
            'code': 'restore_drops_delivery_provenance',
            'detail': (f'{sum(len(v) for v in source_delivery.values())} published external ids '
                       'exist only in delivery[] on the source; restore clears delivery[] '
                       '(ai_bridge/restore.py::_item), so after a disaster recovery the '
                       'publication external id/url/publishedAt are not in the restored store. '
                       'The record still carries reporting.platformId/reference, and the '
                       'archive keeps publications.json. docs/BACKUP-API.md §4 says external '
                       'publication ids "travel inside each report\'s reporting metadata"; in '
                       'this dataset they lived in delivery[], so that sentence does not hold.'),
            'reproduction': ('backup a record whose draft payload has delivery[].externalId, '
                             'restore_apply it into a clean store, then read central_drafts: '
                             'delivery == []'),
        })

    # 4. attachment bytes, re-hashed from the destination store and compared to the source
    import hashlib as _h
    seed_bytes = seed.get('attachment_bytes') or {}
    att = {'rows_a': ca['counts']['attachments'], 'rows_b': cb['counts']['attachments'],
           'checked': 0, 'byte_identical': 0, 'mismatches': [], 'missing': []}
    for key, info in seed_bytes.items():
        source = Path(info['path']).read_bytes() if Path(info['path']).is_file() else None
        target = a / 'blobs' / info['sha256'][:2] / info['sha256']
        dest = b / 'blobs' / info['sha256'][:2] / info['sha256']
        att['checked'] += 1
        if source is None:
            att['missing'].append({'key': key, 'where': 'source-blob'})
            continue
        if not dest.is_file():
            att['missing'].append({'key': key, 'where': 'restored-blob'})
            continue
        restored = dest.read_bytes()
        digest = _h.sha256(restored).hexdigest()
        if digest == info['sha256'] and restored == source and len(restored) == info['size']:
            att['byte_identical'] += 1
        else:
            att['mismatches'].append({'key': key, 'expected': info['sha256'], 'actual': digest,
                                      'bytes_equal': restored == source})

    # 5. zero side effects: no audit row records a send or a publish during the restore
    sent = [row for row in rel(b, 'SELECT client, tool, detail FROM audit')
            if row[1] in ('send_email', 'send_rfq_email', 'publish_rfq', 'unpublish_rfq',
                          'resume_email_sending')]
    state_a = ca['emails_by_state']
    state_b = cb['emails_by_state']
    unsafe = {state: count for state, count in state_b.items()
              if state not in ('draft', 'held', 'cancelled')}

    # 6. the one soft-deleted record: the archive carries it in deleted.json and records
    #    `soft_deleted: 1` in its manifest. It is *not* a row in the record set, so the
    #    restore must not invent it back as a live record either.
    deleted_a = {ident for ident, item in pa.items()
                 if (item['record'].get('collection') or 'active') == 'deleted'}
    deleted_b = {ident for ident, item in pb.items()
                 if (item['record'].get('collection') or 'active') == 'deleted'}
    soft = {'a_soft_deleted': sorted(deleted_a), 'b_soft_deleted': sorted(deleted_b),
            'archive_manifest_soft_deleted': manifest_counts.get('soft_deleted'),
            'archive_carries_deleted_json': manifest.get('deleted_ids'),
            'carried_not_as_live_row': not (carried & deleted_a),
            'not_resurrected_on_b': not (deleted_b & deleted_a)}

    ok = (rec['body_mismatches'] == rec['revision_mismatches'] == []
          and rec['reporting_missing'] == [] and rec['collection_mismatches'] == []
          and rec['ids_equal']
          and all(item['identical'] for item in rels.values())
          and pubs['reporting_platform_and_reference']['identical']
          and att['byte_identical'] == att['checked']
          and not sent and not unsafe
          and soft['not_resurrected_on_b'] and soft['carried_not_as_live_row']
          and manifest_counts.get('soft_deleted') == 1)

    return {'ok': ok, 'findings': findings, 'records': rec, 'relations': rels,
            'publications': pubs,
            'attachments': att,
            'soft_deleted': soft,
            'emails_by_state': {'a': state_a, 'b': state_b,
                                'unsafe_states_on_b': unsafe,
                                'coerced_on_restore': sorted(set(state_a) - set(state_b))},
            'side_effects': {'send_or_publish_audit_rows_on_b': sent,
                             'count': len(sent)},
            'counts': {'a': ca['counts'], 'b': cb['counts'], 'archive_manifest': manifest_counts},
            'audit_tail_b': cb['audit_tail']}


if __name__ == '__main__':
    sys.exit(main())
