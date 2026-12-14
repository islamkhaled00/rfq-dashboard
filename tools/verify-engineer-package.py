"""Prove the RC.1 engineer package installs from a clean extraction. Offline, synthetic data.

    python tools/verify-engineer-package.py [--zip dist/RFQ-Desk-Engineer-RC1-v19.zip]
                                            [--evidence docs/deployment/evidence/RC1-F-clean-extract.json]
                                            [--keep]

What it does, in a fresh temporary directory that is never inside the repository:

1. extracts the archive and compares it with its own `manifest.json`, `SHA256SUMS-engineer.txt`
   and `VERSION.json` — including a check that nothing was added after signing;
2. refuses forbidden material (owner env files, `wrangler.toml`, databases, archives, keys);
3. re-runs the builder's secret scanner over the extracted tree;
4. runs the shipped `scripts/verify-package.py` and `scripts/health-check.py --json`;
4b. validates the shipped `app/frontend/dist` from the extracted tree (index.html, every asset
   it references, chunk count and total size) and proves `scripts/serve-ui.py` serves it —
   `index.html`, the entry chunk and the stylesheet, all HTTP 200 — while still refusing a
   directory that has no build;
5. initialises a data directory with `db/init-db.py --schema-only` (standard library only),
   then checks the table set against the shipped schema;
6. runs `scripts/smoke-test.py`, which starts the real bridge on a loopback port with a
   throwaway store and asserts the frozen `/api/ai/status` contract, the Host guard, the
   closed unknown route and the absence of a logged bootstrap code;
7. takes a backup of that store and restores it into a second data directory, verifying
   every member digest;
8. writes a JSON evidence file and exits non-zero if any step failed.

Nothing here installs a package, opens a network connection or touches a real data directory.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / 'tools' / 'build-engineer-package.py'
DEFAULT_EVIDENCE = ROOT / 'docs' / 'deployment' / 'evidence' / 'RC1-F-clean-extract.json'
EXPECTED_ENTRIES = (
    'INSTALL.md', 'manifest.json', 'VERSION.json', 'SHA256SUMS-engineer.txt',
    'app/backend/ai_bridge/server.py', 'app/backend/ai_bridge/__main__.py',
    'app/frontend/package.json', 'app/frontend/pnpm-lock.yaml', 'app/frontend/src/main.tsx',
    'app/frontend/dist/index.html', 'app/frontend/dist/rfq-module/editor.html',
    'app/frontend/public/rfq-module/editor.html', 'app/requirements.txt',
    'db/schema.sql', 'db/init-db.py',
    'env/bridge.env.example',
    'scripts/install.sh', 'scripts/start-bridge.sh', 'scripts/health-check.py',
    'scripts/smoke-test.py', 'scripts/backup.py', 'scripts/restore.py',
    'scripts/build-frontend.sh', 'scripts/serve-ui.py', 'scripts/verify-package.py',
    'deploy/nginx/rfq-desk.conf', 'deploy/systemd/rfq-bridge.service',
    'deploy/systemd/rfq-ui.service',
    'docs/OPERATIONS.md', 'docs/TROUBLESHOOTING.md', 'docs/BACKUP-RESTORE.md',
    'docs/INTEGRATION-BOUNDARY.md', 'docs/PRODUCTION_PROXY.md',
    'generated/tools.json', 'generated/scopes.json', 'generated/openapi.json',
    'generated/REGISTRY.md', 'generated/dependencies.json',
    'contracts/core-contracts.md', 'mock_connector/server.py',
    'tests/test_connector_contract.py',
)
FORBIDDEN_NAMES = {'.dev.vars', '.env', 'wrangler.toml', 'owner-access.html', 'python-path.txt',
                   'id_rsa', 'id_ed25519', 'SHA256SUMS-release.txt'}
FORBIDDEN_SUFFIXES = ('.sqlite', '.sqlite3', '.db', '.zip', '.pem', '.key', '.p12', '.pyc')


def sha256(blob):
    return hashlib.sha256(blob).hexdigest()


def load_builder():
    """Import the builder as a module so the verifier reuses its exact scanner.

    The module must be registered in sys.modules before execution: its ``@dataclass``
    definitions resolve annotations through ``sys.modules[cls.__module__]``.
    """
    name = 'engineer_package_builder'
    loader = importlib.machinery.SourceFileLoader(name, str(BUILDER))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def run(command, cwd, timeout=240):
    started = time.monotonic()
    process = subprocess.run(command, cwd=str(cwd), capture_output=True, text=True,
                             errors='replace', timeout=timeout)
    return {'command': command, 'cwd': str(cwd), 'code': process.returncode,
            'seconds': round(time.monotonic() - started, 2),
            'stdout': process.stdout[-4000:], 'stderr': process.stderr[-2000:]}


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--zip', default='')
    parser.add_argument('--evidence', default=str(DEFAULT_EVIDENCE))
    parser.add_argument('--keep', action='store_true')
    args = parser.parse_args()

    zip_path = Path(args.zip) if args.zip else max(
        (ROOT / 'dist').glob('RFQ-Desk-Engineer-RC1-*.zip'), key=lambda p: p.stat().st_mtime)
    zip_path = zip_path.resolve()
    if not zip_path.is_file():
        raise SystemExit(f'error: no archive at {zip_path}')

    started_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    steps, failures = [], []

    def record(name, passed, detail, **extra):
        entry = {'step': name, 'passed': bool(passed), 'detail': detail}
        entry.update(extra)
        steps.append(entry)
        if not passed:
            failures.append(f'{name}: {detail}')
        return entry

    workdir = Path(tempfile.mkdtemp(prefix='rfq-extract-'))
    package = workdir / 'pkg'
    package.mkdir()
    data_dir = workdir / 'data'
    restore_dir = workdir / 'restored'
    backup_dir = workdir / 'backups'
    python = sys.executable

    names, manifest = [], {}
    try:
        # --- 1. extract ---------------------------------------------------------------
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
            archive.extractall(package)
        record('extract', True, f'{len(names)} entries into {package}', entries=len(names))

        present = [name for name in EXPECTED_ENTRIES if not (package / name).is_file()]
        record('layout', not present,
               'every documented entry is present' if not present else f'missing {present}')

        # --- 2. integrity -------------------------------------------------------------
        manifest = json.loads((package / 'manifest.json').read_text(encoding='utf-8'))
        version = json.loads((package / 'VERSION.json').read_text(encoding='utf-8'))
        mismatches = []
        for entry in manifest['files']:
            path = package / entry['path']
            if not path.is_file():
                mismatches.append(f'missing {entry["path"]}')
                continue
            blob = path.read_bytes()
            if len(blob) != entry['bytes'] or sha256(blob) != entry['sha256']:
                mismatches.append(f'hash/size {entry["path"]}')
        record('manifest_hashes', not mismatches,
               f'{len(manifest["files"])} files match the manifest' if not mismatches
               else f'{len(mismatches)} mismatches')

        recorded = {}
        for line in (package / 'SHA256SUMS-engineer.txt').read_text(encoding='utf-8').splitlines():
            if '  ' in line:
                digest, name = line.split('  ', 1)
                recorded[name.strip()] = digest.strip()
        sums_bad = [entry['path'] for entry in manifest['files']
                    if recorded.get(entry['path']) != entry['sha256']]
        record('checksums_file', not sums_bad and 'manifest.json' in recorded,
               f'{len(recorded)} lines, manifest.json covered' if not sums_bad
               else f'{len(sums_bad)} disagreements')

        listed = {entry['path'] for entry in manifest['files']} | {'manifest.json',
                                                                 'SHA256SUMS-engineer.txt'}
        extra_files = [path.relative_to(package).as_posix() for path in package.rglob('*')
                       if path.is_file() and path.relative_to(package).as_posix() not in listed]
        record('no_unlisted_files', not extra_files,
               'nothing added after signing' if not extra_files else f'extra {extra_files[:5]}')

        forbidden = []
        for path in package.rglob('*'):
            relative = path.relative_to(package).as_posix()
            if path.is_dir():
                continue
            if path.name in FORBIDDEN_NAMES or path.name.endswith(FORBIDDEN_SUFFIXES):
                forbidden.append(relative)
        record('forbidden_material', not forbidden,
               'no owner env files, databases, archives or keys' if not forbidden
               else f'found {forbidden[:5]}')

        # --- 3. secret scan -----------------------------------------------------------
        builder = load_builder()
        payload = {}
        for path in sorted(package.rglob('*')):
            if path.is_file():
                payload[path.relative_to(package).as_posix()] = path.read_bytes()
        findings = builder.scan_payload(payload)
        high = [f for f in findings if f['severity'] == 'high']
        record('secret_scan', not high,
               f'{len(payload)} files, {len(findings)} low-severity note(s)'
               if not high else f'{len(high)} high-severity findings',
               findings=findings[:10])

        # --- 4. shipped verifier and documented install path --------------------------
        result = run([python, 'scripts/verify-package.py'], cwd=package)
        record('verify_package', result['code'] == 0,
               (result['stdout'] or result['stderr']).strip().splitlines()[-1] if
               (result['stdout'] or result['stderr']).strip() else 'no output')

        bash = shutil.which('bash')
        if bash:
            install_env = {**os.environ, 'RFQ_ENV_FILE': str(workdir / 'bridge.env')}
            install_started = time.monotonic()
            install = subprocess.run(
                [bash, 'scripts/install.sh', '--offline', '--skip-deps', '--no-venv',
                 '--python', python, '--data-dir', str(workdir / 'installed')],
                cwd=str(package), capture_output=True, text=True, errors='replace',
                timeout=240, env=install_env)
            record('install_sh', install.returncode == 0,
                   f'exit {install.returncode} in {round(time.monotonic() - install_started, 2)}s '
                   f'(offline, deps already present, no venv)',
                   stdout=install.stdout[-2500:], stderr=install.stderr[-1500:])
            bridge_check = subprocess.run(
                [bash, 'scripts/start-bridge.sh', '--check', '--data-dir', str(workdir / 'installed')],
                cwd=str(package), capture_output=True, text=True, errors='replace',
                timeout=120, env=install_env)
            record('start_bridge_check', bridge_check.returncode == 0,
                   f'exit {bridge_check.returncode}', stdout=bridge_check.stdout[-1500:])
        else:
            record('install_sh', False, 'bash not available on this host; the bash installer '
                                        'was not exercised', soft=True)

        result = run([python, 'scripts/health-check.py', '--json', '--data-dir', str(data_dir)],
                     cwd=package)
        health = json.loads(result['stdout']) if result['stdout'].strip().startswith('{') else {}
        record('health_check', result['code'] == 0,
               f'status {health.get("status")}, {health.get("warnings")} warning(s)',
               checks=health.get('checks'))

        # --- 5. schema init (stdlib only) ---------------------------------------------
        init = run([python, 'db/init-db.py', '--schema-only', '--json', '--data-dir', str(data_dir)],
                   cwd=package)
        schema = json.loads(init['stdout']) if init['stdout'].strip().startswith('{') else {}
        record('schema_init', init['code'] == 0 and schema.get('ok'),
               f'{schema.get("tables")} tables, integrity {schema.get("integrity")}',
               table_names=schema.get('table_names'))

        shipped = (package / 'db' / 'schema.sql').read_text(encoding='utf-8')
        declared = shipped.count('CREATE TABLE')
        record('schema_snapshot_matches', declared == schema.get('tables', -1),
               f'{declared} CREATE TABLE statements in schema.sql, {schema.get("tables")} applied')

        check = run([python, 'db/init-db.py', '--check', '--json', '--data-dir', str(data_dir)],
                    cwd=package)
        record('schema_check', check['code'] == 0, f'exit {check["code"]}')

        # --- 6. runtime smoke test ----------------------------------------------------
        smoke = run([python, 'scripts/smoke-test.py', '--json', '--python', python], cwd=package)
        report = json.loads(smoke['stdout']) if smoke['stdout'].strip().startswith('{') else {}
        record('smoke_test', smoke['code'] == 0 and report.get('passed'),
               f'{len(report.get("steps", []))} steps, passed={report.get("passed")}',
               steps=report.get('steps'))

        # --- 7. backup and restore ----------------------------------------------------
        backup = run([python, 'scripts/backup.py', '--data-dir', str(data_dir),
                      '--out', str(backup_dir), '--json'], cwd=package)
        backup_info = json.loads(backup['stdout']) if backup['stdout'].strip().startswith('{') else {}
        record('backup', backup['code'] == 0 and backup_info.get('sha256'),
               f'{backup_info.get("files")} files, {backup_info.get("bytes")} bytes, '
               f'{backup_info.get("tables")} tables')

        restore = run([python, 'scripts/restore.py', '--archive', backup_info.get('archive', ''),
                       '--data-dir', str(restore_dir), '--json'], cwd=package)
        restore_info = json.loads(restore['stdout']) if restore['stdout'].strip().startswith('{') else {}
        record('restore', restore['code'] == 0 and restore_info.get('integrity') == 'ok',
               f'{restore_info.get("verified_members")} verified members, '
               f'{restore_info.get("tables")} tables')

        original = sqlite3.connect(str(data_dir / 'rfq.sqlite3'))
        restored = sqlite3.connect(str(restore_dir / 'rfq.sqlite3'))
        try:
            same = (original.execute('select count(*) from settings').fetchone() ==
                    restored.execute('select count(*) from settings').fetchone())
        finally:
            original.close()
            restored.close()
        record('restore_content', same, 'settings rows match after restore')

        # --- 8. connector contract against the shipped mock (stdlib only) -------------
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            mock_port = probe.getsockname()[1]
        mock = subprocess.Popen([python, 'mock_connector/server.py', '--port', str(mock_port)],
                                cwd=str(package), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors='replace')
        try:
            base = f'http://127.0.0.1:{mock_port}'
            ready = False
            for _ in range(100):
                if mock.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(base + '/health', timeout=1):
                        ready = True
                        break
                except Exception:       # noqa: BLE001 - still starting up
                    time.sleep(0.1)
            contract = subprocess.run(
                [python, 'tests/test_connector_contract.py'], cwd=str(package),
                capture_output=True, text=True, errors='replace', timeout=180,
                env={**os.environ, 'MOCK_BASE': base, 'PYTHONIOENCODING': 'utf-8'})
            tail = (contract.stderr or contract.stdout).strip().splitlines()
            record('connector_contract', ready and contract.returncode == 0,
                   f'mock on 127.0.0.1:{mock_port}; ' +
                   (tail[-1] if tail else f'exit {contract.returncode}'),
                   stdout=contract.stdout[-2000:], stderr=contract.stderr[-1500:])
        finally:
            mock.terminate()
            try:
                mock.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                mock.kill()
                mock.communicate(timeout=10)

        # --- 9. the shipped frontend, from the artifact, with no build step -----------------
        dist = package / 'app' / 'frontend' / 'dist'
        dist_files = [path for path in dist.rglob('*') if path.is_file()] if dist.is_dir() else []
        index_blob = (dist / 'index.html').read_bytes() if (dist / 'index.html').is_file() else b''
        html = index_blob.decode('utf-8', 'replace')
        references = []
        for pattern in (r'<script[^>]+src="([^"]+)"', r'<link[^>]+href="([^"]+)"'):
            for match in re.finditer(pattern, html):
                reference = match.group(1)
                if reference.startswith(('data:', 'http:', 'https:', '//')):
                    continue
                if reference not in references:
                    references.append(reference)
        missing = [ref for ref in references if not (dist / ref.lstrip('/')).is_file()]
        dist_bytes = sum(path.stat().st_size for path in dist_files)
        javascript = [path for path in dist_files if path.suffix == '.js']
        dist_ok = (bool(index_blob) and 'id="root"' in html and not missing
                   and len(javascript) >= 20 and dist_bytes >= 1_000_000)
        entry = (references[0].lstrip('/') if references else '')
        record('frontend_dist', dist_ok,
               f'{len(dist_files)} files, {dist_bytes} bytes, {len(javascript)} chunks, '
               f'entry {entry}, all {len(references)} index references present'
               if dist_ok else
               f'{len(dist_files)} files, {dist_bytes} bytes, missing {missing[:5]}',
               entry=entry, references=references)

        # The UI server must refuse a directory with no index.html, and must serve the real one.
        empty = workdir / 'empty-dist'
        empty.mkdir()
        ui = run([python, 'scripts/serve-ui.py', '--port', '0', '--dist', str(empty)], cwd=package,
                 timeout=60)
        record('serve_ui_refuses_empty_dist', ui['code'] == 2,
               f'exit {ui["code"]}; ' + (ui['stderr'].strip().splitlines() or [''])[0][:120])

        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            ui_port = probe.getsockname()[1]
        ui_server = subprocess.Popen([python, 'scripts/serve-ui.py', '--port', str(ui_port)],
                                     cwd=str(package), stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, errors='replace')
        served = []
        try:
            base = f'http://127.0.0.1:{ui_port}'
            for _ in range(100):
                if ui_server.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(base + '/', timeout=1) as response:
                        served.append((('/', response.status,
                                       response.headers.get('content-type', ''))))
                        html_served = response.read().decode('utf-8', 'replace')
                    break
                except Exception:       # noqa: BLE001 - still starting up
                    time.sleep(0.1)
            if served:
                html_served = (package / 'app' / 'frontend' / 'dist' / 'index.html').read_text(
                    encoding='utf-8', errors='replace')
                script = (re.search(r'<script[^>]+src="([^"]+)"', html_served) or [None, ''])[1]
                stylesheet = (re.search(r'<link[^>]+rel="stylesheet"[^>]+href="([^"]+)"',
                                        html_served) or [None, ''])[1]
                for asset in (script, stylesheet):
                    if not asset:
                        continue
                    with urllib.request.urlopen(base + asset, timeout=5) as response:
                        body = response.read()
                        served.append((asset, response.status,
                                       response.headers.get('content-type', ''), len(body)))
            statuses = [entry[1] for entry in served]
            record('serve_ui_serves_dist', statuses == [200, 200, 200],
                   'index.html 200, entry script 200, stylesheet 200 from the extracted package '
                   f'({len(served)} requests)' if statuses == [200, 200, 200]
                   else f'statuses {served}', served=served)
        finally:
            ui_server.terminate()
            try:
                ui_server.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                ui_server.kill()
                ui_server.communicate(timeout=10)

        build = run([bash, 'scripts/build-frontend.sh', '--offline'], cwd=package, timeout=120) \
            if bash else {'code': None, 'stdout': '', 'stderr': 'bash unavailable'}
        loud = build['code'] not in (0, None) and (
            'pnpm' in build['stdout'] + build['stderr']
            or 'node_modules' in build['stdout'] + build['stderr'])
        record('frontend_build_fails_loudly', loud,
               f'exit {build["code"]} without node_modules; no half-built tree' if loud
               else 'frontend build unexpectedly succeeded or said nothing useful',
               stdout=build['stdout'][-1200:], stderr=build['stderr'][-800:])

    except Exception as failure:      # noqa: BLE001 - evidence must survive a crash
        record('verifier', False, f'{type(failure).__name__}: {failure}')
    finally:
        kept = None
        if args.keep:
            kept = str(workdir)
        else:
            shutil.rmtree(workdir, ignore_errors=True)

    hard_failures = [step for step in steps
                     if not step['passed'] and not step.get('soft')]
    evidence = {
        'task': 'RC.1-F engineer package — clean-extraction installation evidence',
        'started_at': started_at,
        'completed_at': datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        'archive': {'path': str(zip_path), 'bytes': zip_path.stat().st_size,
                    'sha256': sha256(zip_path.read_bytes())},
        'extracted': {'entries': len(names), 'workdir': kept},
        'manifest': {'release': version.get('release'), 'version': version.get('version'),
                     'source_commit': version.get('source', {}).get('commit'),
                     'files': len(manifest.get('files', [])),
                     'schema_tables': manifest.get('totals', {}).get('schema_tables'),
                     'bridge_tools': manifest.get('totals', {}).get('bridge_tools')},
        'environment': {'python': sys.version.split()[0], 'platform': sys.platform,
                        'offline': True, 'synthetic_data_only': True},
        'steps': steps,
        'passed': not hard_failures,
        'failures': [f'{step["step"]}: {step["detail"]}' for step in hard_failures],
    }
    evidence_path = Path(args.evidence)
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')

    print(f'archive   {zip_path.name} ({evidence["archive"]["bytes"]} bytes)')
    print(f'sha256    {evidence["archive"]["sha256"]}')
    print(f'commit    {evidence["manifest"]["source_commit"]}')
    for step in steps:
        mark = 'pass' if step['passed'] else ('warn' if step.get('soft') else 'FAIL')
        print(f'  [{mark}] {step["step"]:<26} {step["detail"]}')
    print(f'\n{"PASSED" if evidence["passed"] else "FAILED"}: '
          f'{sum(1 for s in steps if s["passed"])}/{len(steps)} steps')
    print(f'evidence  {evidence_path}')
    return 0 if evidence['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
