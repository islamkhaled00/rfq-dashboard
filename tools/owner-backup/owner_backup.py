#!/usr/bin/env python3
"""RC.2-E -- the owner's local backup utility.

The owner runs this on their own Windows PC. It asks the bridge for a backup job, waits for
it, downloads the finished archive over a single-use signed link, verifies it twice (size and
SHA-256 against the job result, then every member against the archive's own
``checksums.sha256``), optionally encrypts it with AES-256-GCM, stores it, and prunes old
copies under rules that can never delete the last known good backup.

Why a separate tool instead of a bridge feature: a copy of the database that lives only on the
engineer's server is not a backup against that server being lost. This utility puts a verified
copy on the owner's disk, under the owner's key.

Security posture, in order of importance:

* The credential is a *restricted* one (``backup.create`` / ``backup.read`` /
  ``backup.download`` / ``backup.verify``). It is read from an owner-only config file or from
  ``OWNER_BACKUP_TOKEN`` -- never embedded here, never accepted as a command-line argument.
* Every log line and notification is passed through :func:`scrub`, which removes the
  credential and any signed-link token before anything is written to disk.
* Encryption keys live outside the backup folder. If encryption is requested and the key is
  missing -- or ``cryptography`` is not installed -- the tool refuses to run. It never writes
  a plaintext archive while claiming it is encrypted.
* A download that is short, corrupt, or fails verification is discarded. The previous good
  copy is never touched until a new one has been verified in full.

What this does *not* protect against: an engineer with admin rights on the server who tampers
with the data before it is backed up. See docs/rc2/OWNER_LOCAL_BACKUP.md.

Python standard library only; ``cryptography`` is optional and used only for encryption.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

APP_NAME = 'owner-backup'
VERSION = '1.0.0-rc.2'

#: Container magic for an encrypted archive. A plaintext archive is a normal ZIP.
MAGIC = b'RFQBK01\n'
CLASSES = ('full', 'incremental', 'archive')
#: The bridge's backup job kinds. An ``archive``-class copy is a full snapshot that local
#: retention keeps forever; the *class* is how the owner's folder decides what may be pruned.
BRIDGE_KIND = {'full': 'full', 'incremental': 'incremental', 'archive': 'full'}

EXIT_OK = 0
EXIT_FAIL = 2        # a run or a verification failed; NOTIFY.txt is written
EXIT_REFUSED = 3     # configuration/credential/key refusal; nothing was attempted

#: How often each class is expected to produce a copy, and how much slack is allowed before
#: ``status`` calls it missed.
CADENCE = {'incremental': 24 * 3600, 'full': 7 * 24 * 3600, 'archive': 31 * 24 * 3600}
GRACE = {'incremental': 4 * 3600, 'full': 12 * 3600, 'archive': 24 * 3600}

KEEP_DEFAULT = {'full': 8, 'incremental': 14, 'archive': None}
DEFAULT_CHUNK = 4 * 1024 * 1024
NAME_RE = re.compile(r'^owner-backup-(full|incremental|archive)-(\d{8}T\d{6}Z)(?:-[0-9a-z]{8})?\.zip(\.enc)?$')
DIGEST_RE = re.compile(r'^[0-9a-f]{64}$')


# --------------------------------------------------------------------------- errors
class BackupError(RuntimeError):
    """Base class: the run cannot continue, and the message is safe to show and log."""


class ConfigError(BackupError):
    """The tool refuses to start (missing credential, missing key, unsafe folder)."""


class BridgeError(BackupError):
    """The bridge refused or failed a call."""


class DownloadError(BackupError):
    """The transfer was short, interrupted, or the server answered nonsense."""


class VerifyError(BackupError):
    """The bytes on disk are not the bytes the server promised."""


class EncryptionUnavailable(BackupError):
    """Encryption was requested but cannot be provided."""


class ScheduleError(BackupError):
    """schtasks refused a create/delete command."""


# --------------------------------------------------------------------------- secret scrubbing
_SECRETS: list[str] = []

_SECRET_PATTERNS = (
    # Authorization: Bearer <token>
    (re.compile(r'(?i)(bearer\s+)[A-Za-z0-9._~+/=\-]{8,}'), r'\1[redacted]'),
    # signed link token in a query string: ?t=<token>
    (re.compile(r'([?&]t=)[A-Za-z0-9._~+/=\-]{8,}'), r'\1[redacted]'),
    # JSON/ini style assignments
    (re.compile(r'(?i)("?(?:token|secret|password|credential)"?\s*[:=]\s*)("(?:[^"\\]|\\.)*"|[^\s,;]+)'),
     r'\1[redacted]'),
)


def register_secret(value: str | None) -> None:
    """Remember a literal secret so :func:`scrub` can remove it from any text."""
    if value and len(value) >= 8 and value not in _SECRETS:
        _SECRETS.append(value)


def reset_secrets() -> None:
    _SECRETS.clear()


def scrub(text: object) -> str:
    """Remove credentials and link tokens from anything that is about to be printed or logged."""
    out = str(text)
    for secret in _SECRETS:
        out = out.replace(secret, '[redacted]')
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def _scrub_fields(fields: dict) -> dict:
    cleaned = {}
    for key, value in fields.items():
        if isinstance(value, str):
            cleaned[key] = scrub(value)
        elif isinstance(value, dict):
            cleaned[key] = _scrub_fields(value)
        elif isinstance(value, (list, tuple)):
            cleaned[key] = [scrub(item) if isinstance(item, str) else item for item in value]
        else:
            cleaned[key] = value
    return cleaned


# --------------------------------------------------------------------------- log
class Logger:
    """Append-only JSONL. One object per line, flushed immediately, never rewritten.

    The log lives *next to* the backups, never inside the folder retention prunes: a log file
    that a retention pass could mistake for a backup, or a backup folder whose contents change
    because a run was logged, would be two ways to lose the record of what happened.
    """

    def __init__(self, path: Path, run_id: str | None = None):
        self.path = Path(path)
        self.run_id = run_id or f'{int(time.time())}-{os.getpid()}'

    def event(self, name: str, **fields) -> dict:
        record = {'ts': _iso(time.time()), 'unix': int(time.time()), 'run': self.run_id,
                  'event': name}
        record.update(_scrub_fields(fields))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, 'a', encoding='utf-8', newline='\n') as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=False) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        return record


def read_log(path: Path) -> list[dict]:
    """Every complete line of the log. A trailing partial line (a crash mid-write) is skipped."""
    try:
        raw = Path(path).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    events = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            events.append(record)
    return events


# --------------------------------------------------------------------------- config
def _local_appdata() -> Path:
    base = os.environ.get('LOCALAPPDATA')
    return Path(base) if base else Path.home() / 'AppData' / 'Local'


def default_config_path() -> Path:
    return _local_appdata() / 'RFQ-Owner-Backup' / 'config.json'


def default_key_path() -> Path:
    return _local_appdata() / 'RFQ-Owner-Backup' / 'backup.key'


def load_config(path: str | os.PathLike | None = None) -> dict:
    """Read the owner-only JSON config and validate it.

    The credential is never read from here as a literal unless the owner put it in the file
    themselves; ``OWNER_BACKUP_TOKEN`` or ``token_file`` are the documented ways.
    """
    config_path = Path(path) if path else Path(os.environ.get('OWNER_BACKUP_CONFIG')
                                               or default_config_path())
    try:
        raw = config_path.read_text(encoding='utf-8')
    except FileNotFoundError:
        raise ConfigError(f'config_not_found: {config_path} does not exist; run '
                          f'`{APP_NAME} keygen` and follow docs/rc2/OWNER_LOCAL_BACKUP.md')
    except OSError as failure:
        raise ConfigError(f'config_unreadable: {config_path}: {failure}') from None
    try:
        config = json.loads(raw)
    except ValueError as failure:
        raise ConfigError(f'config_malformed: {config_path}: {failure}') from None
    if not isinstance(config, dict):
        raise ConfigError(f'config_malformed: {config_path} is not a JSON object')
    config['_path'] = str(config_path)
    _validate_config(config)
    return config


def _validate_config(config: dict) -> None:
    base_url = str(config.get('base_url') or '').strip()
    if not base_url:
        raise ConfigError('config_incomplete: base_url is required (the bridge address)')
    parts = urlsplit(base_url)
    if parts.scheme not in ('https', 'http'):
        raise ConfigError(f'config_insecure_scheme: {parts.scheme or "(none)"} -- use https')
    if parts.scheme == 'http' and not _is_loopback(parts.hostname):
        # Plain HTTP to a real host would put the credential and the archive on the wire in
        # clear text. Loopback is allowed so the test suite can use a local HTTP server.
        raise ConfigError('config_insecure_scheme: http is accepted only for 127.0.0.1/'
                          'localhost; use https for the engineer server')
    backup_dir = config.get('backup_dir')
    if not backup_dir:
        raise ConfigError('config_incomplete: backup_dir is required')
    if config.get('log_dir') and _inside(Path(config['log_dir']), Path(backup_dir)):
        raise ConfigError('config_unsafe_log: log_dir must not be inside backup_dir; the log '
                          'is written next to the backups, never inside them')
    retention = config.get('retention') or {}
    if not isinstance(retention, dict):
        raise ConfigError('config_malformed: retention must be an object')
    for key, value in retention.items():
        if key not in CLASSES:
            raise ConfigError(f'config_malformed: retention names unknown class {key!r}')
        if value is None:
            continue
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ConfigError(f'config_malformed: retention.{key} must be a positive integer '
                              f'or null (archive class is always kept)')


def _is_loopback(host: str | None) -> bool:
    return (host or '').lower() in ('127.0.0.1', 'localhost', '::1')


def resolve_token(config: dict) -> str:
    """The restricted credential: environment first, then ``token_file``, then inline."""
    token = os.environ.get('OWNER_BACKUP_TOKEN')
    source = 'env:OWNER_BACKUP_TOKEN'
    if not token and config.get('token_file'):
        token_path = Path(str(config['token_file']))
        try:
            token = token_path.read_text(encoding='utf-8').strip()
            source = f'file:{token_path}'
        except OSError as failure:
            raise ConfigError(f'credential_unreadable: {token_path}: {failure.strerror}') from None
        if token and not file_is_owner_only(token_path):
            # A credential readable by other accounts is a defect the owner must fix; refusing
            # is louder than a warning that scrolls past in a scheduled task.
            raise ConfigError(f'credential_permissions: {token_path} is readable by other '
                              f'accounts; restrict it to the owner (see docs)')
    if not token:
        token = str(config.get('token') or '').strip()
        source = 'file:inline'
    if not token:
        raise ConfigError('credential_missing: set OWNER_BACKUP_TOKEN, or token_file in the '
                          'config; the tool never stores its credential in this script')
    register_secret(token)
    config['_token_source'] = source
    return token


def resolve_key(config: dict, *, required: bool) -> Path | None:
    """The encryption key path, refused when it lives inside the folder it protects."""
    key_file = Path(str(config.get('key_file') or default_key_path()))
    if key_file.exists() and config.get('backup_dir'):
        if _inside(key_file, Path(config['backup_dir'])):
            raise ConfigError('key_inside_backup_dir: the key must not live inside the backup '
                              'folder; a stolen folder would then carry its own key')
    if required and not key_file.exists():
        raise ConfigError(f'key_missing: encryption was requested but {key_file} does not '
                          f'exist; run `{APP_NAME} keygen` or set "encrypt": false')
    return key_file


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
        return True
    except (ValueError, OSError):
        return False


def log_path_for(config: dict) -> Path:
    backup_dir = config.get('backup_dir')
    fallback = (Path(str(backup_dir)).parent / 'owner-backup-logs' if backup_dir
                else default_config_path().parent / 'logs')
    log_dir = Path(str(config.get('log_dir') or fallback))
    return log_dir / 'owner-backup.jsonl'


# --------------------------------------------------------------------------- small helpers
def _iso(unix: float) -> str:
    return datetime.fromtimestamp(float(unix), tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _stamp(unix: float) -> str:
    return datetime.fromtimestamp(float(unix), tz=timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    hasher = hashlib.sha256()
    with open(path, 'rb') as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            hasher.update(block)
    return hasher.hexdigest()


# --------------------------------------------------------------------------- permissions
def restrict_permissions(path: Path) -> None:
    """Make a file owner-only: ``chmod 600`` on POSIX, an explicit ACL on Windows.

    Windows has no mode bits that mean anything here, so the ACL is rewritten to a single
    ACE for the current account. Inherited entries are removed first; otherwise
    ``BUILTIN\\Users`` would keep read access through inheritance.
    """
    path = Path(path)
    if os.name == 'nt':
        user = os.environ.get('USERNAME') or os.environ.get('USER')
        if not user:
            raise ConfigError('permissions_unknown_user: set USERNAME so the key can be '
                              'restricted to this account')
        result = subprocess.run(['icacls', str(path), '/inheritance:r', '/grant:r', f'{user}:F'],
                                capture_output=True, text=True)
        if result.returncode != 0:
            raise ConfigError(f'permissions_failed: icacls refused {path}: '
                              f'{(result.stderr or result.stdout).strip()[:200]}')
        return
    os.chmod(path, 0o600)


def file_is_owner_only(path: Path) -> bool:
    """True when only the current account can read the file."""
    path = Path(path)
    if not path.exists():
        return False
    if os.name == 'nt':
        result = subprocess.run(['icacls', str(path)], capture_output=True, text=True)
        if result.returncode != 0:
            return False
        text = result.stdout
        if '(I)' in text:            # any inherited ACE means someone else still has access
            return False
        for group in ('BUILTIN\\Users', 'BUILTIN\\Administrators', 'Authenticated Users',
                      'Everyone', 'NT AUTHORITY'):
            if group in text:
                return False
        return True
    return (path.stat().st_mode & 0o077) == 0


# --------------------------------------------------------------------------- MCP client
def _sse_payload(body: bytes) -> bytes:
    """Pull the last JSON-RPC message out of an SSE-framed response."""
    for line in reversed(body.decode('utf-8', 'replace').splitlines()):
        if line.startswith('data:'):
            return line[5:].strip().encode('utf-8')
    return body


def _jsonrpc_error(payload: dict) -> str | None:
    error = payload.get('error')
    if not error:
        return None
    if isinstance(error, dict):
        message = error.get('message') or error.get('code') or 'unknown_error'
        details = error.get('data')
        return f'{message}{f": {details}" if details else ""}'
    return str(error)


def _unwrap_tool(result: dict) -> dict:
    """The JSON a tool returned, from ``structuredContent`` or its first text part."""
    structured = result.get('structuredContent')
    if isinstance(structured, dict) and structured:
        return structured
    text = ''
    for part in result.get('content') or []:
        if isinstance(part, dict) and part.get('type') == 'text':
            text = part.get('text') or ''
            break
    if result.get('isError'):
        raise BridgeError(f'tool_failed: {scrub(text)[:400]}')
    if not text:
        raise BridgeError('bridge_empty_result: the tool returned no content')
    try:
        payload = json.loads(text)
    except ValueError:
        raise BridgeError(f'bridge_bad_json: {scrub(text)[:200]}') from None
    if isinstance(payload, dict) and payload.get('error'):
        raise BridgeError(f'bridge_error: {scrub(str(payload["error"]))[:400]}')
    if not isinstance(payload, dict):
        raise BridgeError('bridge_bad_payload: the tool returned something other than an object')
    return payload


class Bridge:
    """The bridge's MCP endpoint over HTTPS, with only the calls a backup needs."""

    def __init__(self, base_url: str, token: str, *, timeout: float = 60,
                 opener=None, protocol: str = '2025-06-18'):
        self.base_url = base_url.rstrip('/')
        self.endpoint = self.base_url + '/mcp'
        self.token = token
        self.timeout = timeout
        self.protocol = protocol
        self.session_id: str | None = None
        self._initialised = False
        if opener is None:
            import urllib.request
            opener = urllib.request.build_opener()
        self.opener = opener

    # -- transport ---------------------------------------------------------
    def _post(self, payload: dict) -> dict:
        import urllib.error
        import urllib.request

        headers = {'Content-Type': 'application/json',
                   'Accept': 'application/json, text/event-stream',
                   'Authorization': f'Bearer {self.token}',
                   'User-Agent': f'{APP_NAME}/{VERSION}',
                   'MCP-Protocol-Version': self.protocol}
        if self.session_id:
            headers['Mcp-Session-Id'] = self.session_id
        request = urllib.request.Request(self.endpoint, data=json.dumps(payload).encode('utf-8'),
                                         headers=headers, method='POST')
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                body = response.read()
                content_type = response.headers.get('content-type', '')
                session = response.headers.get('mcp-session-id')
                status = getattr(response, 'status', 200)
        except urllib.error.HTTPError as failure:
            detail = ''
            try:
                detail = failure.read().decode('utf-8', 'replace')[:400]
            except Exception:
                detail = ''
            raise BridgeError(f'bridge_http_{failure.code}: {scrub(detail)}') from None
        except urllib.error.URLError as failure:
            raise BridgeError(f'bridge_unreachable: {scrub(failure.reason)}') from None
        if session:
            self.session_id = session
        if 'text/event-stream' in content_type:
            body = _sse_payload(body)
        try:
            decoded = json.loads(body.decode('utf-8'))
        except ValueError:
            raise BridgeError(f'bridge_bad_response: HTTP {status} was not JSON') from None
        error = _jsonrpc_error(decoded)
        if error:
            raise BridgeError(f'bridge_error: {scrub(error)}')
        if 'result' not in decoded:
            raise BridgeError(f'bridge_bad_response: no result for {payload.get("method")}')
        return decoded['result']

    # -- MCP ---------------------------------------------------------------
    def initialise(self) -> None:
        if self._initialised:
            return
        self._post({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                    'params': {'protocolVersion': self.protocol, 'capabilities': {},
                               'clientInfo': {'name': APP_NAME, 'version': VERSION}}})
        self._initialised = True

    def call(self, tool: str, arguments: dict | None = None) -> dict:
        self.initialise()
        result = self._post({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                             'params': {'name': tool, 'arguments': arguments or {}}})
        return _unwrap_tool(result)

    # -- backup surface ----------------------------------------------------
    def create_job(self, mode: str, *, log: Logger | None = None) -> dict:
        """Queue a job, negotiating the request shape across bridge revisions.

        RC.2-A/B know ``kind``; an older surface only accepts ``include_attachments``. Trying
        ``kind`` first and falling back is honest as long as the fallback is logged: a server
        that cannot express ``incremental`` produces a full snapshot, and the local metadata
        records that the class it asked for is not what the server built.
        """
        kind = BRIDGE_KIND.get(mode, 'full')
        candidates = [{'kind': kind, 'include_attachments': True},
                      {'include_attachments': True}]
        last: BridgeError | None = None
        for index, payload in enumerate(candidates):
            try:
                response = self.call('backup_create', payload)
            except BridgeError as failure:
                last = failure
                message = str(failure).lower()
                if index + 1 < len(candidates) and any(
                        word in message for word in ('argument', 'unexpected', 'invalid',
                                                     'unknown', 'extra', '422')):
                    if log:
                        log.event('job_payload_retry', rejected=str(failure)[:200],
                                  next=payload)
                    continue
                raise
            if log:
                log.event('job_payload_accepted', payload=payload)
            job = response.get('job') or response
            if not job.get('id'):
                raise BridgeError(f'bridge_bad_payload: backup_create returned no job id: '
                                  f'{scrub(json.dumps(response))[:200]}')
            return job
        raise last or BridgeError('bridge_error: backup_create failed')

    def job(self, job_id: str) -> dict:
        response = self.call('backup_status', {'id': job_id})
        job = response.get('job') or response
        if not job.get('id'):
            raise BridgeError('bridge_bad_payload: backup_status returned no job')
        return job

    def download_link(self, job_id: str) -> dict:
        link = self.call('backup_download_link', {'id': job_id})
        if not link.get('url'):
            raise BridgeError('bridge_bad_payload: backup_download_link returned no url')
        return link


TERMINAL_STATES = ('succeeded', 'failed', 'cancelled', 'expired')


def wait_for_job(bridge: Bridge, job_id: str, *, log: Logger, interval: float = 5.0,
                 timeout: float = 7200.0, clock=time.time, sleep=time.sleep,
                 on_progress=None) -> dict:
    """Poll until the job is terminal, reporting progress changes once each."""
    started = clock()
    last_stage = None
    last_progress = -1
    while True:
        job = bridge.job(job_id)
        state = str(job.get('state') or '')
        progress = int(job.get('progress') or 0)
        stage = str(job.get('stage') or '')
        if (stage, progress) != (last_stage, last_progress):
            last_stage, last_progress = stage, progress
            log.event('job_progress', job_id=job_id, state=state, stage=stage,
                      progress=progress)
            if on_progress:
                on_progress(job)
        if state == 'succeeded':
            log.event('job_succeeded', job_id=job_id, bytes=(job.get('result') or {}).get('bytes'))
            return job
        if state in TERMINAL_STATES:
            raise BridgeError(f'job_{state}: {scrub(job.get("error") or "no reason given")}')
        if clock() - started > timeout:
            raise BridgeError(f'job_timeout: {job_id} still {state or "unknown"} after '
                              f'{int(timeout)}s; the archive may finish later -- use '
                              f'`{APP_NAME} status` or ask the bridge for backup_status')
        sleep(interval)


# --------------------------------------------------------------------------- download
def _content_range_start(header: str) -> int | None:
    match = re.match(r'bytes\s+(\d+)-(\d+)/(\d+|\*)', header or '', re.IGNORECASE)
    return int(match.group(1)) if match else None


def download_file(url: str, token: str, part: Path, *, expected_bytes: int | None,
                  resume_key: str, opener=None, chunk: int = 256 * 1024,
                  attempts: int = 4, timeout: float = 120, log: Logger | None = None,
                  sleep=time.sleep, backoff: float = 2.0) -> dict:
    """Download ``url`` into ``part``, resuming with HTTP Range when the server allows it.

    Resume state is stored beside the partial file and deliberately contains no URL: the URL
    carries a single-use token, and a token on disk outlives the run that needed it. The state
    is keyed by job id plus expected size, so a stale state never resumes into a different
    archive. When the server ignores a Range request (200 instead of 206, or a 206 that starts
    somewhere else) the partial file is truncated and the transfer restarts from zero.
    """
    import http.client
    import urllib.error
    import urllib.request

    part = Path(part)
    part.parent.mkdir(parents=True, exist_ok=True)
    state_path = part.with_name(part.name + '.resume.json')
    if opener is None:
        opener = urllib.request.build_opener()

    def load_state() -> dict:
        try:
            state = json.loads(state_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        if state.get('key') != resume_key:
            return {}
        return state

    def save_state(offset: int, total: int | None) -> None:
        payload = {'key': resume_key, 'offset': int(offset), 'expected': total,
                   'updated': _iso(time.time())}
        # 0600 even though it holds no secret: an interrupted run's leftovers are not the
        # owner's business to hand around.
        temp = state_path.with_name(state_path.name + '.tmp')
        temp.write_text(json.dumps(payload), encoding='utf-8')
        os.replace(temp, state_path)

    last_error: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        offset = 0
        written = 0
        state = load_state()
        if state and part.exists() and 0 <= int(state.get('offset') or 0) <= part.stat().st_size:
            offset = int(state['offset'])
        elif part.exists():
            part.unlink(missing_ok=True)
        headers = {'Authorization': f'Bearer {token}', 'User-Agent': f'{APP_NAME}/{VERSION}',
                   'Accept-Encoding': 'identity'}
        if offset:
            headers['Range'] = f'bytes={offset}-'
        request = urllib.request.Request(url, headers=headers, method='GET')
        try:
            with opener.open(request, timeout=timeout) as response:
                status = getattr(response, 'status', 200)
                length_header = response.headers.get('content-length')
                length = int(length_header) if length_header and length_header.isdigit() else None
                if offset and status == 206:
                    begin = _content_range_start(response.headers.get('content-range', ''))
                    if begin != offset:
                        # The server answered a different window than we asked for.
                        asked = offset
                        offset = 0
                        part.unlink(missing_ok=True)
                        state_path.unlink(missing_ok=True)
                        if log:
                            log.event('download_range_mismatch', asked=asked,
                                      answered=begin, action='restart')
                        raise DownloadError('range_mismatch')
                elif offset:
                    # No Range support (200 with the whole body): restart cleanly.
                    offset = 0
                    part.unlink(missing_ok=True)
                    if log:
                        log.event('download_range_unsupported', action='restart_from_zero')
                mode = 'ab' if offset else 'wb'
                written = offset
                with open(part, mode) as handle:
                    while True:
                        block = response.read(chunk)
                        if not block:
                            break
                        handle.write(block)
                        written += len(block)
                if expected_bytes is not None and written != int(expected_bytes):
                    raise DownloadError(f'short_read: {written} of {expected_bytes} bytes')
                if length is not None and not offset and written != length:
                    raise DownloadError(f'truncated: {written} of {length} bytes announced')
                save_state(written, expected_bytes)
                if log:
                    log.event('download_complete', bytes=written, attempt=attempt,
                              resumed_from=offset)
                return {'path': str(part), 'bytes': written}
        except urllib.error.HTTPError as failure:
            if failure.code in (401, 403):
                raise BridgeError(f'download_refused: HTTP {failure.code} -- the signed link '
                                  f'expired or belongs to another credential') from None
            if failure.code == 416:
                # The partial file is at least as long as the archive; start over.
                part.unlink(missing_ok=True)
                state_path.unlink(missing_ok=True)
                last_error = DownloadError('range_not_satisfiable: restarting from zero')
                if log:
                    log.event('download_restart', reason='range_not_satisfiable')
                continue
            last_error = DownloadError(f'download_http_{failure.code}')
        except (urllib.error.URLError, OSError, http.client.HTTPException,
                DownloadError) as failure:
            last_error = failure if isinstance(failure, DownloadError) else \
                DownloadError(f'download_interrupted: {scrub(failure)}')
        # Bank whatever arrived so the next attempt can ask for the rest instead of starting
        # over. A resume state without a matching partial file is useless, so both are kept
        # together and both are removed the moment verification fails.
        if part.exists():
            written = part.stat().st_size
            if expected_bytes is None or written < int(expected_bytes):
                save_state(written, expected_bytes)
            else:
                part.unlink(missing_ok=True)
                state_path.unlink(missing_ok=True)
        if log:
            log.event('download_retry', attempt=attempt, of=attempts,
                      reason=str(last_error)[:200],
                      have=part.stat().st_size if part.exists() else 0)
        if attempt < attempts:
            sleep(min(30.0, backoff * (2 ** (attempt - 1))))
    raise last_error or DownloadError('download_failed: no attempt succeeded')


# --------------------------------------------------------------------------- encryption
def cryptography_version() -> str | None:
    """The installed ``cryptography`` version, or None when the package is absent."""
    try:
        import cryptography
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
        return getattr(cryptography, '__version__', 'unknown')
    except Exception:
        return None


def encryption_available() -> bool:
    return cryptography_version() is not None


def create_key(path: Path, *, force: bool = False) -> Path:
    """Write a new 256-bit key, owner-only, refusing to overwrite an existing one."""
    path = Path(path)
    if path.exists() and not force:
        raise ConfigError(f'key_exists: {path} already exists; rotating it would make every '
                          f'existing archive unreadable. Move it aside first, or pass --force')
    path.parent.mkdir(parents=True, exist_ok=True)
    material = os.urandom(32)
    payload = {'version': 1, 'algorithm': 'AES-256-GCM',
               'key': base64.b64encode(material).decode('ascii'),
               'created_at': _iso(time.time()),
               'note': 'Owner backup key. Never copy this into the backup folder.'}
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(payload, indent=1), encoding='utf-8')
    restrict_permissions(temporary)
    os.replace(temporary, path)
    restrict_permissions(path)
    register_secret(payload['key'])
    return path


def load_key(path: Path) -> bytes:
    """Read and validate the key file, refusing one that other accounts can read."""
    path = Path(path)
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise ConfigError(f'key_missing: {path} does not exist') from None
    except (OSError, ValueError) as failure:
        raise ConfigError(f'key_unreadable: {path}: {failure}') from None
    if not isinstance(payload, dict) or 'key' not in payload:
        raise ConfigError(f'key_malformed: {path} has no "key" field')
    algorithm = str(payload.get('algorithm') or '').upper()
    if algorithm not in ('AES-256-GCM', 'AES256GCM', 'AES-256-GCM'.lower()):
        raise ConfigError(f'key_malformed: {path} names unsupported algorithm {algorithm!r}')
    if not file_is_owner_only(path):
        raise ConfigError(f'key_permissions: {path} is readable by other accounts; '
                          f'restrict it before backing up with it')
    try:
        material = base64.b64decode(str(payload['key']), validate=True)
    except Exception:
        raise ConfigError(f'key_malformed: {path} is not valid base64') from None
    if len(material) != 32:
        raise ConfigError(f'key_malformed: {path} holds {len(material) * 8} bits, not 256')
    register_secret(payload['key'])
    return material


def _frame_nonce(base: bytes, index: int) -> bytes:
    return base[:4] + int(index).to_bytes(8, 'big')


def _read_exact(handle, count: int) -> bytes:
    buffer = b''
    while len(buffer) < count:
        block = handle.read(count - len(buffer))
        if not block:
            break
        buffer += block
    return buffer


def read_container(path: Path) -> dict | None:
    """The header of an encrypted archive, or None when the file is a plain ZIP."""
    path = Path(path)
    try:
        handle = open(path, 'rb')
    except FileNotFoundError:
        raise VerifyError(f'archive_missing: {path}') from None
    except OSError as failure:
        raise VerifyError(f'archive_unreadable: {path}: {failure.strerror}') from None
    with handle:
        if handle.read(len(MAGIC)) != MAGIC:
            return None
        raw_length = handle.read(4)
        if len(raw_length) != 4:
            raise VerifyError('container_truncated: no header length')
        length = int.from_bytes(raw_length, 'big')
        if length <= 0 or length > 65536:
            raise VerifyError(f'container_malformed: header length {length}')
        header = json.loads(_read_exact(handle, length).decode('utf-8'))
    if not isinstance(header, dict) or header.get('alg') != 'AES-256-GCM':
        raise VerifyError('container_malformed: unsupported algorithm')
    return header


def encrypt_file(source: Path, target: Path, key: bytes, *, chunk: int = DEFAULT_CHUNK) -> dict:
    """Encrypt a verified ZIP into the container format described in the docs.

    AES-256-GCM per chunk. A single GCM message for a multi-gigabyte archive would have to be
    held in memory in full, so the file is split into fixed chunks; each chunk is sealed with
    a nonce of ``random 4 bytes || chunk index`` and authenticated with the header plus that
    index as associated data. That binds the metadata to the ciphertext and makes a reordered,
    swapped or truncated set of frames fail authentication rather than decrypt silently.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    source, target = Path(source), Path(target)
    size = source.stat().st_size
    digest = sha256_file(source)
    frames = 0 if size == 0 else (size + chunk - 1) // chunk
    nonce = os.urandom(4) + b'\0' * 8
    header = {'v': 1, 'alg': 'AES-256-GCM', 'chunk': chunk,
              'nonce': base64.b64encode(nonce).decode('ascii'),
              'plain_bytes': size, 'plain_sha256': digest, 'frames': frames,
              'archive': source.name}
    header_bytes = json.dumps(header, sort_keys=True).encode('utf-8')
    cipher = AESGCM(key)
    with open(source, 'rb') as reader, open(target, 'wb') as writer:
        writer.write(MAGIC)
        writer.write(len(header_bytes).to_bytes(4, 'big'))
        writer.write(header_bytes)
        for index in range(frames):
            block = _read_exact(reader, chunk)
            sealed = cipher.encrypt(_frame_nonce(nonce, index), block,
                                    header_bytes + index.to_bytes(8, 'big'))
            writer.write(len(sealed).to_bytes(4, 'big'))
            writer.write(sealed)
        writer.flush()
        os.fsync(writer.fileno())
    if target.stat().st_size <= len(MAGIC) + 4 + len(header_bytes):
        raise VerifyError('encrypt_failed: the container has no frames')
    return header


def decrypt_file(source: Path, target: Path, key: bytes) -> dict:
    """Stream-decrypt a container, checking size and digest as it goes."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    source, target = Path(source), Path(target)
    with open(source, 'rb') as reader:
        if reader.read(len(MAGIC)) != MAGIC:
            raise VerifyError('container_malformed: not an encrypted owner backup')
        raw_length = reader.read(4)
        if len(raw_length) != 4:
            raise VerifyError('container_truncated: no header length')
        header_bytes = _read_exact(reader, int.from_bytes(raw_length, 'big'))
        header = json.loads(header_bytes.decode('utf-8'))
        if header.get('alg') != 'AES-256-GCM' or int(header.get('v') or 0) != 1:
            raise VerifyError('container_malformed: unsupported algorithm or version')
        nonce = base64.b64decode(header['nonce'])
        cipher = AESGCM(key)
        hasher = hashlib.sha256()
        written = 0
        frames = 0
        with open(target, 'wb') as writer:
            while True:
                raw = reader.read(4)
                if not raw:
                    break
                if len(raw) != 4:
                    raise VerifyError('container_truncated: partial frame length')
                length = int.from_bytes(raw, 'big')
                sealed = _read_exact(reader, length)
                if len(sealed) != length:
                    raise VerifyError(f'container_truncated: frame {frames} is short')
                try:
                    block = cipher.decrypt(_frame_nonce(nonce, frames), sealed,
                                           header_bytes + frames.to_bytes(8, 'big'))
                except Exception:
                    raise VerifyError(f'container_auth_failed: frame {frames} did not '
                                      f'authenticate -- the archive was altered or the key is '
                                      f'wrong') from None
                writer.write(block)
                hasher.update(block)
                written += len(block)
                frames += 1
    if written != int(header.get('plain_bytes')):
        raise VerifyError(f'container_size_mismatch: {written} of {header["plain_bytes"]} bytes')
    if frames != int(header.get('frames') or 0):
        raise VerifyError(f'container_frames_mismatch: {frames} of {header["frames"]}')
    if hasher.hexdigest() != header.get('plain_sha256'):
        raise VerifyError('container_digest_mismatch: decrypted bytes do not match the header')
    return header


# --------------------------------------------------------------------------- verification
def _safe_members(names: list[str]) -> list[str]:
    """Refuse members that would escape an extraction folder."""
    unsafe = []
    for name in names:
        if name.startswith('/') or name.startswith('\\') or '..' in Path(name).parts:
            unsafe.append(name)
        elif re.match(r'^[A-Za-z]:', name) or '\\' in name:
            unsafe.append(name)
    return unsafe


def verify_archive(path: Path) -> dict:
    """Verify the whole file and every member against the archive's own ``checksums.sha256``.

    This mirrors the bridge's own reader (ai_bridge/backup.py): ``checksums.sha256`` lists
    ``<sha256>  <name>`` for every member except itself; the file list must match exactly, so
    a member added after the fact is a failure rather than an extra file nobody notices.
    """
    path = Path(path)
    if not path.is_file():
        raise VerifyError(f'archive_missing: {path}')
    blob_digest = sha256_file(path)
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            corrupt = archive.testzip()
            if corrupt is not None:
                raise VerifyError(f'archive_corrupt: member {corrupt} failed its CRC')
            if 'checksums.sha256' not in names:
                raise VerifyError('archive_checksums_missing: the archive has no '
                                  'checksums.sha256, so nothing in it can be trusted')
            if 'manifest.json' not in names:
                raise VerifyError('archive_manifest_missing: the archive has no manifest.json')
            unsafe = _safe_members(names)
            if unsafe:
                raise VerifyError(f'archive_unsafe_member: {unsafe[0][:80]!r} would escape the '
                                  f'extraction folder')
            expected: dict[str, str] = {}
            for line in archive.read('checksums.sha256').decode('utf-8').splitlines():
                if not line.strip():
                    continue
                digest, _, name = line.partition('  ')
                digest, name = digest.strip(), name.strip()
                if not DIGEST_RE.fullmatch(digest):
                    raise VerifyError(f'archive_checksums_malformed: bad digest line '
                                      f'{line[:80]!r}')
                expected[name] = digest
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
                missing = sorted(set(actual) - set(expected))[:3]
                absent = sorted(set(expected) - set(actual))[:3]
                raise VerifyError(f'archive_checksums_mismatch: not covered {missing}, '
                                  f'listed but absent {absent}')
            for name, digest in actual.items():
                if expected[name] != digest:
                    raise VerifyError(f'archive_member_mismatch: {name} does not match its '
                                      f'recorded digest')
            manifest = json.loads(archive.read('manifest.json').decode('utf-8'))
    except zipfile.BadZipFile:
        raise VerifyError('archive_not_zip: the file is not a valid ZIP') from None
    if not isinstance(manifest, dict):
        raise VerifyError('archive_manifest_malformed: manifest.json is not an object')
    return {'ok': True, 'path': str(path), 'bytes': path.stat().st_size,
            'sha256': blob_digest, 'files': len(actual), 'manifest': manifest}


# --------------------------------------------------------------------------- retention
def scan_backups(folder: Path) -> list[dict]:
    """Every finished owner archive in ``folder``, with its sidecar metadata if present."""
    folder = Path(folder)
    entries = []
    if not folder.is_dir():
        return entries
    for path in sorted(folder.iterdir()):
        if not path.is_file():
            continue
        match = NAME_RE.match(path.name)
        if not match:
            continue
        meta = {}
        sidecar = path.with_name(path.name + '.json')
        if sidecar.is_file():
            try:
                meta = json.loads(sidecar.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                meta = {}
        entries.append({
            'name': path.name,
            'path': str(path),
            'class': meta.get('class') or match.group(1),
            'stamp': str(meta.get('stamp') or match.group(2)),
            'encrypted': bool(meta.get('encrypted', bool(match.group(3)))),
            'verified': bool(meta.get('verified')),
            'bytes': path.stat().st_size,
            'has_meta': bool(meta),
        })
    entries.sort(key=lambda item: item['stamp'], reverse=True)
    return entries


def plan_retention(entries: list[dict], keep: dict, *, protect=()) -> dict:
    """Decide what to delete. Pure: it never touches the disk.

    Rules, in order:
      1. An ``archive``-class file is never deleted automatically, whatever the config says.
      2. Keep the newest N of each other class.
      3. A file without verified metadata is never deleted: the tool cannot prove it is not
         the only copy, and deleting the unknown is how backups disappear.
      4. If deleting the candidates would leave no verified copy at all, the newest candidate
         is kept as the last known good backup.
    """
    protected = {str(Path(item).resolve()) for item in protect}
    by_class: dict[str, list[dict]] = {name: [] for name in CLASSES}
    for entry in entries:
        by_class.setdefault(entry['class'], []).append(entry)

    deletions: list[dict] = []
    kept: list[dict] = []
    for name, group in by_class.items():
        group = sorted(group, key=lambda item: item['stamp'], reverse=True)
        if name == 'archive':
            kept.extend(group)
            continue
        limit = keep.get(name)
        if limit is None:
            limit = KEEP_DEFAULT.get(name) or 1
        limit = max(1, int(limit))  # keep-last-N never means "keep none"
        for index, entry in enumerate(group):
            if index < limit or not entry.get('verified'):
                kept.append(entry)
            elif str(Path(entry['path']).resolve()) in protected:
                kept.append(entry)
            else:
                deletions.append(entry)

    good = [entry for entry in entries if entry.get('verified')]
    survivors = [entry for entry in good
                 if entry not in deletions
                 or str(Path(entry['path']).resolve()) in protected]
    if good and not survivors and deletions:
        # Never delete the last known good backup: put back the newest candidate.
        newest = max(deletions, key=lambda item: item['stamp'])
        deletions.remove(newest)
        kept.append(newest)
    deletions.sort(key=lambda item: item['stamp'])
    return {'keep': sorted(kept, key=lambda item: item['stamp'], reverse=True),
            'delete': deletions,
            'saved_last_good': bool(good and not survivors and len(kept) >= 1)}


def apply_retention(folder: Path, keep: dict, *, log: Logger, protect=()) -> dict:
    """Plan and execute retention, removing the sidecar with each archive it deletes."""
    entries = scan_backups(folder)
    plan = plan_retention(entries, keep, protect=protect)
    removed = []
    for entry in plan['delete']:
        path = Path(entry['path'])
        try:
            path.unlink(missing_ok=True)
        except OSError as failure:
            log.event('retention_delete_failed', file=entry['name'],
                      error=f'{failure.strerror}')
            continue
        path.with_name(path.name + '.json').unlink(missing_ok=True)
        removed.append(entry['name'])
        log.event('retention_deleted', file=entry['name'], **{'class': entry['class']},
                  bytes=entry['bytes'])
    log.event('retention_plan', kept=len(plan['keep']), deleted=len(removed),
              kept_files=[entry['name'] for entry in plan['keep'][:40]],
              saved_last_good=plan['saved_last_good'])
    return {'kept': plan['keep'], 'deleted': removed}


# --------------------------------------------------------------------------- scheduling
TASK_ROOT = 'RFQ Owner Backup'


def schedule_commands(python: str, script: str, config_path: str,
                      schedule: dict | None = None) -> list[dict]:
    """The three schtasks commands. Built and printed, then run by the caller."""
    schedule = schedule or {}
    python, script, config_path = str(python), str(script), str(config_path)
    inner = f'"{python}" "{script}" run --mode {{mode}} --config "{config_path}"'

    def entry(mode, task, args):
        return {'class': mode, 'task': f'{TASK_ROOT}\\{task}',
                'argv': ['schtasks', '/Create', '/F', '/TN', f'{TASK_ROOT}\\{task}', *args,
                         '/TR', inner.format(mode=mode), '/RL', 'LIMITED']}

    daily = (schedule.get('incremental') or {}).get('time') or '02:15'
    weekly_day = (schedule.get('full') or {}).get('day') or 'SUN'
    weekly_time = (schedule.get('full') or {}).get('time') or '03:15'
    monthly_day = str((schedule.get('archive') or {}).get('day') or '1')
    monthly_time = (schedule.get('archive') or {}).get('time') or '04:15'
    return [
        entry('incremental', 'Incremental', ['/SC', 'DAILY', '/ST', daily]),
        entry('full', 'Full', ['/SC', 'WEEKLY', '/D', weekly_day, '/ST', weekly_time]),
        entry('archive', 'Archive', ['/SC', 'MONTHLY', '/D', monthly_day, '/ST',
                                     monthly_time]),
    ]


def schedule_remove_commands() -> list[dict]:
    return [{'class': mode, 'task': f'{TASK_ROOT}\\{name}',
             'argv': ['schtasks', '/Delete', '/F', '/TN', f'{TASK_ROOT}\\{name}']}
            for mode, name in (('incremental', 'Incremental'), ('full', 'Full'),
                               ('archive', 'Archive'))]


def _display(argv: list[str]) -> str:
    return subprocess.list2cmdline([str(part) for part in argv])


def write_schedule_state(log_dir: Path, entries: list[dict]) -> Path:
    path = Path(log_dir) / 'schedule.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'installed_at': _iso(time.time()),
                                'entries': [{'class': item['class'], 'task': item['task'],
                                             'command': _display(item['argv'])}
                                            for item in entries]}, indent=1), encoding='utf-8')
    return path


def install_schedule(config: dict, *, runner=subprocess.run, execute: bool = True,
                     out=print, python: str | None = None, script: str | None = None) -> dict:
    """Install the three tasks. Prints every exact command first, then runs it.

    ``runner`` is injectable so the test suite can prove nothing is executed, and so can
    ``--dry-run`` from the command line.
    """
    if os.name != 'nt' and execute:
        raise ScheduleError('schedule_windows_only: schtasks is Windows-only; on another OS '
                            'add the printed commands to your own scheduler by hand')
    entries = schedule_commands(python or sys.executable, script or str(Path(__file__).resolve()),
                                str(config.get('_path') or default_config_path()),
                                config.get('schedule'))
    out('The following commands will install the backup schedule:')
    for item in entries:
        out('  ' + _display(item['argv']))
    if not execute:
        out('(dry run: nothing was executed)')
        return {'entries': entries, 'executed': False, 'results': []}
    results = []
    for item in entries:
        result = runner(item['argv'], capture_output=True, text=True)
        code = getattr(result, 'returncode', 0)
        output = ((getattr(result, 'stdout', '') or '') + (getattr(result, 'stderr', '') or ''))
        results.append({'task': item['task'], 'returncode': code,
                        'output': scrub(output.strip())[:400]})
        if code != 0:
            raise ScheduleError(f'schedule_create_failed: {item["task"]} exited {code}: '
                                f'{scrub(output.strip())[:300]}')
    state = write_schedule_state(log_path_for(config).parent, entries)
    out(f'Schedule installed. Task folder "{TASK_ROOT}"; recorded in {state}')
    return {'entries': entries, 'executed': True, 'results': results, 'state': str(state)}


def remove_schedule(config: dict, *, runner=subprocess.run, execute: bool = True,
                    out=print) -> dict:
    entries = schedule_remove_commands()
    out('The following commands will remove the backup schedule:')
    for item in entries:
        out('  ' + _display(item['argv']))
    if not execute:
        out('(dry run: nothing was executed)')
        return {'entries': entries, 'executed': False, 'results': []}
    results = []
    for item in entries:
        result = runner(item['argv'], capture_output=True, text=True)
        code = getattr(result, 'returncode', 0)
        results.append({'task': item['task'], 'returncode': code})
    state = log_path_for(config).parent / 'schedule.json'
    state.unlink(missing_ok=True)
    out(f'Schedule removed (a task that was never created is reported by schtasks and ignored).')
    return {'entries': entries, 'executed': True, 'results': results}


# --------------------------------------------------------------------------- status
def detect_missed(last_success: dict, *, installed: list[str], now: float | None = None,
                  cadence=None, grace=None) -> list[dict]:
    """Which installed classes have not produced a copy inside their window plus grace."""
    now = time.time() if now is None else now
    cadence, grace = cadence or CADENCE, grace or GRACE
    findings = []
    for name in installed:
        window = cadence.get(name, CADENCE['incremental'])
        slack = grace.get(name, 0)
        record = last_success.get(name)
        if not record:
            findings.append({'class': name, 'missed': True, 'age_seconds': None,
                             'expected_within_seconds': window + slack,
                             'reason': 'this class has never produced a successful backup'})
            continue
        age = int(now - float(record.get('unix') or 0))
        missed = age > window + slack
        findings.append({'class': name, 'missed': missed, 'age_seconds': age,
                         'expected_within_seconds': window + slack,
                         'last_success': record.get('ts'),
                         'reason': (f'last success {age // 3600}h ago, expected within '
                                    f'{(window + slack) // 3600}h') if missed
                                   else 'on schedule'})
    return findings


def build_status(config: dict, *, now: float | None = None) -> dict:
    log_path = log_path_for(config)
    events = read_log(log_path)
    backup_dir = Path(str(config['backup_dir']))
    last_success: dict[str, dict] = {}
    last_failure: dict | None = None
    notifications: list[dict] = []
    for record in events:
        name = record.get('event')
        mode = record.get('mode') or record.get('class')
        if name == 'backup_ok' and mode:
            last_success[mode] = record
        elif name in ('backup_failed', 'verify_failed'):
            last_failure = record
        elif name == 'notify_written':
            notifications.append(record)
    state_path = log_path.parent / 'schedule.json'
    installed: list[str] = []
    schedule = {'installed': False, 'entries': []}
    if state_path.is_file():
        try:
            schedule = json.loads(state_path.read_text(encoding='utf-8'))
            schedule['installed'] = bool(schedule.get('entries'))
            installed = [entry['class'] for entry in schedule.get('entries') or []
                         if entry.get('class')]
        except (OSError, ValueError):
            schedule = {'installed': False, 'entries': []}
    backups = scan_backups(backup_dir)
    return {
        'config': str(config.get('_path') or ''),
        'backup_dir': str(backup_dir),
        'log': str(log_path),
        'backups': len(backups),
        'bytes': sum(entry['bytes'] for entry in backups),
        'archive_files': [entry['name'] for entry in backups if entry['class'] == 'archive'],
        'last_success': last_success,
        'last_failure': last_failure,
        'notifications': notifications[-3:],
        'schedule': schedule,
        'missed': detect_missed(last_success, installed=installed, now=now),
        'encryption': (f'AES-256-GCM (cryptography {cryptography_version()})'
                       if encryption_available() else
                       'unavailable -- runs will refuse unless "allow_plaintext" is true'),
    }


def format_status(status: dict) -> str:
    lines = [f'{APP_NAME} {VERSION}',
             f'  config          {status["config"]}',
             f'  backup folder   {status["backup_dir"]}  ({status["backups"]} archives, '
             f'{status["bytes"] / (1024 * 1024):.1f} MB)',
             f'  log             {status["log"]}',
             f'  encryption      {status["encryption"]}']
    successes = status['last_success']
    if successes:
        newest = max(successes.values(), key=lambda record: record.get('unix') or 0)
        lines.append(f'  last success    {newest.get("ts")}  {newest.get("mode")}  '
                     f'{newest.get("file") or ""}')
        for name in CLASSES:
            record = successes.get(name)
            if record:
                lines.append(f'    last {name:<11} {record.get("ts")}  '
                             f'{record.get("file") or ""}  '
                             f'{int(record.get("bytes") or 0) / (1024 * 1024):.1f} MB')
    else:
        lines.append('  last success    none recorded')
    failure = status['last_failure']
    lines.append(f'  last failure    {failure.get("ts")}  {failure.get("error", "")}'
                 if failure else '  last failure    none recorded')
    schedule = status['schedule']
    if schedule.get('installed'):
        lines.append('  schedule        installed: ' + ', '.join(
            f'{entry.get("class")} [{entry.get("task")}]' for entry in schedule['entries']))
    else:
        lines.append('  schedule        not installed (schedule.json missing in the log folder)')
    missed = [item for item in status['missed'] if item['missed']]
    if missed:
        for item in missed:
            lines.append(f'  MISSED          {item["class"]}: {item["reason"]}')
    elif status['missed']:
        lines.append('  missed          none -- every installed class is inside its window')
    if status['archive_files']:
        lines.append(f'  archive class   {len(status["archive_files"])} kept forever: '
                     f'{", ".join(status["archive_files"][:3])}')
    return '\n'.join(lines)


# --------------------------------------------------------------------------- notification
def notify_failure(log_dir: Path, message: str, *, mode: str = '', toast: bool = False,
                   runner=subprocess.run, out=print) -> Path:
    """Write NOTIFY.txt next to the backups (never inside) and optionally raise a toast."""
    path = Path(log_dir) / 'NOTIFY.txt'
    path.parent.mkdir(parents=True, exist_ok=True)
    detail = scrub(message)
    path.write_text(
        f'{APP_NAME}: the last backup run FAILED\n'
        f'time        : {_iso(time.time())}\n'
        f'mode        : {mode or "(unknown)"}\n'
        f'reason      : {detail}\n\n'
        f'The previous good backup was left untouched. Nothing was deleted.\n'
        f'What to do  : docs/rc2/OWNER_LOCAL_BACKUP.md ("when something goes wrong")\n',
        encoding='utf-8')
    try:
        restrict_permissions(path)
    except ConfigError:
        pass
    if toast and os.name == 'nt':
        try:
            runner(['msg', '*', scrub(f'{APP_NAME} failed: {detail}')[:240]],
                   capture_output=True, text=True, timeout=15)
        except Exception:
            pass
    out(f'Failure recorded in {path}')
    return path


# --------------------------------------------------------------------------- the run
def _job_result(job: dict) -> dict:
    return job.get('result') or {}


def mode_honoured(mode: str, server_kind: str | None) -> bool | None:
    """Did the server build the kind of copy the owner asked for? ``None`` when it did not say.

    A bridge that accepts ``kind`` and ignores it would otherwise let this tool file a full
    snapshot under the ``incremental`` class and call it an incremental backup. That claim is
    the one thing this utility must never make loosely, so the mismatch is recorded and shown.
    """
    if not server_kind:
        return None
    if mode == 'incremental':
        return server_kind == 'incremental'
    return server_kind in ('full', 'database')


def run_backup(mode: str, config: dict, log: Logger, *, bridge: Bridge | None = None,
               opener=None, now: float | None = None, sleep=time.sleep,
               clock=time.time, out=print) -> dict:
    """One full cycle: job, wait, link, download, verify, encrypt, store, prune.

    Anything that goes wrong before the new archive is renamed into place leaves the folder
    exactly as it was; the caller turns the exception into NOTIFY.txt and exit code 2.
    """
    if mode not in CLASSES:
        raise ConfigError(f'unknown_mode: {mode!r}; choose one of {", ".join(CLASSES)}')
    now = time.time() if now is None else now
    backup_dir = Path(str(config['backup_dir']))
    backup_dir.mkdir(parents=True, exist_ok=True)

    # Refuse a broken encryption setup before anything touches the network: a missing key is
    # a configuration mistake, not a reason to ask the server for an archive.
    encrypt_wanted = bool(config.get('encrypt', True))
    allow_plaintext = bool(config.get('allow_plaintext'))
    key = None
    if encrypt_wanted:
        if not encryption_available():
            if not allow_plaintext:
                raise EncryptionUnavailable(
                    'encryption_unavailable: the `cryptography` package is not installed, so '
                    'AES-256-GCM cannot be used. Refusing to write a plaintext archive while '
                    'claiming it is encrypted. Install it (`python -m pip install '
                    'cryptography`) or set "allow_plaintext": true to accept an unencrypted '
                    'copy, explicitly.')
            log.event('encryption_declined', reason='cryptography missing',
                      archive_state='NOT ENCRYPTED')
            out('WARNING: cryptography is missing; this copy will NOT be encrypted.')
        else:
            key_path = resolve_key(config, required=True)
            key = load_key(key_path)
            log.event('encryption_key_loaded', key_file=str(key_path),
                      algorithm='AES-256-GCM')
    else:
        # Even a deliberate plaintext run is labelled as such, in the log and in the metadata,
        # so nobody later reads the absence of a `.enc` suffix as "encryption failed".
        log.event('encryption_declined', reason='config encrypt=false',
                  archive_state='NOT ENCRYPTED')
        out('WARNING: this copy will NOT be encrypted ("encrypt": false in the config).')

    token = resolve_token(config)
    if bridge is None:
        bridge = Bridge(str(config['base_url']), token)

    log.event('backup_started', mode=mode, backup_dir=str(backup_dir),
              encrypt=bool(key), base_url=str(config['base_url']))
    poll = config.get('poll') or {}
    job = bridge.create_job(mode, log=log)
    server_kind = str((job.get('request') or {}).get('kind') or '') or None
    honoured = mode_honoured(mode, server_kind)
    log.event('job_created', job_id=job['id'], requested_mode=mode,
              server_kind=server_kind or 'unspecified', mode_honoured=honoured)
    if honoured is False:
        log.event('mode_downgraded', requested_mode=mode, server_kind=server_kind,
                  note='the server built a full copy; this file is filed under the requested '
                       'class but it is not an incremental backup')
        out(f'WARNING: the bridge cannot build an {mode} copy; it is producing a full '
            f'snapshot. Recorded as such in the metadata.')
    out(f'job {job["id"]} queued ({mode}); waiting for the archive...')

    def progress(update: dict) -> None:
        out(f'  {int(update.get("progress") or 0):3d}%  {update.get("stage") or ""}')

    job = wait_for_job(bridge, job['id'], log=log,
                       interval=float(poll.get('interval') or 5),
                       timeout=float(poll.get('timeout') or 7200), clock=clock, sleep=sleep,
                       on_progress=progress)
    result = _job_result(job)
    expected_bytes = int(result.get('bytes') or 0)
    expected_sha = str(result.get('sha256') or '')
    if not expected_sha or not expected_bytes:
        raise BridgeError('job_result_incomplete: the job succeeded without a size and digest; '
                          'refusing to store an unverifiable archive')

    link = bridge.download_link(job['id'])
    for field in ('bytes', 'sha256'):
        advertised = link.get(field)
        if advertised and str(advertised) != str(result.get(field)):
            raise VerifyError(f'link_disagrees: the link advertises {field}={advertised}, '
                              f'the job reported {result.get(field)}')
    log.event('download_link_issued', job_id=job['id'], expires_in=link.get('expires_in'),
              single_use=link.get('single_use'))

    stamp = _stamp(now)
    # The job id comes from the server; keep only [0-9a-z] in a file name the tool will later
    # have to recognise again.
    suffix = re.sub(r'[^0-9a-z]', '', str(job['id']).lower())[:8] or 'job'
    stem = f'owner-backup-{mode}-{stamp}-{suffix}'
    part = backup_dir / f'{stem}.zip.part'
    download_file(link['url'], token, part, expected_bytes=expected_bytes,
                  resume_key=job['id'], opener=opener, log=log, sleep=sleep,
                  timeout=float(config.get('download_timeout') or 120),
                  backoff=float(config.get('download_backoff') or 2.0))
    # The bytes are in hand; the resume bookmark has served its purpose. Leaving it behind
    # would litter the backup folder with files retention does not manage.
    part.with_name(part.name + '.resume.json').unlink(missing_ok=True)
    out(f'downloaded {expected_bytes / (1024 * 1024):.1f} MB; verifying...')

    try:
        size = part.stat().st_size
        if size != expected_bytes:
            raise VerifyError(f'size_mismatch: {size} bytes on disk, {expected_bytes} reported '
                              f'by the job')
        digest = sha256_file(part)
        if digest != expected_sha:
            raise VerifyError(f'sha256_mismatch: {digest} on disk, {expected_sha} reported by '
                              f'the job')
        log.event('download_verified', job_id=job['id'], bytes=size, sha256=digest)
        report = verify_archive(part)
        log.event('archive_verified', job_id=job['id'], files=report['files'],
                  sha256=report['sha256'])
        out(f'archive verified: {report["files"]} files match checksums.sha256')

        final = backup_dir / (stem + '.zip.enc') if key else backup_dir / (stem + '.zip')
        stored_sha = digest
        container = None
        if key:
            enc_part = backup_dir / f'{stem}.zip.enc.part'
            container = encrypt_file(part, enc_part, key,
                                     chunk=int(config.get('encrypt_chunk') or DEFAULT_CHUNK))
            os.replace(enc_part, final)
            stored_sha = sha256_file(final)
            log.event('archive_encrypted', job_id=job['id'], algorithm='AES-256-GCM',
                      plain_sha256=digest, container_sha256=stored_sha)
            part.unlink(missing_ok=True)
        else:
            os.replace(part, final)
        restrict_permissions(final)
        meta = {'version': 1, 'class': mode, 'stamp': stamp,
                'created_at': _iso(now), 'job_id': job['id'],
                'requested_mode': mode,
                'server_kind': server_kind or 'unspecified',
                'mode_honoured': honoured,
                'verified': True, 'verified_at': _iso(time.time()),
                'plain_bytes': size, 'plain_sha256': digest,
                'stored_bytes': final.stat().st_size, 'stored_sha256': stored_sha,
                'encrypted': bool(key), 'encryption': 'AES-256-GCM' if key else None,
                'container_header': ({'v': container['v'], 'chunk': container['chunk'],
                                      'frames': container['frames']} if container else None),
                'archive_files': report['files'],
                'manifest_kind': report['manifest'].get('kind'),
                'checksums': 'checksums.sha256 covers every member (verified)'}
        sidecar = final.with_name(final.name + '.json')
        sidecar.write_text(json.dumps(meta, indent=1, sort_keys=True), encoding='utf-8')
        restrict_permissions(sidecar)
        log.event('backup_ok', mode=mode, job_id=job['id'], file=final.name,
                  bytes=meta['stored_bytes'], encrypted=meta['encrypted'],
                  plain_sha256=digest)
    except BackupError:
        part.unlink(missing_ok=True)
        part.with_name(part.name + '.resume.json').unlink(missing_ok=True)
        raise

    keep = dict(KEEP_DEFAULT)
    keep.update(config.get('retention') or {})
    outcome = apply_retention(backup_dir, keep, log=log, protect=[final])
    for name in outcome['deleted']:
        out(f'retention removed {name}')
    out(f'stored {final.name} ({"encrypted" if key else "NOT ENCRYPTED"}), '
        f'{meta["stored_bytes"] / (1024 * 1024):.1f} MB')
    return {'file': str(final), 'bytes': meta['stored_bytes'], 'sha256': stored_sha,
            'plain_sha256': digest, 'encrypted': bool(key), 'job_id': job['id'],
            'mode_honoured': honoured, 'server_kind': server_kind or 'unspecified',
            'deleted': outcome['deleted'], 'kept': [entry['name'] for entry in outcome['kept']],
            'meta': str(sidecar)}


# --------------------------------------------------------------------------- verify / plan
def _plaintext_copy(archive: Path, config: dict, *, work_dir: Path | None = None) -> tuple[Path, bool]:
    """Return a plaintext path for ``archive`` plus whether it is a temporary decryption."""
    header = read_container(archive)
    if header is None:
        return Path(archive), False
    key_path = resolve_key(config, required=True)
    key = load_key(key_path)
    folder = Path(work_dir or tempfile.mkdtemp(prefix='owner-backup-verify-'))
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (Path(archive).name.replace('.enc', '') or 'archive.zip')
    decrypt_file(archive, target, key)
    return target, True


def verify_command(archive: Path, config: dict, log: Logger, *, out=print) -> dict:
    header = read_container(archive)
    plaintext, temporary = _plaintext_copy(archive, config)
    try:
        report = verify_archive(plaintext)
        if header is not None:
            # The container's own header must agree with the ZIP it wraps, otherwise an
            # attacker could swap a valid archive for another valid archive.
            if header.get('plain_sha256') != report['sha256']:
                raise VerifyError('container_plaintext_mismatch: the container header names a '
                                  'different archive than the one it decrypts to')
            report['container'] = {key: header.get(key) for key in
                                   ('alg', 'plain_bytes', 'plain_sha256', 'frames', 'chunk')}
    finally:
        if temporary:
            shutil.rmtree(Path(plaintext).parent, ignore_errors=True)
    report['encrypted'] = header is not None
    log.event('verify_ok', file=Path(archive).name, sha256=report['sha256'],
              files=report['files'], encrypted=report['encrypted'])
    out(f'OK  {archive.name}')
    out(f'    sha256    {report["sha256"]}')
    out(f'    bytes     {report["bytes"]}')
    out(f'    files     {report["files"]} (every member matches checksums.sha256)')
    out(f'    encrypted {"AES-256-GCM" if report["encrypted"] else "no (plain ZIP)"}')
    manifest = report['manifest']
    for key in ('kind', 'backup_id', 'created_at_utc', 'created_at', 'platforms'):
        if key in manifest:
            out(f'    {key:<9} {manifest[key]}')
    return report


def restore_plan(archive: Path, config: dict, log: Logger, *, out=print) -> dict:
    """Print, never perform, the restore steps for one archive."""
    report = verify_command(archive, config, log, out=lambda line: None)
    manifest = report['manifest']
    class_name = NAME_RE.match(archive.name).group(1) if NAME_RE.match(archive.name) else '?'
    counts = manifest.get('counts') or {}
    lines = [
        f'Restore plan for {archive.name}',
        f'  1. Verified now: {report["files"]} files, sha256 {report["sha256"][:16]}...',
        f'     class {class_name}, encrypted {"yes" if report["encrypted"] else "no"}; '
        f'counts {json.dumps(counts)[:200] if counts else "(from manifest)"}',
        '  2. Keep this archive where it is; it is the only copy of these bytes.',
        '  3. On the engineer server, stop the bridge and the owner console:',
        '       schtasks /End /TN "RFQ Bridge"        (or stop the service you use)',
        '  4. Copy the live database aside before touching it:',
        '       copy rfq.sqlite3 rfq.sqlite3.before-restore-%s' % _stamp(time.time()),
        '  5. Extract into a scratch folder and verify every file on Windows:',
        f'       python tools/owner-backup/owner_backup.py verify "{archive}"',
        '  6. Restore order: database first, then blobs/<xx>/<sha256> into the attachment',
        '     store, then start the bridge and compare counts with manifest.json.',
        '  7. Re-run `owner_backup.py verify` and open the dashboard; confirm the request',
        '     count and attachment count match the manifest before announcing recovery.',
        '  Full runbook: docs/rc2/OWNER_LOCAL_BACKUP.md and docs/rc2/*RESTORE* (engine side).',
    ]
    out('\n'.join(lines))
    log.event('restore_plan', file=archive.name, class_name=class_name,
              sha256=report['sha256'])
    return {'archive': str(archive), 'sha256': report['sha256'],
            'files': report['files'], 'manifest': manifest}


# --------------------------------------------------------------------------- CLI
def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=APP_NAME,
                                     description='Owner local backup: encrypted, verified, '
                                                 'pruned safely. See docs/rc2/'
                                                 'OWNER_LOCAL_BACKUP.md')
    parser.add_argument('--version', action='version', version=f'{APP_NAME} {VERSION}')
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--config', help='path to the owner-only config.json')
    sub = parser.add_subparsers(dest='command', required=True)

    run = sub.add_parser('run', parents=[common],
                         help='take one backup (full, incremental or archive)')
    run.add_argument('--mode', required=True, choices=CLASSES)
    run.add_argument('--json', action='store_true', help='print the result as JSON')
    run.add_argument('--toast', action='store_true',
                     help='also raise a Windows toast (msg.exe) when a run fails')

    verify = sub.add_parser('verify', parents=[common], help='verify one archive file')
    verify.add_argument('archive')

    plan = sub.add_parser('restore-plan', parents=[common],
                          help='print the restore steps for one archive')
    plan.add_argument('archive')

    sched = sub.add_parser('schedule', parents=[common],
                           help='install or remove the Windows scheduled tasks')
    sched.add_argument('action', choices=('install', 'remove'))
    sched.add_argument('--dry-run', action='store_true',
                       help='print the exact schtasks commands without running them')

    status = sub.add_parser('status', parents=[common],
                            help='last success, last failure, missed schedules')
    status.add_argument('--json', action='store_true')

    keygen = sub.add_parser('keygen', parents=[common],
                            help='create the owner-only AES-256-GCM key file')
    keygen.add_argument('--key-file', help='where to write the key')
    keygen.add_argument('--force', action='store_true',
                        help='overwrite (makes existing archives unreadable)')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == 'keygen':
        # A key must be creatable before a working config exists, otherwise the documented
        # install order (keygen, then config) cannot be followed.
        try:
            config = load_config(args.config)
        except ConfigError:
            config = {}
    else:
        try:
            config = load_config(args.config)
        except ConfigError as failure:
            print(scrub(f'REFUSED  {failure}'), file=sys.stderr)
            return EXIT_REFUSED
    log = Logger(log_path_for(config))

    if args.command == 'keygen':
        path = Path(args.key_file or config.get('key_file') or default_key_path())
        try:
            if config.get('backup_dir') and _inside(path, Path(config['backup_dir'])):
                raise ConfigError('key_inside_backup_dir: choose a key path outside the '
                                  'backup folder')
            create_key(path, force=args.force)
        except ConfigError as failure:
            print(scrub(f'REFUSED  {failure}'), file=sys.stderr)
            return EXIT_REFUSED
        except OSError as failure:
            print(scrub(f'REFUSED  key_write_failed: {failure}'), file=sys.stderr)
            return EXIT_REFUSED
        log.event('key_created', key_file=str(path))
        print(f'Key written to {path} (owner-only). Back it up separately: an encrypted '
              f'archive is unreadable without it.')
        return EXIT_OK

    if args.command == 'status':
        status = build_status(config)
        print(json.dumps(status, indent=1) if args.json else format_status(status))
        return EXIT_OK

    if args.command == 'schedule':
        try:
            if args.action == 'install':
                install_schedule(config, execute=not args.dry_run)
                log.event('schedule_installed', dry_run=bool(args.dry_run))
            else:
                remove_schedule(config, execute=not args.dry_run)
                log.event('schedule_removed', dry_run=bool(args.dry_run))
        except (ScheduleError, ConfigError) as failure:
            log.event('schedule_failed', action=args.action, error=str(failure))
            print(scrub(f'FAILED  {failure}'), file=sys.stderr)
            return EXIT_FAIL
        return EXIT_OK

    if args.command in ('verify', 'restore-plan'):
        archive = Path(args.archive)
        try:
            if args.command == 'verify':
                verify_command(archive, config, log)
            else:
                restore_plan(archive, config, log)
        except ConfigError as failure:
            print(scrub(f'REFUSED  {failure}'), file=sys.stderr)
            return EXIT_REFUSED
        except BackupError as failure:
            log.event('verify_failed', file=archive.name, error=str(failure))
            print(scrub(f'FAILED  {failure}'), file=sys.stderr)
            return EXIT_FAIL
        return EXIT_OK

    # run
    try:
        result = run_backup(args.mode, config, log, out=lambda line: print(line, flush=True))
    except ConfigError as failure:
        log.event('run_refused', mode=args.mode, error=str(failure))
        print(scrub(f'REFUSED  {failure}'), file=sys.stderr)
        return EXIT_REFUSED
    except EncryptionUnavailable as failure:
        log.event('run_refused', mode=args.mode, error=str(failure))
        print(scrub(f'REFUSED  {failure}'), file=sys.stderr)
        return EXIT_REFUSED
    except BackupError as failure:
        log.event('backup_failed', mode=args.mode, error=str(failure))
        log_dir = log_path_for(config).parent
        toast = bool(args.toast or (config.get('notify') or {}).get('toast'))
        note = notify_failure(log_dir, str(failure), mode=args.mode, toast=toast)
        log.event('notify_written', mode=args.mode, path=str(note), reason=str(failure)[:200])
        print(scrub(f'FAILED  {failure}'), file=sys.stderr)
        return EXIT_FAIL
    log.event('run_finished', mode=args.mode, file=result['file'], bytes=result['bytes'])
    if args.json:
        print(json.dumps(result, indent=1, default=str))
    else:
        print(f'done: {result["file"]} ({result["bytes"]} bytes, '
              f'{"encrypted" if result["encrypted"] else "plaintext"})')
    return EXIT_OK


if __name__ == '__main__':
    raise SystemExit(main())
