#!/usr/bin/env python3
"""Check that this extracted package can run on this host. Standard library only.

    python3 scripts/health-check.py                 # human summary, exit 0 when ready
    python3 scripts/health-check.py --json          # machine-readable, for scripts/CI
    python3 scripts/health-check.py --data-dir /srv/rfq-data

Fails (exit 1) only on something that genuinely prevents the bridge from starting: a wrong
Python version, a missing package file, a missing runtime dependency, a declared dependency that
never arrived, an unresolvable Africa/Cairo zone (the backup filters bind to it), an unusable data
directory. A missing frontend build and an absent node/pnpm are warnings — the bridge is useful
without them.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_FILES = (
    'INSTALL.md', 'manifest.json', 'SHA256SUMS-engineer.txt', 'VERSION.json',
    'app/backend/ai_bridge/__main__.py', 'app/backend/ai_bridge/server.py',
    'app/backend/ai_bridge/requirements.txt', 'app/requirements.txt',
    'app/frontend/package.json', 'app/frontend/pnpm-lock.yaml',
    'db/schema.sql', 'db/init-db.py',
    'env/bridge.env.example',
    'scripts/install.sh', 'scripts/start-bridge.sh', 'scripts/backup.py', 'scripts/restore.py',
    'deploy/nginx/rfq-desk.conf', 'deploy/systemd/rfq-bridge.service',
    'docs/OPERATIONS.md', 'docs/TROUBLESHOOTING.md', 'docs/BACKUP-RESTORE.md',
    'docs/INTEGRATION-BOUNDARY.md', 'generated/tools.json',
)
RUNTIME_MODULES = ('mcp', 'starlette', 'uvicorn', 'pydantic')
#: The zone the backup foundation binds its date filters to. Windows and most CI images ship no
#: IANA tz database, so this is checked as a dependency rather than assumed from the OS.
TIMEZONE = 'Africa/Cairo'
#: Declared under the manifest's "# tests only" heading: absent from a runtime interpreter is not
#: a reason to refuse to start, so it is reported as a note instead of a failure.
TEST_ONLY = ('httpx2', 'pypdf')

SECRET_NAME = re.compile(r'(TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|SIGNING_KEY|API_KEY)$')
PLACEHOLDER = re.compile(
    r'(?i)^(?:<[^>]*>|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|replace[-_ ].*|change[-_ ]?me|'
    r'example.*|placeholder.*|dummy.*|your[-_ ].*|x{4,}|\*{3,}|)$')


class Report:
    def __init__(self):
        self.checks = []

    def add(self, ident, status, detail, **extra):
        entry = {'check': ident, 'status': status, 'detail': detail}
        entry.update(extra)
        self.checks.append(entry)
        return entry

    @property
    def failures(self):
        return [c for c in self.checks if c['status'] == 'fail']

    @property
    def warnings(self):
        return [c for c in self.checks if c['status'] == 'warn']

    def as_dict(self):
        return {'package_root': str(ROOT), 'python': sys.version.split()[0],
                'status': 'fail' if self.failures else 'ok',
                'failures': len(self.failures), 'warnings': len(self.warnings),
                'checks': self.checks}


def read_env(path):
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def pinned_requirements(path):
    pins = {}
    if not path.is_file():
        return pins
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.split('#')[0].strip()
        if '==' in line:
            name, version = line.split('==', 1)
            pins[name.strip()] = version.strip()
        elif line:
            pins[line.strip()] = ''
    return pins


def check_layout(report):
    missing = [name for name in EXPECTED_FILES if not (ROOT / name).is_file()]
    if missing:
        report.add('layout', 'fail', 'missing packaged files: ' + ', '.join(sorted(missing)),
                   missing=missing)
    else:
        report.add('layout', 'ok', f'{len(EXPECTED_FILES)} expected files present')


def check_python(report):
    if sys.version_info < (3, 11):
        report.add('python_version', 'fail', f'{sys.version.split()[0]} is too old; 3.11+ required')
    else:
        report.add('python_version', 'ok', sys.version.split()[0])


def check_dependencies(report):
    missing = [name for name in RUNTIME_MODULES if importlib.util.find_spec(name) is None]
    if missing:
        report.add('dependencies', 'fail',
                   'missing modules: ' + ', '.join(missing) +
                   ' — run scripts/install.sh (or point RFQ_PYTHON at a prepared interpreter)',
                   missing=missing)
        return
    installed, drift, absent, absent_tests = {}, [], [], []
    for name, expected in pinned_requirements(ROOT / 'app/requirements.txt').items():
        try:
            actual = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            (absent_tests if name in TEST_ONLY else absent).append(name)
            continue
        installed[name] = actual
        if expected and actual != expected:
            drift.append(f'{name} {actual} != pinned {expected}')
    if absent:
        # A declared dependency that never arrived is how the bridge used to die after a
        # "successful" install: every import succeeded on the machine that built the wheelhouse
        # and one importer failed on the machine that ran it.
        report.add('dependencies', 'fail',
                   'declared in app/requirements.txt but not installed: ' + ', '.join(absent) +
                   ' — re-run scripts/install.sh; on an offline host the wheelhouse must carry '
                   'every pinned wheel, not only the ones that machine already had',
                   missing=absent, installed=installed)
        return
    if absent_tests:
        report.add('test_dependencies', 'warn',
                   'test-only packages absent: ' + ', '.join(absent_tests) +
                   '; the bridge runs, the acceptance tests that use them do not')
    if drift:
        report.add('dependencies', 'warn', 'version drift: ' + '; '.join(drift), installed=installed)
    else:
        report.add('dependencies', 'ok', f'{len(installed)} pinned packages match', installed=installed)


def check_timezone(report):
    """The IANA zone the backup foundation binds to must resolve on this interpreter.

    ``ai_bridge/backup.py`` raises RuntimeError at import time without it, which kills the whole
    bridge (exit 1) rather than one route - so this is a start-up failure, checked here where it
    can still name the fix.
    """
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(TIMEZONE)
        winter = datetime(2026, 1, 15, 12, tzinfo=zone).utcoffset()
        summer = datetime(2026, 7, 15, 12, tzinfo=zone).utcoffset()
    except Exception as failure:  # noqa: BLE001 - any failure here stops the bridge
        try:
            provider = importlib.metadata.version('tzdata')
        except importlib.metadata.PackageNotFoundError:
            provider = 'not installed'
        report.add('timezone', 'fail',
                   f'{TIMEZONE} does not resolve ({type(failure).__name__}: {failure}); '
                   f'tzdata: {provider}. The bridge refuses to start without it — '
                   'install tzdata from app/requirements.txt (Windows/CI images ship no IANA '
                   'tz database) and re-run this check',
                   timezone=TIMEZONE, tzdata=provider)
        return
    report.add('timezone', 'ok',
               f'{TIMEZONE} resolves: {winter} in January, {summer} in July (Egypt observes DST)',
               timezone=TIMEZONE)


def check_data_dir(report, candidate):
    if not candidate:
        report.add('data_dir', 'warn', 'no --data-dir and no RFQ_DATA_DIR; skipped the data checks')
        return
    path = Path(candidate).expanduser()
    try:
        path = path.resolve()
    except OSError:
        pass
    if path == ROOT or ROOT in path.parents:
        report.add('data_dir', 'fail',
                   f'{path} is inside the package tree; the bridge refuses that layout',
                   path=str(path))
        return
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as failure:
        report.add('data_dir', 'fail', f'cannot create {path}: {failure}', path=str(path))
        return
    if not os.access(path, os.W_OK):
        report.add('data_dir', 'fail', f'{path} is not writable', path=str(path))
        return
    database = path / 'rfq.sqlite3'
    if not database.is_file():
        report.add('data_dir', 'ok', f'{path} writable; store not created yet (the bridge does that)',
                   path=str(path), tables=0)
        return
    try:
        db = sqlite3.connect(str(database))
        try:
            db.execute('PRAGMA query_only=ON')
            objects = db.execute(
                "select count(*) from sqlite_master where type='table' and name not like 'sqlite_%'"
            ).fetchone()[0]
            integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
        finally:
            db.close()
    except sqlite3.Error as failure:
        report.add('data_dir', 'fail', f'unreadable store {database}: {failure}', path=str(path))
        return
    status = 'ok' if integrity == 'ok' and objects >= 25 else 'warn'
    report.add('data_dir', status, f'{path}: {objects} tables, integrity {integrity}',
               path=str(path), tables=objects, integrity=integrity)


def check_env(report):
    template = ROOT / 'env/bridge.env.example'
    values = read_env(template)
    if not values:
        report.add('env_template', 'fail', 'env/bridge.env.example is missing or empty')
        return
    suspicious = [key for key, value in values.items()
                  if value and SECRET_NAME.search(key) and not PLACEHOLDER.match(value)
                  and len(value) >= 12]
    if suspicious:
        report.add('env_template', 'fail',
                   'template carries a non-placeholder secret value: ' + ', '.join(suspicious))
    else:
        report.add('env_template', 'ok', f'{len(values)} variables, placeholders only')

    active = ROOT / 'env/bridge.env'
    if active.is_file():
        live = read_env(active)
        mode = oct(active.stat().st_mode & 0o777)
        if os.name == 'posix' and mode != '0o600':
            report.add('env_file', 'warn', f'env/bridge.env has mode {mode}; expected 0o600')
        else:
            report.add('env_file', 'ok', f'env/bridge.env present ({mode})')
        if live.get('APP_ENV', '').lower() in ('production', 'prod'):
            missing = [key for key in ('OWNER_GATEWAY_URL', 'OWNER_GATEWAY_VERIFY_SECRET')
                       if not live.get(key)]
            if missing:
                report.add('production_gateway', 'fail',
                           'APP_ENV=production without ' + ', '.join(missing) +
                           ' — the bridge will refuse to start')
            else:
                report.add('production_gateway', 'ok', 'gateway URL and service credential are set')
            if live.get('RFQ_COOKIE_SECURE') != '1':
                report.add('cookie_secure', 'fail',
                           'APP_ENV=production requires RFQ_COOKIE_SECURE=1')
    else:
        report.add('env_file', 'warn', 'env/bridge.env not created yet; scripts/install.sh writes it')


def check_frontend(report):
    dist = ROOT / 'app/frontend' / 'dist'
    if (dist / 'index.html').is_file():
        assets = list((dist / 'assets').glob('*')) if (dist / 'assets').is_dir() else []
        report.add('frontend_build', 'ok', f'built UI present ({len(assets)} asset files)')
    else:
        report.add('frontend_build', 'warn',
                   'app/frontend/dist is not built; run scripts/build-frontend.sh (needs node 20+ and pnpm)')
    node = shutil.which('node')
    pnpm = shutil.which('pnpm')
    if node and pnpm:
        report.add('frontend_toolchain', 'ok', 'node and pnpm found')
    else:
        report.add('frontend_toolchain', 'warn',
                   'missing ' + ', '.join(name for name, found in (('node', node), ('pnpm', pnpm)) if not found) +
                   '; only needed to build the UI')


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--data-dir', default='')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    report = Report()
    check_python(report)
    check_layout(report)
    check_dependencies(report)
    check_timezone(report)
    env_values = read_env(ROOT / 'env/bridge.env')
    check_env(report)
    check_data_dir(report, args.data_dir or env_values.get('RFQ_DATA_DIR', ''))
    check_frontend(report)

    payload = report.as_dict()
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f'RFQ Desk engineer package — health check ({payload["status"]})')
        print(f'  root   {ROOT}')
        print(f'  python {payload["python"]}')
        for entry in report.checks:
            mark = {'ok': ' ok ', 'warn': 'warn', 'fail': 'FAIL'}[entry['status']]
            print(f'  [{mark}] {entry["check"]:<20} {entry["detail"]}')
        if report.failures:
            print(f'\n{len(report.failures)} failure(s): fix those before starting the bridge.')
    return 1 if report.failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
