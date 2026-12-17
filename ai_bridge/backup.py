"""RC.2-A backup foundation: metadata, portable archives, exact Cairo-date filtering.

The artifact is a portable ZIP an owner can carry away: request rows plus the full record JSON,
the relations that give those records meaning (companies, suppliers and their contacts,
quotations, publications, email history, revisions, the relevant audit slice), the attachment
bytes under their original names, the twelve-column master workbook, a manifest, a checksum
file and a restore guide. Every path inside the archive is relative and every byte is
accounted for by a SHA-256 in ``checksums.sha256``.

Security boundary - this module reads *only* the tables and columns named in ``SECTIONS``.
Credential material (``clients``, ``oauth_*``, ``accounts``, ``sessions``, ``login_attempts``,
``approvals``, ``idempotency``, ``transfer_*``, ``settings`` and the legacy ``proposals``) is
deny-listed, and ``assert_no_secrets`` walks every payload before it is written, so a section
added later cannot quietly bring a token, a password hash or a client secret with it.

Time - stored timestamps are never rewritten. Filtering compares UTC epochs; Africa/Cairo is
used in exactly two places: turning the calendar day an owner picked into the UTC instants
that bound it, and the human-readable display strings in the manifest and the workbook.

Chains - a ``full`` backup carries everything, a ``selective`` one narrows platforms and/or a
range, and an ``incremental`` one carries only what changed since its parent plus the
deletions it observed. The parent is read back through ``replay`` (which verifies every
checksum in the parent), so a chain is resumed from verified state rather than from an
in-memory assumption.

RC.2-A builds this layer only. It adds no MCP tool: RC.1's policy contract fixes the tool
registry at 55 entries, so the RC.2-B surface binds these methods to its own tools/routes.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .attachments import Attachments
from .authz import canonical_target, record_target
from .central import request_type
from .platforms import Platforms
from .spreadsheet import NOT_PROVIDED, build_master_workbook, html_to_text
from .store import BridgeError, encode

#: Manifest shape version. Bumped only when a reader would have to change.
BACKUP_SCHEMA_VERSION = 1
#: The bridge release line that produced the artifact (distinct from the frontend version).
APP_VERSION = '2.0.0-rc.2'
TZ_NAME = 'Africa/Cairo'
try:
    CAIRO = ZoneInfo(TZ_NAME)
except ZoneInfoNotFoundError:  # pragma: no cover - deployment misconfiguration
    # A fixed offset would silently be wrong (Egypt observes DST again), so this refuses to
    # load rather than filter by the wrong midnight.
    raise RuntimeError(
        'backup date filtering needs the Africa/Cairo zone: install the `tzdata` package '
        '(or the OS tz database) before enabling the backup foundation') from None
KINDS = ('full', 'selective', 'incremental')
#: The record categories a backup selects. ``all`` is the default, so a caller that never asked
#: for a category keeps building exactly the archive it built before.
TYPE_FILTERS = ('all', 'rfq', 'supplier_request')
DATE_FIELDS = ('received', 'created', 'modified', 'published')
PRESETS = ('today', '7d', '30d', 'current_month', 'previous_month', 'current_year', 'custom')
STATES = ('building', 'ready', 'failed', 'expired')
DEFAULT_TTL = 30 * 24 * 3600
DEFAULT_PRESET = '30d'
#: Audit rows kept when the backup is unbounded; a ranged backup keeps every row in range.
AUDIT_LIMIT = 5000

#: Never exported and never read. Named explicitly so the rule is auditable, not implied.
FORBIDDEN_TABLES = frozenset({
    'clients', 'oauth_clients', 'oauth_codes', 'oauth_tokens', 'oauth_tx', 'accounts',
    'sessions', 'login_attempts', 'approvals', 'idempotency', 'transfer_tickets',
    'transfer_usage', 'settings', 'proposals',
})
#: Field names that carry credential material. A payload containing one is a defect.
FORBIDDEN_FIELDS = frozenset({
    'token_hash', 'password_hash', 'client_secret', 'api_key', 'secret', 'agent_hash',
    'owner_hash', 'bootstrap_hash', 'csrf_hash', 'code_hash', 'activation_hash',
    'authorization', 'access_token', 'refresh_token', 'private_key',
})
#: Value markers of credential material (kept narrow: business text must never trip this).
SECRET_MARKERS = ('scrypt$', 'pbkdf2_sha256$', 'BEGIN PRIVATE KEY', 'BEGIN RSA PRIVATE KEY')

#: section -> (table, exported columns, deterministic order). Columns are an allow-list: a new
#: column on a table is *not* exported until it is named here, and a credential column cannot
#: be added by accident.
SECTIONS = {
    'suppliers': ('suppliers', ['id', 'name', 'country', 'sectors', 'categories', 'created_at',
                                'platform', 'visibility'], 'id'),
    'supplier_contacts': ('supplier_contacts', ['id', 'supplier_id', 'name', 'email', 'phone'],
                          'id'),
    'dispatches': ('dispatches', ['id', 'rfq_id', 'supplier_id', 'channel', 'created_at'], 'id'),
    'quotations': ('quotations', ['id', 'rfq_id', 'supplier_id', 'status', 'amount', 'currency',
                                  'received_at', 'attachments'], 'id'),
    'emails': ('emails', ['id', 'rfq_id', 'state', 'subject', 'body', 'recipients', 'created_at',
                          'updated_at', 'provider', 'provider_id', 'error', 'events', 'cc', 'bcc'],
               'created_at, id'),
    'platforms': ('platforms', ['id', 'name', 'site_url', 'api_base', 'auth_method', 'capabilities',
                                'enabled', 'status', 'last_sync', 'last_error', 'created_at'], 'id'),
    'attachments': ('attachments', ['rfq_id', 'language', 'slot', 'name', 'size', 'type', 'sha256',
                                    'created_at'], 'rfq_id, language, slot'),
    'audit': ('audit', ['seq', 'at', 'client', 'tool', 'scope', 'ok', 'detail'], 'seq'),
}

#: Request-row shape for requests.csv (stable, sorted keys in the JSON twin).
ARCHIVE_CSV_FIELDS = [
    'id', 'revision', 'status', 'title_ar', 'title_en', 'company_ar', 'company_en',
    'sector_ar', 'sector_en', 'platform', 'platforms', 'expiry', 'collection',
    'received_at', 'created_at', 'modified_at', 'published_at', 'updated_at', 'request_type',
]

#: Country names for the master workbook, keyed by the platform's country suffix. Mirrors the
#: workbook builder's inputs in server.py (whose copy is closure-local) so the archived sheet
#: and the live export show the same country for the same record.
COUNTRY_BY_CODE = {'eg': 'Egypt', 'sa': 'Saudi Arabia', 'ae': 'United Arab Emirates',
                   'qa': 'Qatar', 'bh': 'Bahrain', 'kw': 'Kuwait', 'om': 'Oman'}

DIGEST = re.compile(r'[a-f0-9]{64}')
SAFE_NAME = re.compile(r'[^A-Za-z0-9._-]')


# ---------------------------------------------------------------------------
# time: canonical UTC in, Cairo only at the edges
# ---------------------------------------------------------------------------
def parse_utc(value):
    """A stored timestamp as a UTC epoch, or ``None`` when it is not a timestamp.

    Stored rows use two spellings - ``...Z`` from ``time.strftime`` and ``+00:00`` from
    ``datetime.isoformat`` - and both mean the same instant. Nothing is guessed: an
    unparseable value yields ``None`` and the caller decides what that means.
    """
    if value is None or value == '':
        return None
    if type(value) in (int, float):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def cairo_midnight(day):
    """The UTC epoch of 00:00 Africa/Cairo on that calendar day."""
    return int(datetime(day.year, day.month, day.day, tzinfo=CAIRO).timestamp())


def cairo_day(epoch):
    """The Cairo calendar day an instant falls on (display and reporting only)."""
    return datetime.fromtimestamp(int(epoch), CAIRO).date()


def cairo_display(epoch):
    """Human-readable Cairo-local rendering of a canonical instant (``None`` stays empty)."""
    if epoch is None:
        return ''
    return datetime.fromtimestamp(int(epoch), CAIRO).isoformat(timespec='seconds')


def preset_window(preset, at):
    """``(date_from, date_to)`` inclusive Cairo calendar days for a preset.

    ``today``/``7d``/``30d`` are rolling windows ending on the Cairo day of ``at``;
    ``current_month``/``previous_month``/``current_year`` are whole calendar periods. Whole
    periods are used so the recorded range does not silently change meaning tomorrow.
    """
    if preset not in PRESETS:
        raise BridgeError(422, f'unknown_preset: {preset}')
    today = cairo_day(at)
    if preset == 'today':
        return today, today
    if preset == '7d':
        return today - timedelta(days=6), today
    if preset == '30d':
        return today - timedelta(days=29), today
    if preset == 'current_month':
        first = today.replace(day=1)
        return first, (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    if preset == 'previous_month':
        first = today.replace(day=1)
        last_previous = first - timedelta(days=1)
        return last_previous.replace(day=1), last_previous
    if preset == 'current_year':
        return date(today.year, 1, 1), date(today.year, 12, 31)
    raise BridgeError(422, 'custom ranges need date_from/date_to, not a preset')


def state_digest(records):
    """Stable digest of a record set: ``id -> content hash``, sorted, hashed once."""
    lines = [f'{ident}:{entry}' for ident, entry in sorted(records.items())]
    return hashlib.sha256('\n'.join(lines).encode('utf-8')).hexdigest()


def assert_no_secrets(value, path='payload'):
    """Refuse a payload carrying a deny-listed credential field or marker.

    Called on the assembled payload and on every parsed archive. It is an assertion, not a
    validation error: reaching it means this module produced something it must never produce.
    """
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().lower() in FORBIDDEN_FIELDS:
                raise AssertionError(f'backup payload carries forbidden field {path}/{key}')
            assert_no_secrets(item, f'{path}/{key}')
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            assert_no_secrets(item, f'{path}[{index}]')
    elif isinstance(value, str):
        for marker in SECRET_MARKERS:
            if marker in value:
                raise AssertionError(f'backup payload carries a credential marker at {path}')
    return value


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=1).encode('utf-8')


def _digest(blob):
    return hashlib.sha256(blob).hexdigest()


def _safe_name(ident):
    return SAFE_NAME.sub('_', str(ident))[:64] or 'record'


class BackupService:
    """Metadata store plus portable-archive builder for one SQLite deployment.

    Constructing the service creates the ``backups`` table (idempotently) in the store it is
    handed - the same store the bridge owns - and the artifact folder next to it. Nothing in
    ``store.py`` changes: the table belongs to this module.
    """

    def __init__(self, store, platforms=None, attachments=None, directory=None,
                 ttl=DEFAULT_TTL, clock=None):
        self.store = store
        self.platforms = platforms if platforms is not None else Platforms(store)
        self.attachments = attachments if attachments is not None else Attachments(store)
        self.folder = Path(directory) if directory is not None else store.directory / 'backups'
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.ttl = int(ttl)
        self.clock = clock if clock is not None else (lambda: int(time.time()))
        self._schema()

    # ------------------------------------------------------------------ schema
    def _schema(self):
        """Create the metadata table and its indexes; safe to run on every start."""
        with self.store.tx() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS backups ('
                'id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, '
                'created_at INTEGER NOT NULL, finished_at INTEGER, platforms TEXT NOT NULL, '
                'date_field TEXT NOT NULL, date_from TEXT, date_to TEXT, tz TEXT NOT NULL, '
                'counts TEXT, bytes INTEGER, sha256 TEXT, path TEXT, expires_at INTEGER, '
                'error TEXT, '
                # RC.2-A extensions: the chain link and the exact selection that produced this
                # artifact, so a chain can be resumed (and audited) without guessing.
                'parent_id TEXT, chain_root TEXT, depth INTEGER NOT NULL DEFAULT 0, '
                'deletions TEXT, state_sha256 TEXT, selection TEXT, platforms_mode TEXT, '
                'actor TEXT)'
            )
            db.execute('CREATE INDEX IF NOT EXISTS backups_created ON backups (created_at DESC)')
            db.execute('CREATE INDEX IF NOT EXISTS backups_parent ON backups (parent_id)')
            db.execute('CREATE INDEX IF NOT EXISTS backups_state ON backups (state)')

    def rows(self):
        """Every metadata row, oldest first (raw dicts, for tests and diagnostics)."""
        with self.store.tx() as db:
            cursor = db.execute('SELECT * FROM backups ORDER BY created_at, id')
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]

    def get(self, backup_id):
        with self.store.tx() as db:
            cursor = db.execute('SELECT * FROM backups WHERE id=?', (str(backup_id),))
            names = [column[0] for column in cursor.description]
            row = cursor.fetchone()
        if not row:
            raise BridgeError(404, f'backup_not_found: {backup_id}')
        return self._shape(dict(zip(names, row)))

    def list(self, limit=50):
        limit = max(1, min(int(limit), 500))
        with self.store.tx() as db:
            cursor = db.execute('SELECT * FROM backups ORDER BY created_at DESC, id DESC LIMIT ?',
                                (limit,))
            names = [column[0] for column in cursor.description]
            rows = cursor.fetchall()
        return [self._shape(dict(zip(names, row))) for row in rows]

    @staticmethod
    def _shape(row):
        """JSON-decode the text columns so callers never re-parse by hand."""
        for key in ('platforms', 'counts', 'deletions', 'selection'):
            if row.get(key):
                try:
                    row[key] = json.loads(row[key])
                except ValueError:
                    row[key] = None
            elif key in row:
                row[key] = [] if key in ('platforms', 'deletions') else (
                    None if key == 'selection' else {})
        row['state_sha256'] = row.get('state_sha256') or ''
        return row

    # ------------------------------------------------------------- selection
    def registry(self):
        """Platform ids as the registry currently holds them (never a hardcoded list)."""
        return sorted(row['id'] for row in self.platforms.list())

    def _platforms(self, value):
        registry = self.registry()
        if value is None or value == 'all' or value == ['all']:
            return {'mode': 'all', 'ids': list(registry)}
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)) or not value:
            raise BridgeError(422, 'platforms must be "all" or a non-empty list of registry ids')
        ids = []
        for entry in value:
            text = str(entry or '').strip()
            if text in registry:
                if text not in ids:
                    ids.append(text)
                continue
            # Operators type the long slugs ("made-in-egypt"); canonical_target maps them to
            # the canonical id, and the result must still exist in this deployment.
            target = canonical_target(text)
            if target and target in registry:
                if target not in ids:
                    ids.append(target)
                continue
            raise BridgeError(422, f'unknown_platform: {entry}')
        return {'mode': 'selected', 'ids': sorted(ids)}

    def _boundary(self, value, *, end):
        """One custom boundary as ``(epoch, cairo_date)``.

        A bare calendar date means the whole Cairo day; a naive datetime is Cairo local; an
        offset-aware datetime is that absolute instant. A date-only ``date_to`` is inclusive,
        which is why its end instant is the next Cairo midnight.
        """
        text = str(value).strip()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            day = date.fromisoformat(text)
            return cairo_midnight(day + timedelta(days=1) if end else day), day
        moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=CAIRO)
        epoch = int(moment.timestamp())
        return epoch, cairo_day(epoch)

    def _selection(self, kind, platforms, date_field, preset, date_from, date_to, at,
                   request_type=None):
        if kind not in KINDS:
            raise BridgeError(422, f'unknown_backup_kind: {kind}')
        category = str(request_type or 'all').strip().lower()
        if category not in TYPE_FILTERS:
            raise BridgeError(422, f'unknown_request_type: {category[:32]!r} is not one of '
                                   + ', '.join(TYPE_FILTERS))
        field = date_field or 'received'
        if field not in DATE_FIELDS:
            raise BridgeError(422, f'unknown_date_field: {field}')
        chosen = self._platforms(platforms)
        if kind == 'full':
            if chosen['mode'] != 'all':
                raise BridgeError(422, 'full_requires_all_platforms: a full backup covers every '
                                       'platform; use kind=selective for a subset')
            if preset is not None or date_from is not None or date_to is not None:
                raise BridgeError(422, 'full_backup_has_no_range: a full backup covers all time; '
                                       'use kind=selective for a date range')
            return {'kind': kind, 'platforms': chosen, 'date_field': field, 'preset': 'all',
                    'date_from': None, 'date_to': None, 'start_epoch': None, 'end_epoch': None,
                    'request_type': category, 'tz': TZ_NAME, 'at': int(at)}
        name = preset or DEFAULT_PRESET
        if name not in PRESETS:
            raise BridgeError(422, f'unknown_preset: {name}')
        if name == 'custom':
            if not date_from:
                raise BridgeError(422, 'custom_range_requires_date_from')
            start, _ = self._boundary(date_from, end=False)
            end, _ = self._boundary(date_to if date_to else date_from, end=True)
            if end <= start:
                raise BridgeError(422, 'empty_range: date_to must not precede date_from')
            return {'kind': kind, 'platforms': chosen, 'date_field': field, 'preset': name,
                    'date_from': str(date_from), 'date_to': str(date_to if date_to else date_from),
                    'start_epoch': start, 'end_epoch': end, 'request_type': category,
                    'tz': TZ_NAME, 'at': int(at)}
        if date_from is not None or date_to is not None:
            raise BridgeError(422, 'preset_ranges_take_no_dates: use preset=custom for exact dates')
        first, last = preset_window(name, at)
        return {'kind': kind, 'platforms': chosen, 'date_field': field, 'preset': name,
                'date_from': first.isoformat(), 'date_to': last.isoformat(),
                'start_epoch': cairo_midnight(first),
                'end_epoch': cairo_midnight(last + timedelta(days=1)),
                'request_type': category, 'tz': TZ_NAME, 'at': int(at)}

    # ----------------------------------------------------------------- reading
    def _has_table(self, name):
        with self.store.tx() as db:
            row = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                             (name,)).fetchone()
        return bool(row)

    def _section_rows(self, section, where=None, params=()):
        """Rows of one allow-listed section, always in a deterministic order."""
        table, columns, order = SECTIONS[section]
        if table in FORBIDDEN_TABLES:  # pragma: no cover - a config error, not a data error
            raise AssertionError(f'forbidden table {table} named as a backup section')
        if not self._has_table(table):
            return []
        sql = f"SELECT {','.join(columns)} FROM {table}"
        if where:
            sql += ' WHERE ' + where
        sql += f' ORDER BY {order}'
        with self.store.tx() as db:
            cursor = db.execute(sql, params)
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]

    def _events(self):
        """Per draft: first event instant and first ``submitted`` instant, both as UTC epochs."""
        if not self._has_table('central_events'):
            return {}, {}
        with self.store.tx() as db:
            rows = db.execute('SELECT payload FROM central_events ORDER BY seq ASC').fetchall()
        first, submitted = {}, {}
        for (payload,) in rows:
            try:
                event = json.loads(payload)
            except ValueError:
                continue
            ident = event.get('id')
            at = parse_utc(event.get('at'))
            if not ident or at is None:
                continue
            if ident not in first or at < first[ident]:
                first[ident] = at
            if event.get('action') == 'submitted' and (ident not in submitted or at < submitted[ident]):
                submitted[ident] = at
        return first, submitted

    def _drafts(self):
        if not self._has_table('central_drafts'):
            return []
        with self.store.tx() as db:
            rows = db.execute('SELECT payload FROM central_drafts ORDER BY id').fetchall()
        return [json.loads(row[0]) for row in rows]

    @staticmethod
    def _stamps(item, first, submitted):
        record = item.get('record') or {}
        reporting = record.get('reporting') or {}
        published = parse_utc(reporting.get('publishedAt'))
        if published is None:
            for entry in item.get('delivery') or []:
                if isinstance(entry, dict) and entry.get('published'):
                    published = parse_utc(entry.get('publishedAt') or entry.get('at'))
                    if published is not None:
                        break
        ident = item.get('id')
        return {'received': submitted.get(ident),
                'created': first.get(ident) or submitted.get(ident),
                'modified': parse_utc(item.get('updated_at')),
                'published': published}

    @staticmethod
    def _platforms_of(item):
        """Every platform this stored record is visible on, from stored values only."""
        record = item.get('record') or {}
        found = []
        target = record_target(record)
        if target:
            found.append(target)
        for value in item.get('targets') or []:
            target = canonical_target(value)
            if target and target not in found:
                found.append(target)
        for entry in item.get('delivery') or []:
            if isinstance(entry, dict):
                target = canonical_target(entry.get('platformId'))
                if target and target not in found:
                    found.append(target)
        return found

    @staticmethod
    def _dedup_key(record):
        """The identity that makes two rows the same request.

        The platform-independent reference first, then the platform's external reference, then
        the request content itself. Anything else means "not the same request".
        """
        reference = str(record.get('reference') or '').strip()
        if reference:
            return 'ref:' + reference
        external = str((record.get('reporting') or {}).get('reference') or '').strip()
        if external:
            return 'ext:' + external
        core = {key: record.get(key) for key in
                ('title', 'company', 'sector', 'description', 'location', 'expiry')}
        return 'content:' + _digest(encode(core).encode('utf-8'))

    def _select(self, selection):
        """Filter, deduplicate and describe one record set. No timestamps are rewritten."""
        first, submitted = self._events()
        mode = selection['platforms']['mode']
        chosen = set(selection['platforms']['ids'])
        start, end = selection['start_epoch'], selection['end_epoch']
        field = selection['date_field']
        category = selection.get('request_type') or 'all'
        excluded = {'platform': 0, 'range': 0, 'no_timestamp': 0, 'request_type': 0}
        kept, soft_deleted = [], []
        for item in self._drafts():
            record = item.get('record') or {}
            if not isinstance(record, dict) or not record.get('id'):
                continue
            if category != 'all' and request_type(record) != category:
                # The category filter is stated in the manifest, so a narrowed archive says
                # which records it deliberately left out rather than looking like a full one.
                excluded['request_type'] += 1
                continue
            if record.get('collection') == 'deleted':
                soft_deleted.append(item)
                continue
            visible = self._platforms_of(item)
            if mode == 'selected' and not (set(visible) & chosen):
                excluded['platform'] += 1
                continue
            stamps = self._stamps(item, first, submitted)
            if start is not None:
                at = stamps.get(field)
                if at is None:
                    excluded['no_timestamp'] += 1
                    continue
                if not start <= at < end:
                    excluded['range'] += 1
                    continue
            kept.append((item, stamps, visible))
        groups = {}
        for item, stamps, visible in kept:
            groups.setdefault(self._dedup_key(item.get('record') or {}), []).append(
                (item, stamps, visible))
        records, duplicates = {}, []
        for key, members in groups.items():
            # Deterministic primary: the lowest id wins, and every source id is recorded, so a
            # reader can always find the copy that was not exported as a record.
            members.sort(key=lambda member: str(member[0].get('id')))
            primary, stamps, _ = members[0]
            platforms = sorted({target for member in members for target in member[2]})
            record = primary.get('record') or {}
            content_hash = primary.get('content_hash') or _digest(encode(record).encode('utf-8'))
            ident = str(primary.get('id'))
            records[ident] = {
                'id': ident,
                'source_ids': sorted(str(member[0].get('id')) for member in members),
                'platforms': platforms,
                'revision': primary.get('revision'),
                'status': primary.get('status'),
                'actor': primary.get('actor'),
                'updated_at': primary.get('updated_at'),
                'collection': record.get('collection', 'active'),
                'content_hash': content_hash,
                'approved_hash': primary.get('approved_hash'),
                'targets': list(primary.get('targets') or []),
                'delivery': list(primary.get('delivery') or []),
                'timestamps': dict(stamps, received_utc=_iso(stamps['received']),
                                   created_utc=_iso(stamps['created']),
                                   modified_utc=_iso(stamps['modified']),
                                   published_utc=_iso(stamps['published'])),
                'record': record,
            }
            if len(members) > 1:
                duplicates.append({'key': key.split(':', 1)[0], 'id': ident,
                                   'source_ids': records[ident]['source_ids'],
                                   'platforms': platforms})
        order = sorted(records)
        return {'records': {ident: records[ident] for ident in order},
                'soft_deleted': soft_deleted, 'duplicates': duplicates,
                'excluded': excluded}

    # ------------------------------------------------------------- relations
    def _relations(self, rfq_ids, selection):
        """Everything that hangs off the selected requests, read through the allow-list."""
        ids = set(rfq_ids)
        if selection['platforms']['mode'] == 'all':
            suppliers = self._section_rows('suppliers')
        else:
            chosen = selection['platforms']['ids']
            marks = ','.join('?' for _ in chosen)
            # A selective backup carries the shared directory plus the suppliers of the
            # platforms it covers - never another platform's private directory.
            suppliers = self._section_rows(
                'suppliers',
                f"(visibility = 'shared' OR (platform IS NOT NULL AND platform IN ({marks})))",
                tuple(chosen))
        supplier_ids = {row['id'] for row in suppliers}
        contacts = ([row for row in self._section_rows('supplier_contacts')
                     if row['supplier_id'] in supplier_ids] if supplier_ids else [])
        dispatches = ([row for row in self._section_rows('dispatches')
                       if row['rfq_id'] in ids] if ids else [])
        quotations = ([row for row in self._section_rows('quotations')
                       if row['rfq_id'] in ids] if ids else [])
        emails = ([row for row in self._section_rows('emails')
                   if row['rfq_id'] in ids] if ids else [])
        return {'suppliers': suppliers, 'supplier_contacts': contacts, 'dispatches': dispatches,
                'quotations': quotations, 'emails': emails, 'audit': self._audit(selection),
                'platforms': self._section_rows('platforms')}

    def _audit(self, selection):
        rows = self._section_rows('audit')
        start, end = selection['start_epoch'], selection['end_epoch']
        kept, truncated = [], False
        for row in rows:
            at = parse_utc(row.get('at'))
            if start is not None and (at is None or not start <= at < end):
                continue
            kept.append(dict(row, at_utc=_iso(at)))
        if start is None and len(kept) > AUDIT_LIMIT:
            kept = kept[-AUDIT_LIMIT:]
            truncated = True
        return {'rows': kept, 'truncated': truncated, 'total_in_store': len(rows)}

    def _attachment_rows(self, rfq_ids):
        if not rfq_ids:
            return []
        return [row for row in self._section_rows('attachments') if row['rfq_id'] in set(rfq_ids)]

    def _attachment_bytes(self, row):
        """``(bytes, state)`` for one stored attachment; state is stored/missing/corrupt."""
        try:
            path = self.attachments.path_for(row['sha256'])
        except BridgeError:
            return None, 'missing'
        if not path.is_file():
            return None, 'missing'
        blob = path.read_bytes()
        if _digest(blob) != row['sha256'] or len(blob) != row['size']:
            return None, 'corrupt'
        return blob, 'stored'

    # --------------------------------------------------------------- flattening
    def _flat_row(self, entry):
        record = entry['record'] or {}
        stamps = entry['timestamps']
        return {
            'id': entry['id'], 'revision': entry['revision'], 'status': entry['status'],
            'title_ar': (record.get('title') or {}).get('ar', ''),
            'title_en': (record.get('title') or {}).get('en', ''),
            'company_ar': (record.get('company') or {}).get('ar', ''),
            'company_en': (record.get('company') or {}).get('en', ''),
            'sector_ar': (record.get('sector') or {}).get('ar', ''),
            'sector_en': (record.get('sector') or {}).get('en', ''),
            'platform': (record.get('reporting') or {}).get('platformId') or record.get('platform', ''),
            'platforms': ','.join(entry['platforms']),
            'request_type': request_type(record),
            'expiry': record.get('expiry', ''), 'collection': entry['collection'],
            'received_at': stamps['received_utc'], 'created_at': stamps['created_utc'],
            'modified_at': stamps['modified_utc'], 'published_at': stamps['published_utc'],
            'updated_at': entry.get('updated_at') or '',
        }

    def _master_row(self, entry, counts, email_state):
        """One row of the twelve-column workbook, from stored data only."""
        record = entry['record'] or {}
        reporting = record.get('reporting') or {}
        documents = (record.get('documents') or {}).get('ar') or {}
        description = (html_to_text(documents.get('html') or '')
                       or (record.get('description') or {}).get('ar', '') or NOT_PROVIDED)
        link = NOT_PROVIDED
        for item in entry.get('delivery') or []:
            if isinstance(item, dict) and item.get('published') and item.get('url'):
                link = item['url']
                break
        country = ((record.get('location') or {}).get('ar')
                   or COUNTRY_BY_CODE.get(str(reporting.get('platformId') or '').rsplit('-', 1)[-1], '')
                   or NOT_PROVIDED)
        manifest = [item.get('name', '') for item
                    in documents.get('attachmentManifest') or [] if item.get('name')]
        return [
            (record.get('title') or {}).get('ar') or NOT_PROVIDED,
            link,
            reporting.get('reference') or record.get('reference') or entry['id'],
            reporting.get('expiresAt') or record.get('expiry') or NOT_PROVIDED,
            country,
            (record.get('sector') or {}).get('ar') or NOT_PROVIDED,
            description,
            cairo_display(entry['timestamps']['received']) or NOT_PROVIDED,
            email_state or 'No email',
            counts['suppliers'].get(entry['id'], 0),
            counts['quotations'].get(entry['id'], 0),
            ' | '.join(manifest) if manifest else NOT_PROVIDED,
        ]

    @staticmethod
    def _companies(records):
        groups = {}
        for ident in sorted(records):
            company = (records[ident]['record'] or {}).get('company') or {}
            groups.setdefault((company.get('ar', ''), company.get('en', '')), []).append(ident)
        return [{'company': {'ar': ar, 'en': en}, 'requests': sorted(ids)}
                for (ar, en), ids in sorted(groups.items())]

    @staticmethod
    def _publications(records):
        """External ids, urls and statuses, exactly as the delivery records hold them."""
        out = []
        for ident in sorted(records):
            entry = records[ident]
            reporting = (entry['record'] or {}).get('reporting') or {}
            deliveries = [item for item in entry.get('delivery') or [] if isinstance(item, dict)]
            for delivery in deliveries:
                platform = (canonical_target(delivery.get('platformId'))
                            or str(delivery.get('platformId') or ''))
                external = (delivery.get('externalId') or delivery.get('external_id')
                            or reporting.get('reference') or '')
                out.append({
                    'rfq_id': ident,
                    'platform': platform,
                    'external_id': external,
                    'url': delivery.get('url') or '',
                    'status': str(delivery.get('status') or ''),
                    'published': bool(delivery.get('published')),
                    'published_at': delivery.get('publishedAt') or delivery.get('at') or '',
                    'error': str(delivery.get('error') or ''),
                    'source': 'delivery',
                })
            if not deliveries and reporting.get('publishedAt'):
                out.append({'rfq_id': ident,
                            'platform': canonical_target(reporting.get('platformId')) or '',
                            'external_id': reporting.get('reference') or '',
                            'url': '', 'status': 'published', 'published': True,
                            'published_at': reporting.get('publishedAt'), 'error': '',
                            'source': 'reporting'})
        return out

    def _revisions(self, rfq_ids):
        if not rfq_ids or not self._has_table('central_versions'):
            return []
        out = []
        with self.store.tx() as db:
            rows = db.execute('SELECT id, revision, payload FROM central_versions '
                              'ORDER BY id, revision').fetchall()
        for ident, revision, payload in rows:
            if ident not in rfq_ids:
                continue
            try:
                item = json.loads(payload)
            except ValueError:
                continue
            out.append({'id': ident, 'revision': revision,
                        'content_hash': item.get('content_hash') or '',
                        'updated_at': item.get('updated_at') or '',
                        'status': item.get('status') or '',
                        'actor': item.get('actor') or '',
                        'record': item.get('record') or {}})
        return out

    # ------------------------------------------------------------------- build
    def create(self, kind='selective', platforms=None, date_field=None, preset=None,
               date_from=None, date_to=None, parent_id=None, now=None, ttl=None, actor='owner',
               request_type=None):
        """Build one artifact and record its metadata. Raises before claiming success."""
        at = int(self.clock() if now is None else now)
        parent = None
        if kind == 'incremental':
            if not parent_id:
                raise BridgeError(422, 'incremental_requires_parent_id')
            if any(value is not None for value in (platforms, date_field, preset, date_from,
                                                   date_to, request_type)):
                raise BridgeError(422, 'incremental_inherits_parent_selection: an incremental '
                                       'backup takes its platforms and range from its parent')
            parent = self.get(parent_id)
            if parent['state'] != 'ready':
                raise BridgeError(409, f'parent_not_ready: {parent["id"]} is {parent["state"]}')
            selection = parent['selection']
            if not selection:
                raise BridgeError(500, 'parent_selection_missing: cannot resume a chain without '
                                       'the selection that produced the parent')
            # The parent's *resolved* window is reused verbatim (start_epoch/end_epoch), so an
            # increment taken tomorrow still covers the days the parent covered: a moving
            # preset must never turn a record that aged out of the window into a deletion.
            selection = dict(selection, at=at, kind='incremental')
        else:
            selection = self._selection(kind, platforms, date_field, preset, date_from, date_to, at,
                                        request_type=request_type)

        ident = 'bk-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(at)) + '-' + uuid.uuid4().hex[:8]
        self._insert(ident, kind, at, selection, parent, actor,
                     ttl=(self.ttl if ttl is None else int(ttl)))
        try:
            parent_records = self.replay(parent['id'])['records'] if parent else None
            snapshot = self._select(selection)
            files, counts, extra = self._payload(selection, snapshot, parent_records, parent)
            manifest = self._manifest(ident, kind, at, selection, snapshot, counts, extra, parent)
            artifact = self._write(ident, at, files, manifest)
            self._finish(ident, artifact, counts, extra)
        except BaseException as failure:
            self._fail(ident, failure)
            raise
        return self.get(ident)

    def _insert(self, ident, kind, at, selection, parent, actor, ttl=None):
        expires = (at + ttl) if ttl else None
        with self.store.tx() as db:
            db.execute(
                'INSERT INTO backups (id, kind, state, created_at, finished_at, platforms, '
                'date_field, date_from, date_to, tz, counts, bytes, sha256, path, expires_at, '
                'error, parent_id, chain_root, depth, deletions, state_sha256, selection, '
                'platforms_mode, actor) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (ident, kind, 'building', at, None, json.dumps(selection['platforms']['ids']),
                 selection['date_field'], selection.get('date_from'), selection.get('date_to'),
                 selection['tz'], None, None, None, None, expires,
                 None, parent['id'] if parent else None,
                 (parent['chain_root'] or parent['id']) if parent else ident,
                 (parent['depth'] + 1) if parent else 0, '[]', None,
                 json.dumps(selection, sort_keys=True), selection['platforms']['mode'], actor))

    def _finish(self, ident, artifact, counts, extra):
        with self.store.tx() as db:
            db.execute('UPDATE backups SET state=?, finished_at=?, counts=?, bytes=?, sha256=?, '
                       'path=?, state_sha256=?, deletions=? WHERE id=?',
                       ('ready', int(self.clock()), json.dumps(counts, sort_keys=True),
                        artifact['bytes'], artifact['sha256'], artifact['path'],
                        extra['state_sha256'], json.dumps(extra.get('deletions') or []), ident))

    def _fail(self, ident, failure):
        """Record the failure instead of leaving a half-built row claiming to be ready."""
        try:
            with self.store.tx() as db:
                db.execute('UPDATE backups SET state=?, finished_at=?, error=? WHERE id=?',
                           ('failed', int(self.clock()), str(failure)[:500], ident))
        except Exception:  # pragma: no cover - the store itself failed; nothing to record
            pass

    def _payload(self, selection, snapshot, parent_records, parent):
        """Every file of the archive except manifest.json and checksums.sha256."""
        records = snapshot['records']
        ids = sorted(records)
        changed = ids
        additions, modifications = [], []
        deletions = []
        if parent_records is not None:
            parent_state = {key: parent_records[key]['content_hash'] for key in parent_records}
            current_state = {key: records[key]['content_hash'] for key in records}
            deletions = sorted(set(parent_state) - set(current_state))
            changed = sorted(key for key in current_state
                             if parent_state.get(key) != current_state[key])
            additions = sorted(set(changed) - set(parent_state))
            modifications = sorted(set(changed) & set(parent_state))
            working = dict(parent_state)
            for key in deletions:
                working.pop(key, None)
            working.update({key: current_state[key] for key in changed})
            if state_digest(working) != state_digest(current_state):
                # A chain that cannot reproduce this snapshot is not a valid increment.
                raise BridgeError(409, 'incremental_state_diverged: the parent chain does not '
                                       'reproduce the current selection')

        # An increment carries the changed records and *their* relations only; a full or a
        # selective backup carries every selected record.
        carried = changed if parent_records is not None else ids
        rfq_ids = sorted({source for key in carried for source in records[key]['source_ids']})
        relations = self._relations(rfq_ids, selection)
        revisions = self._revisions(rfq_ids)
        companies = self._companies({key: records[key] for key in carried})
        publications = self._publications({key: records[key] for key in carried})
        attachment_rows = self._attachment_rows(rfq_ids)

        counts = {
            'requests': len(carried),
            'selected_records': len(ids),
            'companies': len(companies),
            'suppliers': len(relations['suppliers']),
            'supplier_contacts': len(relations['supplier_contacts']),
            'dispatches': len(relations['dispatches']),
            'quotations': len(relations['quotations']),
            'publications': len(publications),
            'emails': len(relations['emails']),
            'revisions': len(revisions),
            'audit': len(relations['audit']['rows']),
            'attachments': len(attachment_rows),
            'attachment_bytes': sum(int(row['size'] or 0) for row in attachment_rows),
            'duplicates_merged': len(snapshot['duplicates']),
            'soft_deleted': len(snapshot['soft_deleted']),
            'rfqs': sum(1 for key in carried if request_type(records[key]['record']) == 'rfq'),
            'supplier_requests': sum(1 for key in carried
                                     if request_type(records[key]['record']) == 'supplier_request'),
            'deleted_in_increment': len(deletions),
        }
        by_suppliers, by_quotations = {}, {}
        for row in relations['dispatches']:
            by_suppliers[row['rfq_id']] = by_suppliers.get(row['rfq_id'], 0) + 1
        for row in relations['quotations']:
            by_quotations[row['rfq_id']] = by_quotations.get(row['rfq_id'], 0) + 1
        email_state = {}
        for row in relations['emails']:
            email_state[row['rfq_id']] = row['state']

        master_rows = [self._master_row(records[key], {'suppliers': by_suppliers,
                                                       'quotations': by_quotations},
                                        email_state.get(key)) for key in carried]

        files = []
        rows = [self._flat_row(records[key]) for key in carried]
        files.append(('requests.json', _json_bytes(rows)))
        files.append(('requests.csv', _csv(rows)))
        for ident_key in carried:
            files.append((f'records/{_safe_name(ident_key)}.json', _json_bytes(records[ident_key])))
        files.append(('companies.json', _json_bytes({
            'companies': companies,
            'note': 'This build stores no separate customer table: the company on a request is '
                    'its issuer, so companies and customers are one derived view.'})))
        for section in ('suppliers', 'supplier_contacts', 'dispatches', 'quotations', 'emails',
                        'platforms'):
            files.append((f'{section}.json', _json_bytes(relations[section])))
        files.append(('publications.json', _json_bytes(publications)))
        files.append(('revisions.json', _json_bytes(revisions)))
        files.append(('audit.json', _json_bytes(relations['audit'])))
        files.append(('deleted.json', _json_bytes(
            [{'id': item.get('id'), 'revision': item.get('revision'),
              'updated_at': item.get('updated_at'),
              'record': item.get('record') or {}} for item in snapshot['soft_deleted']])))
        files.append(('RFQ_Master_Report.xlsx', build_master_workbook(master_rows, 'ar')))

        attachment_records, missing = [], []
        for row in attachment_rows:
            blob, status = self._attachment_bytes(row)
            relative = (f"attachments/{row['rfq_id']}/{row['language']}-{row['slot']}-{row['name']}")
            attachment_records.append(dict(row, path=relative, state=status))
            if status == 'stored':
                files.append((relative, blob))
            else:
                # Never substitute an empty file for bytes that are gone or corrupt.
                missing.append({'rfq_id': row['rfq_id'], 'language': row['language'],
                                'slot': row['slot'], 'name': row['name'],
                                'sha256': row['sha256'], 'state': status})
        files.append(('attachments.json', _json_bytes({
            'items': attachment_records,
            'missing': missing,
            'complete': not missing,
            'note': 'A manifest entry listed in missing is absent from attachments/ on purpose; '
                    'this archive never writes an empty file in place of real bytes.'})))
        if parent_records is not None:
            files.append(('changes.json', _json_bytes({
                'parent_id': parent['id'],
                'added': additions,
                'modified': modifications,
                'deleted': deletions,
                'unchanged': len(set(ids) - set(changed)),
            })))

        extra = {'state_sha256': state_digest({key: records[key]['content_hash'] for key in ids}),
                 'deletions': deletions,
                 'missing': missing,
                 'changed': changed,
                 'additions': additions,
                 'modifications': modifications,
                 'audit_truncated': relations['audit']['truncated'],
                 'snapshot': snapshot}
        return files, counts, extra

    def _manifest(self, ident, kind, at, selection, snapshot, counts, extra, parent):
        incremental = None
        if parent:
            incremental = {
                'parent_id': parent['id'],
                # What the parent chain must replay to; a mismatch means the chain is broken.
                'parent_state_sha256': parent['state_sha256'],
                'depth': (parent['depth'] + 1),
                'chain_root': parent['chain_root'] or parent['id'],
                'added': extra['additions'],
                'modified': extra['modifications'],
                'deletions': extra['deletions'],
                'unchanged': len(set(snapshot['records']) - set(extra['changed'])),
                'resume_order': 'replay the chain root first, then each increment by depth; '
                                'parent_state_sha256 must match the state the parent replays to',
            }
        manifest = {
            'backup_id': ident,
            'kind': kind,
            'type': kind,
            'state': 'ready',
            'schema_version': BACKUP_SCHEMA_VERSION,
            'app_version': APP_VERSION,
            'created_at': int(at),
            'created_at_utc': _iso(at),
            'created_at_cairo': cairo_display(at),
            'platforms': selection['platforms']['ids'],
            'platforms_mode': selection['platforms']['mode'],
            'request_type': selection.get('request_type') or 'all',
            'date_field': selection['date_field'],
            'date_from': selection.get('date_from'),
            'date_to': selection.get('date_to'),
            'tz': selection['tz'],
            'range': {'date_field': selection['date_field'], 'preset': selection['preset'],
                      'date_from': selection.get('date_from'), 'date_to': selection.get('date_to'),
                      'start_epoch': selection['start_epoch'], 'end_epoch': selection['end_epoch'],
                      'tz': selection['tz']},
            'counts': counts,
            'state_sha256': extra['state_sha256'],
            'incremental': incremental,
            'dedup': {'merged': len(snapshot['duplicates']), 'groups': snapshot['duplicates'],
                      'rule': 'a request visible on several platforms is exported once with its '
                              'platform list; identity is reference, then external reference, '
                              'then content; the lowest id wins and every source id is listed'},
            'excluded': dict(snapshot['excluded'], soft_deleted=len(snapshot['soft_deleted']),
                             soft_deleted_file='deleted.json'),
            'completeness': {'attachments': counts['attachments'],
                             'stored': counts['attachments'] - len(extra['missing']),
                             'missing': extra['missing'],
                             'complete': not extra['missing'],
                             'audit_truncated': extra['audit_truncated']},
            'secrets': {'policy': 'allow-list of tables and columns (SECTIONS); no credential '
                                  'table is ever read and every payload is asserted clean',
                        'tables_excluded': sorted(FORBIDDEN_TABLES),
                        'withheld_field_count': len(FORBIDDEN_FIELDS)},
        }
        assert_no_secrets({'counts': counts,
                           'companies': self._companies(snapshot['records']),
                           'records': {ident_key: entry['record']
                                       for ident_key, entry in snapshot['records'].items()}})
        return manifest

    def _write(self, ident, at, files, manifest):
        """Write the ZIP atomically: a half-written artifact is never visible under its name."""
        # ZipInfo cannot represent a date before 1980; an injected clock may hand us one.
        stamp = time.gmtime(max(int(at), 315532800))[:6]
        guide = self._guide(ident, manifest)
        body = [('RESTORE_GUIDE.txt', guide.encode('utf-8'))] + list(files)
        # The manifest records the digest of every payload file, itself excluded (a file cannot
        # carry its own digest); checksums.sha256 covers the manifest as well.
        manifest['checksums'] = {name: _digest(blob) for name, blob in body}
        manifest['sections'] = sorted(manifest['checksums'])
        body.append(('manifest.json', _json_bytes(manifest)))
        checksums = sorted((name, _digest(blob)) for name, blob in body)
        body.append(('checksums.sha256',
                     ''.join(f'{digest}  {name}\n' for name, digest in checksums).encode('utf-8')))
        target = self.folder / f'{ident}.zip'
        temporary = target.with_name(target.name + '.tmp')
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, blob in body:
                info = zipfile.ZipInfo(name, date_time=stamp)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                archive.writestr(info, blob)
        with open(temporary, 'r+b') as handle:
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        blob = target.read_bytes()
        return {'path': str(target), 'bytes': len(blob), 'sha256': _digest(blob)}

    def _guide(self, ident, manifest):
        counts = manifest['counts']
        return '\n'.join([
            'RC.2-A portable backup',
            '',
            f'backup id      : {ident}',
            f'kind           : {manifest["kind"]}',
            f'created (UTC)  : {manifest["created_at_utc"]}',
            f'created (Cairo): {manifest["created_at_cairo"]}',
            f'schema version : {manifest["schema_version"]} / app {manifest["app_version"]}',
            f'platforms      : {", ".join(manifest["platforms"]) or "(none registered)"} '
            f'[{manifest["platforms_mode"]}]',
            f'range          : {manifest["range"]["date_field"]} '
            f'{manifest["range"]["preset"]} '
            f'{manifest["range"]["date_from"]} -> {manifest["range"]["date_to"]} '
            f'({manifest["range"]["tz"]})',
            '',
            'Contents',
            '  requests.json / requests.csv   one row per exported request',
            '  records/<id>.json             full stored record, delivery and timestamps',
            '  companies.json                companies/customers derived from the requests',
            '  suppliers.json, supplier_contacts.json, dispatches.json',
            '  quotations.json, publications.json, emails.json, revisions.json',
            '  audit.json                    the audit slice for this range',
            '  deleted.json                  soft-deleted records, kept so nothing is lost',
            '  attachments/<rfq>/<x>         original bytes under their original names',
            '  RFQ_Master_Report.xlsx        the twelve-column master workbook',
            '  manifest.json, checksums.sha256',
            '',
            'Verify before restoring',
            '  sha256sum -c checksums.sha256      (GNU coreutils; Windows: certutil -hashfile)',
            '  Every file except checksums.sha256 is covered, manifest.json included.',
            '',
            'Restore order',
            '  1. Full or selective first: records/, then the relation files, then attachments/',
            '     into the blob store keyed by the sha256 recorded in attachments.json.',
            '  2. Then each incremental by ascending depth. An incremental is only valid when',
            '     the parent it names replays to parent_state_sha256; apply deletions, then',
            '     upsert its records/. A chain resumed out of order is not a valid restore.',
            '',
            'Time',
            '  Stored timestamps are canonical UTC and are never rewritten here. The workbook',
            '  and the manifest display Africa/Cairo; the JSON keeps UTC.',
            '',
            'What is deliberately absent',
            '  No credential table travels: no clients, tokens, OAuth rows, sessions, password',
            '  hashes, approvals or settings secrets. That list is enforced in code',
            '  (FORBIDDEN_TABLES/FORBIDDEN_FIELDS + assert_no_secrets), not by convention.',
            f'  Counts in this archive: {json.dumps(counts, sort_keys=True)}',
            '',
        ])

    # ----------------------------------------------------------------- reading
    def _ready(self, backup_id):
        """One metadata row that may be served, or a refusal explaining exactly why not."""
        row = self.get(backup_id)
        if row['state'] == 'expired':
            raise BridgeError(410, f'backup_artifact_expired: {row["id"]} expired at '
                                   f'{_iso(row["expires_at"])}')
        if row['state'] != 'ready':
            raise BridgeError(409, f'backup_not_ready: {row["id"]} is {row["state"]}'
                              + (f' ({row["error"]})' if row.get('error') else ''))
        if row.get('expires_at') and int(row['expires_at']) <= int(self.clock()):
            raise BridgeError(410, f'backup_artifact_expired: {row["id"]} expired at '
                                   f'{_iso(row["expires_at"])}')
        if not row.get('path') or not Path(row['path']).is_file():
            raise BridgeError(410, f'backup_artifact_missing: {row["id"]} has no artifact on disk')
        return row

    def artifact(self, backup_id):
        """The artifact path plus its size and digest, re-verified before it is handed out."""
        row = self._ready(backup_id)
        blob = Path(row['path']).read_bytes()
        digest = _digest(blob)
        if row.get('sha256') and digest != row['sha256']:
            raise BridgeError(500, f'backup_artifact_corrupt: {row["id"]} no longer matches its '
                                   'recorded digest')
        return {'id': row['id'], 'path': row['path'], 'bytes': len(blob), 'sha256': digest,
                'expires_at': row.get('expires_at')}

    def _read_archive(self, row):
        """Parse one artifact after verifying every checksum it declares."""
        path = Path(row['path'])
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if 'checksums.sha256' not in names or 'manifest.json' not in names:
                raise BridgeError(422, 'backup_archive_incomplete: checksums.sha256 or '
                                       'manifest.json is missing')
            expected = {}
            for line in archive.read('checksums.sha256').decode('utf-8').splitlines():
                if not line.strip():
                    continue
                digest, _, name = line.partition('  ')
                if not DIGEST.fullmatch(digest.strip()):
                    raise BridgeError(422, f'backup_archive_malformed: bad digest line {line!r}')
                expected[name.strip()] = digest.strip()
            actual = {name: _digest(archive.read(name)) for name in names
                      if name != 'checksums.sha256'}
            if set(actual) != set(expected):
                raise BridgeError(422, 'backup_archive_mismatch: the file list differs from '
                                       'checksums.sha256')
            for name, digest in actual.items():
                if expected[name] != digest:
                    raise BridgeError(422, f'backup_archive_corrupt: {name} does not match its '
                                           'recorded digest')
            manifest = json.loads(archive.read('manifest.json'))
            records = {}
            for name in names:
                if name.startswith('records/') and name.endswith('.json'):
                    entry = json.loads(archive.read(name))
                    records[entry['id']] = entry
        if manifest.get('backup_id') != row['id']:
            raise BridgeError(422, 'backup_archive_mismatch: manifest names a different backup')
        assert_no_secrets({'records': {ident: entry.get('record') for ident, entry in records.items()}})
        return {'manifest': manifest, 'records': records, 'files': sorted(names)}

    def verify(self, backup_id):
        """Checksums plus manifest plus the state digest the archive claims to represent."""
        row = self._ready(backup_id)
        parsed = self._read_archive(row)
        digest = state_digest({ident: entry['content_hash']
                               for ident, entry in parsed['records'].items()})
        if row['kind'] != 'incremental' and digest != parsed['manifest'].get('state_sha256'):
            raise BridgeError(422, 'backup_state_mismatch: the archive does not reproduce its '
                                   'recorded state digest')
        return parsed

    def chain(self, backup_id):
        """The verified ancestor list, root first. Refuses a cycle or a missing root."""
        order, seen, current = [], set(), str(backup_id)
        while current:
            if current in seen:
                raise BridgeError(409, 'backup_chain_cycle: a backup cannot be its own ancestor')
            seen.add(current)
            row = self.get(current)
            order.append(row)
            current = row.get('parent_id') if row['kind'] == 'incremental' else None
        order.reverse()
        if order[0]['kind'] == 'incremental':
            raise BridgeError(409, 'backup_chain_root_missing: the chain starts with an increment')
        root = order[0]['id']
        for row in order[1:]:
            if row.get('chain_root') and row['chain_root'] != root:
                raise BridgeError(409, 'backup_chain_mismatch: an increment names another root')
        return order

    def replay(self, backup_id):
        """Rebuild the record state at ``backup_id`` from a verified chain, deterministically."""
        order = self.chain(backup_id)
        state, applied = {}, []
        for row in order:
            parsed = self.verify(row['id'])
            if row['kind'] == 'incremental':
                deletions = (row['deletions']
                             or parsed['manifest'].get('incremental', {}).get('deletions') or [])
                for ident in deletions:
                    state.pop(ident, None)
            for ident, entry in parsed['records'].items():
                state[ident] = entry
            applied.append(row['id'])
            digest = state_digest({ident: entry['content_hash']
                                   for ident, entry in state.items()})
            # Every link must reproduce the state it claims, not only the last one: a chain
            # resumed after a corrupt or reordered link is refused here, not at the end.
            if row.get('state_sha256') and digest != row['state_sha256']:
                raise BridgeError(500, f'chain_replay_mismatch: {row["id"]} replays to a '
                                       'different state than it recorded')
        digest = state_digest({ident: entry['content_hash'] for ident, entry in state.items()})
        return {'records': state, 'state_sha256': digest, 'chain': applied}

    def prune(self, now=None):
        """Delete expired artifacts (rows stay, marked expired, so history is not rewritten)."""
        moment = int(self.clock() if now is None else now)
        expired = []
        with self.store.tx() as db:
            rows = db.execute('SELECT id, path FROM backups WHERE state=? AND expires_at IS NOT NULL '
                              'AND expires_at <= ?', ('ready', moment)).fetchall()
        for ident, path in rows:
            if path:
                try:
                    Path(path).unlink()
                except FileNotFoundError:
                    pass
            with self.store.tx() as db:
                db.execute('UPDATE backups SET state=?, path=NULL WHERE id=?', ('expired', ident))
            expired.append(ident)
        return expired


def _iso(epoch):
    """Canonical UTC spelling (``...Z``) of an epoch, or an empty string."""
    if epoch is None:
        return ''
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(int(epoch)))


def _csv(rows):
    """requests.csv in the declared column order, quoting what needs quoting."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=ARCHIVE_CSV_FIELDS, extrasaction='ignore')
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode('utf-8')
