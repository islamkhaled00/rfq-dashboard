"""RC.2-C: hardened restore of an RC.2-A archive onto this installation.

An archive is *untrusted input*. It arrives as a ZIP written by another process (possibly
another machine), so every byte is treated as hostile until it has been proved otherwise:

* the ZIP member table is inspected **before** anything is written - absolute paths, ``..``,
  drive letters, backslash separators, NUL bytes, symlinks, encrypted members, oversized
  members, oversized archives, too many members and implausible compression ratios are all
  refused;
* extraction only ever writes inside a throw-away directory under the private data directory,
  and the resolved target of every member is re-checked against that root (so ``..`` cannot
  climb out even if one of the checks above is ever relaxed);
* every extracted file's SHA-256 is compared with ``checksums.sha256``; a member that is not
  listed is refused, not skipped, and one mismatch aborts the whole intake;
* JSON is parsed only after the size cap and only through :func:`json.loads`, so a malformed
  payload is a refusal (``restore_malformed_json``) rather than a traceback.

Documented archive layout (produced by RC.2-A, consumed defensively here)::

    manifest.json          schema_version, created_at, counts{requests, ...},
                           optional requests_file / tables / relations lists
    requests.json          list of {"id", "record", ...} items, or bare records
    relations.json         {"suppliers": [...], "quotations": [...]} - one key per table
    relations/<table>.json the same content split per table
    attachments/...        attachment bytes ("attachments/<rfq>/<lang>-<slot>-<name>"
                           or the content-addressed "blobs/<aa>/<sha256>")
    checksums.sha256       "<sha256>  <path>" for every other member

Hard prohibitions, enforced here rather than promised in a document:

1. **No email dispatch.** This module never imports :mod:`ai_bridge.mailer` and never calls a
   transport. Restored email rows are forced into a non-sendable state (``held``/``draft``/
   ``cancelled``); a downgrade from ``sent`` is reported, never silent.
2. **No external publish or unpublish.** :mod:`ai_bridge.connectors` is not imported. Restored
   records are stored ``pending_review`` with no targets, no approval hash and no delivery
   state, so nothing here can push them anywhere.
3. **No credential or token reactivation.** ``clients``, ``accounts``, ``sessions``,
   ``oauth_*``, ``login_attempts``, ``approvals`` and ``idempotency`` rows are refused by
   name (``restore_refused_credentials``); a raw SQLite dump inside the archive is refused
   outright for the same reason.
4. **No master-secret restore.** ``settings`` and ``controls`` are refused; the agent key,
   owner hash, bootstrap hash and kill switches of this installation are never overwritten.
5. **No audit deletion.** Nothing here runs ``DELETE``, ``DROP`` or ``TRUNCATE`` against
   ``audit``; restore only appends to it.

The restore itself is a single ``BEGIN IMMEDIATE`` batch: either every selected row lands or
none does. A journal row is committed *before* the batch and updated inside it, so a crash
leaves a row that says exactly what happened, and :meth:`Restore.recover` reconciles it against
the live tables instead of assuming success.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
import zipfile
from pathlib import Path

from .attachments import Attachments, DIGEST, LANGUAGES, SLOTS, validate_name, validate_type
from .authz import canonical_target, record_target
from .central import Central, PLATFORMS, validate_record
from .directory import Directory, PRIVATE, SHARED
from .platforms import Platforms
from .store import BridgeError, encode, now

# ---------------------------------------------------------------------------------------
# Caps. Each is a refusal, never a truncation.
# ---------------------------------------------------------------------------------------
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 20000
MAX_RATIO = 120                  # compressed -> uncompressed growth allowed per member
RATIO_FLOOR = 1 * 1024 * 1024    # small members are exempt from the ratio test
MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_RECORDS = 500                # the same ceiling central drafts enforce
MAX_BATCH_ROWS = 50000

#: ``schema_version`` values this build understands. Anything else is refused before a plan is
#: even computed, so a future format can never be half-imported. The RC.2 producer may label an
#: archive by format name, by integer generation or by a 2.x string; all three are the same
#: documented layout, so all three are accepted and none of them is guessed at.
SUPPORTED_SCHEMA_VERSIONS = frozenset({'rc2.1', 'rc2-1', 'rc2', 'rc2.0', '1', 1,
                                       '2', 2, '2.0'})

REQUIRED_MANIFEST_KEYS = ('schema_version', 'created_at', 'counts')

#: Tables this engine can write. Everything else is either refused (credentials/secrets) or
#: reported as not restored (evidence owned by the destination).
RESTORABLE_TABLES = ('requests', 'suppliers', 'supplier_contacts', 'dispatches',
                     'quotations', 'emails', 'attachments')

PROHIBITED_TABLES = {
    'clients': 'API credential rows (token hashes, scopes)',
    'client_secrets': 'credential material',
    'accounts': 'login accounts and password hashes',
    'sessions': 'live session tokens',
    'login_attempts': 'lockout state',
    'oauth_clients': 'OAuth client registrations',
    'oauth_codes': 'OAuth authorisation codes',
    'oauth_tokens': 'OAuth access/refresh tokens',
    'oauth_tx': 'OAuth transaction state',
    'approvals': 'single-use owner approvals',
    'idempotency': 'request replay cache',
    'settings': 'master secrets (agent hash, owner hash, kill switches)',
    'controls': 'owner kill-switch state',
    'transfer_tickets': 'upload tickets',
    'transfer_usage': 'quota counters',
    'backup_jobs': 'backup job state owned by the destination',
}

DEFERRED_TABLES = {
    'audit': 'append-only evidence of the destination installation; never overwritten, never '
             'deleted, and not fabricated from an archive',
    'revisions': 'draft version history owned by the destination',
    'events': 'destination-local event log',
    'platforms': 'connector registry (endpoints) is operator configuration, not data',
    'publications': "external publication ids travel inside each record's reporting "
                    'metadata; no separate table is written, so nothing is republished',
}

#: Names that must never appear in this module's namespace. :meth:`Restore.prohibitions`
#: checks them, so "restore does not send mail or publish" is an assertion about the code.
FORBIDDEN_IMPORTS = ('mailer', 'connectors', 'oauth', 'authn', 'owngateway')

EMAILS_DDL = (
    'CREATE TABLE IF NOT EXISTS emails (id TEXT PRIMARY KEY, rfq_id TEXT, state TEXT, '
    'subject TEXT, body TEXT, recipients TEXT, dedupe TEXT UNIQUE, created_at TEXT, '
    'updated_at TEXT, provider TEXT, provider_id TEXT, error TEXT, events TEXT, cc TEXT, '
    'bcc TEXT)'
)
EMAIL_COLUMNS = ('id', 'rfq_id', 'state', 'subject', 'body', 'recipients', 'dedupe',
                 'created_at', 'updated_at', 'provider', 'provider_id', 'error', 'events',
                 'cc', 'bcc')
#: States that cannot cause a message to leave this process. Anything else is coerced down.
SAFE_EMAIL_STATES = ('draft', 'held', 'cancelled')

JOURNAL_DDL = (
    'CREATE TABLE IF NOT EXISTS restore_journal ('
    'id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL, '
    'mode TEXT, selection TEXT, archive_sha256 TEXT, schema_version TEXT, plan TEXT, '
    'counts TEXT, report TEXT, error TEXT)'
)

MODE_ALIASES = {
    'full': 'full', 'all': 'full',
    'platform': 'platform', 'platform-selective': 'platform', 'selective': 'platform',
    'date': 'range', 'range': 'range', 'date-range': 'range',
    'rfq': 'rfq', 'individual': 'rfq', 'records': 'rfq',
}

TABLES = {'requests': 'central_drafts', 'revisions': 'central_versions',
          'events': 'central_events', 'suppliers': 'suppliers',
          'supplier_contacts': 'supplier_contacts', 'dispatches': 'dispatches',
          'quotations': 'quotations', 'emails': 'emails', 'attachments': 'attachments'}


def _refuse(status, code, detail=''):
    raise BridgeError(status, f'{code}: {detail}' if detail else code)


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _stamp():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


# ---------------------------------------------------------------------------------------
# Safe extraction
# ---------------------------------------------------------------------------------------
def _safe_name(name):
    """Normalise one ZIP member name, or refuse it.

    The name is never repaired into something acceptable: a member that is not a plain
    relative POSIX path is hostile input, and silently rewriting it would hide that.
    """
    if not isinstance(name, str) or not name:
        _refuse(422, 'restore_unsafe_entry', 'empty member name')
    if '\x00' in name:
        _refuse(422, 'restore_unsafe_entry', 'NUL byte in member name')
    if '\\' in name:
        _refuse(422, 'restore_unsafe_entry', f'backslash separator in {name!r}')
    if name.startswith('/'):
        _refuse(422, 'restore_unsafe_entry', f'absolute path {name!r}')
    if re.match(r'^[A-Za-z]:', name):
        _refuse(422, 'restore_unsafe_entry', f'drive-qualified path {name!r}')
    parts = [part for part in name.split('/') if part not in ('', '.')]
    if '..' in parts:
        _refuse(422, 'restore_unsafe_entry', f'parent traversal in {name!r}')
    if not parts:
        _refuse(422, 'restore_unsafe_entry', 'no usable path components')
    return '/'.join(parts)


def _inside(root, target):
    real_root = os.path.normcase(os.path.realpath(str(root)))
    real_target = os.path.normcase(os.path.realpath(str(target)))
    try:
        return os.path.commonpath([real_root, real_target]) == real_root
    except ValueError:  # different drives on Windows
        return False


def _check_entry(info):
    """Refuse one ZIP member whose metadata alone is disqualifying."""
    name = info.filename
    if info.flag_bits & 0x1:
        _refuse(422, 'restore_encrypted_entry', name)
    mode = (info.external_attr >> 16) & 0xFFFF
    if stat.S_ISLNK(mode):
        _refuse(422, 'restore_symlink_entry', name)
    if info.is_dir():
        return
    if info.file_size > MAX_FILE_BYTES:
        _refuse(413, 'restore_file_too_large',
                f'{name} declares {info.file_size} > {MAX_FILE_BYTES}')
    if info.file_size > RATIO_FLOOR:
        ratio = info.file_size / max(info.compress_size, 1)
        if ratio > MAX_RATIO:
            _refuse(422, 'restore_zip_bomb',
                    f'{name} expands {info.compress_size} -> {info.file_size} '
                    f'(ratio {ratio:.0f} > {MAX_RATIO})')


def extract_archive(path, workdir):
    """Extract ``path`` below ``workdir`` after every metadata guard, returning digests.

    Nothing outside ``workdir`` is ever created or opened for writing; the returned mapping is
    relative path -> SHA-256 of the bytes actually written (not the declared CRC).
    """
    source = Path(path)
    if not source.is_file():
        _refuse(404, 'restore_archive_missing', str(path))
    size = source.stat().st_size
    if size <= 0:
        _refuse(422, 'restore_invalid_archive', 'empty file')
    if size > MAX_ARCHIVE_BYTES:
        _refuse(413, 'restore_archive_too_large', f'{size} > {MAX_ARCHIVE_BYTES}')
    try:
        archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError) as failure:
        _refuse(422, 'restore_invalid_archive', str(failure))
    digests = {}
    with archive:
        members = archive.infolist()
        if not members:
            _refuse(422, 'restore_invalid_archive', 'no members')
        if len(members) > MAX_ENTRIES:
            _refuse(413, 'restore_too_many_entries', f'{len(members)} > {MAX_ENTRIES}')
        declared = 0
        for info in members:
            _check_entry(info)
            if not info.is_dir():
                declared += info.file_size
                if declared > MAX_TOTAL_BYTES:
                    _refuse(413, 'restore_archive_too_large',
                            f'declared total exceeds {MAX_TOTAL_BYTES}')
        written = 0
        for info in members:
            if info.is_dir():
                continue
            relative = _safe_name(info.filename)
            target = Path(workdir) / relative
            if not _inside(workdir, target):
                _refuse(422, 'restore_unsafe_entry', f'{relative} escapes the work directory')
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            count = 0
            try:
                with archive.open(info) as reader, open(target, 'wb') as writer:
                    while True:
                        chunk = reader.read(1024 * 1024)
                        if not chunk:
                            break
                        count += len(chunk)
                        written += len(chunk)
                        # The central directory is a claim; these caps are measured.
                        if count > MAX_FILE_BYTES:
                            _refuse(413, 'restore_file_too_large', relative)
                        if written > MAX_TOTAL_BYTES:
                            _refuse(413, 'restore_archive_too_large', 'measured total')
                        digest.update(chunk)
                        writer.write(chunk)
            except BridgeError:
                raise
            except (OSError, zipfile.BadZipFile, RuntimeError) as failure:
                _refuse(422, 'restore_invalid_archive', f'{relative}: {failure}')
            digests[relative] = digest.hexdigest()
    return digests, size


def parse_checksums(text):
    """Parse ``sha256sum`` output. A line that is not a digest+path is a refusal."""
    entries = {}
    for line in (text or '').splitlines():
        line = line.strip().lstrip('\ufeff')
        if not line or line.startswith('#'):
            continue
        match = re.fullmatch(r'([a-f0-9]{64})[ \t]+\*?(.+)', line)
        if not match:
            _refuse(422, 'restore_malformed_checksums', line[:80])
        relative = match.group(2).strip()
        while relative.startswith('./'):
            relative = relative[2:]
        entries[relative] = match.group(1)
    if not entries:
        _refuse(422, 'restore_malformed_checksums', 'no entries')
    return entries


def _verify_checksums(digests, checksums):
    """Every member except the checksum file itself must be listed and must match."""
    if 'checksums.sha256' not in digests:
        _refuse(422, 'restore_checksums_missing', 'checksums.sha256 is absent')
    for relative, actual in digests.items():
        if relative == 'checksums.sha256':
            continue
        expected = checksums.get(relative)
        if expected is None:
            _refuse(409, 'restore_checksum_missing',
                    f'{relative} is not covered by checksums.sha256')
        if expected != actual:
            _refuse(409, 'restore_checksum_mismatch',
                    f'{relative}: archive {actual[:12]} != recorded {expected[:12]}')
    for relative in checksums:
        if relative == 'checksums.sha256' or relative.endswith('/'):
            continue
        if relative not in digests:
            _refuse(409, 'restore_archive_incomplete',
                    f'checksums.sha256 lists {relative}, which is not in the archive')


# ---------------------------------------------------------------------------------------
# Archive intake
# ---------------------------------------------------------------------------------------
class Archive:
    """A fully verified archive, extracted into a throw-away directory."""

    def __init__(self, path, workdir, sha256, size, manifest, requests, relations,
                 digests, checksums, owned):
        self.path = Path(path)
        self.workdir = Path(workdir)
        self.sha256 = sha256
        self.bytes = size
        self.manifest = manifest
        self.requests = requests
        self.relations = relations
        self.digests = digests
        self.checksums = checksums
        self._owned = owned
        self._blobs = {}
        for relative, digest in digests.items():
            if relative.endswith(('.json', '.sha256')):
                continue
            self._blobs.setdefault(digest, relative)

    # -- manifest-derived facts ---------------------------------------------------------
    @property
    def schema_version(self):
        return self.manifest.get('schema_version')

    @property
    def counts(self):
        value = self.manifest.get('counts')
        return value if isinstance(value, dict) else {}

    @property
    def created_at(self):
        return str(self.manifest.get('created_at') or '')

    def blob(self, digest):
        """Path of the member whose bytes hash to ``digest`` (either layout works)."""
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            return None
        relative = self._blobs.get(digest)
        return self.workdir / relative if relative else None

    def close(self):
        if self._owned:
            shutil.rmtree(self.workdir, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
        return False

    def summary(self):
        return {'path': str(self.path), 'sha256': self.sha256, 'bytes': self.bytes,
                'schema_version': self.schema_version, 'created_at': self.created_at,
                'counts': self.counts, 'files': len(self.digests)}


def _read_json(workdir, relative):
    target = Path(workdir) / relative
    if not target.is_file():
        return None
    size = target.stat().st_size
    if size > MAX_JSON_BYTES:
        _refuse(413, 'restore_json_too_large', f'{relative}: {size}')
    try:
        return json.loads(target.read_text(encoding='utf-8'))
    except (UnicodeError, json.JSONDecodeError, ValueError) as failure:
        _refuse(422, 'restore_malformed_json', f'{relative}: {failure}')


def _normalise_requests(raw):
    """Accept ``[{id, record}]`` items or bare records; never guess past that."""
    if isinstance(raw, dict):
        raw = raw.get('items') or raw.get('requests') or []
    if not isinstance(raw, list):
        _refuse(422, 'restore_malformed_json', 'requests.json must be a list')
    items = []
    seen = set()
    for entry in raw:
        if not isinstance(entry, dict):
            _refuse(422, 'restore_malformed_json', 'request entry is not an object')
        if isinstance(entry.get('record'), dict):
            item = dict(entry)
            record = dict(entry['record'])
        else:
            record = dict(entry)
            item = {'id': record.get('id'), 'record': record}
        ident = item.get('id') or record.get('id')
        if not isinstance(ident, str) or not ident:
            _refuse(422, 'restore_record_id_missing', str(item)[:120])
        if ident != record.get('id'):
            _refuse(409, 'restore_record_id_mismatch',
                    f'item {ident} carries {record.get("id")}')
        if ident in seen:
            _refuse(409, 'restore_duplicate_record', ident)
        seen.add(ident)
        item['id'] = ident
        item['record'] = record
        items.append(item)
    return items


def _normalise_relations(payloads):
    """Merge every relations payload into one table -> rows mapping."""
    tables = {}
    for relative, payload in payloads:
        stem = Path(relative).stem
        if isinstance(payload, dict) and all(isinstance(value, list)
                                             for value in payload.values()):
            for table, rows in payload.items():
                tables.setdefault(str(table), []).extend(rows)
        elif isinstance(payload, list) and relative.startswith('relations/'):
            tables.setdefault(stem, []).extend(payload)
        else:
            _refuse(422, 'restore_malformed_json',
                    f'{relative} is neither a table map nor a row list')
    # ``requests.json`` is the canonical record list; a duplicate key would be ambiguous.
    tables.pop('requests', None)
    return tables


def _refuse_credentials(tables, manifest=None):
    """Refuse an archive that carries any credential/secret/approval table, by name."""
    declared = set(tables)
    if isinstance(manifest, dict):
        declared |= {str(name) for name in (manifest.get('tables') or [])}
        counts = manifest.get('counts') if isinstance(manifest.get('counts'), dict) else {}
        declared |= {str(name) for name in counts}
    for name in sorted(declared):
        if name in PROHIBITED_TABLES:
            _refuse(403, 'restore_refused_credentials',
                    f'table {name} ({PROHIBITED_TABLES[name]}) is never restored')


def _validate_manifest(manifest):
    missing = [key for key in REQUIRED_MANIFEST_KEYS if key not in manifest]
    if missing:
        _refuse(422, 'restore_manifest_incomplete', ', '.join(missing))
    version = manifest.get('schema_version')
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        _refuse(422, 'restore_unsupported_schema',
                f'schema_version {version!r} is not one of '
                f'{sorted(map(str, SUPPORTED_SCHEMA_VERSIONS))}')
    if not isinstance(manifest.get('counts'), dict):
        _refuse(422, 'restore_manifest_incomplete', 'counts must be an object')
    if not str(manifest.get('created_at') or '').strip():
        _refuse(422, 'restore_manifest_incomplete', 'created_at is empty')


def _cross_check_counts(archive):
    """The manifest's record and attachment counts must describe the archive carrying them."""
    counts = archive.counts
    declared = counts.get('requests')
    if declared is None:
        _refuse(422, 'restore_manifest_incomplete', 'counts.requests is required')
    try:
        declared = int(declared)
    except (TypeError, ValueError):
        _refuse(422, 'restore_manifest_incomplete', 'counts.requests is not a number')
    if declared != len(archive.requests):
        _refuse(409, 'restore_count_mismatch',
                f'manifest says {declared} requests, archive carries {len(archive.requests)}')
    for table, rows in archive.relations.items():
        if table not in counts:
            continue
        try:
            expected = int(counts[table])
        except (TypeError, ValueError):
            _refuse(422, 'restore_manifest_incomplete', f'counts.{table} is not a number')
        if expected != len(rows):
            _refuse(409, 'restore_count_mismatch',
                    f'manifest says {expected} {table}, archive carries {len(rows)}')
    if len(archive.requests) > MAX_RECORDS:
        _refuse(413, 'restore_too_many_records', f'{len(archive.requests)} > {MAX_RECORDS}')


def load_archive(path, workdir=None, owned=None):
    """Verify, extract and parse one archive. Never writes outside its work directory."""
    source = Path(path)
    if not source.is_file():
        _refuse(404, 'restore_archive_missing', str(path))
    if workdir is None:
        workdir = tempfile.mkdtemp(prefix='restore-')
        owned = True
    else:
        owned = bool(owned)
        Path(workdir).mkdir(parents=True, exist_ok=True)
    try:
        sha = _sha256_file(source)
        digests, size = extract_archive(source, workdir)
        checksum_file = Path(workdir) / 'checksums.sha256'
        if not checksum_file.is_file():
            _refuse(422, 'restore_checksums_missing', 'checksums.sha256 is absent')
        checksums = parse_checksums(checksum_file.read_text(encoding='utf-8', errors='replace'))
        _verify_checksums(digests, checksums)
        # A raw database dump would import credential tables by construction.
        for relative in digests:
            if relative.lower().endswith(('.sqlite3', '.sqlite', '.db')):
                _refuse(403, 'restore_refused_database_dump',
                        f'{relative}: a raw database copy cannot be restored safely')
        manifest = _read_json(workdir, 'manifest.json')
        if not isinstance(manifest, dict):
            _refuse(422, 'restore_manifest_missing',
                    'manifest.json is absent or not an object')
        _validate_manifest(manifest)
        request_file = str(manifest.get('requests_file') or 'requests.json')
        requests = _normalise_requests(_read_json(workdir, request_file) or [])
        payloads = []
        for relative in sorted(digests):
            if not relative.endswith('.json') or relative in ('manifest.json', request_file):
                continue
            payloads.append((relative, _read_json(workdir, relative)))
        relations = _normalise_relations(payloads)
        _refuse_credentials(relations, manifest)
        archive = Archive(source, workdir, sha, size, manifest, requests, relations,
                          digests, checksums, owned)
        _cross_check_counts(archive)
        return archive
    except BaseException:
        if owned:
            shutil.rmtree(workdir, ignore_errors=True)
        raise


# ---------------------------------------------------------------------------------------
# Row normalisation (shared by preview and execute, so the two counts cannot disagree)
# ---------------------------------------------------------------------------------------
def _text(value, limit=20000, default=''):
    if value is None:
        return default
    if not isinstance(value, str):
        return default
    return value[:limit]


def _record_date(item):
    record = item.get('record') if isinstance(item.get('record'), dict) else {}
    reporting = record.get('reporting') if isinstance(record.get('reporting'), dict) else {}
    for candidate in (item.get('updated_at'), item.get('created_at'),
                      reporting.get('publishedAt'), reporting.get('expiresAt'),
                      record.get('expiry')):
        if isinstance(candidate, str) and len(candidate) >= 10:
            return candidate[:10]
    return ''


def _ids(rows):
    return sorted({row.get('id') for row in rows
                   if isinstance(row, dict) and isinstance(row.get('id'), str)})


class Restore:
    """Preview and execute a verified archive against one live store."""

    def __init__(self, store):
        self.store = store
        self.central = Central(store)
        self.directory = Directory(store)
        self.attachments = Attachments(store)
        self.platforms = Platforms(store)
        #: Fault-injection point used by the crash-recovery test; ``None`` in production.
        self._hook = None
        with store.tx() as db:
            db.execute(JOURNAL_DDL)
            db.execute(EMAILS_DDL)
            columns = tuple(row[1] for row in db.execute('PRAGMA table_info(emails)'))
        if columns != EMAIL_COLUMNS:
            raise BridgeError(500, 'restore_schema_mismatch: emails table does not match '
                                   'the column contract this engine writes')

    # ---------------------------------------------------------------- public operations
    def inspect(self, path):
        """Cheap, side-effect-free archive summary (digest, manifest, member count)."""
        source = Path(path)
        if not source.is_file():
            _refuse(404, 'restore_archive_missing', str(path))
        size = source.stat().st_size
        if size > MAX_ARCHIVE_BYTES:
            _refuse(413, 'restore_archive_too_large', str(size))
        try:
            with zipfile.ZipFile(source) as archive:
                members = [info for info in archive.infolist() if not info.is_dir()]
                if len(members) > MAX_ENTRIES:
                    _refuse(413, 'restore_too_many_entries', str(len(members)))
                for info in members:
                    _check_entry(info)
                manifest = json.loads(archive.read('manifest.json').decode('utf-8'))
        except KeyError:
            _refuse(422, 'restore_manifest_missing', 'manifest.json is absent')
        except (zipfile.BadZipFile, OSError) as failure:
            _refuse(422, 'restore_invalid_archive', str(failure))
        except (UnicodeError, json.JSONDecodeError, ValueError) as failure:
            _refuse(422, 'restore_malformed_json', f'manifest.json: {failure}')
        if not isinstance(manifest, dict):
            _refuse(422, 'restore_manifest_missing', 'manifest.json is not an object')
        _validate_manifest(manifest)
        return {'path': str(source), 'sha256': _sha256_file(source), 'bytes': size,
                'schema_version': manifest.get('schema_version'),
                'created_at': manifest.get('created_at'), 'counts': manifest.get('counts'),
                'files': len(members)}

    def preview(self, path, *, mode='full', platform=None, date_from=None, date_to=None,
                rfq_ids=None, update_existing=False):
        """What execute would do. Reads only; the returned plan says ``writes: 0``."""
        with self._open(path) as archive:
            plan, _ = self._prepare(archive, mode=mode, platform=platform,
                                    date_from=date_from, date_to=date_to, rfq_ids=rfq_ids,
                                    update_existing=update_existing)
        plan['writes'] = 0
        return plan

    def execute(self, path, *, confirm, mode='full', platform=None, date_from=None,
                date_to=None, rfq_ids=None, update_existing=False, actor='owner',
                allowed_targets=None):
        """Apply the plan in one ``BEGIN IMMEDIATE`` batch, with a recoverable journal row.

        ``allowed_targets`` is the caller's platform grant (``None`` for the owner). It is
        checked against the plan *before* a journal row exists, so a date-range or individual
        selection can never carry a record from a tenant the credential does not hold.
        """
        if not isinstance(confirm, str) or not confirm.strip():
            _refuse(422, 'restore_confirmation_required',
                    'the owner must pass the archive SHA-256 as the explicit confirmation')
        with self._open(path) as archive:
            expected = archive.sha256
            if confirm.strip().lower() not in (expected, 'restore:' + expected):
                _refuse(422, 'restore_confirmation_mismatch',
                        f'confirmation does not name this archive ({expected})')
            plan, work = self._prepare(archive, mode=mode, platform=platform,
                                       date_from=date_from, date_to=date_to,
                                       rfq_ids=rfq_ids, update_existing=update_existing)
            if allowed_targets is not None:
                denied = sorted(target for target in plan['platforms']
                                if target not in set(allowed_targets))
                if denied:
                    _refuse(403, 'platform_denied',
                            f'restore_execute would write {", ".join(denied)}')
            blocking = [conflict for conflict in plan['conflicts']
                        if conflict.get('severity') == 'error']
            if blocking:
                raise BridgeError(409, 'restore_blocked: ' + '; '.join(
                    f"{conflict['code']} {conflict.get('detail', '')}".strip()
                    for conflict in blocking[:5]))
            journal_id = self._journal_start(archive, plan)
            blobs_written = []
            try:
                counts = self._apply(plan, work, journal_id, blobs_written)
            except BaseException as failure:
                self._rollback_blobs(blobs_written)
                self._journal_fail(journal_id, failure)
                raise
            report = self.validation_report(extra_unmatched=work['missing_attachments'])
            self._journal_finish(journal_id, report, counts)
            self._audit(True, f'journal {journal_id} {counts}')
        return {'journal_id': journal_id, 'status': 'complete', 'mode': plan['mode'],
                'selection': plan['selection'], 'archive': plan['archive'],
                'counts': counts, 'totals': plan['totals'],
                'conflicts': plan['conflicts'], 'dependencies': plan['dependencies'],
                'missing_attachments': plan['missing_attachments'], 'report': report,
                'prohibitions': plan['prohibitions'],
                'writes': sum(counts.values())}

    # ------------------------------------------------------------------ journal & report
    def journal(self, limit=20):
        limit = max(1, min(int(limit), 200))
        with self.store.tx() as db:
            rows = db.execute(
                'SELECT id,started_at,finished_at,status,mode,selection,archive_sha256,'
                'schema_version,plan,counts,report,error FROM restore_journal '
                'ORDER BY started_at DESC, rowid DESC LIMIT ?', (limit,)).fetchall()
        return [{'id': row[0], 'started_at': row[1], 'finished_at': row[2], 'status': row[3],
                 'mode': row[4], 'selection': json.loads(row[5] or '{}'),
                 'archive_sha256': row[6], 'schema_version': row[7],
                 'plan': json.loads(row[8] or '{}'), 'counts': json.loads(row[9] or '{}'),
                 'report': json.loads(row[10] or '{}'), 'error': row[11]} for row in rows]

    def recover(self):
        """Reconcile journal rows left behind by a crash; never invents success."""
        recovered = []
        for row in self.journal(200):
            if row['status'] not in ('started', 'committed'):
                continue
            planned = row['plan'].get('requests') or []
            with self.store.tx() as db:
                present = [ident for ident in planned if db.execute(
                    'SELECT 1 FROM central_drafts WHERE id=?', (ident,)).fetchone()]
            if row['status'] == 'committed':
                report = self.validation_report()
                with self.store.tx() as db:
                    db.execute("UPDATE restore_journal SET status='complete', finished_at=?, "
                               "report=? WHERE id=?", (now(), encode(report), row['id']))
                recovered.append({'id': row['id'], 'status': 'complete',
                                  'detail': 'batch committed before the process stopped; '
                                            'validation re-run and recorded'})
                continue
            if present:
                status = 'inconsistent'
                detail = (f'interrupted before commit but {len(present)} planned record(s) '
                          f'exist: {present[:5]}')
            else:
                status = 'interrupted'
                detail = (f'process stopped before commit: data batch rolled back, '
                          f'0/{len(planned)} planned records present, database unchanged')
            with self.store.tx() as db:
                db.execute('UPDATE restore_journal SET status=?, finished_at=?, error=? '
                           'WHERE id=?', (status, now(), detail, row['id']))
            recovered.append({'id': row['id'], 'status': status, 'detail': detail})
        return {'recovered': recovered, 'report': self.validation_report()}

    def validation_report(self, extra_unmatched=()):
        """Counts per table, PRAGMA integrity_check, orphans and unmatched attachments."""
        counts = {}
        orphans = {}
        unmatched = []
        with self.store.tx() as db:
            for label, table in TABLES.items():
                counts[label] = db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
            integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
            orphans['attachments_without_request'] = [
                row[0] for row in db.execute(
                    'SELECT rfq_id FROM attachments WHERE rfq_id NOT IN '
                    '(SELECT id FROM central_drafts)')]
            orphans['quotations_without_request'] = [
                row[0] for row in db.execute(
                    'SELECT id FROM quotations WHERE rfq_id NOT IN '
                    '(SELECT id FROM central_drafts)')]
            orphans['quotations_without_supplier'] = [
                row[0] for row in db.execute(
                    'SELECT id FROM quotations WHERE supplier_id NOT IN '
                    '(SELECT id FROM suppliers)')]
            orphans['dispatches_without_request'] = [
                row[0] for row in db.execute(
                    'SELECT id FROM dispatches WHERE rfq_id NOT IN '
                    '(SELECT id FROM central_drafts)')]
            orphans['contacts_without_supplier'] = [
                row[0] for row in db.execute(
                    'SELECT id FROM supplier_contacts WHERE supplier_id NOT IN '
                    '(SELECT id FROM suppliers)')]
            stored_attachments = db.execute(
                'SELECT rfq_id, language, slot, sha256, size FROM attachments').fetchall()
        for rfq_id, language, slot, digest, size in stored_attachments:
            try:
                path = self.attachments.path_for(digest)
            except BridgeError:
                unmatched.append({'rfq_id': rfq_id, 'language': language, 'slot': slot,
                                  'sha256': digest, 'reason': 'invalid_digest'})
                continue
            if not path.is_file():
                unmatched.append({'rfq_id': rfq_id, 'language': language, 'slot': slot,
                                  'sha256': digest, 'reason': 'bytes_missing'})
            elif path.stat().st_size != size:
                unmatched.append({'rfq_id': rfq_id, 'language': language, 'slot': slot,
                                  'sha256': digest, 'reason': 'size_mismatch'})
        for item in extra_unmatched or ():
            unmatched.append(dict(item, reason=item.get('reason', 'absent_from_archive')))
        return {'generated_at': now(), 'counts': counts, 'integrity_check': integrity,
                'integrity_ok': integrity == 'ok', 'orphans': orphans,
                'orphan_count': sum(len(rows) for rows in orphans.values()),
                'unmatched_attachments': unmatched,
                'unmatched_attachment_count': len(unmatched)}

    def prohibitions(self):
        """The prohibitions above, as facts about this module rather than promises."""
        return {
            'imports_send_or_publish': sorted(name for name in FORBIDDEN_IMPORTS
                                              if name in globals()),
            'email_dispatch': False,
            'external_publish': False,
            'credential_restore': False,
            'master_secret_restore': False,
            'audit_delete': False,
            'refused_tables': sorted(PROHIBITED_TABLES),
            'forced_email_states': list(SAFE_EMAIL_STATES),
        }

    # ----------------------------------------------------------------------- internals
    def _open(self, path):
        workdir = tempfile.mkdtemp(prefix='restore-', dir=str(self.store.directory))
        return load_archive(path, workdir, owned=True)

    def _prepare(self, archive, *, mode, platform, date_from, date_to, rfq_ids,
                 update_existing):
        plan_mode = MODE_ALIASES.get(str(mode or 'full').strip().lower())
        if plan_mode is None:
            _refuse(422, 'restore_unknown_mode', str(mode))
        selection, selected_ids = self._select(archive, plan_mode, platform, date_from,
                                               date_to, rfq_ids)
        conflicts = []
        warnings = []
        records = []
        existing = self._existing_records()
        for item in archive.requests:
            if item['id'] not in selected_ids:
                continue
            target = record_target(item['record'])
            if target is None:
                claimed = (item['record'].get('reporting') or {}).get('platformId')
                conflicts.append({'code': 'restore_unknown_platform', 'severity': 'error',
                                  'record': item['id'],
                                  'detail': f'reporting.platformId {claimed!r} names no '
                                            f'publication platform this build knows'})
                continue
            try:
                record = validate_record(dict(item['record'], status='pending'))
            except BridgeError as failure:
                conflicts.append({'code': 'restore_invalid_record', 'severity': 'error',
                                  'record': item['id'], 'detail': str(failure)})
                continue
            stored = existing.get(item['id'])
            if stored is not None:
                old_target = record_target(stored.get('record') or {})
                if old_target != target:
                    conflicts.append({'code': 'restore_tenant_change', 'severity': 'error',
                                      'record': item['id'],
                                      'detail': f'stored on {old_target}, archive says '
                                                f'{target}'})
                    continue
                action = 'update' if update_existing else 'skip'
            else:
                action = 'create'
            records.append({'id': item['id'], 'record': record, 'target': target,
                            'action': action,
                            'revision': stored.get('revision') if stored else None})
        selected_after = {entry['id'] for entry in records}
        table_plan, work = self._plan_tables(archive, plan_mode, selected_after, records,
                                             conflicts, warnings)
        platform_report = {target: {'registered': self._registered(target)}
                           for target in sorted({entry['target'] for entry in records})}
        totals = {'create': 0, 'update': 0, 'skip': 0}
        for buckets in table_plan.values():
            for action in totals:
                totals[action] += len(buckets[action])
        plan = {'mode': plan_mode, 'selection': selection, 'archive': archive.summary(),
                'tables': table_plan, 'totals': totals,
                'conflicts': conflicts, 'warnings': warnings,
                'platforms': platform_report,
                'dependencies': work['dependencies'],
                'missing_attachments': work['missing_attachments'],
                'prohibitions': self.prohibitions()}
        return plan, work

    def _select(self, archive, mode, platform, date_from, date_to, rfq_ids):
        ids = [item['id'] for item in archive.requests]
        if mode == 'full':
            return {'mode': 'full', 'requests': len(ids)}, set(ids)
        if mode == 'platform':
            target = canonical_target(platform)
            if target is None:
                _refuse(422, 'restore_unknown_platform',
                        f'{platform!r} is not a publication target such as {PLATFORMS[0]}')
            chosen = {item['id'] for item in archive.requests
                      if record_target(item['record']) == target}
            return {'mode': 'platform', 'platform': target, 'requests': len(chosen)}, chosen
        if mode == 'range':
            start = str(date_from or '').strip()[:10]
            end = str(date_to or '').strip()[:10]
            if not start and not end:
                _refuse(422, 'restore_range_empty', 'date_from or date_to is required')
            for value in (start, end):
                if value and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                    _refuse(422, 'restore_range_invalid', value)
            chosen = {item['id'] for item in archive.requests
                      if (not start or _record_date(item) >= start)
                      and (not end or _record_date(item) <= end)}
            return {'mode': 'range', 'date_from': start, 'date_to': end,
                    'requests': len(chosen)}, chosen
        wanted = [str(value).strip() for value in (rfq_ids or []) if str(value).strip()]
        if not wanted:
            _refuse(422, 'restore_rfq_required',
                    'rfq_ids is required for an individual restore')
        known = set(ids)
        absent = [ident for ident in wanted if ident not in known]
        if absent:
            _refuse(404, 'restore_rfq_not_in_archive', ', '.join(absent[:5]))
        return {'mode': 'rfq', 'rfq_ids': sorted(set(wanted)),
                'requests': len(set(wanted))}, set(wanted)

    def _existing_records(self):
        with self.store.tx() as db:
            rows = db.execute('SELECT id, payload FROM central_drafts').fetchall()
        found = {}
        for ident, payload in rows:
            try:
                item = json.loads(payload)
            except (TypeError, ValueError):
                continue
            found[ident] = {'revision': item.get('revision') or 0,
                            'record': item.get('record') or {}}
        return found

    def _registered(self, target):
        try:
            return target in {row['id'] for row in self.platforms.list()}
        except BridgeError:
            return False

    @staticmethod
    def _bucket(entries):
        result = {'create': [], 'update': [], 'skip': []}
        for entry in entries:
            result[entry['action']].append(entry['id'])
        return result

    def _plan_tables(self, archive, mode, selected_rfqs, records, conflicts, warnings):
        """Decide, for every table, which rows are created/updated/skipped and why.

        One pass builds both the plan and the rows the plan refers to, which is what makes
        "preview counts == execute counts" a property of the code rather than a hope.
        """
        tables = archive.relations
        full = mode == 'full'

        def rows(name):
            return [row for row in (tables.get(name) or [])
                    if isinstance(row, dict) and isinstance(row.get('id'), str)]

        quotations = rows('quotations')
        dispatches = rows('dispatches')
        all_suppliers = rows('suppliers')
        contacts = rows('supplier_contacts')
        all_emails = rows('emails')
        attachment_rows = [row for row in (tables.get('attachments') or [])
                           if isinstance(row, dict) and isinstance(row.get('rfq_id'), str)]

        if full:
            chosen_quotes = quotations
            chosen_dispatches = dispatches
            chosen_attachments = attachment_rows
            chosen_emails = all_emails
        else:
            chosen_quotes = [row for row in quotations if row.get('rfq_id') in selected_rfqs]
            chosen_dispatches = [row for row in dispatches
                                 if row.get('rfq_id') in selected_rfqs]
            chosen_attachments = [row for row in attachment_rows
                                  if row['rfq_id'] in selected_rfqs]
            chosen_emails = [row for row in all_emails if row.get('rfq_id') in selected_rfqs]

        needed_suppliers = {row.get('supplier_id')
                            for row in chosen_quotes + chosen_dispatches}
        chosen_suppliers = all_suppliers if full else [
            row for row in all_suppliers if row.get('id') in needed_suppliers]
        supplier_ids = {row['id'] for row in chosen_suppliers}
        chosen_contacts = [row for row in contacts if row.get('supplier_id') in supplier_ids]
        # A quotation may already point at a supplier this installation holds from an earlier
        # restore; the orphan check must consult the live directory as well as the archive.
        allowed_suppliers = supplier_ids | self._live_suppliers()

        entries = {
            'suppliers': self._supplier_entries(chosen_suppliers, conflicts),
            'supplier_contacts': self._contact_entries(chosen_contacts, supplier_ids),
            'dispatches': self._simple_entries('dispatches', chosen_dispatches),
            'quotations': self._quotation_entries(chosen_quotes, allowed_suppliers,
                                                  conflicts),
            'emails': self._email_entries(chosen_emails, warnings),
            'attachments': self._attachment_entries(archive, chosen_attachments, conflicts),
        }
        missing = [row for row in entries['attachments'] if row.get('missing')]
        entries['attachments'] = [row for row in entries['attachments']
                                   if not row.get('missing')]
        table_plan = {table: self._bucket(rows_) for table, rows_ in entries.items()}
        table_plan['requests'] = self._bucket(records)

        for name, reason in DEFERRED_TABLES.items():
            if tables.get(name):
                warnings.append({'code': 'restore_table_not_restored', 'table': name,
                                 'rows': len(tables[name]), 'detail': reason})
        for name in sorted(tables):
            if name in RESTORABLE_TABLES or name in DEFERRED_TABLES:
                continue
            warnings.append({'code': 'restore_unknown_table', 'table': name,
                             'rows': len(tables[name]),
                             'detail': 'not part of the documented layout, so it is neither '
                                       'restored nor silently trusted'})
        if tables.get('publications'):
            warnings.append({'code': 'restore_publication_ids_preserved',
                             'rows': len(tables['publications']),
                             'detail': "external publication ids travel inside each record's "
                                       'reporting metadata; nothing is republished'})
        missing = missing + self._declared_missing(archive, records)
        if missing:
            warnings.append({'code': 'restore_missing_attachments', 'count': len(missing),
                             'detail': 'attachment metadata is restored where present and the '
                                       'missing bytes are reported, never silently dropped'})
        dependencies = {
            'requests': sorted(selected_rfqs),
            'suppliers': sorted(supplier_ids),
            'quotations': _ids(chosen_quotes),
            'dispatches': _ids(chosen_dispatches),
            'attachments': sorted(f"{row['rfq_id']}/{row['language']}/{row['slot']}"
                                  for row in chosen_attachments
                                  if row.get('language') in LANGUAGES
                                  and row.get('slot') in SLOTS),
        }
        work = {'records': records, 'rows': entries, 'dependencies': dependencies,
                'missing_attachments': missing, 'tables': table_plan}
        return table_plan, work

    def _live_suppliers(self):
        with self.store.tx() as db:
            return {row[0] for row in db.execute('SELECT id FROM suppliers')}

    def _supplier_entries(self, supplier_rows, conflicts):
        with self.store.tx() as db:
            stored = {row[0] for row in db.execute('SELECT id FROM suppliers')}
        entries = []
        for row in supplier_rows:
            platform = row.get('platform')
            if platform and canonical_target(platform) is None:
                conflicts.append({'code': 'restore_unknown_platform', 'severity': 'error',
                                  'supplier': row['id'],
                                  'detail': f'supplier platform {platform!r} is unknown'})
                continue
            entries.append({'id': row['id'],
                            'action': 'skip' if row['id'] in stored else 'create', 'row': row})
        return entries

    def _contact_entries(self, contact_rows, supplier_ids):
        with self.store.tx() as db:
            stored = {row[0] for row in db.execute('SELECT id FROM supplier_contacts')}
        entries = []
        for row in contact_rows:
            if row.get('supplier_id') not in supplier_ids:
                continue
            email = _text(row.get('email'), 300).lower()
            ident = row.get('id') or f"{row.get('supplier_id')}:{email}"
            entries.append({'id': ident, 'action': 'skip' if ident in stored else 'create',
                            'row': row})
        return entries

    def _simple_entries(self, table, table_rows):
        with self.store.tx() as db:
            stored = {row[0] for row in db.execute(f'SELECT id FROM {table}')}
        return [{'id': row['id'], 'action': 'skip' if row['id'] in stored else 'create',
                 'row': row} for row in table_rows]

    def _quotation_entries(self, quotation_rows, supplier_ids, conflicts):
        with self.store.tx() as db:
            stored = {row[0] for row in db.execute('SELECT id FROM quotations')}
        entries = []
        for row in quotation_rows:
            if row.get('supplier_id') not in supplier_ids:
                conflicts.append({'code': 'restore_orphan_quotation', 'severity': 'error',
                                  'id': row.get('id'),
                                  'detail': f"supplier {row.get('supplier_id')!r} is in "
                                            f'neither the archive selection nor the live '
                                            f'directory'})
                continue
            entries.append({'id': row['id'],
                            'action': 'skip' if row['id'] in stored else 'create', 'row': row})
        return entries

    def _email_entries(self, email_rows, warnings):
        with self.store.tx() as db:
            stored = {row[0] for row in db.execute('SELECT id FROM emails')}
        entries = []
        for row in email_rows:
            ident = row.get('id')
            if not ident:
                continue
            state = row.get('state')
            if state not in SAFE_EMAIL_STATES:
                warnings.append({'code': 'restore_email_state_downgraded', 'id': ident,
                                 'detail': f'state {state!r} is restored as held so no '
                                           f'transport can reopen it'})
            entries.append({'id': ident, 'action': 'skip' if ident in stored else 'create',
                            'row': row})
        return entries

    def _attachment_entries(self, archive, attachment_rows, conflicts):
        with self.store.tx() as db:
            stored = {f'{row[0]}/{row[1]}/{row[2]}' for row in db.execute(
                'SELECT rfq_id, language, slot FROM attachments')}
        entries = []
        for row in attachment_rows:
            rfq_id = row.get('rfq_id')
            language = row.get('language')
            slot = row.get('slot')
            if language not in LANGUAGES or slot not in SLOTS:
                conflicts.append({'code': 'restore_invalid_attachment', 'severity': 'error',
                                  'rfq_id': rfq_id,
                                  'detail': f'language {language!r} / slot {slot!r} is invalid'})
                continue
            digest = row.get('sha256')
            if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                conflicts.append({'code': 'restore_invalid_attachment', 'severity': 'error',
                                  'rfq_id': rfq_id,
                                  'detail': 'sha256 is missing or malformed'})
                continue
            try:
                # Validate the metadata at plan time so preview reports it and execute is
                # blocked before a journal row exists, instead of failing mid-batch.
                validate_name(_text(row.get('name'), 256) or 'attachment.bin')
                validate_type(row.get('type'))
            except BridgeError as failure:
                conflicts.append({'code': 'restore_invalid_attachment', 'severity': 'error',
                                  'rfq_id': rfq_id, 'detail': str(failure)})
                continue
            blob = archive.blob(digest)
            key = f'{rfq_id}/{language}/{slot}'
            if blob is None:
                entries.append({'id': key, 'missing': True, 'rfq_id': rfq_id,
                                'language': language, 'slot': slot, 'sha256': digest})
                continue
            entries.append({'id': key, 'action': 'skip' if key in stored else 'create',
                            'row': row, 'blob': blob})
        return entries

    @staticmethod
    def _declared_missing(archive, records):
        """Attachments a record's own document manifest names but the archive lacks."""
        missing = []
        for entry in records:
            documents = entry['record'].get('documents') or {}
            if not isinstance(documents, dict):
                continue
            for language, document in documents.items():
                manifest = document.get('attachmentManifest') \
                    if isinstance(document, dict) else None
                for item in manifest or []:
                    digest = item.get('sha256') if isinstance(item, dict) else None
                    if isinstance(digest, str) and archive.blob(digest) is None:
                        missing.append({'rfq_id': entry['id'], 'language': language,
                                        'slot': item.get('slot'), 'sha256': digest,
                                        'reason': 'declared_by_record_absent_from_archive'})
        return missing

    # ------------------------------------------------------------------------- journal
    def _journal_start(self, archive, plan):
        ident = secrets.token_hex(8)
        summary = {'requests': plan['tables']['requests']['create']
                   + plan['tables']['requests']['update'],
                   'totals': plan['totals'], 'tables': plan['tables']}
        with self.store.tx() as db:
            db.execute('INSERT INTO restore_journal (id, started_at, status, mode, selection, '
                       'archive_sha256, schema_version, plan) VALUES (?,?,?,?,?,?,?,?)',
                       (ident, now(), 'started', plan['mode'], encode(plan['selection']),
                        archive.sha256, str(archive.schema_version), encode(summary)))
        return ident

    def _journal_fail(self, ident, failure):
        message = f'{type(failure).__name__}: {failure}'[:500]
        try:
            with self.store.tx() as db:
                db.execute("UPDATE restore_journal SET status='interrupted', finished_at=?, "
                           "error=? WHERE id=?", (now(), message, ident))
        except Exception:
            # Journal recovery is best effort; it must never mask the real failure.
            pass
        self._audit(False, f'{ident}: {message}')

    def _journal_finish(self, ident, report, counts):
        with self.store.tx() as db:
            db.execute("UPDATE restore_journal SET status='complete', finished_at=?, "
                       "counts=?, report=? WHERE id=?",
                       (now(), encode(counts), encode(report), ident))

    def _audit(self, ok, detail):
        with self.store.tx() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='audit'").fetchone():
                return
            db.execute('INSERT INTO audit (at, client, tool, scope, ok, detail, '
                       'idempotency_key) VALUES (?,?,?,?,?,?,?)',
                       (now(), 'restore', 'restore.execute', 'restore.execute',
                        1 if ok else 0, str(detail)[:500], None))

    # --------------------------------------------------------------------------- apply
    @staticmethod
    def _selected(work, table):
        source = work['records'] if table == 'requests' else work['rows'][table]
        return [entry for entry in source if entry['action'] in ('create', 'update')]

    def _apply(self, plan, work, journal_id, blobs_written):
        """One BEGIN IMMEDIATE batch: every selected row, or nothing at all."""
        counts = {label: 0 for label in ('requests', 'suppliers', 'supplier_contacts',
                                         'dispatches', 'quotations', 'emails', 'attachments')}
        planned = sum(len(Restore._selected(work, table)) for table in counts)
        if planned > MAX_BATCH_ROWS:
            _refuse(413, 'restore_batch_too_large', f'{planned} > {MAX_BATCH_ROWS}')
        done = 0
        with self.store.tx() as db:
            for entry in self._selected(work, 'requests'):
                done = self._write_request(db, entry, done)
                counts['requests'] += 1
            for entry in self._selected(work, 'suppliers'):
                done = self._write_supplier(db, entry, done)
                counts['suppliers'] += 1
            for entry in self._selected(work, 'supplier_contacts'):
                row = entry['row']
                email = _text(row.get('email'), 300).lower()
                db.execute('INSERT OR IGNORE INTO supplier_contacts VALUES (?,?,?,?,?)',
                           (entry['id'], row.get('supplier_id'), _text(row.get('name'), 300),
                            email, _text(row.get('phone'), 120)))
                done += 1
                counts['supplier_contacts'] += 1
                self._tick(done)
            for entry in self._selected(work, 'dispatches'):
                row = entry['row']
                db.execute('INSERT OR IGNORE INTO dispatches VALUES (?,?,?,?,?)',
                           (entry['id'], row.get('rfq_id'), row.get('supplier_id'),
                            _text(row.get('channel'), 40) or 'restore',
                            _text(row.get('created_at'), 64) or _stamp()))
                done += 1
                counts['dispatches'] += 1
                self._tick(done)
            for entry in self._selected(work, 'quotations'):
                row = entry['row']
                db.execute('INSERT OR IGNORE INTO quotations VALUES (?,?,?,?,?,?,?,?)',
                           (entry['id'], row.get('rfq_id'), row.get('supplier_id'),
                            _text(row.get('status'), 40) or 'received',
                            _text(row.get('amount'), 40), _text(row.get('currency'), 12),
                            _text(row.get('received_at'), 64) or _stamp(),
                            json.dumps(row.get('attachments') or [])))
                done += 1
                counts['quotations'] += 1
                self._tick(done)
            for entry in self._selected(work, 'emails'):
                self._write_email(db, entry)
                done += 1
                counts['emails'] += 1
                self._tick(done)
            for entry in self._selected(work, 'attachments'):
                self._write_attachment(db, entry, blobs_written)
                done += 1
                counts['attachments'] += 1
                self._tick(done)
            db.execute("UPDATE restore_journal SET status='committed', counts=? WHERE id=?",
                       (encode(counts), journal_id))
        return counts

    def _write_request(self, db, entry, done):
        record = dict(entry['record'])
        payload = encode(record)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        stamp = now()
        # A restored record is never pre-approved and never carries a delivery attempt.
        if entry['action'] == 'create':
            revision = 1
            db.execute('INSERT INTO central_drafts (id, payload) VALUES (?,?)',
                       (entry['id'], encode(self._item(entry, record, digest, revision, stamp))))
        else:
            revision = (entry.get('revision') or 0) + 1
            db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                       (encode(self._item(entry, record, digest, revision, stamp)),
                        entry['id']))
        item = self._item(entry, record, digest, revision, stamp)
        db.execute('INSERT INTO central_versions (id, revision, payload) VALUES (?,?,?)',
                   (entry['id'], revision, encode(item)))
        db.execute('INSERT INTO central_events (payload) VALUES (?)',
                   (encode({'id': entry['id'], 'action': 'restored', 'revision': revision,
                            'actor': 'restore', 'at': stamp}),))
        done += 1
        self._tick(done)
        return done

    @staticmethod
    def _item(entry, record, digest, revision, stamp):
        return {'id': entry['id'], 'revision': revision, 'status': 'pending_review',
                'record': record, 'content_hash': digest, 'targets': [],
                'approved_hash': None, 'updated_at': stamp, 'actor': 'restore',
                'delivery': []}

    def _write_supplier(self, db, entry, done):
        row = entry['row']
        platform = row.get('platform')
        visibility = row.get('visibility') if row.get('visibility') in (SHARED, PRIVATE) \
            else PRIVATE
        if visibility == SHARED and platform:
            # A shared directory entry cannot belong to one platform; never invent a mix.
            visibility, platform = PRIVATE, None
        values = (row['id'], _text(row.get('name'), 300) or row['id'],
                  _text(row.get('country'), 120),
                  json.dumps(sorted(row.get('sectors') or [])),
                  json.dumps(sorted(row.get('categories') or [])),
                  _text(row.get('created_at'), 64) or _stamp(), platform, visibility)
        if entry['action'] == 'create':
            db.execute('INSERT INTO suppliers (id,name,country,sectors,categories,created_at,'
                       'platform,visibility) VALUES (?,?,?,?,?,?,?,?)', values)
        else:
            db.execute('UPDATE suppliers SET name=?,country=?,sectors=?,categories=?,'
                       'created_at=?,platform=?,visibility=? WHERE id=?',
                       values[1:] + (row['id'],))
        done += 1
        self._tick(done)
        return done

    def _write_email(self, db, entry):
        row = entry['row']
        state = row.get('state')
        if state not in SAFE_EMAIL_STATES:
            state = 'held'
        recipients = row.get('recipients') or []
        if isinstance(recipients, str):
            try:
                recipients = json.loads(recipients)
            except ValueError:
                recipients = []
        dedupe = row.get('dedupe') or hashlib.sha256(
            (str(row.get('id')) + str(row.get('rfq_id')) + _text(row.get('subject'), 500)
             + ','.join(sorted(str(value) for value in recipients))).encode()).hexdigest()
        db.execute('INSERT OR IGNORE INTO emails (id,rfq_id,state,subject,body,recipients,'
                   'dedupe,created_at,updated_at,provider,provider_id,error,events,cc,bcc) '
                   'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (row.get('id'), row.get('rfq_id'), state,
                    _text(row.get('subject'), 500), _text(row.get('body'), 200000),
                    json.dumps(recipients), dedupe,
                    _text(row.get('created_at'), 64) or _stamp(),
                    _text(row.get('updated_at'), 64) or _stamp(),
                    row.get('provider'), row.get('provider_id'), _text(row.get('error'), 500),
                    json.dumps(row.get('events') or []),
                    json.dumps(row.get('cc') or []), json.dumps(row.get('bcc') or [])))

    def _write_attachment(self, db, entry, blobs_written):
        row = entry['row']
        data = entry['blob'].read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != row['sha256']:
            _refuse(409, 'restore_checksum_mismatch',
                    f"attachment {row['rfq_id']}/{row['language']}/{row['slot']}")
        name = validate_name(_text(row.get('name'), 256) or 'attachment.bin')
        content_type = validate_type(row.get('type'))
        target = self.attachments.path_for(digest)
        if not target.is_file() or target.stat().st_size != len(data):
            self._place_blob(target, data)
            blobs_written.append(target)
        db.execute('INSERT INTO attachments (rfq_id,language,slot,name,size,type,sha256,'
                   'created_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(rfq_id,language,slot) '
                   'DO UPDATE SET name=excluded.name, size=excluded.size, '
                   'type=excluded.type, sha256=excluded.sha256, created_at=excluded.created_at',
                   (row['rfq_id'], row['language'], row['slot'], name, len(data),
                    content_type, digest, _text(row.get('created_at'), 64) or _stamp()))

    @staticmethod
    def _place_blob(target, data):
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = target.with_name(target.name + '.restore')
        with open(temp, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)

    def _rollback_blobs(self, written):
        """After a rolled-back batch, delete blobs that no live attachment row references."""
        for target in written:
            try:
                with self.store.tx() as db:
                    still = db.execute('SELECT 1 FROM attachments WHERE sha256=?',
                                       (target.name,)).fetchone()
                if not still and target.is_file():
                    os.unlink(target)
            except (OSError, BridgeError):
                pass

    def _tick(self, count):
        if self._hook is not None:
            self._hook(count)
