#!/usr/bin/env python3
"""Render the numbers of one simulation run as markdown, straight from its evidence JSON.

The document quotes these tables, and this script is how they are produced, so a number in
`docs/rc2/SCALE_SIMULATION.md` can always be traced back to the artifact it came from.

    python qa/rc2/scale/report.py qa/rc2/scale/evidence/scale-10000-*.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def human(count):
    value = float(count or 0)
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if value < 1024 or unit == 'GiB':
            return f'{int(count)} B' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024.0


def table(headers, rows):
    out = ['| ' + ' | '.join(headers) + ' |',
           '|' + '|'.join('---' for _ in headers) + '|']
    for row in rows:
        out.append('| ' + ' | '.join(str(cell) for cell in row) + ' |')
    return '\n'.join(out)


def render(path):
    evidence = json.loads(Path(path).read_text(encoding='utf-8'))
    label = evidence.get('label') or Path(path).stem
    print(f'## Run `{label}` — result **{evidence.get("result")}**')
    print()
    print(f'Evidence: `{Path(path).name}` · total wall clock '
          f'{evidence.get("seconds_total")}s · started {evidence.get("started_at")}')
    print()

    sizes = evidence.get('sizes_requested') or {}
    print('### Data actually used')
    print()
    seed = (evidence.get('seed') or {}).get('summary') or {}
    counts = (evidence.get('seed') or {}).get('counts') or {}
    rows = [
        ('requests seeded (rows)', sizes.get('rfqs'), seed.get('requests')),
        ('shared copies on a second platform', sizes.get('shared'), seed.get('shared_copies')),
        ('suppliers', sizes.get('suppliers'), seed.get('suppliers')),
        ('attachments', sizes.get('attachments'), seed.get('attachments')),
        ('attachment bytes', '', human(seed.get('attachment_bytes'))),
        ('platforms registered', sizes.get('platforms'),
         (evidence.get('platforms') or {}).get('count')),
        ('months of timestamps', sizes.get('months'), seed.get('months')),
    ]
    print(table(['item', 'requested', 'observed'], rows))
    print()
    if counts:
        print(table(['table', 'rows'], [(name, value) for name, value in sorted(counts.items())]))
        print()

    phases = evidence.get('phases') or []
    if phases:
        print('### Per-phase wall clock')
        print()
        print(table(['phase', 'seconds', 'outcome'],
                    [(phase.get('name'), '-' if phase.get('seconds') is None
                      else phase.get('seconds'), phase.get('outcome'))
                     for phase in phases]))
        print()

    archives = evidence.get('archives') or []
    if archives:
        print('### Archives: built, downloaded, verified')
        print()
        rows = []
        for entry in archives:
            manifest_counts = entry.get('manifest_counts') or {}
            rows.append((entry.get('class'),
                         entry.get('file'),
                         human(entry.get('bytes')),
                         entry.get('cli_seconds'),
                         manifest_counts.get('requests'),
                         manifest_counts.get('attachments'),
                         human(manifest_counts.get('attachment_bytes') or 0),
                         (entry.get('sha256') or '')[:16] + '…'))
        print(table(['class', 'file', 'size', 'download+verify s', 'requests', 'attachments',
                     'attachment bytes', 'sha256'], rows))
        print()

    digests = evidence.get('digests') or {}
    if digests:
        print('### Canonical content digests')
        print()
        keys = ['a_before_changes', 'full_manifest', 'full_matches_a', 'a_final',
                'incremental_1_manifest', 'incremental_1_matches_a',
                'incremental_2_manifest', 'incremental_2_matches_a',
                'common_requests', 'digest_common_expected', 'digest_common_actual',
                'digest_match', 'status_only_differences', 'attachments_declared',
                'attachments_restored', 'attachment_index_matches']
        print(table(['key', 'value'],
                    [(key, digests[key]) for key in keys if key in digests]))
        print()

    restore = evidence.get('restore') or {}
    if restore:
        print('### Restore onto the clean installation')
        print()
        if restore.get('preview_refused'):
            print(f'- preview refused after {restore.get("preview_seconds")}s: '
                  f'`{restore["preview_refused"]}`')
        for row in restore.get('executed') or []:
            print(f'- {row["class"]}: journal {row["journal"]} status={row["status"]} '
                  f'writes={row["writes"]} {json.dumps(row["counts"], sort_keys=True)} '
                  f'({row["seconds"]}s)')
        verification = restore.get('verification') or {}
        if verification:
            full = verification.get('attachment_full') or {}
            print(f'- requests expected {verification.get("requests_expected")}, restored '
                  f'{verification.get("requests_restored")}, missing '
                  f'{verification.get("missing")}, extra {verification.get("extra")} '
                  f'{verification.get("extra_ids")}')
            print(f'- attachments: {full.get("ok")}/{full.get("checked")} re-hashed, '
                  f'{human(full.get("bytes"))}, mismatches {full.get("mismatch_count")}')
        print()

    resources = evidence.get('resources') or {}
    if resources:
        print('### Resources')
        print()
        bridge = resources.get('bridge') or {}
        print(table(['measure', 'value'], [
            ('bridge A peak RSS', f'{bridge.get("a_peak_mb")} MiB'),
            ('bridge B peak RSS', f'{bridge.get("b_peak_mb")} MiB'),
            ('harness peak RSS', f'{resources.get("harness_peak_mb")} MiB'),
            ('database size after seeding',
             human((evidence.get('seed') or {}).get('database_bytes'))),
            ('attachment bytes on disk',
             human((evidence.get('seed') or {}).get('blob_bytes'))),
        ]))
        print()
        print(f'measured by: {bridge.get("a_measured_by")}')

    side = evidence.get('side_effects') or {}
    if side:
        print('### Side effects')
        print()
        print(f'- A instrumentation counts: `{json.dumps((side.get("a") or {}).get("counts"))}`')
        print(f'- B instrumentation counts: `{json.dumps((side.get("b") or {}).get("counts"))}`')
        print(f'- B audit rows about publishing or sending: '
              f'{(side.get("b") or {}).get("publish_or_send_audit_rows")}')
        print()

    if evidence.get('defects'):
        print('### Defects observed')
        print()
        for defect in evidence['defects']:
            print(f'- `{defect.get("code")}`: {defect.get("detail") or defect}')
        print()
    if evidence.get('limits'):
        print('### Limits probed')
        print()
        for limit in evidence['limits']:
            print(f'- `{limit.get("code")}`: HTTP {limit.get("http_status")} '
                  f'`{str(limit.get("response"))[:120]}`')
        print()
    if evidence.get('error'):
        print(f'**error:** `{evidence["error"]}`')
        print()
    return evidence


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit('usage: report.py <evidence.json> [...]')
    for name in sys.argv[1:]:
        render(name)
        print()
