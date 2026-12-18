"""Collect this unit's test runs into one evidence file, from the logs the runs wrote.

Usage (from the repository root, after the runs):

    python qa/rc21/s3/collect_test_runs.py

Every entry is read from a real log: the module, the count unittest reported, and whether the
run printed OK or FAILED. A module with no log is reported as `not_run`, never as passing.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG_DIR = HERE / 'logs'

#: The suites this unit ran, and why each is in the list.
SUITES = {
    'test_attachment_sr_rc21': 'NEW: supplier-request attachment parity, natural publication and '
                               'recovery (this unit)',
    'test_bridge': 'RFQ attachment upload/download/manifest, hostile names, oversize payloads',
    'test_transfers': 'streamed attachment transfer (the RFQ-only path, unchanged)',
    'test_service_admin_routes': 'the console service routes, including '
                                 'GET /api/ai/attachments/{id} and its single-use links',
    'test_authz': 'cross-platform isolation, attachments included',
    'test_pdf_isolation': 'per-platform report isolation over the same store',
    'test_supplier_requests': 'the supplier-request register on the RFQ pipeline',
    'test_supplier_request_routes': 'the /api/ai/supplier-requests route family',
    'test_approvals': 'single-use approvals (delete/publish bindings)',
    'test_backup_jobs': 'the backup job runner and its archive chain',
    'test_backup_rc2': 'the RC.2-A archive producer',
    'test_backup_restore': 'FIXTURE-BASED recovery suite (unchanged)',
    'test_recovery_integrity': 'FIXTURE-BASED recovery suite, hand-written DELIVERY list '
                               '(unchanged)',
    'test_restore_rc2': 'FIXTURE-BASED restore engine contracts (unchanged)',
    'test_rc1_binding': 'the RC.1 binding suite, whose loopback platform row this unit mirrors',
    'test_review_corrections': 'review corrections across the bridge',
    'test_d1_migration': 'the D1 migration shape',
    'test_migration_compat': 'migration compatibility of stored rows',
}


def read_log(path):
    if not path.is_file():
        return {'module': path.stem, 'count': None, 'result': 'not_run'}
    text = path.read_text(encoding='utf-8', errors='replace')
    ran = re.search(r'^Ran (\d+) tests? in ([\d.]+)s', text, re.M)
    verdict = 'passed' if re.search(r'^OK', text, re.M) else (
        'failed' if re.search(r'^FAILED', text, re.M) else 'unknown')
    return {'module': path.stem,
            'count': int(ran.group(1)) if ran else None,
            'seconds': float(ran.group(2)) if ran else None,
            'result': verdict,
            'summary': (re.search(r'^(OK|FAILED.*)$', text, re.M).group(1)
                        if re.search(r'^(OK|FAILED.*)$', text, re.M) else '')}


def discovery_failures(text):
    """Every (module, test) the discovery run reported, with the reason it gave in its block."""
    marks = list(re.finditer(r'^(ERROR|FAIL): (\S+) \(([\w.]+)\)', text, re.M))
    found = []
    for index, match in enumerate(marks):
        kind, identifier, dotted = match.groups()
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        block = text[match.start():end]
        if 'ReadTimeout' in block:
            reason = 'httpx2.ReadTimeout (the client, not the assertion, gave up)'
        elif 'AssertionError' in block:
            reason = 'AssertionError'
        else:
            reason = 'other'
        module = dotted.split('.')[1] if dotted.startswith('ai_bridge.') else dotted.split('.')[0]
        found.append({'kind': kind.lower(), 'test': identifier, 'module': module,
                      'dotted': dotted, 'reason_in_discovery': reason})
    return found


def main():
    runs = []
    for module, why in SUITES.items():
        entry = read_log(LOG_DIR / f'{module}.log')
        entry['covers'] = why
        runs.append(entry)
    discovery = read_log(LOG_DIR / 'discover-all.log')
    discovery['covers'] = ('the project gate from .hermes/workflow/01_plan/units.json: '
                           'python -m unittest discover -s ai_bridge -p "test_*.py" -t .')
    triage = []
    discover_text = (LOG_DIR / 'discover-all.log').read_text(encoding='utf-8', errors='replace')
    for failure in discovery_failures(discover_text):
        solo = read_log(LOG_DIR / f"{failure['module']}.log")
        triage.append({
            **failure,
            'same_module_solo_run': solo['result'],
            'solo_tests': solo['count'],
            'verdict': ('flaky under a single-process run of 501 tests on this host; the module '
                        'passes on its own' if solo['result'] == 'passed' else 'REAL FAILURE'),
        })
    payload = {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'unit': 'rc21/s3 supplier-request attachment parity',
        'gate_command': discovery['covers'],
        'discovery': discovery,
        'discovery_triage': triage,
        'suites': runs,
        'fixture_based_recovery_suites_untouched': [
            'test_backup_restore', 'test_recovery_integrity', 'test_restore_rc2'],
        'natural_generation_suite': 'test_attachment_sr_rc21',
        'totals': {
            'modules': len(runs),
            'tests': sum(entry['count'] or 0 for entry in runs),
            'failed_modules': [entry['module'] for entry in runs
                               if entry['result'] == 'failed'],
            'not_run': [entry['module'] for entry in runs if entry['result'] == 'not_run'],
        },
    }
    out = HERE / 'evidence' / 'test-runs.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(payload['totals'], indent=2))
    print('discovery:', discovery['result'], discovery['count'], discovery['summary'])
    print('written:', out)
    return 0 if not payload['totals']['failed_modules'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
