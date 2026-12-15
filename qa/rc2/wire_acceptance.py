#!/usr/bin/env python3
"""RC.2 wire acceptance: backup -> download -> restore onto a clean installation.

This is the acceptance run, not a unit test. It starts two real bridges on loopback:

* the **engine server**, with synthetic records, a real backup job and the real RC.2-A builder;
* a **clean installation**, an empty data directory, where the archive has to land.

Between them sits RC.2-E's own CLI, executed as a subprocess exactly as the owner would run it
(``owner_backup.py run --mode full``), then ``verify`` and ``restore-plan`` on the file it
downloaded. The downloaded file - not a copy produced inside this script - is what the clean
installation is asked to restore, through the ``restore_preview`` and ``restore_execute`` tools.

Nothing leaves the machine: two loopback listeners, temporary directories, synthetic records,
no connector, no mail, no publication. Every stage prints its own evidence and the run exits
non-zero the moment an expectation fails, so a green exit is a claim that can be trusted.

Usage:  python qa/rc2/wire_acceptance.py [--keep]
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools' / 'owner-backup'))

import uvicorn  # noqa: E402
import httpx2  # noqa: E402

from ai_bridge.store import Store  # noqa: E402
from ai_bridge.central import Central  # noqa: E402
from ai_bridge.attachments import Attachments  # noqa: E402
from ai_bridge.directory import Directory  # noqa: E402
from ai_bridge.platforms import Platforms  # noqa: E402
from ai_bridge.server import create_app  # noqa: E402
import owner_backup as cli  # noqa: E402

UI_ORIGIN = 'http://127.0.0.1:8788'
CLI_SCRIPT = ROOT / 'tools' / 'owner-backup' / 'owner_backup.py'
SCOPES = ['mcp.access', 'dashboard.read', 'rfq.read', 'attachments.read', 'platforms.read',
          'suppliers.read', 'quotations.read', 'audit.read',
          'backup.create', 'backup.read', 'backup.verify', 'backup.download',
          'restore.preview', 'restore.execute']

BLOB = b'%PDF-1.4 synthetic RC.2 acceptance attachment, not a real document.\n' * 64
BLOB_SHA = __import__('hashlib').sha256(BLOB).hexdigest()


def say(message=''):
    print(message, flush=True)


def step(title):
    say('')
    say('=' * 78)
    say(title)
    say('=' * 78)


def free_port():
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def start_bridge(directory):
    """A real bridge on a loopback port. Returns a handle with its base URL and server."""
    port = free_port()
    app = create_app(Path(directory), port, UI_ORIGIN)
    sock = socket.socket()
    sock.bind(('127.0.0.1', port))
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port,
                                           access_log=False, log_level='critical'))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError(f'the bridge on {port} failed to start')
    return {'port': port, 'base': f'http://127.0.0.1:{port}', 'server': server,
            'thread': thread, 'socket': sock, 'directory': Path(directory)}


def stop_bridge(handle):
    handle['server'].should_exit = True
    handle['thread'].join(15)
    handle['socket'].close()


def owner_session(bridge):
    """Bootstrap the owner console session (the same path a browser takes)."""
    client = httpx2.Client(base_url=bridge['base'], follow_redirects=False, timeout=60)
    page = (bridge['directory'] / 'owner-access.html').read_text(encoding='utf-8')
    code = re.search(r'code=([^"&]+)', page).group(1)
    answer = client.get('/api/ai/bootstrap', params={'code': code})
    assert answer.status_code == 303, answer.text
    headers = {'Origin': UI_ORIGIN, 'X-RFQ-Review': '1'}
    answer = client.post('/api/ai/config', json={'enabled': True}, headers=headers)
    assert answer.status_code == 200, answer.text
    return client, headers


def make_client(session, bridge, headers, name, kind='owner', mode='all', platforms=None,
                scopes=None):
    answer = session.post(bridge['base'] + '/api/ai/clients', headers=headers, json={
        'name': name, 'scopes': scopes or SCOPES, 'platforms': platforms or [],
        'expires_in_hours': None, 'kind': kind, 'platform_mode': mode, 'rate_limit': 5000})
    assert answer.status_code == 200, answer.text
    return answer.json()


def approve_job(bridge, client, headers, token, params):
    """File and approve one backup job, exactly as the owner console would."""
    filed = client.post('/api/ai/approvals', headers={'Authorization': 'Bearer ' + token},
                        json={'tool': 'backup_create', 'target': 'database', 'params': params,
                              'reason': 'RC.2 acceptance run'})
    assert filed.status_code == 200, filed.text
    ident = filed.json()['id']
    decided = client.post(f'/api/ai/approvals/{ident}/decision', headers=headers,
                          json={'decision': 'approve'})
    assert decided.status_code == 200, decided.text
    return ident


def record(ident, platform, title):
    return {'id': ident, 'revision': 1, 'status': 'pending',
            'updated_at': '2026-12-01T10:00:00Z', 'collection': 'active',
            'targets': [], 'approved_hash': None, 'actor': 'seed', 'delivery': [],
            'record': {
                'id': ident,
                'title': {'ar': title, 'en': title},
                'company': {'ar': 'شركة ' + ident, 'en': 'Company ' + ident},
                'sector': {'ar': 'قطاع', 'en': 'Sector'},
                'description': {'ar': 'وصف الطلب', 'en': 'Request description'},
                'location': {'ar': 'مصر', 'en': 'Egypt'},
                'platform': 'supply', 'status': 'draft', 'expiry': '2027-12-31',
                'reference': 'REF-' + ident,
                'offers': [], 'activity': [],
                'reporting': {'platformId': platform, 'reference': 'EXT-' + ident},
            }}


def seed(store, blob_path):
    """Synthetic records, a supplier, an attachment row and its stored bytes."""
    with store.tx() as db:
        for ident, platform, title, at in (
                ('ACC-1', 'made-eg', 'طلبية مصر', '2026-12-01T09:00:00Z'),
                ('ACC-2', 'tenders-sa', 'Saudi tender', '2026-12-02T09:00:00Z')):
            db.execute('INSERT OR REPLACE INTO central_drafts (id, payload) VALUES (?,?)',
                       (ident, json.dumps(record(ident, platform, title), ensure_ascii=False)))
            db.execute('INSERT INTO central_events (payload) VALUES (?)',
                       (json.dumps({'id': ident, 'action': 'submitted', 'at': at}),))
        db.execute('INSERT OR REPLACE INTO suppliers (id,name,country,sectors,categories,'
                   'created_at,platform,visibility) VALUES (?,?,?,?,?,?,?,?)',
                   ('SUP-ACC', 'Al Noor Co', 'EG', '[]', '[]', '2026-01-01T00:00:00Z',
                    'made-eg', 'private'))
        db.execute('INSERT OR REPLACE INTO attachments (rfq_id,language,slot,name,size,type,'
                   'sha256,created_at) VALUES (?,?,?,?,?,?,?,?)',
                   ('ACC-1', 'ar', 0, 'offer.pdf', len(BLOB), 'application/pdf', BLOB_SHA,
                    '2026-12-01T09:30:00Z'))
    blob_path.parent.mkdir(parents=True, exist_ok=True)
    blob_path.write_bytes(BLOB)


def run_cli(argv, env, label):
    """Run the owner's CLI as a subprocess and print exactly what it said."""
    say(f'$ python tools/owner-backup/owner_backup.py {" ".join(argv)}')
    result = subprocess.run([sys.executable, str(CLI_SCRIPT), *argv], cwd=str(ROOT),
                            env=env, capture_output=True, text=True, timeout=600)
    for line in (result.stdout or '').splitlines():
        say('  | ' + line)
    for line in (result.stderr or '').splitlines():
        say('  ! ' + line)
    say(f'  exit code: {result.returncode}')
    return result


def main(argv):
    keep = '--keep' in argv
    SCRATCH.mkdir(exist_ok=True)
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    root = Path(tempfile.mkdtemp(prefix=f'rc2-wire-acceptance-{stamp}-', dir=SCRATCH))
    engine_dir = root / 'engine-server'
    clean_dir = root / 'clean-installation'
    owner_dir = root / 'owner-pc'
    for folder in (engine_dir, clean_dir, owner_dir, owner_dir / 'backups',
                   owner_dir / 'logs'):
        folder.mkdir(parents=True, exist_ok=True)
    say(f'workspace: {root}')

    engine = start_bridge(engine_dir)
    say(f'engine bridge listening on {engine["base"]}')
    try:
        # ---------------------------------------------------------------- synthetic data
        step('1. synthetic data on the engine server (loopback, no connectors)')
        store = Store(engine_dir)
        Central(store)
        Attachments(store)
        Directory(store)
        registry = Platforms(store)
        for ident, name in (('made-eg', 'Made in Egypt'), ('tenders-sa', 'Tenders SA')):
            registry.add(ident, name, f'https://api.{ident}.example.com', 'oauth2', ['publish'])
        blob_path = engine_dir / 'blobs' / BLOB_SHA[:2] / BLOB_SHA
        seed(store, blob_path)
        with store.tx() as db:
            counts = {name: db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]
                      for name in ('central_drafts', 'central_events', 'suppliers',
                                   'attachments')}
        say(f'seeded: {json.dumps(counts, sort_keys=True)}')
        say(f'attachment bytes stored at blobs/{BLOB_SHA[:2]}/{BLOB_SHA[:12]}... '
            f'({len(BLOB)} bytes)')

        # ---------------------------------------------------------------- credentials
        step('2. owner credential and the approval for one full-database job')
        session, headers = owner_session(engine)
        owner = make_client(session, engine, headers, 'rc2-acceptance-owner')
        say(f'credential kind={owner["kind"]} platform_mode={owner.get("platform_mode")} '
            f'scopes={len(owner["scopes"])}')
        approval = approve_job(engine, session, headers, owner['token'], {})
        say(f'approval {approval} granted for backup_create/database params={{"kind": "full"}}')

        # ---------------------------------------------------------------- the CLI
        step('3. RC.2-E owner CLI: run --mode full')
        config = {'base_url': engine['base'], 'backup_dir': str(owner_dir / 'backups'),
                  'log_dir': str(owner_dir / 'logs'), 'encrypt': False,
                  'poll': {'interval': 0.2, 'timeout': 300},
                  'retention': {'full': 4, 'incremental': 6}}
        config_path = owner_dir / 'config.json'
        config_path.write_text(json.dumps(config, indent=1), encoding='utf-8')
        say(f'config: {config_path}')
        env = dict(os.environ, OWNER_BACKUP_TOKEN=owner['token'],
                   OWNER_BACKUP_CONFIG=str(config_path))
        run = run_cli(['run', '--mode', 'full', '--config', str(config_path)], env, 'run')

        log_path = owner_dir / 'logs' / 'owner-backup.jsonl'
        events = [json.loads(line) for line in
                  log_path.read_text(encoding='utf-8').splitlines() if line.strip()]
        names = [event.get('event') for event in events]
        say(f'  log events: {", ".join(names)}')
        for key in ('download_verified', 'archive_verified', 'backup_ok'):
            if key not in names:
                raise SystemExit(f'FAILED: the CLI never logged {key}')
        if 'archive_checksums_missing' in json.dumps(events):
            raise SystemExit('FAILED: the CLI reported archive_checksums_missing')
        if run.returncode != 0:
            raise SystemExit(f'FAILED: the CLI exited {run.returncode}')

        archives = sorted((owner_dir / 'backups').glob('owner-backup-full-*.zip'))
        if len(archives) != 1:
            raise SystemExit(f'FAILED: expected one downloaded archive, found {archives}')
        downloaded = archives[0]
        sidecar = json.loads(Path(str(downloaded) + '.json').read_text(encoding='utf-8'))
        say('')
        say(f'  downloaded: {downloaded.name} ({downloaded.stat().st_size} bytes)')
        say(f'  sidecar: requested_mode={sidecar["requested_mode"]} '
            f'server_kind={sidecar["server_kind"]} mode_honoured={sidecar["mode_honoured"]} '
            f'manifest_kind={sidecar["manifest_kind"]}')
        say(f'  plain_sha256={sidecar["plain_sha256"]}')
        if sidecar['mode_honoured'] is not True:
            raise SystemExit('FAILED: the bridge did not build the kind that was asked for')

        # ---------------------------------------------------------------- verify + plan
        step('4. the owner verifies the file it holds, and prints a restore plan')
        verify = run_cli(['verify', str(downloaded), '--config', str(config_path)], env, 'verify')
        if verify.returncode != 0:
            raise SystemExit(f'FAILED: verify exited {verify.returncode}')
        plan = run_cli(['restore-plan', str(downloaded), '--config', str(config_path)],
                       env, 'restore-plan')
        if plan.returncode != 0:
            raise SystemExit(f'FAILED: restore-plan exited {plan.returncode}')

        # ---------------------------------------------------------------- clean install
        step('5. the archive is handed to a CLEAN installation (empty data directory)')
        clean = start_bridge(clean_dir)
        say(f'clean bridge listening on {clean["base"]} with {clean_dir}')
        try:
            clean_session, clean_headers = owner_session(clean)
            clean_owner = make_client(clean_session, clean, clean_headers, 'rc2-clean-owner')
            clean_store = Store(clean_dir)
            Central(clean_store)
            Attachments(clean_store)
            Directory(clean_store)
            Platforms(clean_store)
            with clean_store.tx() as db:
                before = {name: db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]
                          for name in ('central_drafts', 'central_events', 'suppliers',
                                       'attachments')}
            say(f'before restore: {json.dumps(before, sort_keys=True)}')

            bridge = cli.Bridge(clean['base'], clean_owner['token'])
            preview = bridge.call('restore_preview', {'path': str(downloaded), 'mode': 'full'})
            say('')
            say('restore_preview accepted the job archive:')
            say(f'  schema_version  {preview["archive"]["schema_version"]}')
            say(f'  archive sha256  {preview["archive"]["sha256"]}')
            say(f'  source sha256   {preview["archive"]["source_sha256"]}  '
                f'(converted={preview["archive"]["converted"]})')
            say(f'  mode            {preview["mode"]}')
            say(f'  totals          {json.dumps(preview["totals"], sort_keys=True)}')
            say(f'  requests        {json.dumps(preview["tables"]["requests"], ensure_ascii=False)}')
            say(f'  per table       ' + json.dumps(
                {table: sum(len(ids) for ids in buckets.values())
                 for table, buckets in preview['tables'].items()}, sort_keys=True))
            say(f'  conflicts       {len(preview["conflicts"])} (blocking: '
                f'{sum(1 for c in preview["conflicts"] if c.get("severity") == "error")})')
            say(f'  warnings        {[w["code"] for w in preview["warnings"]]}')
            say(f'  intake          requests={preview["intake"]["requests"]} '
                f'relations={json.dumps(preview["intake"]["relations"], sort_keys=True)} '
                f'attachments={preview["intake"]["attachments"]}')
            say(f'  not carried     {", ".join(sorted(preview["intake"]["not_carried"]))}')
            if preview['writes'] != 0:
                raise SystemExit('FAILED: a preview wrote something')
            if any(c.get('severity') == 'error' for c in preview['conflicts']):
                raise SystemExit('FAILED: the preview reports blocking conflicts')

            step('6. restore_execute into the clean installation')
            result = bridge.call('restore_execute', {
                'path': str(downloaded), 'confirm': sidecar['plain_sha256'], 'mode': 'full'})
            say(f'  journal      {result["journal_id"]}  status={result["status"]}  '
                f'writes={result["writes"]}')
            say(f'  counts       {json.dumps(result["counts"], sort_keys=True)}')
            report = result['report']
            say(f'  validation   integrity_check={report["integrity_check"]} '
                f'orphans={report["orphan_count"]} '
                f'unmatched_attachments={report["unmatched_attachment_count"]}')
            say(f'  per table    {json.dumps(report["counts"], sort_keys=True)}')
            say(f'  prohibitions {json.dumps(result["prohibitions"], sort_keys=True)}')

            with clean_store.tx() as db:
                after = {name: db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]
                         for name in ('central_drafts', 'central_events', 'suppliers',
                                      'attachments')}
                ids = sorted(row[0] for row in db.execute('SELECT id FROM central_drafts'))
                stored = db.execute('SELECT sha256 FROM attachments').fetchall()
            say(f'  after restore     {json.dumps(after, sort_keys=True)} requests={ids}')
            restored_blob = Attachments(clean_store).path_for(BLOB_SHA)
            say(f'  attachment bytes  {restored_blob} exists={restored_blob.is_file()}')
            if after['central_drafts'] != 2:
                raise SystemExit('FAILED: the clean installation did not receive both requests')
            if after['suppliers'] != 1:
                raise SystemExit('FAILED: the clean installation did not receive the supplier')
            if not restored_blob.is_file():
                raise SystemExit('FAILED: the attachment bytes were not restored')
            if not report['integrity_ok'] or report['orphan_count']:
                raise SystemExit('FAILED: the post-restore validation report is not clean')
            if [row[0] for row in stored] != [BLOB_SHA]:
                raise SystemExit('FAILED: the restored attachment digest does not match')
        finally:
            stop_bridge(clean)

        step('RESULT')
        say('backup -> download -> verify -> restore-plan -> restore onto a clean '
            'installation: PASSED')
        say(f'workspace kept at {root}' if keep else f'workspace at {root} (synthetic, small)')
        return 0
    finally:
        stop_bridge(engine)


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
