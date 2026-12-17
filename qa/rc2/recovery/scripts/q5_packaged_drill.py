#!/usr/bin/env python3
"""Q5: re-verify the CURRENT RC.2 packages and run one real packaged restore.

Verifies the three ``d50d17e`` archives - hash, member inventory against each package's own
``SHA256SUMS*`` - then runs one end-to-end recovery entirely from the extracted trees:

    A  engineer package #1, own data dir, loopback port   - the deployment that has the data
    C  owner-backup package, own key and backup folder    - the owner's machine
    B  engineer package #2, a *clean* second extraction    - the disaster target

A is seeded with a few synthetic RFQs (one of them published to three platforms), backed up by
the packaged owner-backup tool (create -> poll -> download -> verify -> encrypt), decrypted with
the packaged module, and restored into B with ``restore_preview`` + ``restore_apply``. Records,
platform relationships, delivery provenance, attachments and the journal are compared.

Nothing here touches production, Cloudflare, a mail provider or a platform connector: both
bridges are loopback-only, every request is synthetic, and the keys live in the work folder.

    python qa/rc2/recovery/scripts/q5_packaged_drill.py --work E:/dvp-recovery-work \
        --out qa/rc2/recovery/evidence/q5

The existing driver scripts (``qa/rc2/packaged/scripts/drill_api.py``, ``seed_env.py``) are used
unmodified: they already speak only the shipped surfaces. This script owns the orchestration,
the multi-platform seed and the comparison this question asks for.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

DIST = Path('E:/dvp made in egypt/rfq-dashboard-repo/dist')
REPO = Path(__file__).resolve().parents[4]
DRILL = REPO / 'qa' / 'rc2' / 'packaged' / 'scripts'
UI_ORIGIN = 'http://127.0.0.1:8788'

PACKAGES = {
    'engineer': ('RFQ-Desk-Engineer-RC2.zip',
                 '981e866818c6a86d99670ded2aa05e5118134bc35428da888e1944c94b3f849b'),
    'owner-cloudflare': ('RFQ-Owner-Cloudflare-RC2.zip',
                         '0f7964b15720f57a92ac6b9f2c579203e789bd766fa309c0b335ab8ac718645c'),
    'owner-local-backup': ('RFQ-Owner-Local-Backup-RC2.zip',
                           '25279c450f2923716f34ef80d051718b20a373dc0095454eb0836f65338557dc'),
}

#: The multi-platform RFQ this drill adds: three platforms, three external ids, three outcomes.
MULTI = 'RFQ-0009'
MULTI_DELIVERY = [
    {'platformId': 'made-eg', 'status': 'published', 'published': True,
     'externalId': 'EG-EXT-9001', 'url': 'https://made-eg.example.invalid/t/9001',
     'publishedAt': '2026-12-05T08:00:00Z'},
    {'platformId': 'tenders-sa', 'status': 'unpublished', 'published': False,
     'externalId': 'SA-EXT-4242', 'url': 'https://tenders-sa.example.invalid/t/4242',
     'publishedAt': '2026-12-06T09:30:00Z'},
    {'platformId': 'made-ae', 'status': 'failed', 'published': False, 'externalId': '',
     'url': '', 'error': 'platform permission not configured'},
]

LOG = []


def step(name, **fields):
    record = {'step': name, 'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), **fields}
    LOG.append(record)
    print(json.dumps(record, ensure_ascii=False)[:400])
    return record


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def run(command, *, cwd=None, env=None, timeout=600, expect=0, label=''):
    started = time.time()
    completed = subprocess.run(command, cwd=str(cwd) if cwd else None, env=env,
                               capture_output=True, text=True, timeout=timeout)
    elapsed = int((time.time() - started) * 1000)
    ok = completed.returncode in (expect if isinstance(expect, (list, tuple)) else [expect])
    step(label or ' '.join(map(str, command))[:120],
         command=[str(part) for part in command], exit=completed.returncode, ms=elapsed,
         ok=ok, stdout=completed.stdout[-3000:], stderr=completed.stderr[-2000:])
    if not ok:
        raise SystemExit(f'step failed ({completed.returncode}): {command}\n'
                         f'{completed.stdout[-2000:]}\n{completed.stderr[-2000:]}')
    return completed


# ------------------------------------------------------------------ 1. package verification
def verify_packages(work: Path) -> dict:
    declared = json.loads((DIST / 'rc2-packages.json').read_text(encoding='utf-8'))
    out = {}
    for key, (name, expected) in PACKAGES.items():
        path = DIST / name
        actual = sha256(path)
        entry = {'name': name, 'expected': expected, 'actual': actual,
                 'matches_expected': actual == expected,
                 'matches_manifest': declared['packages'][key]['sha256'] == actual,
                 'bytes': path.stat().st_size,
                 'source_commit': declared['source']['commit']}
        out[key] = entry
        if not (entry['matches_expected'] and entry['matches_manifest']):
            raise SystemExit(f'package hash mismatch: {key} {actual} != {expected}')
        # member inventory against the package's own SHA256SUMS file
        folder = work / key
        shutil.rmtree(folder, ignore_errors=True)
        with zipfile.ZipFile(path) as archive:
            archive.extractall(folder)
            members = [info.filename for info in archive.infolist() if not info.is_dir()]
        sums = sorted(folder.glob('SHA256SUMS*'))
        if not sums:
            raise SystemExit(f'no SHA256SUMS file in {key}')
        sums_file = sums[0]
        completed = subprocess.run(['sha256sum', '-c', sums_file.name], cwd=str(folder),
                                   capture_output=True, text=True)
        listed = [line.split('  ', 1)[1].strip() for line in
                  sums_file.read_text(encoding='utf-8').splitlines() if '  ' in line]
        verified = completed.stdout.count(': OK')
        failures = [line for line in completed.stdout.splitlines() if not line.endswith(': OK')]
        entry.update({'members': len(members), 'sums_file': sums_file.name,
                      'sums_listed': len(listed), 'verified': verified,
                      'failures': failures, 'exit': completed.returncode,
                      # A checksum file cannot list itself; every other member must be covered.
                      'unlisted_members': sorted(set(members) - set(listed) - {sums_file.name}),
                      'missing_listed': sorted(set(listed) - set(members))})
        if completed.returncode != 0 or failures or entry['unlisted_members']:
            raise SystemExit(f'member verification failed for {key}: {entry}')
        step('package_verified', package=key, sha256=actual, members=len(members),
             verified=verified, exit=completed.returncode)
    return out


# ------------------------------------------------------------------------ 2. the environments
def init_store(package: Path, data: Path, label: str) -> dict:
    completed = run([sys.executable, str(package / 'db' / 'init-db.py'),
                     '--data-dir', str(data)], label=f'init-db-{label}', timeout=300)
    with sqlite3.connect(str(data / 'rfq.sqlite3')) as db:
        tables = db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    step('init_store', label=label, tables=tables, stdout=completed.stdout[-400:])
    return {'data': data, 'tables': tables}


def bridge_env(package: Path) -> dict:
    env = dict(os.environ)
    env['PYTHONPATH'] = str(package / 'app' / 'backend')
    env['PYTHONUNBUFFERED'] = '1'
    return env


def free_port() -> int:
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def start_bridge(package: Path, data: Path, port: int, log_path: Path):
    handle = open(log_path, 'wb')
    process = subprocess.Popen([sys.executable, '-m', 'ai_bridge', '--port', str(port),
                                '--data-dir', str(data), '--ui-origin', UI_ORIGIN],
                               cwd=str(package), env=bridge_env(package),
                               stdout=handle, stderr=subprocess.STDOUT)
    base = f'http://127.0.0.1:{port}'
    for _ in range(400):
        if (data / 'owner-access.html').is_file():
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=1):
                    step('bridge_started', port=port, pid=process.pid, log=log_path.name)
                    return process, base, handle
            except OSError:
                pass
        if process.poll() is not None:
            raise SystemExit(f'bridge exited: {log_path.read_text(errors="replace")[-1500:]}')
        time.sleep(0.05)
    raise SystemExit(f'bridge never became ready: {log_path.read_text(errors="replace")[-1500:]}')


def drill(base, *args, cookie=None, token=None, label=None):
    command = [sys.executable, str(DRILL / 'drill_api.py'), args[0], *args[1:],
               '--base', base]
    if cookie:
        command += ['--cookie', str(cookie)]
    if token:
        command += ['--token', str(token)]
    return run(command, label=label or f'drill-api:{args[0]}', expect=[0])


def http_json(method, url, body=None, headers=None, timeout=30):
    data = None if body is None else json.dumps(body).encode('utf-8')
    hdrs = {'Content-Type': 'application/json'} if data else {}
    hdrs.update(headers or {})
    request = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode('utf-8') or 'null')
    except urllib.error.HTTPError as failure:
        raw = failure.read().decode('utf-8', 'replace')
        try:
            return failure.code, json.loads(raw)
        except ValueError:
            return failure.code, {'raw': raw[:400]}


def bootstrap(base, data, folder, name):
    cookie = folder / f'{name}-cookie.txt'
    token = folder / f'{name}-token.txt'
    drill(base, 'bootstrap', '--data-dir', str(data), '--out', str(cookie))
    drill(base, 'client', '--cookie', str(cookie), '--out', str(token))
    status, payload = http_json('POST', base + '/api/ai/config', {'enabled': True},
                                {'Cookie': f'rfq_owner={cookie.read_text().strip()}',
                                 'Origin': UI_ORIGIN, 'X-RFQ-Review': '1'})
    step('config_enabled', status=status, enabled=(payload or {}).get('enabled'))
    if status != 200:
        raise SystemExit(f'config enable failed: {status} {payload}')
    return cookie, token


# ------------------------------------------------------------------------- 3. the multi-platform seed
def seed_multi(data: Path) -> dict:
    """Turn one seeded RFQ into a three-platform publication, in the store's own payload shape."""
    path = data / 'rfq.sqlite3'
    with sqlite3.connect(str(path)) as db:
        row = db.execute('SELECT payload FROM central_drafts WHERE id=?', (MULTI,)).fetchone()
        if not row:
            raise SystemExit(f'{MULTI} is not in the seeded store')
        item = json.loads(row[0])
        before = {'targets': item.get('targets'), 'delivery': item.get('delivery')}
        item['delivery'] = [dict(entry) for entry in MULTI_DELIVERY]
        item['targets'] = [entry['platformId'] for entry in MULTI_DELIVERY]
        item['status'] = 'approved'
        item['approved_hash'] = item['content_hash']
        db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                   (json.dumps(item, ensure_ascii=False, sort_keys=True,
                               separators=(',', ':')), MULTI))
        db.commit()
    step('seed_multiplatform', id=MULTI, before=before, delivery=MULTI_DELIVERY)
    return {'id': MULTI, 'delivery': MULTI_DELIVERY}


def payloads(data: Path) -> dict:
    with sqlite3.connect(f'file:{(data / "rfq.sqlite3").as_posix()}?mode=ro', uri=True) as db:
        return {ident: json.loads(payload) for ident, payload in
                db.execute('SELECT id, payload FROM central_drafts ORDER BY id')}


def journal_rows(data: Path) -> list:
    with sqlite3.connect(f'file:{(data / "rfq.sqlite3").as_posix()}?mode=ro', uri=True) as db:
        columns = {row[1] for row in db.execute('PRAGMA table_info(restore_journal)')}
        source = 'source_sha256' if 'source_sha256' in columns else "NULL AS source_sha256"
        rows = db.execute(f'SELECT id, status, archive_sha256, {source}, plan '
                          'FROM restore_journal ORDER BY started_at').fetchall()
    return [{'id': row[0], 'status': row[1], 'archive_sha256': row[2],
             'source_sha256': row[3], 'plan': json.loads(row[4] or '{}'),
             'journal_has_source_column': 'source_sha256' in columns} for row in rows]


def packaged_engine(package: Path) -> dict:
    """Which engine the package actually ships: the correction markers, or their absence."""
    restore = (package / 'app' / 'backend' / 'ai_bridge' / 'restore.py').read_text(encoding='utf-8')
    intake = (package / 'app' / 'backend' / 'ai_bridge' / 'backup_intake.py').read_text(
        encoding='utf-8')
    version = package / 'VERSION.json'
    return {'VERSION.json': json.loads(version.read_text(encoding='utf-8')) if version.is_file()
            else None,
            'restore_has_delivery_restore': 'DELIVERY_ENTRY_LIMIT' in restore,
            'restore_has_journal_source_sha256': 'source_sha256 TEXT' in restore,
            'intake_carries_delivery': "'delivery': entry.get('delivery')" in intake}


def blob_digests(data: Path) -> dict:
    blobs = data / 'blobs'
    return {path.relative_to(blobs).as_posix(): sha256(path)
            for path in sorted(blobs.rglob('*')) if path.is_file()}


# ------------------------------------------------------------------------------- 4. the drill
def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--work', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--rfqs', type=int, default=12)
    args = parser.parse_args()
    work = Path(args.work).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    evidence = {'started': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}

    # 1. packages
    evidence['packages'] = verify_packages(work)
    engineer = work / 'engineer'
    backup_tool = work / 'owner-local-backup'
    evidence['packaged_engine'] = packaged_engine(engineer)

    # 2. environment A: init, seed, multi-platform patch, bridge
    a = init_store(engineer, work / 'A-data', 'A')
    seed_cmd = [sys.executable, str(DRILL / 'seed_env.py'), '--data-dir', str(a['data']),
                '--rfqs', str(args.rfqs), '--platforms', 'made-eg,tenders-sa,made-ae',
                '--report', str(out / 'A-seed.json')]
    run(seed_cmd, env=bridge_env(engineer), label='seed-A', timeout=600)
    evidence['multi'] = seed_multi(a['data'])
    evidence['A_counts_before'] = drill_counts(a['data'])
    port_a = free_port()
    bridge_a, base_a, handle_a = start_bridge(engineer, a['data'], port_a,
                                              out / 'bridge-A.log')
    # Credentials (owner cookie, client token) are written outside the evidence folder: an
    # evidence tree must never carry a live credential, even a loopback one.
    folder_a = work / 'cli-A'
    folder_a.mkdir(exist_ok=True)
    cookie_a, token_a = bootstrap(base_a, a['data'], folder_a, 'A')

    # 3. the approval gate, exercised on a real full backup
    refused = run([sys.executable, str(DRILL / 'drill_api.py'), 'call', 'backup_create',
                   '--base', base_a, '--token', str(token_a),
                   '--json', json.dumps({'kind': 'full'})],
                  expect=[1], label='backup_create_without_approval')
    evidence['approval_required'] = {'exit': refused.returncode,
                                     'message': (refused.stdout + refused.stderr)[-600:]}
    if 'approval_required' not in (refused.stdout + refused.stderr):
        raise SystemExit('a full backup was accepted without an owner approval')
    drill(base_a, 'approve-backup', '--token', str(token_a), '--cookie', str(cookie_a),
          label='file_and_decide_approval')

    # 4. the owner's own tool: key, config, run, verify, restore-plan
    secrets = work / 'owner-secrets'
    backups = work / 'owner-backups'
    secrets.mkdir(exist_ok=True)
    backups.mkdir(exist_ok=True)
    (secrets / 'backup-token.txt').write_text(token_a.read_text().strip() + '\n',
                                              encoding='utf-8')
    # The owner tool refuses a credential another account can read; restrict the file with the
    # tool's own documented helper rather than hand-editing permissions in the drill.
    restrict = ('import sys;sys.path.insert(0, sys.argv[1]);import owner_backup as ob;'
                'from pathlib import Path;[ob.restrict_permissions(Path(p)) for p in sys.argv[2:]]')
    run([sys.executable, '-c', restrict, str(backup_tool),
         str(secrets / 'backup-token.txt')], label='restrict_token_permissions')
    config = {'base_url': base_a, 'token_file': str(secrets / 'backup-token.txt'),
              'backup_dir': str(backups), 'log_dir': str(out / 'owner' / 'logs'),
              'key_file': str(secrets / 'backup.key'), 'encrypt': True,
              'allow_plaintext': False, 'retention': {'full': 8, 'incremental': 14,
                                                      'archive': None},
              'poll': {'interval': 0.4, 'timeout': 300}, 'download_timeout': 60,
              'download_backoff': 0.4, 'notify': {'toast': False}}
    config_path = secrets / 'config.json'
    config_path.write_text(json.dumps(config, indent=2), encoding='utf-8')
    tool = [sys.executable, str(backup_tool / 'owner_backup.py')]
    run(tool + ['keygen', '--config', str(config_path)], label='owner_backup_keygen')
    first_run = run(tool + ['run', '--mode', 'full', '--config', str(config_path)],
                    label='owner_backup_run_full', timeout=900, expect=[0, 2])
    if first_run.returncode != 0:
        # A single-use approval is spent by the operation it names; if the first attempt did not
        # reach it (or was consumed by a refused call), file a fresh one and retry once.
        drill(base_a, 'approve-backup', '--token', str(token_a), '--cookie', str(cookie_a),
              label='refile_approval_after_run_failure')
        run(tool + ['run', '--mode', 'full', '--config', str(config_path)],
            label='owner_backup_run_full_retry', timeout=900)
    archives = sorted(backups.glob('*.enc')) or sorted(backups.glob('*.zip'))
    if not archives:
        raise SystemExit('the owner tool produced no archive')
    encrypted = archives[-1]
    evidence['owner_archive'] = {'file': encrypted.name, 'bytes': encrypted.stat().st_size,
                                 'sha256': sha256(encrypted)}
    run(tool + ['verify', str(encrypted), '--config', str(config_path)],
        label='owner_backup_verify')
    run(tool + ['restore-plan', str(encrypted), '--config', str(config_path)],
        label='owner_backup_restore_plan')

    # 5. decrypt with the packaged module (there is no decrypt subcommand)
    decrypted = work / (encrypted.name.replace('.enc', ''))
    decrypt_script = (
        'import sys,json;from pathlib import Path;sys.path.insert(0, sys.argv[1]);'
        'import owner_backup as ob;'
        'ob.decrypt_file(Path(sys.argv[2]), Path(sys.argv[3]), ob.load_key(Path(sys.argv[4])));'
        'print(json.dumps({"bytes": Path(sys.argv[3]).stat().st_size}))')
    run([sys.executable, '-c', decrypt_script, str(backup_tool), str(encrypted),
         str(decrypted), str(secrets / 'backup.key')], label='decrypt_with_packaged_module')
    plaintext_digest = sha256(decrypted)
    with zipfile.ZipFile(decrypted) as bundle:
        manifest = json.loads(bundle.read('manifest.json'))
        publications = json.loads(bundle.read('publications.json'))
        carried = [item['id'] for item in json.loads(bundle.read(
            manifest.get('requests_file') or 'requests.json'))]
    evidence['plaintext'] = {'file': decrypted.name, 'bytes': decrypted.stat().st_size,
                             'sha256': plaintext_digest,
                             'manifest_counts': manifest['counts'],
                             'carried_records': len(carried),
                             'publications_rows': publications,
                             'multi_platform_rows':
                                 [row for row in publications if row['rfq_id'] == MULTI]}
    if len(carried) != manifest['counts']['requests']:
        raise SystemExit('manifest requests count does not match requests.json')

    # 6. environment B: a second, clean extraction of the same package
    engineer_b = work / 'engineer-b'
    shutil.rmtree(engineer_b, ignore_errors=True)
    with zipfile.ZipFile(DIST / PACKAGES['engineer'][0]) as archive:
        archive.extractall(engineer_b)
    completed = subprocess.run(['sha256sum', '-c', 'SHA256SUMS-engineer.txt'], cwd=str(engineer_b),
                               capture_output=True, text=True)
    step('second_extraction_verified', exit=completed.returncode,
         ok=completed.stdout.count(': OK'))
    if completed.returncode != 0:
        raise SystemExit('the second extraction failed its own SHA256SUMS check')
    b = init_store(engineer_b, work / 'B-data', 'B')
    port_b = free_port()
    bridge_b, base_b, handle_b = start_bridge(engineer_b, b['data'], port_b,
                                              out / 'bridge-B.log')
    folder_b = work / 'cli-B'
    folder_b.mkdir(exist_ok=True)
    cookie_b, token_b = bootstrap(base_b, b['data'], folder_b, 'B')

    # 7. restore_preview then restore_apply, against the decrypted artifact the owner holds
    preview = run([sys.executable, str(DRILL / 'drill_api.py'), 'call', 'restore_preview',
                   '--base', base_b, '--token', str(token_b),
                   '--json', json.dumps({'path': str(decrypted), 'mode': 'full'})],
                  label='restore_preview')
    (out / '23-restore-preview.json').write_text(preview.stdout, encoding='utf-8')
    apply_ = run([sys.executable, str(DRILL / 'drill_api.py'), 'call', 'restore_apply',
                  '--base', base_b, '--token', str(token_b),
                  '--json', json.dumps({'path': str(decrypted), 'mode': 'full',
                                        'confirm': plaintext_digest})],
                 label='restore_apply')
    (out / '24-restore-apply.json').write_text(apply_.stdout, encoding='utf-8')
    applied = json.loads(apply_.stdout[apply_.stdout.index('{'):])
    evidence['restore_apply'] = {key: applied.get(key) for key in
                                 ('journal_id', 'status', 'counts', 'writes', 'publications')}
    evidence['restore_apply']['archive'] = applied.get('archive')
    evidence['restore_apply']['warnings'] = applied.get('warnings')
    if applied.get('status') != 'complete':
        raise SystemExit('restore did not complete')

    # 8. compare A, the archive and B
    comparison = run([sys.executable, str(DRILL / 'drill_api.py'), 'verify',
                      '--data-dir', str(a['data']), '--data-dir-b', str(b['data']),
                      '--seed', str(out / 'A-seed.json'), '--archive', str(decrypted),
                      '--out', str(out / '25-verify.json')],
                     expect=[0, 2], label='verify_A_archive_B')
    evidence['verify_exit'] = comparison.returncode
    evidence['verify'] = json.loads((out / '25-verify.json').read_text(encoding='utf-8'))

    # 9. delivery provenance and the journal binding, read straight from B
    source_payloads, restored_payloads = payloads(a['data']), payloads(b['data'])
    def view(entries):
        return sorted(({'platformId': entry.get('platformId'),
                        'externalId': entry.get('externalId') or '',
                        'url': entry.get('url') or '',
                        'status': entry.get('status') or '',
                        'published': bool(entry.get('published')),
                        'publishedAt': entry.get('publishedAt') or '',
                        'error': entry.get('error') or ''} for entry in entries or []),
                      key=lambda row: str(row['platformId']))
    provenance = {}
    for ident in sorted(set(source_payloads) & set(restored_payloads)):
        before = view(source_payloads[ident].get('delivery'))
        after = view(restored_payloads[ident].get('delivery'))
        if before or after:
            provenance[ident] = {'entries_a': len(before), 'entries_b': len(after),
                                 'identical': before == after,
                                 'platforms_a': [row['platformId'] for row in before],
                                 'platforms_b': [row['platformId'] for row in after]}
    evidence['delivery_provenance'] = provenance
    evidence['multi_platform_on_B'] = view(restored_payloads[MULTI].get('delivery'))
    evidence['multi_platform_identical'] = (
        view(restored_payloads[MULTI].get('delivery')) == view(MULTI_DELIVERY))
    journals = journal_rows(b['data'])
    evidence['journal'] = journals
    evidence['journal_binding'] = {
        'plaintext_sha256': plaintext_digest,
        'journal_source_sha256': [row['source_sha256'] for row in journals],
        'journal_archive_sha256': [row['archive_sha256'] for row in journals],
        'source_matches_owner_archive': [row['source_sha256'] == plaintext_digest
                                         for row in journals],
        'relationship': [row['plan'].get('binding', {}).get('relationship')
                         for row in journals],
        'publications': [row['plan'].get('publications') for row in journals]}
    evidence['blobs'] = {'A': len(blob_digests(a['data'])), 'B': len(blob_digests(b['data'])),
                         'equal': blob_digests(a['data']) == blob_digests(b['data'])}

    # 10. shut the bridges down before the folders are described as finished
    for process, handle in ((bridge_a, handle_a), (bridge_b, handle_b)):
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
        handle.close()
    step('bridges_stopped')

    evidence['finished'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    evidence['steps'] = LOG
    (out / 'q5-evidence.json').write_text(
        json.dumps(evidence, indent=2, ensure_ascii=False), encoding='utf-8')
    print(json.dumps({'ok': True, 'evidence': str(out / 'q5-evidence.json'),
                      'multi_identical': evidence['multi_platform_identical'],
                      'delivery_records': {k: v['identical'] for k, v in provenance.items()},
                      'journal_binding': evidence['journal_binding'],
                      'verify_ok': evidence['verify'].get('ok')}, indent=2,
                     ensure_ascii=False))
    return 0


def drill_counts(data: Path) -> dict:
    completed = subprocess.run([sys.executable, str(DRILL / 'drill_api.py'), 'counts',
                                '--data-dir', str(data)], capture_output=True, text=True)
    if completed.returncode != 0:
        return {'error': completed.stderr[-400:]}
    return json.loads(completed.stdout)


if __name__ == '__main__':
    raise SystemExit(main())
