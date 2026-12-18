#!/usr/bin/env python3
"""Poll ``backup_status`` the way the owner console does, under load, and record every status.

This exists because one transient ``bridge_http_500`` was seen while polling ``backup_status`` and
the cause was never confirmed. The harness measures instead of guessing: it seeds a store, starts
nothing itself, then drives the documented service routes with several concurrent pollers and
keeps every non-200 response verbatim (status, body, latency, phase).

It does not retry a failed poll and it does not swallow one: a 500 is recorded as a failure with
the job state at the time, so the observation is reproducible instead of hidden.

    # 1. seed a store the bridge will serve (bridge stopped)
    <pkg>/.venv/Scripts/python.exe qa/rc21/s4/poll-storm.py --backend <pkg>/app/backend \
        --seed-dir <data-dir> --platform made-eg --drafts 200

    # 2. run, against a bridge started with OWNER_SERVICE_KEY=<key>
    <pkg>/.venv/Scripts/python.exe qa/rc21/s4/poll-storm.py --base http://127.0.0.1:18798 \
        --key <key> --platform made-eg --threads 8 --seconds 20 --json <out>.json
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HEADER = 'x-owner-service-key'


def call(base, path, key, method='GET', body=None, timeout=30):
    data = None
    headers = {HEADER: key}
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['content-type'] = 'application/json'
    request = urllib.request.Request(base.rstrip('/') + path, data=data, headers=headers,
                                     method=method)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode('utf-8', 'replace')
            return response.status, payload, time.perf_counter() - started
    except urllib.error.HTTPError as failure:
        return failure.code, failure.read().decode('utf-8', 'replace'), \
            time.perf_counter() - started


def seed(args):
    """Create the platform and the drafts the archive will carry, in the bridge's own schema."""
    sys.path.insert(0, str(Path(args.backend).resolve()))
    from ai_bridge.central import Central                                  # noqa: PLC0415
    from ai_bridge.platforms import Platforms                             # noqa: PLC0415
    from ai_bridge.store import Store                                     # noqa: PLC0415

    store = Store(Path(args.seed_dir))
    platforms = Platforms(store)
    if args.platform not in [row['id'] for row in platforms.list()]:
        platforms.add(args.platform, 'Made in Egypt (QA seed)', 'https://api.made-in-egypt.com/v1')
    central = Central(store)
    created = 0
    for index in range(args.drafts):
        record = {'id': f'RFQ-SEED-{index:05d}', 'collection': 'active', 'status': 'pending',
                  'platform': 'supply',
                  'title': {'ar': 'طلب عرض سعر', 'en': f'Seeded RFQ {index}'},
                  'company': {'ar': 'شركة', 'en': f'Company {index}'},
                  'sector': {'ar': 'قطاع', 'en': 'Sector'},
                  'description': {'ar': 'وصف', 'en': 'Seed description ' * 20},
                  'location': {'ar': 'القاهرة', 'en': 'Cairo'},
                  'expiry': '2026-12-31', 'offers': [], 'activity': []}
        central.save(record, 0, actor='owner')
        created += 1
    print(json.dumps({'platform': args.platform, 'drafts_created': created,
                      'data_dir': str(store.directory)}, indent=2))
    return 0


def run(args):
    if not args.reuse_id:
        status, body, _ = call(args.base, '/api/ai/backups', args.key)
        if status != 200:
            print(f'precondition failed: GET /api/ai/backups -> {status}: {body[:300]}',
                  file=sys.stderr)
            return 2

    jobs, rate_limited = list(args.reuse_id or []), 0
    # ``--reuse-id`` polls jobs that already exist and creates nothing: that is the shape of the
    # observation under investigation (a console polling a status route while the store is busy).
    # Queue as many jobs as the bridge allows: a poller that reports "no job" is not under the
    # condition this harness is measuring (a job in flight while status is being polled).
    for _ in range(0 if jobs else args.jobs):
        status, body, _ = call(args.base, '/api/ai/backups', args.key, 'POST',
                               {'kind': 'selective', 'platforms': [args.platform],
                                'range': {'preset': 'custom', 'start_date': args.day,
                                          'end_date': args.day}})
        if status in (200, 201, 202):
            try:
                jobs.append(json.loads(body)['id'])
            except (KeyError, ValueError):
                pass
        elif status == 429:
            rate_limited += 1
            time.sleep(0.2)
        else:
            print(f'create -> {status}: {body[:300]}', file=sys.stderr)
            return 2
    if not jobs:
        print('no job could be created', file=sys.stderr)
        return 2
    source = 'reused' if args.reuse_id else 'created'
    print(f'jobs: {len(jobs)} {source}, {rate_limited} refused by the queue limit')

    stop = threading.Event()
    observations = []
    lock = threading.Lock()

    def poll(index):
        while not stop.is_set():
            for ident in jobs:
                if stop.is_set():
                    return
                code, payload, elapsed = call(args.base, f'/api/ai/backups/{ident}', args.key)
                with lock:
                    observations.append({'thread': index, 'id': ident, 'code': code,
                                         'ms': round(elapsed * 1000, 1),
                                         'body': '' if code == 200 else payload[:400],
                                         'at': time.strftime('%H:%M:%S')})
                if code == 200:
                    try:
                        state = json.loads(payload)['job']['state']
                    except (KeyError, ValueError):
                        state = 'unparsable'
                    # A reused (already finished) job must keep being polled for the whole
                    # window: stopping on the first terminal state would measure one request.
                    if not args.reuse_id and state in ('ready', 'failed', 'expired', 'cancelled'):
                        stop.set()
                        return

    threads = [threading.Thread(target=poll, args=(n,), daemon=True)
               for n in range(args.threads)]
    started = time.time()
    for thread in threads:
        thread.start()
    while time.time() - started < args.seconds and not stop.is_set():
        time.sleep(0.1)
    stop.set()
    for thread in threads:
        thread.join(timeout=5)

    codes = {}
    for entry in observations:
        codes[entry['code']] = codes.get(entry['code'], 0) + 1
    failures = [entry for entry in observations if entry['code'] != 200]
    durations = [entry['ms'] for entry in observations] or [0.0]
    report = {
        'base': args.base, 'threads': args.threads, 'jobs': jobs,
        'polls': len(observations), 'codes': codes,
        'latency_ms': {'min': min(durations), 'p50': statistics.median(durations),
                       'max': max(durations)},
        'failures': failures[:50],
        'window_seconds': round(time.time() - started, 1),
    }
    print(json.dumps({key: value for key, value in report.items() if key != 'failures'},
                     indent=2))
    for entry in failures[:10]:
        print(f'  {entry["code"]} {entry["at"]} {entry["ms"]}ms {entry["id"]}: {entry["body"]}')
    if args.json:
        target = Path(args.json)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return 0 if not failures else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--backend', default='')
    parser.add_argument('--seed-dir', default='')
    parser.add_argument('--platform', default='made-eg')
    parser.add_argument('--drafts', type=int, default=100)
    parser.add_argument('--base', default='http://127.0.0.1:18798')
    parser.add_argument('--key', default='')
    parser.add_argument('--day', default=time.strftime('%Y-%m-%d'))
    parser.add_argument('--jobs', type=int, default=1)
    parser.add_argument('--reuse-id', action='append', default=[],
                        help='poll this existing job id instead of creating new jobs')
    parser.add_argument('--threads', type=int, default=8)
    parser.add_argument('--seconds', type=float, default=20.0)
    parser.add_argument('--json', default='')
    args = parser.parse_args()
    if args.seed_dir:
        return seed(args)
    if not args.key:
        parser.error('--key is required when polling a running bridge')
    return run(args)


if __name__ == '__main__':
    raise SystemExit(main())
