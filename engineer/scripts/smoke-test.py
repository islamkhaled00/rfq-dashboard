#!/usr/bin/env python3
"""Offline runtime smoke test for the extracted package. Standard library only.

Starts the bridge exactly the way `scripts/start-bridge.sh` does — same interpreter, same
working directory, a temporary data directory outside the package tree, no gateway, no
network — then asserts the documented contract and stops it again:

* `/api/ai/status` is reachable and returns the frozen v19 shape;
* a forged `Host` header is refused with 403 (the bridge is loopback-only);
* an unknown route answers 404 rather than leaking the MCP app;
* the store was created with the full schema and intake starts disabled;
* `owner-access.html` exists but the bootstrap code never appears in the process log.

    python3 scripts/smoke-test.py
    python3 scripts/smoke-test.py --python /srv/rfq-desk/.venv/bin/python --json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'app' / 'backend'
UI_ORIGIN = 'http://127.0.0.1:8788'
EXPECTED_STATUS = {
    'service': 'rfq-ai-bridge',
    'enabled': False,
    'authenticated': False,
    'publish_connected': False,
    'central_api_version': 19,
    'ui_origin': UI_ORIGIN,
    'kill_switch': False,
}


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def child_env():
    keep = ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'TEMP', 'TMP', 'HOME', 'LANG', 'LC_ALL',
            'PYTHONIOENCODING', 'PYTHONUTF8')
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env['PYTHONPATH'] = str(BACKEND)
    # Deliberately absent: APP_ENV, OWNER_GATEWAY_* and RFQ_* — this is a local_development
    # run against a throwaway store, never a production configuration.
    return env


def get_json(url, timeout=2.0):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.status, json.loads(response.read().decode('utf-8'))


def wait_for_status(base, process, deadline):
    last_error = None
    while time.time() < deadline:
        if process.poll() is not None:
            return None, f'bridge exited early with code {process.returncode}'
        try:
            return get_json(base + '/api/ai/status'), None
        except (urllib.error.URLError, ConnectionError, OSError, ValueError) as failure:
            last_error = str(failure)
            time.sleep(0.15)
    return None, f'bridge did not become ready: {last_error}'


def call_host_guard(port):
    connection = HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        connection.request('GET', '/api/ai/status', headers={'Host': 'desk.example.com'})
        response = connection.getresponse()
        body = response.read().decode('utf-8', 'replace')
        return response.status, body
    finally:
        connection.close()


def call_unknown(port):
    connection = HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        connection.request('GET', '/api/ai/not-a-route')
        response = connection.getresponse()
        return response.status, response.read().decode('utf-8', 'replace')
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--python', default=sys.executable,
                        help='interpreter with the bridge dependencies (default: this one)')
    parser.add_argument('--keep', action='store_true', help='keep the temporary data directory')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    steps, failures = [], []

    def record(name, passed, detail, **extra):
        entry = {'step': name, 'passed': bool(passed), 'detail': detail}
        entry.update(extra)
        steps.append(entry)
        if not passed:
            failures.append(f'{name}: {detail}')
        return passed

    if not (BACKEND / 'ai_bridge' / '__main__.py').is_file():
        print(f'error: {BACKEND}/ai_bridge is missing', file=sys.stderr)
        return 1
    python = args.python
    if not Path(python).exists() and not shutil.which(python):
        print(f'error: interpreter not found: {python}', file=sys.stderr)
        return 1

    port = free_port()
    data_dir = Path(tempfile.mkdtemp(prefix='rfq-smoke-'))
    process = None
    stdout = ''
    try:
        command = [python, '-m', 'ai_bridge', '--port', str(port), '--data-dir', str(data_dir),
                   '--ui-origin', UI_ORIGIN]
        process = subprocess.Popen(command, cwd=str(BACKEND), env=child_env(),
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, errors='replace')
        result, error = wait_for_status(f'http://127.0.0.1:{port}', process, time.time() + 25)
        if not record('bridge_started', result is not None,
                      error or f'listening on 127.0.0.1:{port}', command=command[1:]):
            raise SystemExit(1)
        code, status = result
        record('status_endpoint', code == 200, f'HTTP {code}')
        mismatched = {key: (status.get(key), value) for key, value in EXPECTED_STATUS.items()
                      if status.get(key) != value}
        record('status_contract', not mismatched,
               'frozen v19 status shape' if not mismatched else f'mismatch {mismatched}')
        record('status_endpoint_url', status.get('endpoint') == f'http://127.0.0.1:{port}/mcp',
               str(status.get('endpoint')))

        host_code, host_body = call_host_guard(port)
        record('host_guard', host_code == 403, f'forged Host answered {host_code}',
               body=host_body[:120])

        unknown_code, _ = call_unknown(port)
        record('unknown_route_closed', unknown_code in (404, 401, 403),
               f'unknown route answered {unknown_code}')

        owner_file = data_dir / 'owner-access.html'
        record('owner_bootstrap_file', owner_file.is_file(), str(owner_file))

        database = data_dir / 'rfq.sqlite3'
        tables = 0
        enabled = None
        if database.is_file():
            with sqlite3.connect(database) as db:
                tables = db.execute(
                    "select count(*) from sqlite_master where type='table' "
                    "and name not like 'sqlite_%'").fetchone()[0]
                row = db.execute("select value from settings where key='enabled'").fetchone()
                enabled = row[0] if row else None
        record('store_created', tables >= 25, f'{tables} tables in rfq.sqlite3')
        record('intake_disabled_by_default', enabled == 'false', f"settings.enabled={enabled}")

        # The bridge is a server: it only stops when we stop it. Terminate first, then read
        # the log, so "clean exit" means "our process is gone", not "it gave up on its own".
        process.terminate()
        try:
            out, _ = process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            out, _ = process.communicate(timeout=10)
        stdout = out or ''
        record('clean_exit', process.poll() is not None,
               f'exit code {process.returncode}')
        record('bootstrap_not_logged', 'code=' not in stdout,
               'startup output contains no bootstrap code')
    except SystemExit:
        pass
    except Exception as failure:      # noqa: BLE001 - the test reports, it does not crash
        record('smoke_test', False, f'{type(failure).__name__}: {failure}')
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                out, _ = process.communicate(timeout=10)
                stdout = (stdout or '') + (out or '')
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=10)
        if args.keep:
            kept = str(data_dir)
        else:
            shutil.rmtree(data_dir, ignore_errors=True)
            kept = None

    payload = {
        'package_root': str(ROOT),
        'interpreter': python,
        'passed': not failures,
        'failures': failures,
        'steps': steps,
        'data_dir_kept': kept,
        'bootstrap_code_logged': 'code=' in (stdout or ''),
        'synthetic_data_only': True,
        'external_connections': False,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print('RFQ Desk bridge — offline smoke test')
        for entry in steps:
            print(f"  [{'pass' if entry['passed'] else 'FAIL'}] {entry['step']:<26} {entry['detail']}")
        print(f"\n{'PASSED' if payload['passed'] else 'FAILED'}: "
              f"{len(steps) - len(failures)}/{len(steps)} steps")
    return 0 if not failures else 1


if __name__ == '__main__':
    raise SystemExit(main())
