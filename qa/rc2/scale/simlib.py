"""Shared machinery for the RC.2 production-scale simulation.

Everything here talks to a *real* bridge over loopback HTTP, or reads the SQLite file the bridge
itself wrote. There is no mock of the backup, restore, job or download path anywhere in this
package - the only synthetic things are the business records.

Resource measurement, the owner console session, the owner's own CLI and the MCP client (the one
shipped in ``tools/owner-backup``) all live here so the phases in ``run_simulation.py`` read as
what they are.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import psutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CLI_SCRIPT = ROOT / 'tools' / 'owner-backup' / 'owner_backup.py'
RUNNER = HERE / 'bridge_runner.py'

if str(ROOT / 'tools' / 'owner-backup') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tools' / 'owner-backup'))
import owner_backup as owner_cli  # noqa: E402  the owner's own MCP client

#: The owner console is served from a fixed origin in this build; the bridge checks it exactly.
UI_ORIGIN = 'http://127.0.0.1:8788'
CONSOLE_HEADERS = {'Origin': UI_ORIGIN, 'X-RFQ-Review': '1'}

OWNER_SCOPES = ['mcp.access', 'dashboard.read', 'rfq.read', 'attachments.read',
                'platforms.read', 'suppliers.read', 'quotations.read', 'audit.read',
                'backup.create', 'backup.read', 'backup.verify', 'backup.download',
                'restore.preview', 'restore.execute']

RESTORE_SCOPES = ['mcp.access', 'platforms.read', 'backup.read', 'backup.verify',
                  'restore.preview', 'restore.execute']


# --------------------------------------------------------------------------- text and digests
def encode(value):
    """The bridge's own canonical JSON spelling (``store.encode``)."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def sha256_text(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def sha256_file(path, chunk=1024 * 1024):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def state_digest(records):
    """``backup.state_digest``: sha256 over ``id:content_hash`` lines, sorted."""
    lines = [f'{ident}:{records[ident]}' for ident in sorted(records)]
    return sha256_text('\n'.join(lines))


# ------------------------------------------------------------------------------- log and time
class Log:
    """Append-only JSONL log plus a readable console echo."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.phase = ''
        self._lock = threading.Lock()

    def line(self, message=''):
        with self._lock:
            print(message, flush=True)

    def event(self, kind, **fields):
        payload = {'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                   'phase': self.phase, 'event': kind, **fields}
        with self._lock:
            with open(self.path, 'a', encoding='utf-8') as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + '\n')


class Phase:
    """One measured phase: wall clock, console banner, and a log boundary."""

    def __init__(self, log, title, record=None):
        self.log = log
        self.title = title
        self.record = record
        self.seconds = 0.0

    def __enter__(self):
        self.log.phase = self.title
        self.log.line('')
        self.log.line('=' * 78)
        self.log.line(f'{self.title}')
        self.log.line('=' * 78)
        self.started = time.perf_counter()
        self.log.event('phase_start', title=self.title)
        return self

    def __exit__(self, kind, *_):
        self.seconds = round(time.perf_counter() - self.started, 3)
        outcome = 'ok' if kind is None else getattr(kind, '__name__', 'error')
        if self.record is not None:
            self.record['seconds'] = self.seconds
            self.record['outcome'] = outcome
        self.log.event('phase_end', title=self.title, seconds=self.seconds, outcome=outcome)
        self.log.line(f'-- {self.title}: {self.seconds}s')
        return False

    def say(self, message):
        self.log.line('  ' + message)


# ------------------------------------------------------------------------------------ network
def free_port():
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def wait_for_port(port, timeout=60.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        probe = socket.socket()
        probe.settimeout(0.5)
        try:
            probe.connect(('127.0.0.1', port))
            return True
        except OSError:
            time.sleep(0.1)
        finally:
            probe.close()
    return False


# ------------------------------------------------------------------------------ bridge process
class Bridge:
    """One bridge in its own process, with a sampled peak RSS and its own ledger."""

    def __init__(self, name, data_dir, ledger_path, log, env=None, sample_interval=0.15):
        self.name = name
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_path = Path(ledger_path)
        self.log = log
        self.port = free_port()
        self.base = f'http://127.0.0.1:{self.port}'
        self.peak_rss = 0
        self.rss_samples = 0
        self.process = None
        self._stop = threading.Event()
        self._sampler = None
        self._sample_interval = sample_interval
        self.stdout_path = self.data_dir.parent / f'{name}.bridge.log'
        self.rss_path = self.data_dir.parent / f'{name}.rss.json'
        self.env = dict(os.environ, **(env or {}))
        self.env['RFQ_SCALE_LEDGER'] = str(self.ledger_path)
        self.env['RFQ_SCALE_RSS'] = str(self.rss_path)
        self.tree_peak = 0
        self.started_at = None

    def start(self, timeout=90.0):
        handle = open(self.stdout_path, 'w', encoding='utf-8')
        self._out = handle
        creation = 0
        if os.name == 'nt':
            creation = subprocess.CREATE_NEW_PROCESS_GROUP
        self.process = subprocess.Popen(
            [sys.executable, str(RUNNER), '--data-dir', str(self.data_dir),
             '--port', str(self.port), '--ui-origin', UI_ORIGIN, '--label', self.name],
            cwd=str(ROOT), env=self.env, stdout=handle, stderr=subprocess.STDOUT,
            creationflags=creation)
        self.started_at = time.time()
        if not wait_for_port(self.port, timeout):
            tail = ''
            try:
                tail = self.stdout_path.read_text(encoding='utf-8', errors='replace')[-2000:]
            except OSError:
                pass
            raise RuntimeError(f'{self.name}: bridge did not listen on {self.port}\n{tail}')
        self._sampler = threading.Thread(target=self._sample, name=f'rss-{self.name}',
                                         daemon=True)
        self._sampler.start()
        self.log.line(f'  {self.name}: bridge pid {self.process.pid} on {self.base} '
                      f'({self.data_dir})')
        return self

    def _sample(self):
        """Sample the process tree's working set. The authoritative peak comes from inside."""
        try:
            handle = psutil.Process(self.process.pid)
        except psutil.Error:
            return
        while not self._stop.wait(self._sample_interval):
            rss = 0
            try:
                rss = handle.memory_info().rss
            except psutil.Error:
                rss = 0
            try:
                for child in handle.children(recursive=True):
                    try:
                        rss += child.memory_info().rss
                    except psutil.Error:
                        pass
            except psutil.Error:
                pass
            if not rss:
                return
            self.rss_samples += 1
            if rss > self.tree_peak:
                self.tree_peak = rss

    def stop(self, graceful=True, timeout=25.0):
        if self.process is None:
            return
        self._stop.set()
        if self._sampler is not None:
            self._sampler.join(2)
        if self.process.poll() is None:
            try:
                if graceful and os.name == 'nt':
                    import signal
                    self.process.send_signal(signal.CTRL_BREAK_EVENT)
                elif graceful:
                    self.process.terminate()
                else:
                    self.process.kill()
            except (OSError, ValueError):
                pass
        try:
            self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(10)
        try:
            self._out.close()
        except Exception:
            pass
        self.log.line(f'  {self.name}: stopped (exit {self.process.returncode})')
        self.process = None

    def ledger(self):
        """The instrumentation ledger written by this bridge's own process."""
        if not self.ledger_path.is_file():
            return {'counts': {}, 'events': [], 'missing': True}
        try:
            return json.loads(self.ledger_path.read_text(encoding='utf-8'))
        except ValueError:
            return {'counts': {}, 'events': [], 'unreadable': True}

    def peak_mb(self):
        """The bridge's own peak working set, as measured from inside it when possible."""
        return round(self.peak_bytes() / (1024 * 1024), 1)

    def peak_bytes(self):
        """The bridge's own working set when it reported one; the tree otherwise."""
        reported = self.reported_peak()
        return reported or self.tree_peak

    def reported_peak(self):
        try:
            payload = json.loads(self.rss_path.read_text(encoding='utf-8'))
            return int(payload.get('peak_rss') or 0)
        except (OSError, ValueError):
            return 0

    def peak_source(self):
        if self.reported_peak():
            return 'self-reported inside the bridge process (psutil, every 150 ms)'
        return 'sampled from the harness over the process tree'


# ------------------------------------------------------------------------------- owner console
class Console:
    """The owner console session: the same bootstrap path a browser takes."""

    def __init__(self, bridge, log):
        self.bridge = bridge
        self.log = log
        self.client = httpx.Client(base_url=bridge.base, follow_redirects=False, timeout=180)
        page = (Path(bridge.data_dir) / 'owner-access.html').read_text(encoding='utf-8')
        marker = 'code='
        start = page.index(marker) + len(marker)
        end = min(index for index in (page.find('"', start), page.find('&', start))
                  if index != -1)
        self.code = page[start:end]
        answer = self.client.get('/api/ai/bootstrap', params={'code': self.code})
        if answer.status_code != 303:
            raise RuntimeError(f'bootstrap refused: {answer.status_code} {answer.text[:200]}')
        answer = self.client.post('/api/ai/config', json={'enabled': True},
                                  headers=CONSOLE_HEADERS)
        if answer.status_code != 200:
            raise RuntimeError(f'config refused: {answer.status_code} {answer.text[:200]}')

    def post(self, path, payload=None):
        answer = self.client.post(path, headers=CONSOLE_HEADERS, json=payload or {})
        if answer.status_code >= 300:
            raise RuntimeError(f'POST {path} -> {answer.status_code} {answer.text[:400]}')
        return answer.json() if answer.content else {}

    def get(self, path, **params):
        answer = self.client.get(path, headers=CONSOLE_HEADERS, params=params or None)
        if answer.status_code >= 300:
            raise RuntimeError(f'GET {path} -> {answer.status_code} {answer.text[:400]}')
        return answer.json() if answer.content else {}

    def credential(self, name, scopes=None, kind='owner', platform_mode='all'):
        payload = self.post('/api/ai/clients', {
            'name': name, 'scopes': scopes or OWNER_SCOPES, 'platforms': [],
            'expires_in_hours': None, 'kind': kind, 'platform_mode': platform_mode,
            'rate_limit': 5000})
        return payload

    def approve(self, tool, target, params, reason):
        """File and approve one sensitive operation exactly as the console would."""
        filed = self.client.post('/api/ai/approvals',
                                 headers={'Authorization': 'Bearer ' + self.token},
                                 json={'tool': tool, 'target': target, 'params': params,
                                       'reason': reason})
        if filed.status_code != 200:
            raise RuntimeError(f'approval filing refused: {filed.status_code} {filed.text[:300]}')
        ident = filed.json()['id']
        decided = self.client.post(f'/api/ai/approvals/{ident}/decision',
                                    headers=CONSOLE_HEADERS, json={'decision': 'approve'})
        if decided.status_code != 200:
            raise RuntimeError(f'approval decision refused: {decided.status_code} '
                               f'{decided.text[:300]}')
        return ident

    token = ''

    def close(self):
        self.client.close()


def console_for(bridge, log, name='scale-owner'):
    session = Console(bridge, log)
    credential = session.credential(name)
    session.token = credential['token']
    session.client_id = credential['id']
    log.line(f'  credential {credential["id"]} kind={credential.get("kind")} '
             f'mode={credential.get("platform_mode")} scopes={len(credential["scopes"])}')
    return session


# ------------------------------------------------------------------------------------ the CLI
def run_cli(argv, env, log, timeout=7200):
    """Run RC.2-E's ``owner_backup.py`` as a subprocess and echo exactly what it said."""
    log.line(f'  $ python tools/owner-backup/owner_backup.py {" ".join(argv)}')
    result = subprocess.run([sys.executable, str(CLI_SCRIPT), *argv], cwd=str(ROOT), env=env,
                            capture_output=True, text=True, timeout=timeout)
    for line in (result.stdout or '').splitlines():
        log.line('    | ' + line)
    for line in (result.stderr or '').splitlines():
        log.line('    ! ' + line)
    log.line(f'    exit code: {result.returncode}')
    log.event('cli', argv=argv, code=result.returncode,
              tail=(result.stdout or '')[-1500:])
    return result


def cli_env(token, config_path, extra=None):
    return dict(os.environ, OWNER_BACKUP_TOKEN=token,
                OWNER_BACKUP_CONFIG=str(config_path), **(extra or {}))


def mcp(bridge, token):
    """The owner's own MCP client, so tool calls travel the real wire."""
    return owner_cli.Bridge(bridge.base, token)


# ------------------------------------------------------------------------------- store reading
def db_path(data_dir):
    return Path(data_dir) / 'rfq.sqlite3'


def query(data_dir, sql, params=()):
    handle = sqlite3.connect(str(db_path(data_dir)), timeout=30)
    try:
        return handle.execute(sql, params).fetchall()
    finally:
        handle.close()


@contextmanager
def store_tx(data_dir):
    """One write transaction against the bridge's own SQLite file, for cleanup only."""
    handle = sqlite3.connect(str(db_path(data_dir)), timeout=30)
    try:
        handle.execute('BEGIN IMMEDIATE')
        yield handle
        handle.commit()
    except BaseException:
        handle.rollback()
        raise
    finally:
        handle.close()


def table_counts(data_dir):
    names = ('central_drafts', 'central_versions', 'central_events', 'suppliers',
             'supplier_contacts', 'dispatches', 'quotations', 'emails', 'attachments',
             'platforms', 'audit')
    present = {row[0] for row in query(data_dir,
                                       "SELECT name FROM sqlite_master WHERE type='table'")}
    counts = {}
    for name in names:
        counts[name] = query(data_dir, f'SELECT COUNT(*) FROM {name}')[0][0] \
            if name in present else None
    return counts


def dedup_key(record):
    """The backup builder's identity rule, re-implemented here so it is checked independently."""
    reference = str(record.get('reference') or '').strip()
    if reference:
        return 'ref:' + reference
    external = str((record.get('reporting') or {}).get('reference') or '').strip()
    if external:
        return 'ext:' + external
    core = {key: record.get(key) for key in
            ('title', 'company', 'sector', 'description', 'location', 'expiry')}
    return 'content:' + sha256_text(encode(core))


def canonical_state(data_dir, include_deleted=False, view=None):
    """``{id: content_hash}`` for the records a full backup would export, plus its digest.

    Recomputed from the live rows with the producer's own dedup rule (lowest id wins, soft
    deleted rows excluded), which is what makes the comparison against a downloaded manifest an
    independent check rather than a read-back of the same number.

    ``view`` narrows a record before it is hashed. The restore engine deliberately rewrites one
    field (``status`` becomes ``pending``, so nothing arrives pre-approved); passing
    ``content_view`` compares business content and reports that rewrite separately instead of
    calling a documented prohibition a corruption.
    """
    groups = {}
    soft_deleted = 0
    rows = query(data_dir, 'SELECT id, payload FROM central_drafts ORDER BY id')
    for ident, payload in rows:
        try:
            item = json.loads(payload)
        except ValueError:
            continue
        record = item.get('record') if isinstance(item, dict) else None
        if not isinstance(record, dict) or not record.get('id'):
            continue
        if record.get('collection') == 'deleted':
            soft_deleted += 1
            if not include_deleted:
                continue
        digest = item.get('content_hash') or sha256_text(encode(record))
        groups.setdefault(dedup_key(record), []).append(
            (str(item.get('id') or ident), digest, record))
    records, sources = {}, {}
    for members in groups.values():
        members.sort(key=lambda member: member[0])
        ident, digest, record = members[0]
        sources[ident] = sorted({member[0] for member in members})
        records[ident] = sha256_text(encode(view(record))) if view is not None else digest
    return {'records': records, 'sources': sources, 'digest': state_digest(records),
            'rows': len(rows), 'soft_deleted': soft_deleted,
            'merged': len(rows) - soft_deleted - len(records)}


def content_view(record):
    """A record as business content: the review state is the engine's documented rewrite."""
    return {key: value for key, value in record.items() if key != 'status'}


def attachment_index(data_dir):
    rows = query(data_dir, 'SELECT rfq_id, language, slot, name, size, type, sha256, created_at '
                           'FROM attachments ORDER BY rfq_id, language, slot')
    keys = ('rfq_id', 'language', 'slot', 'name', 'size', 'type', 'sha256', 'created_at')
    return [dict(zip(keys, row)) for row in rows]


def attachment_digest(rows):
    lines = [f'{row["rfq_id"]}/{row["language"]}/{row["slot"]}:{row["sha256"]}:{row["size"]}'
             for row in rows]
    return sha256_text('\n'.join(sorted(lines)))


def archive_attachments(path):
    """The attachment rows an archive declares, straight from its own attachments.json."""
    import zipfile
    with zipfile.ZipFile(path) as archive:
        payload = json.loads(archive.read('attachments.json').decode('utf-8'))
    return payload.get('items') or []


def verify_blobs(data_dir, rows, sample=None):
    """Re-hash attachment bytes on disk. ``sample`` limits it to that many files."""
    chosen = rows if sample is None else rows[:sample]
    root = Path(data_dir) / 'blobs'
    bad, missing, hashed = [], [], 0
    total = 0
    for row in chosen:
        path = root / row['sha256'][:2] / row['sha256']
        if not path.is_file():
            missing.append(row['sha256'])
            continue
        digest = sha256_file(path)
        if digest != row['sha256'] or path.stat().st_size != row['size']:
            bad.append({'sha256': row['sha256'], 'actual': digest})
            continue
        hashed += 1
        total += path.stat().st_size
    return {'checked': len(chosen), 'ok': hashed, 'missing': missing[:10],
            'missing_count': len(missing), 'mismatched': bad[:10],
            'mismatch_count': len(bad), 'bytes': total}


def tree_size(path):
    total = 0
    count = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
                count += 1
            except OSError:
                pass
    return {'files': count, 'bytes': total}


def rmtree(path):
    shutil.rmtree(path, ignore_errors=True)


def human(count):
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if count < 1024 or unit == 'GiB':
            return f'{count:.1f} {unit}' if unit != 'B' else f'{count} B'
        count /= 1024.0


def archive_manifest(path):
    """The manifest inside a downloaded ZIP, without extracting anything."""
    import zipfile
    with zipfile.ZipFile(path) as archive:
        return json.loads(archive.read('manifest.json').decode('utf-8'))
