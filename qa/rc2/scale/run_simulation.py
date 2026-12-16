#!/usr/bin/env python3
"""RC.2 production-scale simulation: seed A, back it up, download it, restore onto clean B.

This is a *simulation of production*, not a unit test. It starts two real bridges on loopback,
each in its own process:

* **A** - fifteen dynamically registered platforms, then the dataset (10,000 requests, 1,000
  suppliers, 2,000 attachments, twelve months of timestamps, requests visible on two platforms,
  every state), a full backup, two incremental backups after synthetic edits/creations/deletions;
  every archive is downloaded by RC.2-E's own CLI (``owner_backup.py``), verified against the
  bridge's published SHA-256 and its own ``checksums.sha256``, then A is destroyed;
* **B** - a clean installation that receives the *downloaded* files through ``restore_preview``
  and ``restore_execute``, and is then compared with what A held.

Both bridges run with transport instrumentation installed inside their own process, so "no email
was sent and nothing was published" is a count taken where the call would have happened.

Usage::

    python qa/rc2/scale/run_simulation.py --rfqs 10000
    python qa/rc2/scale/run_simulation.py --rfqs 500 --label ceiling

The second form is the smaller end-to-end run: it reaches every phase in about two minutes. The
first form is the requested production scale; it used to stop at the restore (``MAX_RECORDS`` was
500, so a 10,000-request archive was refused), and that ceiling is now a selection guard
(``RFQ_RESTORE_MAX_RECORDS``, default 20,000 - see docs/rc2/SCALE_SIMULATION.md §13).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

import psutil  # noqa: E402

import seed as seeder  # noqa: E402
import simlib as lib  # noqa: E402

SCRATCH = ROOT.parent / 'rfq-ai-test-scratch' / 'rc2-scale'
EVIDENCE = HERE / 'evidence'


def parse(argv):
    parser = argparse.ArgumentParser(description='RC.2 production-scale backup/restore simulation')
    parser.add_argument('--rfqs', type=int, default=10000, help='requests to seed (default 10000)')
    parser.add_argument('--suppliers', type=int, default=1000)
    parser.add_argument('--attachments', type=int, default=2000)
    parser.add_argument('--shared', type=int, default=1000,
                        help='extra rows that duplicate a request on a second platform')
    parser.add_argument('--platforms', type=int, default=15)
    parser.add_argument('--months', type=int, default=12)
    parser.add_argument('--updates', type=float, default=0.12, help='share of requests edited')
    parser.add_argument('--creates', type=float, default=0.02)
    parser.add_argument('--deletes', type=float, default=0.015)
    parser.add_argument('--label', default='')
    parser.add_argument('--workdir', default='')
    parser.add_argument('--out', default='', help='evidence JSON path')
    parser.add_argument('--keep', action='store_true', help='keep the work directory (default)')
    parser.add_argument('--clean', action='store_true', help='delete the work directory at the end')
    parser.add_argument('--skip-restore', action='store_true')
    parser.add_argument('--sample-attachments', type=int, default=50,
                        help='how many attachment files to re-hash in the sampled check')
    return parser.parse_args(argv)


class Harness:
    def __init__(self, args):
        self.args = args
        stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        self.stamp = stamp
        label = args.label or f'{args.rfqs}'
        self.root = Path(args.workdir) if args.workdir else SCRATCH / f'{label}-{stamp}'
        self.root.mkdir(parents=True, exist_ok=True)
        self.log = lib.Log(self.root / 'run.jsonl')
        self.phases = []
        self.evidence = {
            'label': label, 'started_at': datetime.now(timezone.utc).isoformat(),
            'sizes_requested': {'rfqs': args.rfqs, 'suppliers': args.suppliers,
                                'attachments': args.attachments, 'shared': args.shared,
                                'platforms': args.platforms, 'months': args.months},
            'phases': self.phases, 'archives': [], 'digests': {}, 'restore': {},
            'side_effects': {}, 'limits': [], 'defects': [], 'resources': {},
            'environment': {'python': sys.version.split()[0], 'platform': sys.platform,
                            'root': str(ROOT), 'workdir': str(self.root),
                            'cpus': psutil.cpu_count(), 'memory_mb': round(
                                psutil.virtual_memory().total / (1024 * 1024))},
        }
        self.peak_harness = 0
        self.bridge_a = None
        self.bridge_b = None
        self._stop = threading.Event()
        self._sampler = None

    # ------------------------------------------------------------------ phase helpers
    def phase(self, title):
        record = {'name': title}
        self.phases.append(record)
        return lib.Phase(self.log, title, record=record)

    def note(self, message):
        self.log.line(message)

    def sample_harness(self):
        handle = psutil.Process()
        while not self._stop.wait(0.25):
            rss = handle.memory_info().rss
            if rss > self.peak_harness:
                self.peak_harness = rss

    def start_sampling(self):
        self._sampler = threading.Thread(target=self.sample_harness, daemon=True)
        self._sampler.start()

    def finish_sampling(self):
        self._stop.set()
        if self._sampler is not None:
            self._sampler.join(2)

    # ------------------------------------------------------------------ backup helpers
    def backup(self, bridge, console, cli_env, mode, owner_dir, log, job_approval=True):
        """Queue, approve, run the owner CLI, then verify what it downloaded."""
        if job_approval:
            params = {'kind': mode} if mode else {}
            ident = console.approve('backup_create', 'database', params,
                                    f'RC.2 scale simulation: {mode} copy')
            self.note(f'  approval {ident} granted for backup_create {params}')
        argv = ['run', '--mode', mode, '--config', str(owner_dir / 'config.json')]
        started = time.perf_counter()
        result = lib.run_cli(argv, cli_env, log)
        seconds = round(time.perf_counter() - started, 3)
        if result.returncode != 0:
            raise RuntimeError(f'owner CLI run --mode {mode} exited {result.returncode}')
        events = [json.loads(line) for line in
                  (owner_dir / 'logs' / 'owner-backup.jsonl').read_text(encoding='utf-8')
                  .splitlines() if line.strip()]
        names = [event.get('event') for event in events]
        for required in ('download_verified', 'archive_verified', 'backup_ok'):
            if required not in names:
                raise RuntimeError(f'the owner CLI never logged {required}')
        archive = sorted((owner_dir / 'backups').glob(f'owner-backup-{mode}-*.zip'))[-1]
        sidecar = json.loads(Path(str(archive) + '.json').read_text(encoding='utf-8'))
        manifest = lib.archive_manifest(archive)
        entry = {
            'class': mode, 'cli_seconds': seconds, 'job_id': sidecar.get('job_id'),
            'file': archive.name, 'bytes': archive.stat().st_size,
            'sha256': lib.sha256_file(archive),
            'sidecar_plain_sha256': sidecar.get('plain_sha256'),
            'server_kind': sidecar.get('server_kind'),
            'mode_honoured': sidecar.get('mode_honoured'),
            'manifest_kind': manifest.get('kind'),
            'manifest_state_sha256': manifest.get('state_sha256'),
            'manifest_counts': manifest.get('counts'),
            'manifest_incremental': manifest.get('incremental'),
            'log_events': names,
            'path': str(archive),
        }
        self.evidence['archives'].append(entry)
        self.note(f'  downloaded {archive.name} ({lib.human(entry["bytes"])}) '
                  f'sha256={entry["sha256"][:16]}... in {seconds}s')
        self.note(f'  sidecar: requested={sidecar.get("requested_mode")} '
                  f'server={sidecar.get("server_kind")} honoured={sidecar.get("mode_honoured")} '
                  f'manifest={manifest.get("kind")} counts={json.dumps(manifest.get("counts"), sort_keys=True)}')
        if sidecar.get('plain_sha256') != entry['sha256']:
            raise RuntimeError('the sidecar digest does not name the downloaded file')
        if sidecar.get('mode_honoured') is not True:
            raise RuntimeError(f'the bridge did not build a {mode} archive')
        return entry, manifest, archive, sidecar

    def verify_cli(self, cli_env, archive, log):
        result = lib.run_cli(['verify', str(archive), '--config', cli_env['OWNER_BACKUP_CONFIG']],
                             cli_env, log)
        if result.returncode != 0:
            raise RuntimeError(f'the owner CLI could not verify {archive.name}')
        return True


def pick(count, step, limit, start=0, skip=()):
    chosen = []
    for index in range(start, limit, step):
        if index in skip:
            continue
        chosen.append(index)
        if len(chosen) >= count:
            break
    return chosen


def main(argv):
    args = parse(argv)
    harness = Harness(args)
    args = harness.args
    log = harness.log
    started_all = time.perf_counter()
    harness.start_sampling()

    a_dir = harness.root / 'a-server'
    b_dir = harness.root / 'b-server'
    owner_dir = harness.root / 'owner-pc'
    for folder in (a_dir, b_dir, owner_dir, owner_dir / 'backups', owner_dir / 'logs'):
        folder.mkdir(parents=True, exist_ok=True)
    harness.note(f'work directory: {harness.root}')

    bridge_a = None
    bridge_b = None
    console_a = None
    try:
        # ------------------------------------------------------------------ 1. server A
        with harness.phase('1. provision server A (owner bootstrap, credential)') as phase:
            bridge_a = lib.Bridge('a', a_dir, harness.root / 'ledger-a.json', log).start()
            harness.bridge_a = bridge_a
            console_a = lib.console_for(bridge_a, log, 'scale-owner-a')
            phase.say(f'A: {bridge_a.base}, data {a_dir}')
            harness.evidence['bridges'] = {'a': {'port': bridge_a.port, 'data': str(a_dir)}}

        # ------------------------------------------------------- 2. dynamic platforms
        with harness.phase('2. register 15 platforms through the registry API') as phase:
            specs = seeder.platform_specs(args.platforms)
            for spec in specs:
                created = console_a.post('/api/ai/platforms', spec)
                if created.get('id') != spec['id']:
                    raise RuntimeError(f'platform registration returned {created}')
            listed = console_a.get('/api/ai/platforms')
            ids = [row['id'] for row in listed['items']]
            if len(ids) != args.platforms:
                raise RuntimeError(f'expected {args.platforms} platforms, registry holds {len(ids)}')
            phase.say(f'registered {len(ids)}: {", ".join(ids)}')
            phase.say(f'capabilities sample: {json.dumps(specs[0]["capabilities"])}')
            harness.evidence['platforms'] = {'count': len(ids), 'ids': ids,
                                             'registration': 'POST /api/ai/platforms (owner session)'}

        # ---------------------------------------------------------------- 3. seed A
        with harness.phase('3. seed A (requests, suppliers, attachments, relations)') as phase:
            summary = seeder.seed(a_dir, rfqs=args.rfqs, suppliers=args.suppliers,
                                  attachments=args.attachments, shared=args.shared,
                                  log=log, months=args.months)
            counts = lib.table_counts(a_dir)
            sizes = {name: lib.tree_size(a_dir / name) for name in ('blobs', 'backups')}
            db_bytes = lib.db_path(a_dir).stat().st_size
            phase.say(f'counts: {json.dumps(counts, sort_keys=True)}')
            phase.say(f'database: {lib.human(db_bytes)}; blobs: '
                      f'{lib.human(sizes["blobs"]["bytes"])} in {sizes["blobs"]["files"]} files')
            harness.evidence['seed'] = {'summary': summary, 'counts': counts,
                                        'database_bytes': db_bytes,
                                        'blob_files': sizes['blobs']['files'],
                                        'blob_bytes': sizes['blobs']['bytes']}

        # ------------------------------------- 4. the draft API's own capacity, as evidence
        with harness.phase('4. probe the draft write API beyond its own limit') as phase:
            probe_record = seeder.Records().build(999_999, status='pending')
            probe_record['id'] = 'RC2S-API-PROBE'
            answer = console_a.client.post('/api/ai/central/draft', headers=lib.CONSOLE_HEADERS,
                                           json={'record': probe_record, 'revision': 0})
            phase.say(f'POST /api/ai/central/draft with {args.rfqs} drafts stored -> '
                      f'{answer.status_code} {answer.text[:200]}')
            limit_reached = answer.status_code != 200
            if not limit_reached:
                # Below the ceiling the write succeeds; remove it so the dataset stays exactly
                # what this run declares. The refusal only shows at production size.
                with lib.store_tx(a_dir) as db:
                    for table in ('central_drafts', 'central_versions'):
                        db.execute(f'DELETE FROM {table} WHERE id=?', ('RC2S-API-PROBE',))
                    db.execute("DELETE FROM central_events WHERE payload LIKE '%RC2S-API-PROBE%'")
                phase.say('the ceiling was not reached at this size; the probe row was removed')
            harness.evidence['limits'].append({
                'code': 'draft_api_capacity',
                'detail': 'the owner draft API refuses new rows once the store holds its '
                          'ceiling (500 drafts / 5,000,000 aggregate payload bytes)',
                'http_status': answer.status_code,
                'limit_observed': limit_reached,
                'response': answer.text[:300],
                'observed_at_rows': lib.table_counts(a_dir)['central_drafts'],
                'source': 'ai_bridge/central.py:118-122',
            })

        # -------------------------------------------------------- 5. full backup on A
        owner_config = {'base_url': bridge_a.base,
                        'backup_dir': str(owner_dir / 'backups'),
                        'log_dir': str(owner_dir / 'logs'),
                        'encrypt': False, 'allow_plaintext': True,
                        'poll': {'interval': 0.25, 'timeout': 3600},
                        'retention': {'full': 4, 'incremental': 6}}
        config_path = owner_dir / 'config.json'
        config_path.write_text(json.dumps(owner_config, indent=1), encoding='utf-8')
        env = lib.cli_env(console_a.token, config_path)

        with harness.phase('5. full backup through the job API, download and verify') as phase:
            before = lib.canonical_state(a_dir)
            harness.evidence['digests']['a_before_changes'] = before['digest']
            harness.evidence['digests']['a_before_changes_records'] = len(before['records'])
            phase.say(f'A holds {before["rows"]} rows -> {len(before["records"])} exportable '
                      f'requests (soft-deleted {before["soft_deleted"]}, merged '
                      f'{before["merged"]}), canonical digest {before["digest"]}')
            entry, manifest, archive, sidecar = harness.backup(
                bridge_a, console_a, env, 'full', owner_dir, log)
            harness.verify_cli(env, archive, log)
            client = lib.mcp(bridge_a, console_a.token)
            report = client.call('backup_verify', {'id': entry['job_id']})
            phase.say(f'bridge-side verify: ok={report["ok"]} digest_matches='
                      f'{report["digest_matches"]} members={len(report["members"])}')
            if not report['ok']:
                raise RuntimeError('the bridge could not re-verify its own archive')
            matches = manifest['state_sha256'] == before['digest']
            phase.say(f'manifest state_sha256 == A digest: {matches}')
            harness.evidence['digests']['full_manifest'] = manifest['state_sha256']
            harness.evidence['digests']['full_matches_a'] = matches
            if not matches:
                raise RuntimeError('the full archive does not reproduce A before any change')
            entry['members'] = len(report['members'])
            entry['bridge_verify'] = {'ok': report['ok'], 'digest_matches': report['digest_matches']}

        # ------------------------------------------------------------- 6. change round 1
        def change_round(round_no, step_offset):
            updates_count = max(3, int(args.rfqs * args.updates))
            creates_count = max(2, int(args.rfqs * args.creates))
            deletes_count = max(1, int(args.rfqs * args.deletes))
            updates = [index for index in pick(updates_count + 12, 8, args.rfqs,
                                               start=step_offset)
                       if index % 67 != 0][:updates_count]
            creates = [args.rfqs + round_no * 1000 + step for step in range(creates_count)]
            deletes = [index for index in
                       pick(deletes_count + 12, 64, args.rfqs,
                            start=args.shared + 3 + step_offset * 3, skip=set(updates))
                       if index % 67 != 0 and index not in set(updates)][:deletes_count]
            return updates, creates, deletes

        archive_paths = {}
        for round_no in (1, 2):
            updates, creates, deletes = change_round(round_no, round_no - 1)
            with harness.phase(f'6.{round_no} synthetic changes (edit/create/soft-delete)'
                               ) as phase:
                changes = seeder.apply_changes(a_dir, updates=updates, creates=creates,
                                               deletes=deletes, log=log)
                after = lib.canonical_state(a_dir)
                phase.say(f'edited {len(changes["updated"])}, created {len(changes["created"])}, '
                          f'soft-deleted {len(changes["deleted"])}; canonical digest now '
                          f'{after["digest"]}')
                harness.evidence.setdefault('changes', []).append({
                    'round': round_no, 'updated': len(changes['updated']),
                    'created': len(changes['created']), 'deleted': len(changes['deleted']),
                    'digest_after': after['digest'],
                    'ids': {'updated': changes['updated'][:5], 'created': changes['created'],
                            'deleted': changes['deleted'][:5]}})

            with harness.phase(f'7.{round_no} incremental backup {round_no}, download and verify'
                               ) as phase:
                entry, manifest, archive, sidecar = harness.backup(
                    bridge_a, console_a, env, 'incremental', owner_dir, log)
                harness.verify_cli(env, archive, log)
                incremental = manifest.get('incremental') or {}
                expected = {'added': sorted(changes['created']),
                            'modified': sorted(changes['updated']),
                            'deletions': sorted(changes['deleted'])}
                actual = {'added': sorted(incremental.get('added') or []),
                          'modified': sorted(incremental.get('modified') or []),
                          'deletions': sorted(incremental.get('deletions') or [])}
                phase.say(f'manifest added={len(actual["added"])} '
                          f'modified={len(actual["modified"])} '
                          f'deletions={len(actual["deletions"])} '
                          f'unchanged={incremental.get("unchanged")}')
                for key in expected:
                    if expected[key] != actual[key]:
                        harness.evidence['defects'].append({
                            'code': 'increment_content_mismatch', 'round': round_no, 'field': key,
                            'expected': expected[key][:5], 'actual': actual[key][:5]})
                        raise RuntimeError(f'increment {round_no} {key} does not match the '
                                           f'change log')
                after = lib.canonical_state(a_dir)
                matches = manifest['state_sha256'] == after['digest']
                phase.say(f'parent={incremental.get("parent_id")} depth='
                          f'{incremental.get("depth")} state_sha256 matches A: {matches}')
                if not matches:
                    raise RuntimeError(f'increment {round_no} does not reproduce A')
                entry['changes'] = {key: len(value) for key, value in actual.items()}
                entry['parent_id'] = incremental.get('parent_id')
                entry['depth'] = incremental.get('depth')
                harness.evidence['digests'][f'incremental_{round_no}_manifest'] = \
                    manifest['state_sha256']
                harness.evidence['digests'][f'incremental_{round_no}_matches_a'] = matches
                client = lib.mcp(bridge_a, console_a.token)
                chain = client.call('backup_status', {'id': entry['job_id']})
                entry['chain'] = (chain['job'].get('result') or {}).get('chain')
                phase.say(f'chain: {entry["chain"]}')
                archive_paths[round_no] = archive

        # ------------------------------------------------- 8. destroy and disconnect A
        with harness.phase('8. destroy server A and disconnect it from the downloads') as phase:
            final_a = lib.canonical_state(a_dir)
            final_a_content = lib.canonical_state(a_dir, view=lib.content_view)
            final_attachments = lib.attachment_index(a_dir)
            exported_sources = set()
            for ids in final_a['sources'].values():
                exported_sources.update(ids)
            expected_attachments = [row for row in final_attachments
                                    if row['rfq_id'] in exported_sources]
            harness.evidence['digests']['a_final'] = final_a['digest']
            harness.evidence['digests']['a_final_content'] = final_a_content['digest']
            harness.evidence['digests']['a_final_records'] = len(final_a['records'])
            harness.evidence['digests']['a_final_soft_deleted'] = final_a['soft_deleted']
            harness.evidence['digests']['a_attachments'] = \
                lib.attachment_digest(final_attachments)
            harness.evidence['digests']['a_attachments_exported'] = \
                lib.attachment_digest(expected_attachments)
            phase.say(f'A before destruction: {len(final_a["records"])} exportable requests, '
                      f'{len(expected_attachments)} of {len(final_attachments)} attachments '
                      f'belong to them, digest {final_a["digest"]}')
            bridge_a.stop()
            destroyed = a_dir.with_name(a_dir.name + '-destroyed')
            os.rename(a_dir, destroyed)
            phase.say(f'A process stopped and its data directory moved to {destroyed.name}')
            if lib.wait_for_port(bridge_a.port, 2):
                raise RuntimeError('A is still listening after being stopped')
            if a_dir.exists():
                raise RuntimeError('A data directory still exists')
            harness.evidence['destroyed'] = {'a_dir_moved_to': str(destroyed),
                                             'port_closed': True}

        if args.skip_restore:
            harness.evidence['result'] = 'SKIPPED_RESTORE'
            return finish(harness, started_all, args)

        # ------------------------------------------------------------ 9. clean server B
        with harness.phase('9. start clean server B and create its restore credential') as phase:
            bridge_b = lib.Bridge('b', b_dir, harness.root / 'ledger-b.json', log).start()
            harness.bridge_b = bridge_b
            console_b = lib.console_for(bridge_b, log, 'scale-restorer-b')
            console_b_credential = console_b.credential('scale-restore-b', lib.RESTORE_SCOPES)
            harness.evidence['bridges']['b'] = {'port': bridge_b.port, 'data': str(b_dir)}
            before_b = lib.table_counts(b_dir)
            phase.say(f'B holds: {json.dumps(before_b, sort_keys=True)}')
            # Provisioning this bridge wrote one audit row (its own credential creation) and the
            # registry is empty by design. Every table that holds business data must be empty.
            data_tables = ('central_drafts', 'central_versions', 'central_events', 'suppliers',
                           'supplier_contacts', 'dispatches', 'quotations', 'emails',
                           'attachments')
            dirty = {name: before_b.get(name) for name in data_tables if before_b.get(name)}
            if dirty:
                raise RuntimeError(f'B is not a clean installation: {dirty}')

        # ----------------------------------------------------------- 10. restore preview
        restore_evidence = harness.evidence['restore']
        full_entry = harness.evidence['archives'][0]
        refusal = ''
        with harness.phase('10. restore_preview on the downloaded full archive') as phase:
            restorer = lib.mcp(bridge_b, console_b_credential['token'])
            preview_started = time.perf_counter()
            try:
                preview = restorer.call('restore_preview',
                                        {'path': full_entry['path'], 'mode': 'full'})
            except Exception as failure:              # the refusal is the finding
                refusal = str(failure)
                elapsed = round(time.perf_counter() - preview_started, 3)
                phase.say(f'restore_preview REFUSED after {elapsed}s: {refusal}')
                restore_evidence['preview_refused'] = refusal
                restore_evidence['preview_seconds'] = elapsed
                harness.evidence['defects'].append({
                    'code': 'restore_record_ceiling',
                    'detail': 'the restore engine refuses an archive holding more requests than '
                              'its own MAX_RECORDS=500 ceiling, so a production-scale backup '
                              'cannot be restored at all',
                    'observed': refusal,
                    'seconds_wasted': elapsed,
                    'source': 'ai_bridge/restore.py:60 (MAX_RECORDS = 500), '
                              '_cross_check_counts at restore.py:522',
                })
                harness.evidence['result'] = 'RESTORE_BLOCKED'
            else:
                phase.say(f'preview mode={preview["mode"]} '
                          f'totals={json.dumps(preview["totals"], sort_keys=True)} '
                          f'conflicts={len(preview["conflicts"])} warnings='
                          f'{[item["code"] for item in preview["warnings"]]}')
                phase.say(f'intake: requests={preview["intake"]["requests"]} '
                          f'attachments={preview["intake"]["attachments"]} '
                          f'not_carried={sorted(preview["intake"]["not_carried"])}')
                restore_evidence['preview'] = {
                    'totals': preview['totals'], 'mode': preview['mode'],
                    'conflicts': preview['conflicts'][:5],
                    'warnings': [item['code'] for item in preview['warnings']],
                    'intake': preview['intake'], 'archive': preview['archive'],
                    'writes': preview['writes'],
                }
                if preview['writes'] != 0:
                    raise RuntimeError('restore_preview wrote something')
        if refusal:
            phase.say('recording the refusal and stopping the restore path here')
            return finish(harness, started_all, args)

        # ------------------------------------------------------------ 11. restore chain
        with harness.phase('11. restore_execute: full archive, then each increment') as phase:
            results = []
            order = [full_entry] + [entry for entry in harness.evidence['archives'][1:]]
            for position, entry in enumerate(order):
                step_started = time.perf_counter()
                result = restorer.call('restore_execute', {
                    'path': entry['path'], 'confirm': entry['sha256'], 'mode': 'full',
                    'update_existing': position > 0})
                seconds = round(time.perf_counter() - step_started, 3)
                counts = result.get('counts') or {}
                phase.say(f'{entry["class"]} -> journal {result["journal_id"]} '
                          f'status={result["status"]} writes={result["writes"]} '
                          f'counts={json.dumps(counts, sort_keys=True)} in {seconds}s')
                results.append({'class': entry['class'], 'journal': result['journal_id'],
                                'status': result['status'], 'writes': result['writes'],
                                'counts': counts, 'seconds': seconds,
                                'archive': result.get('archive'),
                                'intake': result.get('intake'),
                                'prohibitions': result.get('prohibitions')})
            restore_evidence['executed'] = results

        # -------------------------------------------------------- 12. verify B against A
        with harness.phase('12. verify B: counts, content digests, attachment bytes, silence'
                           ) as phase:
            after_b = lib.table_counts(b_dir)
            restored = lib.canonical_state(b_dir)
            restored_content = lib.canonical_state(b_dir, view=lib.content_view)
            expected_ids_set = set(final_a['records'])
            actual_ids_set = set(restored['records'])
            missing = sorted(expected_ids_set - actual_ids_set)
            extra = sorted(actual_ids_set - expected_ids_set)
            common = sorted(expected_ids_set & actual_ids_set)
            digest_expected = lib.state_digest({ident: final_a_content['records'][ident]
                                               for ident in common})
            digest_actual = lib.state_digest({ident: restored_content['records'][ident]
                                              for ident in common})
            status_only = [ident for ident in common
                           if final_a_content['records'][ident] ==
                           restored_content['records'][ident]
                           and final_a['records'][ident] != restored['records'][ident]]
            phase.say(f'B counts: {json.dumps(after_b, sort_keys=True)}')
            phase.say(f'requests: expected {len(expected_ids_set)}, got {len(actual_ids_set)}, '
                      f'missing {len(missing)}, extra {len(extra)}')
            phase.say(f'content digest over the {len(common)} shared requests matches: '
                      f'{digest_expected == digest_actual} '
                      f'({len(status_only)} records differ only in review state, which the '
                      f'engine rewrites by design)')
            if digest_expected != digest_actual:
                mismatched = [ident for ident in common
                              if final_a_content['records'][ident] !=
                              restored_content['records'][ident]]
                harness.evidence['defects'].append({
                    'code': 'content_digest_mismatch', 'count': len(mismatched),
                    'mismatched_sample': mismatched[:5]})
            if extra:
                harness.evidence['defects'].append({
                    'code': 'soft_deletions_not_applied',
                    'detail': 'records soft-deleted in A before an increment are still live on '
                              'B: the intake adapter drops deleted.json and the engine applies '
                              'no deletion list',
                    'extra_count': len(extra), 'extra_sample': extra[:5],
                    'source': 'ai_bridge/backup_intake.py:65 (NOT_CARRIED deleted.json)',
                })
            declared = {}
            for entry in harness.evidence['archives']:
                for row in lib.archive_attachments(entry['path']):
                    declared[(row['rfq_id'], row['language'], row['slot'])] = row
            b_attachments = lib.attachment_index(b_dir)
            b_keys = {(row['rfq_id'], row['language'], row['slot'])
                      for row in b_attachments}
            attachment_missing = sorted(set(declared) - b_keys)
            attachment_extra = sorted(b_keys - set(declared))
            declared_rows = [declared[key] for key in sorted(declared)]
            attachment_equal = lib.attachment_digest(b_attachments) == \
                lib.attachment_digest(declared_rows)
            sampled = lib.verify_blobs(b_dir, b_attachments, sample=args.sample_attachments)
            full = lib.verify_blobs(b_dir, b_attachments)
            phase.say(f'attachments: the chain declares {len(declared_rows)}, B holds '
                      f'{len(b_attachments)} (missing {len(attachment_missing)}, unexpected '
                      f'{len(attachment_extra)}); index digest matches: {attachment_equal}')
            phase.say(f'A held {len(final_attachments)} attachment rows, of which '
                      f'{len(expected_attachments)} belonged to requests still live at the end')
            phase.say(f'sampled bytes: {sampled["ok"]}/{sampled["checked"]} verified; full: '
                      f'{full["ok"]}/{full["checked"]} verified, {lib.human(full["bytes"])}')
            if attachment_missing or attachment_extra or not attachment_equal:
                harness.evidence['defects'].append({
                    'code': 'attachment_set_mismatch',
                    'missing': attachment_missing[:5], 'unexpected': attachment_extra[:5],
                    'digest_equal': attachment_equal})
            harness.evidence['digests'].update({
                'b_final': restored['digest'],
                'b_requests': len(restored['records']),
                'common_requests': len(common),
                'digest_common_expected': digest_expected,
                'digest_common_actual': digest_actual,
                'digest_match': digest_expected == digest_actual,
                'status_only_differences': len(status_only),
                'missing': missing[:10], 'extra': extra[:10],
                'attachment_index_matches': attachment_equal,
                'attachments_declared': len(declared_rows),
                'attachments_restored': len(b_attachments),
                'attachments_live_in_a': len(expected_attachments),
            })
            restore_evidence['verification'] = {
                'counts': after_b, 'requests_expected': len(expected_ids_set),
                'requests_restored': len(actual_ids_set), 'missing': len(missing),
                'extra': len(extra), 'extra_ids': extra[:10],
                'digest_common_expected': digest_expected,
                'digest_common_actual': digest_actual,
                'status_only_differences': len(status_only),
                'attachments_declared': len(declared_rows),
                'attachments_restored': len(b_attachments),
                'attachment_index_matches': attachment_equal,
                'attachment_sampled': sampled, 'attachment_full': full,
            }

        # ------------------------------------------------------- 13. zero side effects
        with harness.phase('13. prove zero email sends and zero external publish calls') as phase:
            counts_a = bridge_a.ledger().get('counts') or {}
            ledger_b = bridge_b.ledger()
            counts_b = ledger_b.get('counts') or {}
            if not ledger_b.get('installed'):
                raise RuntimeError('the instrumentation did not install inside B; a zero count '
                                   'would prove nothing')
            phase.say(f'A ledger at destruction: {json.dumps(counts_a, sort_keys=True)}')
            phase.say(f'B ledger after restore:  {json.dumps(counts_b, sort_keys=True)}')
            prohibited = ('smtp_connect', 'mailer_send', 'connector_fetch', 'publication_post',
                          'publication_send', 'https_connect', 'http_connect',
                          'socket_create_connection')
            for kind in prohibited:
                if counts_b.get(kind):
                    raise RuntimeError(f'B made an outbound attempt: {kind}={counts_b[kind]}')
            audit_after = lib.query(b_dir, "SELECT COUNT(*) FROM audit")[0][0]
            publish_rows = lib.query(b_dir, "SELECT client, tool, ok, detail FROM audit "
                                            "WHERE tool IN ('publish_rfq','unpublish_rfq',"
                                            "'send_email','send_rfq_email')")
            phase.say(f'B audit rows: {audit_after} total, {len(publish_rows)} about publishing '
                      f'or sending')
            if publish_rows:
                raise RuntimeError('a publish or send operation is recorded in B\'s audit log')
            harness.evidence['side_effects'] = {
                'a': {'counts': counts_a, 'blocked': os.environ.get('RFQ_SCALE_BLOCK_OUTBOUND',
                                                                    '1') != '0'},
                'b': {'counts': counts_b, 'events': bridge_b.ledger().get('events') or [],
                      'audit_rows': audit_after, 'publish_or_send_audit_rows': len(publish_rows)},
                'prohibitions': (restore_evidence.get('executed') or [{}])[0].get('prohibitions'),
                'assertion': 'zero smtp/mailer/connector/http attempts inside either bridge '
                             'process, counted by the instrumentation those processes installed',
            }

        # ------------------------------------------------------------------ result
        digest_match = harness.evidence['digests'].get('digest_match')
        extra_count = len(harness.evidence['digests'].get('extra') or [])
        if digest_match and not extra_count:
            harness.evidence['result'] = 'PASS'
        elif digest_match:
            harness.evidence['result'] = 'PASS_WITH_FINDINGS'
        else:
            harness.evidence['result'] = 'FAIL'
        return finish(harness, started_all, args)
    except Exception as failure:
        harness.evidence['result'] = 'ERROR'
        harness.evidence['error'] = f'{type(failure).__name__}: {failure}'
        harness.note('')
        harness.note(f'RUN ERROR: {type(failure).__name__}: {failure}')
        import traceback
        traceback.print_exc()
        return finish(harness, started_all, args)
    finally:
        for bridge in (bridge_a, bridge_b):
            if bridge is not None and bridge.process is not None:
                try:
                    bridge.stop()
                except Exception:
                    pass


def gather_side_effects(harness):
    """Collect what both bridge processes counted, and refuse a run that made any attempt.

    Called from ``finish`` so the proof travels with every outcome - including a run that stopped
    before the restore phase. A non-zero count is not a note: it turns the run into a failure.
    """
    prohibited = ('smtp_connect', 'mailer_send', 'connector_fetch', 'publication_post',
                  'publication_send', 'https_connect', 'http_connect',
                  'socket_create_connection')
    evidence = {}
    attempted = {}
    for name, bridge in (('a', harness.bridge_a), ('b', harness.bridge_b)):
        if bridge is None:
            continue
        ledger = bridge.ledger()
        counts = ledger.get('counts') or {}
        evidence[name] = {'counts': counts, 'installed': bool(ledger.get('installed')),
                          'blocking': ledger.get('blocking'),
                          'pid': ledger.get('pid')}
        for kind in prohibited:
            if counts.get(kind):
                attempted[f'{name}.{kind}'] = counts[kind]
    if harness.bridge_b is not None:
        try:
            audit = lib.query(b_dir_of(harness), "SELECT COUNT(*) FROM audit")[0][0]
            rows = lib.query(b_dir_of(harness),
                             "SELECT tool FROM audit WHERE tool IN ('publish_rfq',"
                             "'unpublish_rfq','send_email','send_rfq_email')")
            evidence.setdefault('b', {})['audit_rows'] = audit
            evidence['b']['publish_or_send_audit_rows'] = len(rows)
        except Exception:
            pass
    evidence['attempted'] = attempted
    evidence['assertion'] = ('zero SMTP/mailer/connector/outbound-connection attempts inside '
                             'either bridge process, counted by instrumentation those processes '
                             'installed themselves')
    if attempted:
        evidence['violated'] = True
        harness.evidence['defects'].append({'code': 'side_effect_observed', 'counts': attempted})
        harness.evidence['result'] = 'FAIL'
    return evidence


def b_dir_of(harness):
    return harness.root / 'b-server'


def finish(harness, started_all, args):
    harness.finish_sampling()
    elapsed = round(time.perf_counter() - started_all, 3)
    harness.evidence['seconds_total'] = elapsed
    harness.evidence['finished_at'] = datetime.now(timezone.utc).isoformat()
    peaks = {}
    for name, bridge in (('a', harness.bridge_a), ('b', harness.bridge_b)):
        if bridge is not None:
            peaks[f'{name}_peak_mb'] = bridge.peak_mb()
            peaks[f'{name}_tree_peak_mb'] = round(bridge.tree_peak / (1024 * 1024), 1)
            peaks[f'{name}_rss_samples'] = bridge.rss_samples
            peaks[f'{name}_measured_by'] = bridge.peak_source()
    harness.evidence['resources'] = {
        'harness_peak_mb': round(harness.peak_harness / (1024 * 1024), 1),
        'bridge': peaks,
        'phases': {record['name']: record.get('seconds') for record in harness.phases},
        'rss_method': 'peak working set sampled every 150 ms; the primary number is written by '
                      'the bridge process itself (the harness only sees the launcher stub on '
                      'this host), with the process-tree sample kept alongside',
    }
    side = gather_side_effects(harness)
    merged = dict(harness.evidence.get('side_effects') or {})
    for key in ('a', 'b'):
        if key in side:
            base = dict(merged.get(key) or {})
            base.update(side[key])
            merged[key] = base
    for key in ('attempted', 'assertion', 'violated'):
        if key in side:
            merged[key] = side[key]
    harness.evidence['side_effects'] = merged
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    label = harness.evidence['label']
    out = Path(args.out) if args.out else EVIDENCE / f'scale-{label}-{harness.stamp}.json'
    out.write_text(json.dumps(harness.evidence, ensure_ascii=False, indent=1, sort_keys=True),
                   encoding='utf-8')
    report = {
        'result': harness.evidence.get('result'),
        'seconds_total': elapsed,
        'evidence': str(out),
        'log': str(harness.log.path),
        'sizes': harness.evidence['sizes_requested'],
        'seed_counts': (harness.evidence.get('seed') or {}).get('counts'),
        'archives': [{'class': entry['class'], 'bytes': entry['bytes'],
                      'seconds': entry['cli_seconds']} for entry in harness.evidence['archives']],
        'digests': {key: value for key, value in harness.evidence['digests'].items()
                    if not isinstance(value, list)},
        'restore': {key: value for key, value in (harness.evidence.get('restore') or {}).items()
                    if key in ('preview_refused', 'verification')},
        'defects': harness.evidence['defects'],
        'limits': harness.evidence['limits'],
        'error': harness.evidence.get('error'),
    }
    harness.note('')
    harness.note('=' * 78)
    harness.note(json.dumps(report, indent=1, sort_keys=True, default=str)[:6000])
    if args.clean and not args.keep:
        shutil.rmtree(harness.root, ignore_errors=True)
    return 0 if harness.evidence.get('result') in ('PASS', 'PASS_WITH_FINDINGS') else 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
