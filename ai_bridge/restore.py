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
    deletions.json         optional: soft deletions this archive carries, each
                           {"id", "deleted_at", "reason"} - applied by a full chain restore
    relations.json         {"suppliers": [...], "quotations": [...]} - one key per table
    relations/<table>.json the same content split per table
    attachments/...        attachment bytes ("attachments/<rfq>/<lang>-<slot>-<name>"
                           or the content-addressed "blobs/<aa>/<sha256>")
    checksums.sha256       "<sha256>  <path>" for every other member

Two properties of the size of an archive are enforced here, and they are different questions:

* **How large may one archive be?** :data:`MAX_ARCHIVE_BYTES` / :data:`MAX_TOTAL_BYTES` /
  :data:`MAX_ENTRIES` / :data:`MAX_FILE_BYTES` / :data:`MAX_RATIO`. These are the hostile-input
  guards; they never depend on how much of the archive is selected.
* **How much may one restore write?** :func:`record_cap` (``RFQ_RESTORE_MAX_RECORDS``, default
  :data:`DEFAULT_MAX_RECORDS`) and :data:`MAX_BATCH_ROWS`. These are resource guards on the
  *plan*, so they are applied to the selected records **after** the mode/platform/date/rfq_ids
  selection - a date window or an ``rfq_ids`` list taken out of a production archive is not
  refused because the archive is large. A selection above the cap is still refused, and the
  refusal names the cap and the environment variable that raises it.

Reading a production archive is streamed rather than loaded: :class:`RequestFile` indexes the
byte offset of every item in ``requests.json`` once and :meth:`Archive.request` parses one record
on demand, so no code path here holds every record of the archive in memory at the same time.
Writes stay in one ``BEGIN IMMEDIATE`` batch (all-or-nothing), row by row.

Hard prohibitions, enforced here rather than promised in a document:

1. **No email dispatch.** This module never imports :mod:`ai_bridge.mailer` and never calls a
   transport. Restored email rows are forced into a non-sendable state (``held``/``draft``/
   ``cancelled``); a downgrade from ``sent`` is reported, never silent.
2. **No external publish or unpublish.** :mod:`ai_bridge.connectors` is not imported. Restored
   records are stored ``pending_review`` with no targets and no approval hash, so nothing here
   can push them anywhere. Their ``delivery`` list is restored as *provenance* - the external id,
   url, status and publish instant each platform already reported - and no code path publishes
   from that list: :meth:`Central.dispatch` requires an approved status and a matching
   ``approved_hash``, which a restore never writes.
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
import mmap
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
import time
import zipfile
from contextlib import contextmanager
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
#: The producer's ceiling (``backup_jobs.DEFAULT_MAX_ARCHIVE_BYTES``) is 512 MiB. An engine that
#: accepted less than the backups it is asked to restore would be refusing its own artifacts, so
#: the two numbers are deliberately equal. The artifact size is the producer's decision; the reader
#: does not get a private, smaller opinion (see docs/rc2/SCALE_SIMULATION.md §13.3).
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
#: Uncompressed total. Four times the archive ceiling: a 512 MiB archive whose members compress
#: to a quarter of their size is still a plausible backup. The per-member ratio test below is
#: what refuses a zip bomb; this one is the disk-space budget of one extraction.
MAX_TOTAL_BYTES = 2048 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 20000
MAX_RATIO = 120                  # compressed -> uncompressed growth allowed per member
RATIO_FLOOR = 1 * 1024 * 1024    # small members are exempt from the ratio test
MAX_JSON_BYTES = 64 * 1024 * 1024
#: Records one restore may write, unless ``RFQ_RESTORE_MAX_RECORDS`` says otherwise. Sized for the
#: measured owner scale (10,000 requests in docs/rc2/SCALE_SIMULATION.md) with headroom for the
#: relations and attachments that travel with them, not for the local draft workspace: a restore
#: is a disaster-recovery path, and the 500-draft ceiling of the write API belongs to the API.
DEFAULT_MAX_RECORDS = 20000
RECORD_CAP_ENV = 'RFQ_RESTORE_MAX_RECORDS'
#: An absolute ceiling on what an archive may *declare*, checked from the manifest before a single
#: member is extracted. It is not a selection guard (a 200,000-record archive may still be mined
#: for one RFQ), it is the memory/time guard for the streaming reader itself.
MAX_ARCHIVE_RECORDS = 500000
#: Rows written in one all-or-nothing batch. Counted over requests *and* every relation row and
#: attachment, so it is larger than :data:`DEFAULT_MAX_RECORDS` on purpose.
MAX_BATCH_ROWS = 200000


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
    'publications': "external publication ids travel inside each record's own delivery list, "
                    'which is restored verbatim as provenance; this derived report is never '
                    'written as a table and nothing is republished',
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

#: Publication provenance, restored verbatim from the archive's own record entry.
#:
#: ``delivery[]`` is the per-platform attempt list a stored draft carries (see
#: ``central.Central.dispatch``, ``central.py:146``): one entry per target platform with that
#: platform's external record id, URL, status, publish instant and error. It is the only place
#: the application keeps a *per-platform* external id - the record's ``reporting`` object names
#: one platform and one reference - so dropping it loses publication provenance.
#:
#: It is read from the request item itself (``records/<id>.json`` -> the intake item), never from
#: the producer's derived ``publications.json``: that report falls back to
#: ``reporting.reference`` when an entry has no external id (``backup.py:712-713``), so rebuilding
#: from it would *invent* an external id for a delivery that never had one.
DELIVERY_ENTRY_LIMIT = 32
DELIVERY_TEXT_FIELDS = (('status', 64), ('url', 2048), ('externalId', 256),
                        ('publishedAt', 64), ('error', 500))


def _delivery_entries(raw):
    """The archive's own ``delivery[]`` list, sanitised and never extended.

    Every value is copied from the archive; nothing is normalised into a claim the archive did
    not make: an entry that names no platform is dropped (it is not publication provenance), an
    optional field that is empty or not a string is omitted rather than written as ``''``, and
    ``published`` is coerced to a real boolean so no string can read as ``True``. Statuses are
    preserved verbatim, including ``failed``/``unpublished``.
    """
    if not isinstance(raw, list):
        return []
    entries = []
    for value in raw[:DELIVERY_ENTRY_LIMIT]:
        if not isinstance(value, dict):
            continue
        platform = value.get('platformId')
        if not isinstance(platform, str) or not platform.strip():
            continue
        entry = {'platformId': platform.strip()[:64],
                 'published': value.get('published') in (True, 1)}
        for key, limit in DELIVERY_TEXT_FIELDS:
            text = value.get(key)
            if isinstance(text, str) and text:
                entry[key] = text[:limit]
        entries.append(entry)
    return entries


JOURNAL_DDL = (
    'CREATE TABLE IF NOT EXISTS restore_journal ('
    'id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL, '
    'mode TEXT, selection TEXT, archive_sha256 TEXT, source_sha256 TEXT, schema_version TEXT, '
    'plan TEXT, counts TEXT, report TEXT, error TEXT)'
)

#: Columns added to ``restore_journal`` after the first RC.2 build. A journal written by an older
#: engine is read, not rewritten: the column is added in place and its existing rows keep ``NULL``
#: (which is the honest value - that engine did not record a source digest).
JOURNAL_ADDED_COLUMNS = (('source_sha256', 'TEXT'),)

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


def record_cap():
    """How many records one restore may write, from ``RFQ_RESTORE_MAX_RECORDS`` or the default.

    Read per call rather than at import, so an operator can raise the ceiling for one recovery
    without restarting anything, and a test can lower it for one case. A value that is not a
    positive integer is a refusal of its own: a typo must never silently become a smaller cap.
    """
    raw = os.environ.get(RECORD_CAP_ENV)
    if raw is None or not str(raw).strip():
        return DEFAULT_MAX_RECORDS
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        _refuse(500, 'restore_misconfigured',
                f'{RECORD_CAP_ENV} must be a positive integer, not {raw!r}')
    if value < 1:
        _refuse(500, 'restore_misconfigured',
                f'{RECORD_CAP_ENV} must be a positive integer, not {raw!r}')
    return value


def _cap_detail(selected, cap):
    return (f'{selected} selected records > {cap} '
            f'({RECORD_CAP_ENV} or {DEFAULT_MAX_RECORDS} by default); raise {RECORD_CAP_ENV} or '
            f'restore a narrower selection (mode/platform/date_from/rfq_ids)')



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
class RequestFile:
    """``requests.json`` indexed by byte offset, parsed one item at a time.

    A restore of a real installation has to read ten thousand records; holding all of them as
    parsed dictionaries, on top of the relations and the *destination* rows, is what made the
    RC.2 engine's peak memory a property of the backup size. So the file is memory-mapped once
    (pages are reclaimable, the whole file is never copied), the offsets of every top-level item
    are recorded - sixteen bytes per record - and a record is decoded only when the plan or the
    writer asks for that one record.

    The layout accepted is the documented one: a JSON array of request items, or an object
    carrying that array under ``items``/``requests``. Anything else is a refusal, not a guess.
    """

    def __init__(self, path):
        self.path = Path(path)
        size = self.path.stat().st_size
        if size > MAX_JSON_BYTES:
            _refuse(413, 'restore_json_too_large', f'{self.path.name}: {size}')
        try:
            self._handle = open(self.path, 'rb')
            self._map = mmap.mmap(self._handle.fileno(), 0, access=mmap.ACCESS_READ)
        except (OSError, ValueError) as failure:
            _refuse(422, 'restore_malformed_json', f'{self.path.name}: {failure}')
        self._offsets = []
        try:
            self._scan()
        except BaseException:
            self.close()
            raise

    # -- indexing -----------------------------------------------------------------------
    def _scan(self):
        data = self._map
        length = len(data)
        depth = 0
        array_level = None
        in_string = False
        escaped = False
        position = 0
        while position < length:
            char = data[position]
            if in_string:
                if escaped:
                    escaped = False
                elif char == 0x5C:      # backslash
                    escaped = True
                elif char == 0x22:      # quote
                    in_string = False
                position += 1
                continue
            if char == 0x22:
                in_string = True
            elif char == 0x7B:          # {
                if array_level is not None and depth == array_level:
                    self._offsets.append(position)
                depth += 1
            elif char == 0x5B:          # [
                if array_level is None:
                    array_level = depth + 1
                depth += 1
            elif char in (0x7D, 0x5D):  # } ]
                depth -= 1
            position += 1
        if array_level is None:
            _refuse(422, 'restore_malformed_json',
                    f'{self.path.name} is not a JSON array of request items')
        if len(self._offsets) > MAX_ARCHIVE_RECORDS:
            _refuse(413, 'restore_too_many_records',
                    f'{self.path.name} carries {len(self._offsets)} request items > '
                    f'structural ceiling {MAX_ARCHIVE_RECORDS}')

    def __len__(self):
        return len(self._offsets)

    # -- reading ------------------------------------------------------------------------
    def item(self, position):
        """The request item at ``position``, decoded now and not retained."""
        start = self._offsets[position]
        end = (self._offsets[position + 1] if position + 1 < len(self._offsets)
               else len(self._map))
        try:
            text = bytes(self._map[start:end]).decode('utf-8')
        except UnicodeDecodeError as failure:
            _refuse(422, 'restore_malformed_json', f'{self.path.name}: {failure}')
        try:
            value, _ = json.JSONDecoder().raw_decode(text)
        except (json.JSONDecodeError, ValueError) as failure:
            _refuse(422, 'restore_malformed_json', f'{self.path.name}[{position}]: {failure}')
        return value

    def close(self):
        try:
            self._map.close()
        except (BufferError, ValueError):
            pass
        try:
            self._handle.close()
        except OSError:
            pass


class Archive:
    """A fully verified archive, extracted into a throw-away directory.

    ``refs`` is one small dictionary per request (``id``, publication ``target``, ``date``);
    ``request(ident)`` decodes that one record out of the extracted ``requests.json``. Nothing
    holds the record set, which is what lets a production archive be planned and written here.
    """

    def __init__(self, path, workdir, sha256, size, manifest, source, refs, deletions,
                 relations, digests, checksums, owned):
        self.path = Path(path)
        self.workdir = Path(workdir)
        self.sha256 = sha256
        self.bytes = size
        self.manifest = manifest
        self.source = source
        self.refs = refs
        self.deletions = deletions
        self.relations = relations
        self.digests = digests
        self.checksums = checksums
        self._owned = owned
        self._blobs = {}
        #: Where the deletion list came from (``deletions.json`` / the manifest), or ``None``.
        self.deletion_source = None
        self._index = {ref['id']: position for position, ref in enumerate(refs)}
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

    @property
    def incremental(self):
        value = self.manifest.get('incremental')
        return value if isinstance(value, dict) else {}

    def __len__(self):
        return len(self.refs)

    def ref(self, ident):
        position = self._index.get(ident)
        return None if position is None else self.refs[position]

    def request(self, ident):
        """One request item (``{id, record, ...}``), decoded on demand, or ``None``."""
        position = self._index.get(ident)
        if position is None:
            return None
        return _normalise_request(self.source.item(position))

    def blob(self, digest):
        """Path of the member whose bytes hash to ``digest`` (either layout works)."""
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            return None
        relative = self._blobs.get(digest)
        return self.workdir / relative if relative else None

    def close(self):
        self.source.close()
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
                'counts': self.counts, 'files': len(self.digests),
                'deletions': len(self.deletions)}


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


def _normalise_request(entry):
    """One request item: ``{id, record}`` or a bare record. Never guesses past that.

    The same rule as before the reader was streamed, applied to a single item so it can be used
    by the offset reader without holding the list.
    """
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
    item['id'] = ident
    item['record'] = record
    return item


def _index_requests(source):
    """Scan the request file once into ``[{'id','target','date'}]``, refusing duplicates."""
    refs = []
    seen = set()
    for position in range(len(source)):
        item = _normalise_request(source.item(position))
        ident = item['id']
        if ident in seen:
            _refuse(409, 'restore_duplicate_record', ident)
        seen.add(ident)
        record = item['record']
        refs.append({'id': ident, 'target': record_target(record),
                     'date': _record_date(item)})
    return refs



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
    """The manifest's record and attachment counts must describe the archive carrying them.

    This is a consistency check, not a size guard: how much one restore may *write* is decided
    against the cap by :meth:`Restore._prepare`, on the selected records only.
    """
    counts = archive.counts
    declared = counts.get('requests')
    if declared is None:
        _refuse(422, 'restore_manifest_incomplete', 'counts.requests is required')
    try:
        declared = int(declared)
    except (TypeError, ValueError):
        _refuse(422, 'restore_manifest_incomplete', 'counts.requests is not a number')
    if declared != len(archive.refs):
        _refuse(409, 'restore_count_mismatch',
                f'manifest says {declared} requests, archive carries {len(archive.refs)}')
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
    # An increment declares how many records it deleted. If it declares a number and carries a
    # different list, the chain would replay to a state nobody recorded: refuse, do not guess.
    declared_deletions = counts.get('deleted_in_increment')
    if declared_deletions is not None and archive.incremental:
        try:
            expected = int(declared_deletions)
        except (TypeError, ValueError):
            _refuse(422, 'restore_manifest_incomplete', 'counts.deleted_in_increment is not a number')
        if archive.deletions and expected != len(archive.deletions):
            _refuse(409, 'restore_count_mismatch',
                    f'manifest says {expected} deletions, archive carries '
                    f'{len(archive.deletions)}')


def _normalise_deletions(raw, manifest):
    """The soft deletions one archive carries, as ``[{'id','deleted_at','reason'}]``.

    Two shapes are accepted, because two producers describe the same fact twice: the intake
    view's own ``deletions.json`` (ids with the timestamp and reason recorded on the source) and
    an increment's ``manifest.incremental.deletions`` (ids only, the shape RC.2-A has always
    written). Neither is guessed at: an id that is not a non-empty string is a refusal.
    """
    source = 'deletions.json'
    entries = raw
    if entries is None:
        entries = (manifest.get('incremental') or {}).get('deletions') or []
        source = 'manifest.incremental.deletions'
    if not isinstance(entries, list):
        _refuse(422, 'restore_malformed_json', 'deletions.json must be a list')
    if len(entries) > MAX_ARCHIVE_RECORDS:
        _refuse(413, 'restore_too_many_records',
                f'deletions.json carries {len(entries)} entries > {MAX_ARCHIVE_RECORDS}')
    stamp = str(manifest.get('created_at_utc') or manifest.get('created_at') or '')
    items = []
    seen = set()
    for entry in entries:
        if isinstance(entry, str):
            ident, deleted_at, reason = entry, stamp, 'deleted_on_source'
        elif isinstance(entry, dict):
            ident = entry.get('id')
            deleted_at = entry.get('deleted_at') or entry.get('updated_at') or stamp
            reason = entry.get('reason') or 'deleted_on_source'
        else:
            _refuse(422, 'restore_malformed_json',
                    f'deletion entry is neither an id nor an object: {entry!r}'[:120])
        if not isinstance(ident, str) or not ident.strip():
            _refuse(422, 'restore_malformed_json',
                    f'deletion entry has no usable id: {str(entry)[:120]}')
        ident = ident.strip()
        if ident in seen:
            continue          # the same deletion stated twice is one deletion
        seen.add(ident)
        items.append({'id': ident, 'deleted_at': str(deleted_at or '')[:64],
                      'reason': str(reason)[:120]})
    return items, (source if items else None)


def preflight(path, *, mode='full'):
    """Manifest-level checks that need no extraction at all.

    Called before a member is written to disk, so an archive that is going to be refused because
    of what its *manifest* says costs a few milliseconds instead of a full extraction. The
    selection cap is skipped when ``mode='any'`` (the intake adapter, which does not know yet how
    much of the archive the owner will select); it is applied when the mode is known, because a
    full restore selects every record by definition.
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
        with zipfile.ZipFile(source) as archive:
            members = [info for info in archive.infolist() if not info.is_dir()]
            if not members:
                _refuse(422, 'restore_invalid_archive', 'no members')
            if len(members) > MAX_ENTRIES:
                _refuse(413, 'restore_too_many_entries', f'{len(members)} > {MAX_ENTRIES}')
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
    _refuse_credentials({}, manifest)
    counts = manifest.get('counts') if isinstance(manifest.get('counts'), dict) else {}
    declared = counts.get('requests')
    if declared is None:
        _refuse(422, 'restore_manifest_incomplete', 'counts.requests is required')
    try:
        declared = int(declared)
    except (TypeError, ValueError):
        _refuse(422, 'restore_manifest_incomplete', 'counts.requests is not a number')
    if declared > MAX_ARCHIVE_RECORDS:
        _refuse(413, 'restore_too_many_records',
                f'manifest declares {declared} requests > structural ceiling '
                f'{MAX_ARCHIVE_RECORDS}; no selection can be planned from it')
    cap = record_cap()
    if mode != 'any' and MODE_ALIASES.get(str(mode or 'full').strip().lower()) == 'full' \
            and declared > cap:
        _refuse(413, 'restore_too_many_records', _cap_detail(declared, cap))
    return {'path': str(source), 'bytes': size, 'sha256': _sha256_file(source),
            'schema_version': manifest.get('schema_version'),
            'created_at': manifest.get('created_at'), 'counts': counts,
            'files': len(members), 'manifest': manifest}


def load_archive(path, workdir=None, owned=None, *, mode='full'):
    """Verify, extract and index one archive. Never writes outside its work directory."""
    source = Path(path)
    if not source.is_file():
        _refuse(404, 'restore_archive_missing', str(path))
    # Checks that need only the central directory and the manifest, before 46 seconds of
    # extraction that a refusal would have thrown away.
    preflight(source, mode=mode)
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
        payloads = []
        for relative in sorted(digests):
            if not relative.endswith('.json') or relative in ('manifest.json', 'deletions.json',
                                                              request_file):
                continue
            payloads.append((relative, _read_json(workdir, relative)))
        relations = _normalise_relations(payloads)
        _refuse_credentials(relations, manifest)
        request_path = Path(workdir) / request_file
        if not request_path.is_file():
            _refuse(422, 'restore_malformed_json', f'{request_file} is absent')
        source_file = RequestFile(request_path)
        try:
            refs = _index_requests(source_file)
            deletions, deletion_source = _normalise_deletions(
                _read_json(workdir, 'deletions.json'), manifest)
        except BaseException:
            source_file.close()
            raise
        archive = Archive(source, workdir, sha, size, manifest, source_file, refs,
                          deletions, relations, digests, checksums, owned)
        archive.deletion_source = deletion_source
        _cross_check_counts(archive)
        return archive
    except BaseException:
        reader = locals().get('source_file')
        if reader is not None:
            reader.close()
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
            journal_columns = {row[1] for row in db.execute('PRAGMA table_info(restore_journal)')}
            for name, kind in JOURNAL_ADDED_COLUMNS:
                if name not in journal_columns:
                    db.execute(f'ALTER TABLE restore_journal ADD COLUMN {name} {kind}')
        if columns != EMAIL_COLUMNS:
            raise BridgeError(500, 'restore_schema_mismatch: emails table does not match '
                                   'the column contract this engine writes')

    # ---------------------------------------------------------------- public operations
    def inspect(self, path):
        """Cheap, side-effect-free archive summary (digest, manifest, member count)."""
        summary = preflight(path, mode='any')
        summary.pop('manifest', None)
        return summary

    def preview(self, path, *, mode='full', platform=None, date_from=None, date_to=None,
                rfq_ids=None, update_existing=False):
        """What execute would do. Reads only; the returned plan says ``writes: 0``."""
        with self._open(path, mode) as archive:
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
        with self._open(path, mode) as archive:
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
                            f'restore_apply would write {", ".join(denied)}')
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
            self._audit(True, f'journal {journal_id} {counts} '
                              f'deletions {len(work.get("deletions") or [])}')
        deletions_applied = sorted(work.get('deletions') or [])
        return {'journal_id': journal_id, 'status': 'complete', 'mode': plan['mode'],
                'selection': plan['selection'], 'archive': plan['archive'],
                'counts': counts, 'totals': plan['totals'],
                'conflicts': plan['conflicts'], 'dependencies': plan['dependencies'],
                'missing_attachments': plan['missing_attachments'], 'report': report,
                'publications': plan.get('publications'),
                'prohibitions': plan['prohibitions'],
                'deletions': dict(plan['deletions'], applied=deletions_applied),
                'writes': sum(counts.values()) + len(deletions_applied)}

    # ------------------------------------------------------------------ journal & report
    def journal(self, limit=20):
        limit = max(1, min(int(limit), 200))
        with self.store.tx() as db:
            rows = db.execute(
                'SELECT id,started_at,finished_at,status,mode,selection,archive_sha256,'
                'schema_version,plan,counts,report,error,source_sha256 FROM restore_journal '
                'ORDER BY started_at DESC, rowid DESC LIMIT ?', (limit,)).fetchall()
        return [{'id': row[0], 'started_at': row[1], 'finished_at': row[2], 'status': row[3],
                 'mode': row[4], 'selection': json.loads(row[5] or '{}'),
                 'archive_sha256': row[6], 'schema_version': row[7],
                 'plan': json.loads(row[8] or '{}'), 'counts': json.loads(row[9] or '{}'),
                 'report': json.loads(row[10] or '{}'), 'error': row[11],
                 'source_sha256': row[12]} for row in rows]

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
            'record_delete': False,
            'soft_delete_marker': 'collection=deleted',
            'refused_tables': sorted(PROHIBITED_TABLES),
            'forced_email_states': list(SAFE_EMAIL_STATES),
        }

    # ----------------------------------------------------------------------- internals
    def _open(self, path, mode='full'):
        workdir = tempfile.mkdtemp(prefix='restore-', dir=str(self.store.directory))
        return load_archive(path, workdir, owned=True, mode=mode)

    @contextmanager
    def _read(self):
        """A read-only connection: planning never holds the write lock of a live bridge.

        ``Store.tx`` takes ``BEGIN IMMEDIATE``; a plan for a production archive walks tens of
        thousands of primary-key lookups, and holding the write lock for the whole walk would
        stall every other writer of the installation.
        """
        db = sqlite3.connect(self.store.path, timeout=10)
        try:
            yield db
        finally:
            db.close()

    def _prepare(self, archive, *, mode, platform, date_from, date_to, rfq_ids,
                 update_existing):
        plan_mode = MODE_ALIASES.get(str(mode or 'full').strip().lower())
        if plan_mode is None:
            _refuse(422, 'restore_unknown_mode', str(mode))
        # The filters run first: a date window, a platform or an rfq_ids list is answered from
        # the index (id/target/date) and only the *selected* count is held against the cap.
        selection, selected_ids = self._select(archive, plan_mode, platform, date_from,
                                               date_to, rfq_ids)
        cap = record_cap()
        if len(selected_ids) > cap:
            _refuse(413, 'restore_too_many_records', _cap_detail(len(selected_ids), cap))
        conflicts = []
        warnings = []
        records = []
        declared_missing = []
        #: ``{request id: [delivery entry, ...]}`` - publication provenance carried verbatim so a
        #: restored draft still names the platform-side record it was published as.
        deliveries = {}
        # One record at a time: the archive is streamed, the destination is asked by primary
        # key, and only the decision (id/action/target/revision) is kept. The connection is
        # read-only, so planning a production archive never holds the live bridge's write lock.
        with self._read() as db:
            for ref in archive.refs:
                if ref['id'] not in selected_ids:
                    continue
                item = archive.request(ref['id'])
                if item is None:
                    _refuse(409, 'restore_count_mismatch',
                            f'{ref["id"]} is indexed but cannot be read back')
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
                stored = self._stored_record(db, item['id'])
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
                records.append({'id': item['id'], 'target': target, 'action': action,
                                'revision': stored.get('revision') if stored else None})
                provenance = _delivery_entries(item.get('delivery'))
                if provenance:
                    deliveries[item['id']] = provenance
                declared_missing.extend(
                    self._declared_missing(archive, item['id'], record))
        selected_after = {entry['id'] for entry in records}
        table_plan, work = self._plan_tables(archive, plan_mode, selected_after, records,
                                             conflicts, warnings,
                                             declared_missing=declared_missing)
        # Only the records this restore writes, and only their own entries: nothing is invented
        # for a record the archive carried without a delivery list, and a skipped record is not
        # counted as restored provenance.
        written = {entry['id'] for entry in records if entry['action'] in ('create', 'update')}
        work['delivery'] = {ident: rows for ident, rows in deliveries.items()
                            if ident in written}
        publications = {'records_with_delivery': len(work['delivery']),
                        'delivery_entries': sum(len(rows) for rows in work['delivery'].values()),
                        'reported_rows_in_archive': len(archive.relations.get('publications') or []),
                        'not_republished': True,
                        'restored_from': "each request item's own delivery list, verbatim"}
        if publications['reported_rows_in_archive']:
            warnings.append({'code': 'restore_publications_reconciled',
                             'rows': publications['reported_rows_in_archive'],
                             'detail': 'publication rows are a derived report; the delivery list '
                                       'they describe is restored from each record verbatim and '
                                       'nothing is republished'})
        deletions = self._plan_deletions(archive, plan_mode)
        if deletions.get('deferred'):
            warnings.append({'code': 'restore_deletions_deferred',
                             'count': deletions['requested'],
                             'detail': deletions['deferred']})
        work['deletions'] = []
        work['source'] = archive
        platform_report = {target: {'registered': self._registered(target)}
                           for target in sorted({entry['target'] for entry in records})}
        totals = {'create': 0, 'update': 0, 'skip': 0}
        for buckets in table_plan.values():
            for action in totals:
                totals[action] += len(buckets[action])
        plan = {'mode': plan_mode, 'selection': selection, 'archive': archive.summary(),
                'tables': table_plan, 'totals': totals,
                'conflicts': conflicts, 'warnings': warnings,
                'platforms': platform_report, 'deletions': deletions,
                'dependencies': work['dependencies'],
                'publications': publications,
                'missing_attachments': work['missing_attachments'],
                'prohibitions': self.prohibitions()}
        return plan, work

    def _select(self, archive, mode, platform, date_from, date_to, rfq_ids):
        """The selected ids, decided from the index without decoding a single record."""
        ids = [ref['id'] for ref in archive.refs]
        if mode == 'full':
            return {'mode': 'full', 'requests': len(ids)}, set(ids)
        if mode == 'platform':
            target = canonical_target(platform)
            if target is None:
                _refuse(422, 'restore_unknown_platform',
                        f'{platform!r} is not a publication target such as {PLATFORMS[0]}')
            chosen = {ref['id'] for ref in archive.refs if ref['target'] == target}
            return {'mode': 'platform', 'platform': target, 'requests': len(chosen)}, chosen
        if mode == 'range':
            start = str(date_from or '').strip()[:10]
            end = str(date_to or '').strip()[:10]
            if not start and not end:
                _refuse(422, 'restore_range_empty', 'date_from or date_to is required')
            for value in (start, end):
                if value and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                    _refuse(422, 'restore_range_invalid', value)
            chosen = {ref['id'] for ref in archive.refs
                      if (not start or ref['date'] >= start)
                      and (not end or ref['date'] <= end)}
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

    def _plan_deletions(self, archive, mode):
        """Which of the archive's soft deletions this restore applies, and why.

        A chain restore is a **full** restore of each link, so a deletion list describes the
        whole selection and is applied per link, in chain order, after that link's records are
        written: the last link that mentions an id wins. A partial restore (platform, date
        window, individual ids) never applies another selection's deletion list - it would be
        deleting rows the caller did not select - and says so instead of doing it silently.
        """
        items = archive.deletions or []
        report = {'requested': len(items), 'source': archive.deletion_source,
                  'apply': [], 'applied': [], 'skipped': [], 'skip_count': 0,
                  'deferred': None, 'ids': [item['id'] for item in items][:200]}
        if not items:
            return report
        if mode != 'full':
            report['deferred'] = ('this archive carries soft deletions, but the restore is a '
                                  'partial selection (' + str(mode) + '); a deletion list '
                                  'describes the whole source selection, so it is applied only '
                                  'by a full chain restore')
            return report
        applying, skipped = [], []
        with self._read() as db:
            for item in items:
                stored = self._stored_record(db, item['id'])
                if stored is None:
                    skipped.append({'id': item['id'], 'reason': 'not_present_on_destination'})
                    continue
                if (stored.get('record') or {}).get('collection') == 'deleted':
                    skipped.append({'id': item['id'], 'reason': 'already_deleted'})
                    continue
                applying.append(item['id'])
        report['apply'] = sorted(applying)
        report['skipped'] = skipped[:200]
        report['skip_count'] = len(skipped)
        return report

    @staticmethod
    def _stored_record(db, ident):
        """The destination's row for ``ident`` as ``{revision, record}``, or ``None``.

        One primary-key lookup per record instead of a dictionary of every stored row: the
        destination of a real recovery holds as many records as the archive does.
        """
        row = db.execute('SELECT payload FROM central_drafts WHERE id=?', (ident,)).fetchone()
        if not row:
            return None
        try:
            item = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        if not isinstance(item, dict):
            return None
        return {'revision': item.get('revision') or 0,
                'record': item.get('record') or {}}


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

    def _plan_tables(self, archive, mode, selected_rfqs, records, conflicts, warnings,
                     declared_missing=()):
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
            # ``publications`` is named by its own warning below: its provenance *is* restored,
            # from each record's verbatim delivery list, so "not restored" would be misleading.
            if name != 'publications' and tables.get(name):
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
        missing = missing + list(declared_missing)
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
    def _declared_missing(archive, ident, record):
        """Attachments ``record``'s own document manifest names but the archive lacks."""
        missing = []
        documents = record.get('documents') or {}
        if not isinstance(documents, dict):
            return missing
        for language, document in documents.items():
            manifest = document.get('attachmentManifest') if isinstance(document, dict) else None
            for item in manifest or []:
                digest = item.get('sha256') if isinstance(item, dict) else None
                if isinstance(digest, str) and archive.blob(digest) is None:
                    missing.append({'rfq_id': ident, 'language': language,
                                    'slot': item.get('slot'), 'sha256': digest,
                                    'reason': 'declared_by_record_absent_from_archive'})
        return missing

    # ------------------------------------------------------------------------- journal
    @staticmethod
    def _source_binding(archive):
        """The two digests of one restore, and the documented relationship between them.

        ``source_sha256`` is the artifact the owner downloaded, approved and confirmed - the bytes
        the intake adapter verified against their own ``checksums.sha256``. ``archive_sha256`` is
        the *derived* intake representation the engine reads, which the adapter writes from those
        verified bytes. For an archive already in the intake layout the two are the same file, so
        the derived digest is the source digest and the binding is trivially true.
        """
        declared = archive.manifest.get('source')
        declared = declared if isinstance(declared, dict) else {}
        source = str(declared.get('sha256') or archive.sha256)
        derived = archive.sha256
        return {'source_sha256': source,
                'derived_sha256': derived,
                'source_is_derived': source == derived,
                'relationship': ('the owner archive is unchanged; the derived digest is the '
                                 'intake view the adapter built from it, and re-deriving from '
                                 'the source reproduces this digest (backup_intake.prepare)')
                                if source != derived else
                                ('the archive is already in the intake layout: no conversion '
                                 'happened, so the derived digest IS the source digest')}

    def _journal_start(self, archive, plan):
        ident = secrets.token_hex(8)
        binding = self._source_binding(archive)
        summary = {'requests': plan['tables']['requests']['create']
                   + plan['tables']['requests']['update'],
                   'totals': plan['totals'], 'tables': plan['tables'],
                   'deletions': plan.get('deletions', {}).get('apply') or [],
                   'deletion_source': plan.get('deletions', {}).get('source'),
                   'publications': plan.get('publications'),
                   'binding': binding}
        with self.store.tx() as db:
            db.execute('INSERT INTO restore_journal (id, started_at, status, mode, selection, '
                       'archive_sha256, source_sha256, schema_version, plan) '
                       'VALUES (?,?,?,?,?,?,?,?,?)',
                       (ident, now(), 'started', plan['mode'], encode(plan['selection']),
                        binding['derived_sha256'], binding['source_sha256'],
                        str(archive.schema_version), encode(summary)))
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
        """One BEGIN IMMEDIATE batch: every selected row, or nothing at all.

        Records are read back one at a time from the archive as they are written, so the batch
        holds no parsed record set; deletions are applied last, after every record of this link
        has been written, so a record re-added by a later link wins over an earlier deletion.
        """
        counts = {label: 0 for label in ('requests', 'suppliers', 'supplier_contacts',
                                         'dispatches', 'quotations', 'emails', 'attachments')}
        planned = sum(len(Restore._selected(work, table)) for table in counts)
        planned += len(plan.get('deletions', {}).get('apply') or [])
        if planned > MAX_BATCH_ROWS:
            _refuse(413, 'restore_batch_too_large', f'{planned} > {MAX_BATCH_ROWS}')
        done = 0
        with self.store.tx() as db:
            for entry in self._selected(work, 'requests'):
                record = self._record_for(work, entry)
                done = self._write_request(db, entry, record, done,
                                           work.get('delivery', {}).get(entry['id']) or [])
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
            # Deletions last, and never before the records of this link: the order is what makes
            # "the last link that mentions an id wins" true for a chain.
            for ident in plan.get('deletions', {}).get('apply') or []:
                if self._soft_delete(db, ident) is None:
                    continue
                work.setdefault('deletions', []).append(ident)
                done += 1
                self._tick(done)
            db.execute("UPDATE restore_journal SET status='committed', counts=? WHERE id=?",
                       (encode(counts), journal_id))
        return counts

    def _record_for(self, work, entry):
        """The validated record an entry names, decoded from the extraction now.

        The plan already accepted this exact record (``_prepare`` validated it from the same
        extracted bytes in the same call), so a record that cannot be read back here means the
        work directory changed under the batch: a refusal, never a half-written row.
        """
        item = work['source'].request(entry['id'])
        if item is None:
            _refuse(409, 'restore_archive_changed',
                    f"{entry['id']} is no longer readable from the extracted archive")
        try:
            return validate_record(dict(item['record'], status='pending'))
        except BridgeError as failure:
            _refuse(409, 'restore_archive_changed',
                    f"{entry['id']}: {failure}")

    def _write_request(self, db, entry, record, done, delivery=()):
        record = dict(record)
        payload = encode(record)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        stamp = now()
        # A restored record is never pre-approved and never dispatched: ``targets`` and
        # ``approved_hash`` are cleared (there is no approval to carry), while ``delivery`` is
        # publication *provenance* and is written back exactly as the archive holds it.
        if entry['action'] == 'create':
            revision = 1
            db.execute('INSERT INTO central_drafts (id, payload) VALUES (?,?)',
                       (entry['id'], encode(self._item(entry, record, digest, revision, stamp,
                                                       delivery))))
        else:
            revision = (entry.get('revision') or 0) + 1
            db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                       (encode(self._item(entry, record, digest, revision, stamp, delivery)),
                        entry['id']))
        item = self._item(entry, record, digest, revision, stamp, delivery)
        db.execute('INSERT INTO central_versions (id, revision, payload) VALUES (?,?,?)',
                   (entry['id'], revision, encode(item)))
        db.execute('INSERT INTO central_events (payload) VALUES (?)',
                   (encode({'id': entry['id'], 'action': 'restored', 'revision': revision,
                            'actor': 'restore', 'at': stamp}),))
        done += 1
        self._tick(done)
        return done

    @staticmethod
    def _item(entry, record, digest, revision, stamp, delivery=()):
        return {'id': entry['id'], 'revision': revision, 'status': 'pending_review',
                'record': record, 'content_hash': digest, 'targets': [],
                'approved_hash': None, 'updated_at': stamp, 'actor': 'restore',
                'delivery': [dict(value) for value in delivery]}

    def _soft_delete(self, db, ident):
        """Mark one restored record soft-deleted, the way this application marks a deletion.

        The row is **not** removed and its history is **not** rewritten: the record's
        ``collection`` becomes ``deleted`` (the value ``central.py`` and the backup producer both
        use for a soft deletion), the draft gets a new revision, and a ``central_versions`` row
        plus a ``deleted`` ``central_events`` row are appended. Targets, the approval hash and
        the delivery list are cleared exactly as :meth:`Central.save` clears them, so a deleted
        record can never be published from either state.

        Returns the new revision, or ``None`` when there is nothing to do (absent, or already
        deleted - a deletion applied twice is not an error, it is a no-op).
        """
        row = db.execute('SELECT payload FROM central_drafts WHERE id=?', (ident,)).fetchone()
        if not row:
            return None
        try:
            item = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        if not isinstance(item, dict):
            return None
        if (item.get('record') or {}).get('collection') == 'deleted':
            return None
        stamp = now()
        try:
            record = validate_record(dict(item.get('record') or {}, collection='deleted'))
        except BridgeError:
            return None
        revision = int(item.get('revision') or 0) + 1
        digest = hashlib.sha256(encode(record).encode()).hexdigest()
        fresh = {'id': ident, 'revision': revision, 'status': 'pending_review',
                 'record': record, 'content_hash': digest, 'targets': [],
                 'approved_hash': None, 'updated_at': stamp, 'actor': 'restore',
                 'delivery': []}
        payload = encode(fresh)
        db.execute('UPDATE central_drafts SET payload=? WHERE id=?', (payload, ident))
        db.execute('INSERT INTO central_versions (id, revision, payload) VALUES (?,?,?)',
                   (ident, revision, payload))
        db.execute('INSERT INTO central_events (payload) VALUES (?)',
                   (encode({'id': ident, 'action': 'deleted', 'revision': revision,
                            'actor': 'restore', 'at': stamp}),))
        return revision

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
        """Copy one attachment into the blob store, hashing the bytes as they are written.

        The member is streamed from the extraction to a temporary file and the SHA-256 of what
        actually landed is compared with the row before the file is given its final name, so a
        64 MiB attachment never has to fit in memory and bytes that do not match are never
        published under the digest that names them.
        """
        row = entry['row']
        name = validate_name(_text(row.get('name'), 256) or 'attachment.bin')
        content_type = validate_type(row.get('type'))
        target = self.attachments.path_for(row['sha256'])
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = target.with_name(target.name + '.restore')
        digest = hashlib.sha256()
        size = 0
        try:
            with open(entry['blob'], 'rb') as reader, open(temporary, 'wb') as writer:
                while True:
                    chunk = reader.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    digest.update(chunk)
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
        except OSError as failure:
            if temporary.exists():
                os.unlink(temporary)
            _refuse(422, 'restore_invalid_archive',
                    f"attachment {row['rfq_id']}/{row['language']}/{row['slot']}: {failure}")
        actual = digest.hexdigest()
        if actual != row['sha256']:
            os.unlink(temporary)
            _refuse(409, 'restore_checksum_mismatch',
                    f"attachment {row['rfq_id']}/{row['language']}/{row['slot']}")
        if target.is_file() and target.stat().st_size == size:
            os.unlink(temporary)          # the identical blob is already stored
        else:
            os.replace(temporary, target)
            blobs_written.append(target)
        db.execute('INSERT INTO attachments (rfq_id,language,slot,name,size,type,sha256,'
                   'created_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(rfq_id,language,slot) '
                   'DO UPDATE SET name=excluded.name, size=excluded.size, '
                   'type=excluded.type, sha256=excluded.sha256, created_at=excluded.created_at',
                   (row['rfq_id'], row['language'], row['slot'], name, size,
                    content_type, actual, _text(row.get('created_at'), 64) or _stamp()))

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
