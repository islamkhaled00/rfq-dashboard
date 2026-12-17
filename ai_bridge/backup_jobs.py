"""RC.2-B: persistent asynchronous backup jobs.

The bridge could already produce one backup synchronously, inside the MCP request that asked
for it (``download_backup``). A full copy of a growing database, plus every stored attachment,
does not belong inside a request: it outlives the transport, it can be cancelled, and it must
survive a restart of the process that started it.

This module is the whole job system, and nothing else:

* **A persistent store.** ``backup_jobs`` and ``backup_job_events`` live in the same SQLite
  file as the rest of the bridge, so a job's history is not a memory of one process. Tables are
  created idempotently on construction.
* **One background thread pool with a hard cap.** Default one heavy job at a time, because a
  backup reads the whole database and the disk is the bottleneck; the cap is configuration,
  not a constant. A job is claimed from the store, never from an in-memory queue, so a second
  worker process cannot lose it.
* **Cooperative cancellation.** The flag is persisted (``cancel_requested``) *and* signalled in
  memory, so a cancel issued through another process - or before a restart - is still honoured.
  It is only read between stages, so an archive is never half-written on purpose.
* **Restart recovery.** A row left ``running`` by a process that no longer exists becomes
  ``interrupted`` with a clear reason. It is never silently dropped: ``resume()`` requeues it,
  and the archive it writes is rebuilt from scratch (idempotent), so a resumed job cannot
  produce a truncated download.
* **Short-lived signed download tokens.** HMAC over the job id, expiry and archive digest with
  the service secret the bridge already keeps. Single use, bound to the client that asked for
  it, ten minutes by default. The bytes are served by this (engineer) process; nothing is
  proxied through the Owner Gateway.
* **Retention.** Archives expire after 72h by default; a cleanup pass deletes the file and
  marks the job ``expired``, keeping its result so the history stays truthful. The newest
  successful archive is never deleted while a download of it is in progress.
* **Resource limits.** Max concurrent jobs, max queued jobs and a max archive size, each with a
  refusal that says which limit was hit.
* **Shutdown that actually stops.** ``stop()`` joins every worker *and* the maintenance pass and
  says whether they exited; ``close()`` then removes the work directory. On Windows an open
  SQLite handle keeps a file undeletable, so the order matters: every connection this module
  opens is closed in a ``finally``, a worker is joined before its files are removed, and a
  directory that still holds a file is kept rather than reported as clean.

Deliberately absent: no network, no connector, no platform publication. ``BackupJobs`` is
constructed with a ``runner`` callable, so the archive writer can be replaced without touching
the job store, the worker, the tools or the tokens.

The **default runner delegates to the RC.2-A builder** (:mod:`ai_bridge.backup`). This module
does not own the archive format and must not grow a second one: a job archive is byte-for-byte
what ``BackupService.create`` writes, so it carries ``checksums.sha256``, a ``schema_version``
manifest, the Cairo range it covered and - for an incremental - its parent and deletions. That
is the same artifact the restore engine verifies, which is the only way "the backup you
downloaded" and "the backup you restore" can be the same thing. The runner passes the job's own
parameters (kind ``full|selective|incremental``, platforms, date field and range, the parent of
an increment) and records what was actually produced: artifact path, size, digest, backup id,
manifest and chain.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

from .backup import DATE_FIELDS, KINDS, PRESETS, TYPE_FILTERS
from .store import BridgeError

#: The scopes this feature introduces. They are wired into the gateway allow-list by
#: ``server.py`` (this change owns ``backup_jobs``, not ``gateway``).
BACKUP_SCOPES = ('backup.create', 'backup.read', 'backup.verify')

QUEUED = 'queued'
RUNNING = 'running'
SUCCEEDED = 'succeeded'
FAILED = 'failed'
CANCELLED = 'cancelled'
INTERRUPTED = 'interrupted'
EXPIRED = 'expired'

STATES = (QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED, INTERRUPTED, EXPIRED)
TERMINAL = (SUCCEEDED, FAILED, CANCELLED, EXPIRED)

DEFAULT_RETENTION_HOURS = 72
DEFAULT_TOKEN_TTL = 600
DEFAULT_MAX_CONCURRENT = 1
DEFAULT_MAX_QUEUE = 4
DEFAULT_MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_ATTEMPTS = 3

#: Every field a create request may carry. An unknown name is refused rather than ignored: a
#: caller who mistypes ``date_From`` must be told, not quietly handed an unbounded archive.
REQUEST_FIELDS = frozenset({'kind', 'platforms', 'attachments', 'date_field', 'preset',
                            'date_from', 'date_to', 'parent_id', 'request_type'})

#: Spellings an operator may type for the record category. They normalise to the vocabulary the
#: builder and the manifest use, so an archive always states which category it holds.
TYPE_ALIASES = {'rfq': 'rfq', 'rfqs': 'rfq', 'supplier_request': 'supplier_request',
                'supplier-request': 'supplier_request', 'supplierrequest': 'supplier_request',
                'sr': 'supplier_request', 'all': 'all', 'any': 'all', 'both': 'all'}

#: Older surfaces spelled the scope ``database``/``platforms``. Both keep working, and both
#: normalise to the RC.2-A kind names, so a job row and an archive manifest always agree on
#: what was built.
KIND_ALIASES = {'database': 'full', 'all': 'full', 'platforms': 'selective',
                'platform': 'selective'}

#: The window a *selective* job gets when the caller names no range. It is a pair of constants,
#: not "today" and not RC.2-A's 30-day preset: an approval digest must not move at midnight, and
#: a caller who asked for "this platform" did not ask for the last 30 days. The bounds are wide
#: enough to contain any timestamp this deployment can store, and the manifest records them, so
#: nothing is filtered invisibly.
UNBOUNDED_FROM = '1970-01-01'
UNBOUNDED_TO = '2100-01-01'

#: Manifest members that are a per-file digest table. A status call shows the manifest, not a
#: listing of every member, so these are trimmed from the job summary.
_MANIFEST_BULK = ('checksums', 'sections')


class Cancelled(Exception):
    """Raised by a runner between stages when the requester cancelled the job."""


def is_owner_credential(client) -> bool:
    """Owner identity needs the owner kind *and* an explicit all-platform grant.

    The same rule ``download_backup`` applies: a kind string alone is not authority, and the
    legacy agent key is a credential rather than an owner.
    """
    return bool(client) and client.get('kind') == 'owner' and client.get('platform_mode') == 'all'


def _text_field(request, name, limit=64):
    """One optional string field: absent is ``None``, a non-string is a refusal."""
    value = request.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise BridgeError(422, f'invalid_backup_request: {name} must be a string')
    text = value.strip()
    if len(text) > limit:
        raise BridgeError(422, f'invalid_backup_request: {name} is longer than {limit} characters')
    return text or None


def canonical_request(request, platforms_source=None) -> dict:
    """Normalise a create request to the shape the approval digest and the store both use.

    Key order and list order cannot change the digest, so an approval filed by the caller and
    the operation performed by the server always agree on the same payload. The result is also
    exactly what the RC.2-A builder is called with: the job records the parameters it built
    from, which is what makes "the job row explains the archive" true.

    Kinds are the RC.2-A kinds. ``database``/``platforms`` are accepted as aliases so an older
    surface keeps working, and a declared kind that contradicts the platforms is still refused:
    a job must be the one that was approved.
    """
    if not isinstance(request, dict):
        raise BridgeError(422, 'invalid_backup_request: an object is required')
    unknown = set(request) - REQUEST_FIELDS
    if unknown:
        raise BridgeError(422, f"invalid_backup_request: unknown fields {', '.join(sorted(unknown))}")
    requested = request.get('platforms')
    if requested is None:
        requested = []
    if isinstance(requested, str) or not isinstance(requested, (list, tuple)):
        raise BridgeError(422, 'invalid_backup_request: platforms must be a list')
    if any(not isinstance(value, str) for value in requested):
        raise BridgeError(422, 'invalid_backup_request: every platform must be a string')
    known = set(platforms_source or ())
    cleaned = sorted({value.strip() for value in requested if value.strip()})
    if known:
        foreign = [value for value in cleaned if value not in known]
        if foreign:
            raise BridgeError(422, f"unknown_platform: {', '.join(foreign)}")
    attachments = request.get('attachments', True)
    if type(attachments) is not bool:
        raise BridgeError(422, 'invalid_backup_request: attachments must be boolean')
    if cleaned and known and set(cleaned) == known:
        # Asking for every platform is the full-database scope, and it is treated as such:
        # otherwise a caller could dodge the owner gate by listing all of them explicitly.
        cleaned = []

    declared = request.get('kind')
    kind = None
    if declared is not None:
        if not isinstance(declared, str):
            raise BridgeError(422, 'invalid_backup_request: kind must be a string')
        text = declared.strip().lower()
        kind = KIND_ALIASES.get(text, text)
        if kind not in KINDS:
            raise BridgeError(422, 'invalid_backup_request: kind must be one of '
                                   + ', '.join(KINDS))
    if cleaned:
        if kind == 'full':
            raise BridgeError(422, 'full_takes_no_platforms: a full backup covers every '
                                   'platform; use kind=selective for a subset')
        if kind == 'incremental':
            raise BridgeError(422, 'incremental_inherits_parent_selection: an incremental '
                                   'backup takes its platforms from its parent')
        kind = 'selective'
    else:
        kind = kind or 'full'
        if kind == 'selective':
            raise BridgeError(422, 'platforms_required: a selective backup names its platforms')

    date_field = _text_field(request, 'date_field', 32)
    preset = _text_field(request, 'preset', 32)
    date_from = _text_field(request, 'date_from', 64)
    date_to = _text_field(request, 'date_to', 64)
    parent_id = _text_field(request, 'parent_id', 64)
    if date_field is not None and date_field not in DATE_FIELDS:
        raise BridgeError(422, f"unknown_date_field: {date_field} is not one of "
                               f"{', '.join(DATE_FIELDS)}")
    if kind == 'full':
        if any(value is not None for value in (date_field, preset, date_from, date_to)):
            raise BridgeError(422, 'full_backup_has_no_range: a full backup covers all time; '
                                   'use kind=selective for a date range')
    elif kind == 'incremental':
        if any(value is not None for value in (date_field, preset, date_from, date_to)):
            raise BridgeError(422, 'incremental_inherits_parent_selection: an incremental '
                                   'backup takes its platforms and range from its parent')
    else:
        if preset is not None:
            if preset not in PRESETS:
                raise BridgeError(422, f'unknown_preset: {preset}')
            if preset == 'custom':
                if not date_from:
                    raise BridgeError(422, 'custom_range_requires_date_from')
            elif date_from is not None or date_to is not None:
                raise BridgeError(422, 'preset_ranges_take_no_dates: use preset=custom for '
                                       'exact dates')
        elif date_from is not None or date_to is not None:
            preset = 'custom'
        else:
            # No range was asked for. Record the bounds instead of silently applying RC.2-A's
            # 30-day default: the archive must cover the platform, not the last month of it.
            preset, date_from, date_to = 'custom', UNBOUNDED_FROM, UNBOUNDED_TO
        if preset == 'custom' and date_to is None:
            date_to = date_from
        date_field = date_field or 'received'
    if parent_id is not None and kind != 'incremental':
        raise BridgeError(422, 'invalid_backup_request: parent_id only applies to an '
                               'incremental backup')
    declared_type = _text_field(request, 'request_type', 32)
    if declared_type is not None:
        category = TYPE_ALIASES.get(declared_type.strip().lower().replace(' ', '-'))
        if category is None:
            raise BridgeError(422, 'invalid_backup_request: request_type must be one of '
                                   + ', '.join(TYPE_FILTERS))
        if kind == 'incremental':
            # An increment is defined against its parent's selection; a category it did not
            # inherit would make the chain describe two different record sets.
            raise BridgeError(422, 'incremental_inherits_parent_selection: an incremental '
                                   'backup takes its platforms, range and request_type from '
                                   'its parent')
    else:
        category = 'all'
    payload = {'kind': kind, 'platforms': cleaned, 'attachments': attachments,
               'date_field': date_field, 'preset': preset, 'date_from': date_from,
               'date_to': date_to, 'parent_id': parent_id}
    if category != 'all':
        # Absence means "every category", so a request written before this existed keeps the
        # exact shape - and therefore the exact approval digest - it always had.
        payload['request_type'] = category
    return payload


def is_full_scope(request, platforms_source=None) -> bool:
    """True when the request covers the whole database (and therefore needs owner consent)."""
    return canonical_request(request, platforms_source)['kind'] == 'full'


def _b64(raw) -> str:
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def token_message(job_id, expires, digest, client_id, nonce) -> bytes:
    """What the signature covers. Binding the client id is what makes a leaked link useless."""
    return '\n'.join([str(job_id), str(int(expires)), str(digest), str(client_id), str(nonce)]).encode('utf-8')


def _env_number(name, default, cast=int, minimum=0):
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == '':
        return default
    try:
        value = cast(str(raw).strip())
    except (TypeError, ValueError):
        raise RuntimeError(f'{name} must be a number') from None
    if value < minimum:
        raise RuntimeError(f'{name} must be at least {minimum}')
    return value


def _unlink(path, attempts=6, delay=0.05) -> bool:
    """Remove one file, retrying briefly on the Windows sharing violation.

    A file that was just written and closed can still be refused by the OS for a moment - an
    indexer, a scanner, or the closing thread itself. Retrying is not cosmetic: a work file
    left behind is what makes a temporary directory impossible to remove, and the caller is
    told whether the file is really gone rather than being left to guess.
    """
    target = Path(path)
    for attempt in range(max(1, attempts)):
        try:
            target.unlink()
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt + 1 >= max(1, attempts):
                return False
            time.sleep(delay)
    return False


class BackupJobs:
    """The persistent job store, its worker pool, its tokens and its retention pass."""

    def __init__(self, store, *, root=None, secret='', max_concurrent=None, max_queue=None,
                 retention_hours=None, token_ttl=None, max_archive_bytes=None,
                 max_attempts=DEFAULT_MAX_ATTEMPTS, runner=None, backup_service=None,
                 auto_start=False, maintenance_seconds=0, clock=None):
        self.store = store
        #: The RC.2-A builder. ``None`` means "build one from this store on first use", which
        #: keeps the store, the archive directory and the archive format in a single hand.
        self.backup_service = backup_service
        self.root = Path(root) if root is not None else store.directory / 'backups' / 'jobs'
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.work = self.root / 'work'
        self.work.mkdir(parents=True, exist_ok=True, mode=0o700)
        # The service secret already kept by the bridge (the same one the owner session csrf
        # token is derived from). A deployment may rotate it independently for download links.
        self.secret = str(secret or os.environ.get('RFQ_BACKUP_TOKEN_SECRET') or '')
        if len(self.secret) < 32:
            raise RuntimeError('BackupJobs needs the bridge service secret (>= 32 characters) '
                               'to sign download tokens')
        self.max_concurrent = int(max_concurrent if max_concurrent is not None
                                  else _env_number('RFQ_BACKUP_MAX_CONCURRENT', DEFAULT_MAX_CONCURRENT, minimum=1))
        self.max_queue = int(max_queue if max_queue is not None
                             else _env_number('RFQ_BACKUP_MAX_QUEUE', DEFAULT_MAX_QUEUE))
        self.retention_hours = float(retention_hours if retention_hours is not None
                                     else _env_number('RFQ_BACKUP_RETENTION_HOURS',
                                                      DEFAULT_RETENTION_HOURS, cast=float, minimum=1))
        self.token_ttl = int(token_ttl if token_ttl is not None
                             else _env_number('RFQ_BACKUP_TOKEN_TTL', DEFAULT_TOKEN_TTL, minimum=1))
        self.max_archive_bytes = int(max_archive_bytes if max_archive_bytes is not None
                                     else _env_number('RFQ_BACKUP_MAX_ARCHIVE_MB',
                                                      DEFAULT_MAX_ARCHIVE_BYTES // (1024 * 1024),
                                                      minimum=1) * 1024 * 1024)
        self.max_attempts = max(1, int(max_attempts))
        #: True for the runner a live application owns: nothing is started at construction, and
        #: the first submitted job or the first status poll arms it (see ``ensure_started``).
        #: False (the library default) keeps ``start()`` the only way to run the pool, so a
        #: caller that means "nothing owns this work" gets exactly that.
        self.auto_start = bool(auto_start)
        #: Seconds between retention passes, once the pool is running.
        self.maintenance_seconds = float(maintenance_seconds or 0)
        self.clock = clock or time.time
        self._runner = runner or self.service_archive
        self._lock = threading.RLock()
        self._wake = threading.Condition(self._lock)
        self._stop = threading.Event()
        self._threads = []
        self._maintenance = None
        self._closed = False
        self._flags = {}
        self._inflight = {}
        self._init_schema()
        # Recovery is part of construction: a row this process cannot be running yet is a row
        # left behind by a previous one.
        self.recover()

    # ------------------------------------------------------------------ schema
    def _init_schema(self):
        with self.store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS backup_jobs ('
                       'id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, '
                       "progress INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL DEFAULT '', "
                       'created_at REAL NOT NULL, started_at REAL, finished_at REAL, '
                       "request TEXT NOT NULL DEFAULT '{}', result TEXT, error TEXT, "
                       "attempts INTEGER NOT NULL DEFAULT 0, client_id TEXT NOT NULL DEFAULT '', "
                       'cancel_requested INTEGER NOT NULL DEFAULT 0, expired_at REAL, '
                       'archive TEXT, size INTEGER)')
            db.execute('CREATE TABLE IF NOT EXISTS backup_job_events ('
                       'seq INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, at REAL NOT NULL, '
                       'state TEXT, progress INTEGER, stage TEXT, message TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS backup_job_events_job '
                       'ON backup_job_events (job_id, seq)')
            db.execute('CREATE TABLE IF NOT EXISTS backup_download_tokens ('
                       'nonce TEXT PRIMARY KEY, job_id TEXT NOT NULL, client_id TEXT NOT NULL, '
                       'issued REAL NOT NULL, expires REAL NOT NULL, used REAL)')
            db.execute('CREATE INDEX IF NOT EXISTS backup_download_tokens_job '
                       'ON backup_download_tokens (job_id)')

    # ------------------------------------------------------------------ rows
    @staticmethod
    def _job(row):
        if row is None:
            return None
        return {
            'id': row[0], 'kind': row[1], 'state': row[2], 'progress': int(row[3] or 0),
            'stage': row[4] or '', 'created_at': row[5], 'started_at': row[6],
            'finished_at': row[7], 'request': json.loads(row[8] or '{}'),
            'result': json.loads(row[9]) if row[9] else None, 'error': row[10] or '',
            'attempts': int(row[11] or 0), 'client_id': row[12] or '',
            'cancel_requested': bool(row[13]), 'expired_at': row[14],
            'archive': row[15] or '', 'size': row[16],
        }

    _COLUMNS = ('id, kind, state, progress, stage, created_at, started_at, finished_at, '
                'request, result, error, attempts, client_id, cancel_requested, expired_at, '
                'archive, size')

    def get(self, job_id):
        # A status poll is the second point where the runner is genuinely needed: it starts the
        # pool (once) so a job resumable after a restart is picked up even when nothing is being
        # submitted. Reading a row on its own never needs a thread, so `ensure_started` is a
        # no-op once the pool is up and stays a no-op after `close()`.
        self.ensure_started()
        with self.store.tx() as db:
            row = db.execute(f'SELECT {self._COLUMNS} FROM backup_jobs WHERE id=?',
                             (str(job_id),)).fetchone()
        job = self._job(row)
        if job is None:
            raise BridgeError(404, f'unknown_backup_job: {job_id}')
        return job

    def events(self, job_id, limit=100):
        with self.store.tx() as db:
            rows = db.execute('SELECT at, state, progress, stage, message FROM backup_job_events '
                              'WHERE job_id=? ORDER BY seq DESC LIMIT ?',
                              (str(job_id), max(1, min(int(limit), 500)))).fetchall()
        return [{'at': row[0], 'state': row[1], 'progress': row[2], 'stage': row[3],
                 'message': row[4] or ''} for row in reversed(rows)]

    def owned(self, job_id, client_id=None, owner=False):
        """One job, but only for the credential that created it (or an owner view)."""
        job = self.get(job_id)
        if not owner and job['client_id'] != str(client_id or ''):
            raise BridgeError(403, f'not_job_owner: {job_id} was created by another client')
        return job

    def verify(self, job_id):
        """Re-read the archive: CRC every member, and check each one against ``checksums.sha256``.

        This is the same test the owner's tool and the restore engine apply, so a job that
        verifies here is a job whose file can be restored - not merely one whose bytes still
        hash to the number recorded when it was written.
        """
        job = self.get(job_id)
        if job['state'] != SUCCEEDED or job.get('expired_at'):
            raise BridgeError(409, f'job_not_verifiable: {job_id} is {job["state"]}')
        path = Path(job['archive'] or '')
        if not path.is_file():
            raise BridgeError(410, 'archive_expired: the archive is no longer on this server')
        result = job.get('result') or {}
        recorded = str(result.get('sha256') or '')
        checked = self._checksum_report(path)
        digest = self._digest(path)
        size = path.stat().st_size
        manifest = checked.get('manifest') or {}
        report = {'id': job['id'], 'ok': checked['ok'] and digest == recorded,
                  'digest_matches': digest == recorded, 'sha256': digest,
                  'recorded': recorded, 'bytes': size, 'recorded_bytes': result.get('bytes'),
                  'members': checked.get('members') or [],
                  'corrupt_member': checked.get('corrupt'),
                  'checksums_ok': checked['ok'], 'checksums_error': checked.get('detail') or '',
                  'schema_version': manifest.get('schema_version'),
                  'manifest_kind': manifest.get('kind'),
                  'counts': manifest.get('counts') or {},
                  'checked_at': self.clock()}
        self._event(job['id'], SUCCEEDED, 100, 'verified',
                    'archive verified' if report['ok'] else 'archive does not match its manifest')
        return report

    def record_verification(self, job_id, report):
        """Persist the outcome of a re-read, so a later status/list reports it too."""
        job = self.get(job_id)
        result = dict(job.get('result') or {})
        result.update({'verified': bool(report.get('ok')),
                       'verified_at': float(report.get('checked_at') or self.clock())})
        with self.store.tx() as db:
            db.execute('UPDATE backup_jobs SET result=? WHERE id=?',
                       (json.dumps(result, sort_keys=True), str(job_id)))
        return result

    def list(self, client_id=None, limit=50):
        """Newest first. ``client_id=None`` is the owner view; everyone else sees their own."""
        self.ensure_started()
        query = f'SELECT {self._COLUMNS} FROM backup_jobs'
        params = []
        if client_id is not None:
            query += ' WHERE client_id=?'
            params.append(str(client_id))
        query += ' ORDER BY created_at DESC LIMIT ?'
        params.append(max(1, min(int(limit), 200)))
        with self.store.tx() as db:
            rows = db.execute(query, tuple(params)).fetchall()
        return [self._job(row) for row in rows]

    def summary(self, job):
        """What a caller needs to act on a job: state, progress and the download facts."""
        result = job.get('result') or {}
        view = {key: result.get(key) for key in
                ('bytes', 'sha256', 'files', 'expires_at', 'verified', 'verified_at',
                 'backup_id', 'kind', 'schema_version', 'parent_id', 'counts', 'deletions',
                 'chain', 'replayed_state_sha256', 'attachments') if key in result}
        if 'manifest' in result:
            # The manifest is kept whole in the job row; a status call shows it without the
            # per-member digest table, which would be a file listing in every poll.
            manifest = result.get('manifest') or {}
            if isinstance(manifest, dict):
                view['manifest'] = {key: value for key, value in manifest.items()
                                    if key not in _MANIFEST_BULK}
        return {
            'id': job['id'], 'kind': job['kind'], 'state': job['state'],
            'progress': job['progress'], 'stage': job['stage'],
            'created_at': job['created_at'], 'started_at': job['started_at'],
            'finished_at': job['finished_at'], 'attempts': job['attempts'],
            'client_id': job['client_id'], 'error': job['error'],
            'request': job['request'],
            'result': view or None,
            'expired': bool(job.get('expired_at')) or job['state'] == EXPIRED,
            'cancel_requested': job['cancel_requested'],
        }

    # ------------------------------------------------------------------ lifecycle
    def _event(self, job_id, state, progress, stage, message=''):
        with self.store.tx() as db:
            db.execute('INSERT INTO backup_job_events (job_id, at, state, progress, stage, message) '
                       'VALUES (?,?,?,?,?,?)',
                       (str(job_id), self.clock(), state, int(progress or 0), str(stage or ''),
                        str(message or '')[:500]))

    def _counts(self):
        with self.store.tx() as db:
            rows = dict(db.execute('SELECT state, COUNT(*) FROM backup_jobs '
                                   'WHERE state IN (?,?) GROUP BY state', (QUEUED, RUNNING)).fetchall())
        return int(rows.get(RUNNING, 0)), int(rows.get(QUEUED, 0))

    def submit(self, request, client_id, platforms_source=None, note=''):
        """Queue one job. Refuses with 429 when the configured limits are already reached.

        The returned job is the row this call inserted, read inside the same transaction: a
        worker that claims it microseconds later cannot make the caller's own submission look
        like it was already executed. ``note`` is optional caller context (a requested range,
        for instance) and is recorded as a history entry, never as a decision.
        """
        canonical = canonical_request(request, platforms_source)
        if canonical['kind'] == 'incremental':
            # Refused now rather than failed later: an increment needs a chain to continue, and
            # the caller must be told that before a job row exists. A job that silently became
            # a full snapshot is the defect this check replaces.
            self.incremental_parent(canonical['parent_id'])
        running, queued = self._counts()
        if running >= self.max_concurrent and queued >= self.max_queue:
            raise BridgeError(
                429,
                f'backup_busy: {running} job(s) running and {queued} queued; this server allows '
                f'{self.max_concurrent} concurrent and {self.max_queue} queued backup jobs',
                retry_after=10, limit=self.max_concurrent)
        if self._closed:
            raise BridgeError(503, 'backup_closed: this job runner has been shut down')
        # The first submitted job is the first point a job runner is actually needed.
        self.ensure_started()
        ident = 'bj-' + secrets.token_hex(8)
        stamp = self.clock()
        with self.store.tx() as db:
            db.execute('INSERT INTO backup_jobs (id, kind, state, progress, stage, created_at, '
                       'request, client_id, attempts) VALUES (?,?,?,?,?,?,?,?,?)',
                       (ident, canonical['kind'], QUEUED, 0, 'queued', stamp,
                        json.dumps(canonical, sort_keys=True), str(client_id or ''), 0))
            row = db.execute(f'SELECT {self._COLUMNS} FROM backup_jobs WHERE id=?',
                             (ident,)).fetchone()
        job = self._job(row)
        self._event(ident, QUEUED, 0, 'queued', 'accepted; waiting for a backup worker')
        if note:
            self._event(ident, QUEUED, 0, 'queued', str(note)[:500])
        with self._lock:
            self._wake.notify()
        return job

    def cancel(self, job_id, client_id=None, owner=False):
        """Cooperative cancel. A queued job stops at once; a running one between stages."""
        job = self.get(job_id)
        if not owner and job['client_id'] != str(client_id or ''):
            raise BridgeError(403, f'not_job_owner: {job_id} was created by another client')
        if job['state'] in TERMINAL:
            raise BridgeError(409, f'job_already_finished: {job_id} is {job["state"]}')
        if job['state'] == INTERRUPTED:
            self._mark(job_id, CANCELLED, error='cancelled while interrupted')
            return self.get(job_id)
        with self.store.tx() as db:
            db.execute('UPDATE backup_jobs SET cancel_requested=1 WHERE id=?', (str(job_id),))
        with self._lock:
            flag = self._flags.get(str(job_id))
            if flag is not None:
                flag.set()
        if job['state'] == QUEUED:
            # Nothing has been written yet: the worker will never claim it.
            with self.store.tx() as db:
                db.execute("UPDATE backup_jobs SET state=?, finished_at=?, error=? "
                           "WHERE id=? AND state=?",
                           (CANCELLED, self.clock(), 'cancelled before it started',
                            str(job_id), QUEUED))
            self._event(job_id, CANCELLED, job['progress'], 'cancelled', 'cancelled while queued')
            with self._lock:
                self._wake.notify()
        return self.get(job_id)

    def resume(self, job_id, client_id=None, owner=False):
        """Requeue an interrupted job. The archive is rebuilt from scratch, never patched."""
        job = self.get(job_id)
        if not owner and job['client_id'] != str(client_id or ''):
            raise BridgeError(403, f'not_job_owner: {job_id} was created by another client')
        if job['state'] != INTERRUPTED:
            raise BridgeError(409, f'job_not_resumable: {job_id} is {job["state"]}')
        if job['attempts'] >= self.max_attempts:
            raise BridgeError(409, f'attempts_exhausted: {job_id} already ran {job["attempts"]} '
                                   f'times (limit {self.max_attempts}); create a new job')
        with self.store.tx() as db:
            db.execute("UPDATE backup_jobs SET state=?, error='', cancel_requested=0, stage=? "
                       "WHERE id=? AND state=?",
                       (QUEUED, 'resumed', str(job_id), INTERRUPTED))
        self._event(job_id, QUEUED, job['progress'], 'resumed',
                    f'resumed after interruption (attempt {job["attempts"] + 1})')
        with self._lock:
            self._wake.notify()
        return self.get(job_id)

    def recover(self):
        """Every row left ``running`` belongs to a process that is gone. Never drop it.

        This is a startup pass, and it assumes one bridge process owns this store - the same
        assumption the SQLite store itself makes. Running it against a live second process
        would take that process's jobs away from it, so it is called from the constructor and
        nowhere else.
        """
        recovered = []
        with self.store.tx() as db:
            rows = db.execute("SELECT id, attempts FROM backup_jobs WHERE state=?",
                              (RUNNING,)).fetchall()
            now = self.clock()
            for ident, attempts in rows:
                reason = (f'interrupted: the bridge restarted while this job was running '
                          f'(attempt {attempts}); resume it or start a new one')
                db.execute('UPDATE backup_jobs SET state=?, finished_at=?, error=?, stage=? '
                           'WHERE id=?',
                           (INTERRUPTED, now, reason, 'interrupted', ident))
                db.execute('INSERT INTO backup_job_events (job_id, at, state, progress, stage, '
                           'message) VALUES (?,?,?,?,?,?)',
                           (ident, now, INTERRUPTED, 0, 'interrupted',
                            'the process that was running this job is gone; the job is resumable'))
                recovered.append(ident)
        for ident in recovered:
            self._discard_partials(ident)
        return recovered

    # ------------------------------------------------------------------ worker pool
    def ensure_started(self):
        """Arm an application-owned pool on first use, and never twice.

        ``auto_start`` is what makes this method meaningful: a runner built for a live
        application (``create_app``) is armed here, at the first submitted job or the first
        status poll, and a runner built directly by a caller is untouched - there ``start()``
        is still the only thing that runs the pool.

        The pool is lazy on purpose. Building the application (a test, a script, a read-only
        probe, the owner's own tooling) must not start a thread that polls this store: on
        Windows an open SQLite handle is an undeletable file, so an eager pass outliving the
        process that built the app turns every later ``rmtree`` of the data directory into
        ``WinError 32``. After ``close()`` this is a no-op: a shut-down runner stays shut down.
        """
        if not self.auto_start:
            return self
        with self._lock:
            # `_stop` set means a caller stopped this runner (or closed it) deliberately: a later
            # poll must not resurrect the threads behind that decision. An explicit `start()`
            # clears the flag and is the only way back.
            if self._closed or self._threads or self._stop.is_set():
                return self
        return self.start(self.maintenance_seconds)

    def start(self, maintenance_seconds=None):
        """Start the pool. Idempotent: a second call is a no-op."""
        seconds = self.maintenance_seconds if maintenance_seconds is None else maintenance_seconds
        with self._lock:
            if self._threads:
                return self
            self._stop.clear()
            if self._closed:
                # A closed runner left its work directory behind on purpose (it only removes
                # it once every worker is gone). Reopening creates a fresh one.
                self._closed = False
                self.work.mkdir(parents=True, exist_ok=True, mode=0o700)
            for index in range(self.max_concurrent):
                thread = threading.Thread(target=self._loop, name=f'backup-worker-{index}',
                                          daemon=True)
                thread.start()
                self._threads.append(thread)
            if seconds:
                self._maintenance = threading.Thread(target=self._maintain,
                                                     args=(float(seconds),),
                                                     name='backup-maintenance', daemon=True)
                self._maintenance.start()
        return self

    def stop(self, timeout=5):
        """Stop accepting work. A job already running finishes; a restart marks it interrupted.

        Returns True only when every worker and the maintenance pass have actually exited. A
        caller that intends to delete the store's files must check this: a worker still inside
        a snapshot holds a SQLite handle, and on Windows an open handle is an undeletable file.
        """
        with self._lock:
            self._stop.set()
            self._wake.notify_all()
            threads, self._threads = self._threads, []
            maintenance, self._maintenance = self._maintenance, None
        if maintenance is not None:
            threads = threads + [maintenance]
        stopped = True
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout)
            stopped = stopped and not thread.is_alive()
        return stopped

    def close(self, timeout=10):
        """Quiesce the pool and remove the work directory, in that order.

        The application calls this on shutdown, which is what makes the directory removable:
        the files belong to this process, and no reader outside it may keep a handle. A worker
        that refuses to exit within ``timeout`` is not deleted out from under: ``closed`` stays
        False and the leftover files are kept, because a half-removed work directory during a
        live archive write would be a worse outcome than a temporary directory that survives
        this process.
        """
        if not self.stop(timeout=timeout):
            return False
        if self._closed:
            return True
        if not self.work.is_dir():
            self._closed = True
            return True
        for path in [entry for entry in self.work.glob('*') if entry.is_file()]:
            _unlink(path)
        remaining = [entry for entry in self.work.glob('*')]
        if remaining:
            # Something outside this process still holds a file. Keep the directory (and the
            # truth) rather than reporting a clean shutdown that did not happen.
            return False
        try:
            self.work.rmdir()
        except OSError:
            return False
        self._closed = True
        return True

    def _maintain(self, seconds):
        while not self._stop.wait(max(1.0, seconds)):
            try:
                self.cleanup()
            except Exception:  # a cleanup pass must never kill the process
                pass

    def _loop(self):
        while not self._stop.is_set():
            try:
                job = self._claim()
            except Exception:
                job = None
            if job is None:
                with self._lock:
                    self._wake.wait(0.5)
                continue
            try:
                self._execute(job)
            except Exception as failure:  # never let a worker thread die on one job
                self._mark(job['id'], FAILED, error=f'worker_error: {failure}')

    def _claim(self):
        now = self.clock()
        with self.store.tx() as db:
            row = db.execute('SELECT id FROM backup_jobs WHERE state=? ORDER BY created_at, id '
                             'LIMIT 1', (QUEUED,)).fetchone()
            if row is None:
                return None
            db.execute('UPDATE backup_jobs SET state=?, started_at=COALESCE(started_at, ?), '
                       'attempts=attempts+1, stage=? WHERE id=? AND state=?',
                       (RUNNING, now, 'starting', row[0], QUEUED))
        job = self.get(row[0])
        self._event(job['id'], RUNNING, job['progress'], 'starting',
                    f'worker picked the job up (attempt {job["attempts"]})')
        return job

    def _execute(self, job):
        ident = job['id']
        flag = threading.Event()
        with self._lock:
            self._flags[ident] = flag
        try:
            if job['cancel_requested']:
                raise Cancelled()
            self._progress(ident, max(1, job['progress']), 'starting',
                           'the archive is being written by this process')
            result = self._runner(job, self._reporter(ident), lambda: self._cancelled(ident, flag))
            if not isinstance(result, dict) or not result.get('path'):
                raise BridgeError(500, 'backup_runner_error: the runner returned no archive path')
            path = Path(result['path'])
            if not path.is_file():
                raise BridgeError(500, 'backup_archive_missing: the runner reported an archive '
                                       'that is not on disk')
            size = path.stat().st_size
            if size > self.max_archive_bytes:
                # The ceiling is a refusal, not a truncation - and the metadata row goes with
                # the file, so nothing later advertises an artifact that was discarded.
                self._discard_artifact(result, path)
                raise BridgeError(413, f'archive_too_large: {size} bytes exceeds the '
                                       f'{self.max_archive_bytes}-byte limit')
            digest = self._digest(path)
            result.update({'bytes': size, 'sha256': digest,
                           'expires_at': self.clock() + self.retention_hours * 3600})
            self._finish(ident, result, path, size)
        except Cancelled:
            self._mark(ident, CANCELLED, error='cancelled by the requester between stages')
        except BridgeError as failure:
            self._mark(ident, FAILED, error=str(failure))
        except Exception as failure:
            self._mark(ident, FAILED, error=f'{type(failure).__name__}: {failure}')
        finally:
            with self._lock:
                self._flags.pop(ident, None)
            self._discard_partials(ident)

    def _reporter(self, ident):
        return lambda progress, stage, message='': self._progress(ident, progress, stage, message)

    def _progress(self, job_id, progress, stage, message=''):
        """Monotonic per job: a later stage can never report a lower percentage."""
        value = max(0, min(100, int(progress)))
        with self.store.tx() as db:
            row = db.execute('SELECT state, progress, stage FROM backup_jobs WHERE id=?',
                             (str(job_id),)).fetchone()
            if row is None or row[0] != RUNNING:
                # A cancelled or interrupted job keeps its stored progress; the runner's own
                # callbacks stop mattering the moment the state leaves `running`.
                return value
            previous, previous_stage = int(row[1] or 0), row[2] or ''
            value = max(previous, value)
            db.execute('UPDATE backup_jobs SET progress=?, stage=? WHERE id=?',
                       (value, str(stage or previous_stage), str(job_id)))
            if (stage and stage != previous_stage) or (value - previous) >= 5 or message:
                db.execute('INSERT INTO backup_job_events (job_id, at, state, progress, stage, '
                           'message) VALUES (?,?,?,?,?,?)',
                           (str(job_id), self.clock(), RUNNING, value,
                            str(stage or previous_stage), str(message or '')[:500]))
        return value

    def _cancelled(self, job_id, flag):
        if flag.is_set():
            return True
        with self.store.tx() as db:
            row = db.execute('SELECT cancel_requested, state FROM backup_jobs WHERE id=?',
                             (str(job_id),)).fetchone()
        return bool(row) and (bool(row[0]) or row[1] == CANCELLED)

    def _finish(self, job_id, result, path, size):
        now = self.clock()
        note = (f'{size} bytes, sha256 {result["sha256"][:12]}; expires in '
                f'{int(self.retention_hours)}h')
        with self.store.tx() as db:
            changed = db.execute('UPDATE backup_jobs SET state=?, progress=100, stage=?, '
                                 'finished_at=?, result=?, error=?, archive=?, size=? '
                                 'WHERE id=? AND state=?',
                                 (SUCCEEDED, 'done', now,
                                  json.dumps(result, sort_keys=True), '', str(path), size,
                                  str(job_id), RUNNING)).rowcount
            if changed:
                # The state change and its history entry are one transaction: a reader that
                # sees `succeeded` always sees the event that says so.
                db.execute('INSERT INTO backup_job_events (job_id, at, state, progress, stage, '
                           'message) VALUES (?,?,?,?,?,?)',
                           (str(job_id), now, SUCCEEDED, 100, 'done', note))
        if not changed:
            # The job was cancelled while the runner was finishing: the archive it produced is
            # not advertised, so it is removed rather than left as a stray file.
            _unlink(path)
            self._event(job_id, CANCELLED, 0, 'cancelled',
                        'the runner finished after the job was cancelled; archive discarded')

    def _mark(self, job_id, state, error=''):
        now = self.clock()
        with self.store.tx() as db:
            db.execute('UPDATE backup_jobs SET state=?, finished_at=?, error=?, cancel_requested=0 '
                       'WHERE id=? AND state=?',
                       (state, now, str(error)[:1000], str(job_id), RUNNING))
            db.execute('INSERT INTO backup_job_events (job_id, at, state, progress, stage, message) '
                       'VALUES (?,?,?,?,?,?)',
                       (str(job_id), now, state, 0, state, str(error)[:500]))
        if state != CANCELLED:
            self._discard_partials(job_id)

    def _discard_partials(self, job_id):
        """Remove only this job's own work files; a finished archive is left alone.

        Deletion is retried, and a file that is still held is skipped rather than raising: a
        leftover work file is untidy, a failed job because of one would be wrong. Every handle
        this module opened is already closed here (each connection is closed in a ``finally``),
        so what is left is a transient OS-level refusal, not this process's own descriptor.
        """
        for candidate in self.work.glob(f'{job_id}*'):
            if candidate.is_file():
                _unlink(candidate)

    @staticmethod
    def _digest(path, chunk=1024 * 1024):
        hasher = hashlib.sha256()
        with open(path, 'rb') as handle:
            while True:
                block = handle.read(chunk)
                if not block:
                    break
                hasher.update(block)
        return hasher.hexdigest()

    # ------------------------------------------------------------------ tokens
    def issue_token(self, job_id, client_id=None):
        """A single-use, client-bound link to a finished archive."""
        job = self.get(job_id)
        if job['state'] != SUCCEEDED or job.get('expired_at'):
            raise BridgeError(409, f'job_not_downloadable: {job_id} is {job["state"]}')
        archive = Path(job['archive'] or '')
        result = job.get('result') or {}
        if not archive.is_file():
            raise BridgeError(410, 'archive_expired: the archive is no longer on this server')
        digest = str(result.get('sha256') or '')
        nonce = secrets.token_hex(12)
        expires = int(self.clock()) + self.token_ttl
        signature = hmac.new(self.secret.encode('utf-8'),
                             token_message(job_id, expires, digest, client_id, nonce),
                             hashlib.sha256).digest()
        body = _b64(json.dumps({'j': str(job_id), 'e': expires, 's': digest,
                                'c': str(client_id or ''), 'n': nonce},
                               sort_keys=True, separators=(',', ':')).encode('utf-8'))
        token = f'{body}.{_b64(signature)}'
        with self.store.tx() as db:
            db.execute('INSERT INTO backup_download_tokens (nonce, job_id, client_id, issued, '
                       'expires) VALUES (?,?,?,?,?)',
                       (nonce, str(job_id), str(client_id or ''), self.clock(), expires))
        return {'token': token, 'job_id': str(job_id), 'expires_at': expires,
                'expires_in': self.token_ttl, 'single_use': True, 'sha256': digest,
                'bytes': int(result.get('bytes') or archive.stat().st_size)}

    def redeem(self, token, client_id=None):
        """Verify a download token and spend it. Expiry or a missing archive is a 410."""
        token = str(token or '')
        if token.count('.') != 1:
            raise BridgeError(403, 'invalid_token: not a backup download token')
        body, signature = token.split('.')
        try:
            payload = json.loads(_unb64(body).decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise BridgeError(403, 'invalid_token: unreadable payload') from None
        if not isinstance(payload, dict) or set(payload) != {'j', 'e', 's', 'c', 'n'}:
            raise BridgeError(403, 'invalid_token: unexpected payload')
        message = token_message(payload['j'], payload['e'], payload['s'], payload['c'], payload['n'])
        expected = hmac.new(self.secret.encode('utf-8'), message, hashlib.sha256).digest()
        try:
            presented = _unb64(signature)
        except (ValueError, TypeError):
            raise BridgeError(403, 'invalid_token: unreadable signature') from None
        if not hmac.compare_digest(expected, presented):
            raise BridgeError(403, 'invalid_token: signature mismatch')
        if str(payload['c']) != str(client_id or ''):
            # The token names the client that asked for it; no one else can use it, even with a
            # valid credential of their own.
            raise BridgeError(403, 'token_client_mismatch: this download link was issued to '
                                   'another client')
        now = self.clock()
        if int(payload['e']) < now:
            raise BridgeError(410, f'token_expired: this download link expired at '
                                   f'{time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(payload["e"]))}')
        # The archive is looked at before the token is spent: an expired archive is a 410 even
        # when its bookkeeping row has already been pruned, and a link that cannot produce bytes
        # is never burned.
        job = self.get(payload['j'])
        if job['state'] == EXPIRED or job.get('expired_at'):
            raise BridgeError(410, f'archive_expired: the archive for {job["id"]} passed its '
                                   f'{int(self.retention_hours)}h retention window')
        if job['state'] != SUCCEEDED:
            raise BridgeError(409, f'job_not_downloadable: {job["id"]} is {job["state"]}')
        archive = Path(job['archive'] or '')
        if not archive.is_file():
            raise BridgeError(410, 'archive_expired: the archive is no longer on this server')
        with self.store.tx() as db:
            row = db.execute('SELECT job_id, client_id, used, expires FROM backup_download_tokens '
                             'WHERE nonce=?', (payload['n'],)).fetchone()
            if row is None:
                raise BridgeError(403, 'invalid_token: not issued by this server (or pruned)')
            if row[0] != payload['j'] or row[2] is not None:
                raise BridgeError(409, 'token_already_used: a download link works exactly once')
            if row[3] < now:
                raise BridgeError(410, 'token_expired: this download link has expired')
            db.execute('UPDATE backup_download_tokens SET used=? WHERE nonce=?', (now, payload['n']))
        return job

    # ------------------------------------------------------------------ downloads
    @contextmanager
    def download_window(self, job_id):
        """Mark a stream in progress so retention cannot delete the file underneath it."""
        ident = str(job_id)
        with self._lock:
            self._inflight[ident] = self._inflight.get(ident, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                left = self._inflight.get(ident, 1) - 1
                if left > 0:
                    self._inflight[ident] = left
                else:
                    self._inflight.pop(ident, None)

    def downloads_in_progress(self):
        with self._lock:
            return sum(self._inflight.values())

    # ------------------------------------------------------------------ retention
    def newest_succeeded(self):
        with self.store.tx() as db:
            row = db.execute('SELECT id FROM backup_jobs WHERE state=? AND archive IS NOT NULL '
                             'ORDER BY finished_at DESC, created_at DESC LIMIT 1',
                             (SUCCEEDED,)).fetchone()
        return row[0] if row else None

    def cleanup(self, now=None, retention_hours=None):
        """Delete archives past retention and mark their jobs expired.

        Two jobs are never touched: any job whose bytes are being streamed right now, and the
        newest successful archive while a download is in progress anywhere (an owner restoring
        from the latest copy must not have it vanish mid-transfer).
        """
        now = float(self.clock() if now is None else now)
        hours = self.retention_hours if retention_hours is None else float(retention_hours)
        cutoff = now - hours * 3600
        with self.store.tx() as db:
            rows = db.execute("SELECT id, archive FROM backup_jobs WHERE state=? "
                              "AND finished_at IS NOT NULL AND finished_at < ? "
                              "ORDER BY finished_at", (SUCCEEDED, cutoff)).fetchall()
        newest = self.newest_succeeded()
        expired, skipped = [], []
        for ident, archive in rows:
            with self._lock:
                busy = self._inflight.get(ident, 0) > 0
                streaming = sum(self._inflight.values()) > 0
            if busy or (ident == newest and streaming):
                skipped.append(ident)
                continue
            path = Path(archive) if archive else None
            if path is not None:
                with self._lock:
                    # Re-check under the same lock a downloader takes, then delete in place.
                    if self._inflight.get(ident, 0) > 0:
                        skipped.append(ident)
                        continue
                    _unlink(path)
            self.expire(ident, now)
            expired.append(ident)
        with self.store.tx() as db:
            db.execute('DELETE FROM backup_download_tokens WHERE expires < ?', (now - 3600,))
            for stray in self.work.glob('*'):
                try:
                    stale = stray.is_file() and stray.stat().st_mtime < now - 3600
                except OSError:
                    continue
                if stale:
                    _unlink(stray)
        return {'at': now, 'cutoff': cutoff, 'expired': expired, 'skipped': skipped,
                'retention_hours': hours}

    def expire(self, job_id, now=None):
        now = float(self.clock() if now is None else now)
        job = self.get(job_id)
        with self.store.tx() as db:
            changed = db.execute('UPDATE backup_jobs SET state=?, expired_at=? WHERE id=? '
                                 'AND state=?', (EXPIRED, now, str(job_id), SUCCEEDED)).rowcount
        if changed:
            self._event(job_id, EXPIRED, 100, 'expired',
                        f'retention window ({int(self.retention_hours)}h) elapsed; archive deleted')
            # The bytes are gone because retention deleted them, so the RC.2-A metadata row must
            # stop reporting `ready`: one artifact, one truth.
            self._retire_backup(job.get('result') or {})
        return bool(changed)

    # ------------------------------------------------------------------ default runner
    def _service(self):
        """The RC.2-A builder for this store, created once and shared with the bridge."""
        if self.backup_service is None:
            with self._lock:
                if self.backup_service is None:
                    from .backup import BackupService
                    self.backup_service = BackupService(self.store)
        return self.backup_service

    def incremental_parent(self, parent_id=None):
        """The artifact an increment continues, or a refusal that says why it cannot.

        An explicit ``parent_id`` names the link; otherwise the chain tip is the newest finished
        artifact still on disk. Every link of that chain must be ready and present, because the
        builder resumes from verified state by replaying it - so a chain with a retired parent is
        refused here rather than discovered half-way through an increment.

        ``None`` is never returned as a reason to build something else. The caller refuses.
        """
        service = self._service()
        if parent_id:
            row = service.get(parent_id)
        else:
            row = None
            for candidate in service.list(200):
                if candidate['state'] != 'ready':
                    continue
                location = candidate.get('path')
                if not location or not Path(location).is_file():
                    continue
                row = candidate
                break
        if row is None:
            raise BridgeError(
                409,
                'incremental_requires_live_parent: an incremental backup continues a chain, and '
                'this deployment has no finished backup on disk to continue. Take a full backup '
                'first; the request is refused rather than downgraded to a full copy.')
        if row['state'] != 'ready':
            raise BridgeError(409, f"parent_not_ready: {row['id']} is {row['state']}")
        if not row.get('path') or not Path(row['path']).is_file():
            raise BridgeError(409, f"parent_artifact_missing: {row['id']} has no archive on disk")
        stale = [link['id'] for link in service.chain(row['id'])
                 if link['state'] != 'ready' or not link.get('path')
                 or not Path(link['path']).is_file()]
        if stale:
            raise BridgeError(
                409, 'incremental_parent_chain_incomplete: ' + ', '.join(stale)
                     + ' is no longer on disk, so the chain cannot be resumed; take a full '
                       'backup to start a new one')
        return row

    def service_archive(self, job, report, cancelled):
        """Write one archive through the RC.2-A builder, so backup and restore agree.

        Every parameter comes from the job's own canonical request, and the result records what
        was actually produced - artifact path, size, digest, backup id, manifest and chain - so a
        job row explains its archive instead of describing an intention.

        Attachment bytes always travel: the portable format is defined with them, and an archive
        without them would restore as *incomplete*. A caller that asked for none is told so in
        the result rather than being handed an archive with a silent difference.
        """
        request = job['request']
        kind = request['kind']
        report(4, 'prepare', f'preparing a {kind} archive with the RC.2-A builder')
        if cancelled():
            raise Cancelled()
        parent = None
        if kind == 'incremental':
            parent = self.incremental_parent(request.get('parent_id'))
            report(10, 'chain', f"continuing {parent['chain_root']} at {parent['id']} "
                                f"(depth {int(parent['depth'] or 0) + 1})")
        service = self._service()
        report(20, 'select', f"building the {kind} selection with Africa/Cairo bounds")
        build = {'kind': kind, 'ttl': int(self.retention_hours * 3600),
                 'actor': str(job.get('client_id') or 'backup-job')}
        if kind != 'incremental':
            # An increment inherits its parent's category, exactly as it inherits its platforms
            # and its resolved range: the chain must describe one record set, not two.
            build['request_type'] = request.get('request_type') or 'all'
        if kind == 'selective':
            build.update(platforms=list(request['platforms']),
                         date_field=request.get('date_field'),
                         preset=request.get('preset'),
                         date_from=request.get('date_from'),
                         date_to=request.get('date_to'))
        if parent is not None:
            build['parent_id'] = parent['id']
        built = service.create(**build)
        artifact = Path(built.get('path') or '')
        if cancelled():
            # The archive exists but the requester withdrew: it is not advertised, and its
            # metadata row must not keep claiming to be ready.
            self._discard_artifact({'backup_id': built.get('id')}, artifact)
            raise Cancelled()
        report(80, 'verify', 're-reading checksums.sha256 before the artifact is offered')
        checked = self._checksum_report(artifact)
        if not checked['ok']:
            self._discard_artifact({'backup_id': built.get('id')}, artifact)
            raise BridgeError(500, f"archive_unverifiable: {checked.get('detail') or 'unknown'}")
        manifest = checked['manifest']
        chain = service.chain(built['id'])
        replayed = None
        if kind == 'incremental':
            report(88, 'chain', 'replaying the chain to prove the increment applies')
            replayed = service.replay(built['id'])['state_sha256']
            if replayed != (built.get('state_sha256') or replayed):
                self._discard_artifact({'backup_id': built['id']}, artifact)
                raise BridgeError(500, 'incremental_chain_diverged: the archive replays to a '
                                       'different state than it recorded')
        report(96, 'seal', 'artifact sealed')
        return {
            'path': str(artifact), 'bytes': built['bytes'], 'sha256': built['sha256'],
            'files': len(checked.get('members') or []), 'backup_id': built['id'],
            'kind': kind, 'schema_version': manifest.get('schema_version'),
            'manifest': manifest, 'chain': [row['id'] for row in chain],
            'parent_id': built.get('parent_id'),
            'deletions': list(built.get('deletions') or []),
            'counts': manifest.get('counts') or {},
            'replayed_state_sha256': replayed,
            'attachments': {'requested': bool(request.get('attachments', True)),
                            'included': True,
                            'note': 'the portable format carries attachment bytes; an archive '
                                    'without them would restore as incomplete'},
        }

    @staticmethod
    def _checksum_report(path):
        """Verify an archive the way a restore would: every member against the file it lists."""
        path = Path(path)
        report = {'ok': False, 'members': [], 'manifest': {}, 'detail': '', 'corrupt': None}
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                report['corrupt'] = archive.testzip()
                if report['corrupt'] is not None:
                    report['detail'] = f"{report['corrupt']} failed its CRC"
                    return report
                if 'checksums.sha256' not in names or 'manifest.json' not in names:
                    report['detail'] = 'checksums.sha256 or manifest.json is missing'
                    return report
                expected = {}
                for line in archive.read('checksums.sha256').decode('utf-8').splitlines():
                    if not line.strip():
                        continue
                    digest, _, name = line.partition('  ')
                    expected[name.strip()] = digest.strip()
                actual = {}
                for name in names:
                    if name == 'checksums.sha256' or name.endswith('/'):
                        continue
                    hasher = hashlib.sha256()
                    with archive.open(name) as member:
                        while True:
                            block = member.read(1024 * 1024)
                            if not block:
                                break
                            hasher.update(block)
                    actual[name] = hasher.hexdigest()
                if set(actual) != set(expected):
                    unlisted = sorted(set(actual) - set(expected))[:3]
                    absent = sorted(set(expected) - set(actual))[:3]
                    report['detail'] = (f'not covered by checksums.sha256 {unlisted}, '
                                        f'listed but absent {absent}')
                    return report
                for name, digest in actual.items():
                    if expected[name] != digest:
                        report['detail'] = f'{name} does not match its recorded digest'
                        return report
                report['manifest'] = json.loads(archive.read('manifest.json'))
        except (zipfile.BadZipFile, OSError, KeyError, ValueError) as failure:
            report['detail'] = f'{type(failure).__name__}: {failure}'
            return report
        report['ok'] = True
        report['members'] = sorted(actual)
        return report

    def _retire_backup(self, result):
        """Stop the RC.2-A metadata row from advertising an artifact this module removed.

        Retention owns the file, so the row would otherwise keep saying ``ready`` and the
        RC.2-A surface would answer 410 ``backup_artifact_missing`` for a job whose own history
        already says ``expired``. Two records of one artifact must not disagree.
        """
        ident = str((result or {}).get('backup_id') or '')
        if not ident or self.backup_service is None:
            return False
        try:
            with self.store.tx() as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                  "AND name='backups'").fetchone():
                    return False
                return bool(db.execute("UPDATE backups SET state='expired', path=NULL "
                                       "WHERE id=? AND state='ready'", (ident,)).rowcount)
        except Exception:  # bookkeeping must never fail a job or a cleanup pass
            return False

    def _discard_artifact(self, result, path):
        """Remove an artifact this job will not advertise, and retire its metadata row."""
        _unlink(path)
        self._retire_backup(result)
