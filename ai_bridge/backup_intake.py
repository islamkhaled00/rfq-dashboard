"""Bridge an RC.2-A portable archive into the RC.2-C restore intake.

Two readers grew up separately and neither of them is wrong:

* **RC.2-A** (:mod:`ai_bridge.backup`) writes the owner's artifact: one file per section
  (``suppliers.json`` is a *list*, ``records/<id>.json`` holds the full record, plus a workbook,
  an audit slice and a restore guide), every byte covered by ``checksums.sha256``.
* **RC.2-C** (:mod:`ai_bridge.restore`) reads a stricter *intake* shape: ``requests.json`` as
  ``[{id, record}]`` items, relations either as one table map or as ``relations/<table>.json``
  lists, and nothing else ending in ``.json``.

Handing the first to the second used to fail with ``restore_malformed_json`` - the archive was
integrity-checked, then thrown away on a shape difference. That is the same class of defect as a
job archive with no ``checksums.sha256``: the producer and the consumer disagreed, and the
operator found out at restore time.

This module is the missing adapter, and it changes neither side. A portable archive is verified
with the engine's own extraction guards and against its own ``checksums.sha256``, then re-shaped
into the intake layout in a throw-away directory. What it cannot represent is named rather than
dropped silently: the caller gets the list of members that were not carried and why.

It is deliberately *not* a new archive format: nothing here is stored or served. The bytes the
owner holds stay the RC.2-A artifact, unchanged; this is a view prepared for one restore call and
deleted when that call returns. An archive already in the intake layout is passed through
untouched, so the adapter can sit on the restore path without altering any existing behaviour.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

from . import restore as restore_module
from .store import BridgeError

#: Manifest keys only the portable producer writes. Their presence is what identifies the
#: layout; a guessed heuristic on member names would misread a hand-built archive.
PORTABLE_MARKERS = ('backup_id', 'sections')

#: Relations the restore engine can write, and where the portable archive keeps each one.
RELATION_SOURCES = {
    'suppliers': ('suppliers.json', None),
    'supplier_contacts': ('supplier_contacts.json', None),
    'dispatches': ('dispatches.json', None),
    'quotations': ('quotations.json', None),
    'emails': ('emails.json', None),
    'attachments': ('attachments.json', 'items'),
}

#: Portable members that are deliberately not carried into intake, with the reason.
NOT_CARRIED = {
    'companies.json': 'a derived view of the exported requests; the engine re-derives nothing '
                      'from it and the records carry the company themselves',
    'audit.json': 'the source installation\'s audit slice; the destination keeps its own audit '
                  'and never imports another one',
    'revisions.json': 'draft version history is owned by the destination installation',
    'publications.json': 'external publication ids travel inside each record\'s reporting '
                         'metadata; nothing is republished',
    'platforms.json': 'the connector registry is operator configuration, not data',
    'deleted.json': 'soft-deleted requests are not restored as live rows',
    'RFQ_Master_Report.xlsx': 'the human-readable workbook; it is not restored as data',
    'RESTORE_GUIDE.txt': 'a document for the operator, not a payload',
    'requests.csv': 'the same rows as requests.json, flattened for a spreadsheet',
}

_PORTABLE_INTAKE_NOTE = (
    'Prepared for one restore call from an RC.2-A portable archive. The original artifact is '
    'unchanged and remains the copy of record; this file is deleted when the call returns.')


def sha256_file(path, chunk=1024 * 1024):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _manifest_of(path):
    """The archive's manifest, or a refusal. Never guesses at a missing member."""
    try:
        with zipfile.ZipFile(path) as archive:
            raw = archive.read('manifest.json')
    except KeyError:
        raise BridgeError(422, 'restore_manifest_missing: manifest.json is absent') from None
    except (zipfile.BadZipFile, OSError) as failure:
        raise BridgeError(422, f'restore_invalid_archive: {failure}') from None
    try:
        manifest = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError) as failure:
        raise BridgeError(422, f'restore_malformed_json: manifest.json: {failure}') from None
    if not isinstance(manifest, dict):
        raise BridgeError(422, 'restore_manifest_missing: manifest.json is not an object')
    return manifest


def layout_of(path):
    """``portable`` for an RC.2-A artifact, ``intake`` for anything the engine already reads."""
    manifest = _manifest_of(path)
    if any(marker in manifest for marker in PORTABLE_MARKERS):
        return 'portable'
    return 'intake'


class Prepared:
    """One archive ready for the engine, plus what had to be done to make it so.

    Used as a context manager so the temporary intake copy cannot outlive the call that needed
    it. ``converted`` is False when the archive was already in the intake layout, in which case
    ``path`` is the caller's own file and nothing was written.
    """

    def __init__(self, path, source, sha256, size, converted, report, workdir=None):
        self.path = Path(path)
        self.source = Path(source)
        self.sha256 = sha256
        self.bytes = size
        self.converted = converted
        self.report = report
        self._workdir = Path(workdir) if workdir else None

    @property
    def source_sha256(self):
        return self.report.get('source', {}).get('sha256') or self.sha256

    def close(self):
        if self._workdir is not None:
            shutil.rmtree(self._workdir, ignore_errors=True)
            self._workdir = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
        return False


def prepare(path, workdir=None):
    """Return a :class:`Prepared` view of ``path`` for the restore engine.

    An archive already in the intake layout is returned as-is (no copy, no conversion). An
    RC.2-A portable archive is verified, then re-shaped into a temporary directory under
    ``workdir`` (the caller's data directory, so nothing lands outside it).
    """
    source = Path(path)
    if not source.is_file():
        raise BridgeError(404, f'restore_archive_missing: {path}')
    size = source.stat().st_size
    digest = sha256_file(source)
    layout = layout_of(source)
    if layout != 'portable':
        return Prepared(source, source, digest, size, False, {'layout': 'intake',
                                                             'converted': False})
    return _convert(source, workdir)


def _convert(source, workdir):
    """Verify a portable archive and re-shape it into the intake layout."""
    size = source.stat().st_size
    digest = sha256_file(source)
    root = Path(tempfile.mkdtemp(prefix='rc2a-intake-', dir=str(workdir) if workdir else None))
    extracted = root / 'source'
    try:
        digests, _ = restore_module.extract_archive(source, extracted)
        if 'checksums.sha256' not in digests:
            raise BridgeError(422, 'restore_checksums_missing: checksums.sha256 is absent')
        checksums = restore_module.parse_checksums(
            (extracted / 'checksums.sha256').read_text(encoding='utf-8', errors='replace'))
        actual = {name: value for name, value in digests.items() if name != 'checksums.sha256'}
        unlisted = sorted(set(actual) - set(checksums))
        if unlisted:
            raise BridgeError(409, 'restore_checksum_missing: ' + ', '.join(unlisted[:3])
                              + ' is not covered by checksums.sha256')
        absent = sorted(set(checksums) - set(actual))
        if absent:
            raise BridgeError(409, 'restore_archive_incomplete: checksums.sha256 lists '
                              + ', '.join(absent[:3]) + ', which is not in the archive')
        for name, value in actual.items():
            if checksums[name] != value:
                raise BridgeError(409, f'restore_checksum_mismatch: {name}: archive '
                                       f'{value[:12]} != recorded {checksums[name][:12]}')
        # The engine refuses a raw database dump by name; so does the adapter, before it copies
        # anything a restore could import credential rows from.
        for name in actual:
            if name.lower().endswith(('.sqlite3', '.sqlite', '.db')):
                raise BridgeError(403, 'restore_refused_database_dump: '
                                  + name + ': a raw database copy cannot be restored safely')
        manifest = json.loads((extracted / 'manifest.json').read_text(encoding='utf-8'))
        return _write_view(source, extracted, root, manifest, digest, size, actual)
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise


def _write_view(source, extracted, root, manifest, source_digest, source_size, digests):
    """Assemble the intake members from the verified portable ones."""
    requests, records_seen, refused = [], [], []
    for name in sorted(digests):
        if not (name.startswith('records/') and name.endswith('.json')):
            continue
        entry = json.loads((extracted / name).read_text(encoding='utf-8'))
        record = entry.get('record') if isinstance(entry, dict) else None
        if not isinstance(record, dict) or not isinstance(record.get('id'), str):
            refused.append(name)
            continue
        requests.append({'id': entry['id'], 'record': record,
                         'revision': entry.get('revision'), 'status': entry.get('status'),
                         'updated_at': entry.get('updated_at'),
                         'platforms': entry.get('platforms') or [],
                         'source_ids': entry.get('source_ids') or [entry['id']]})
        records_seen.append(entry['id'])
    requests.sort(key=lambda item: item['id'])

    body = {}
    relations = {}
    for table, (member, key) in RELATION_SOURCES.items():
        path = extracted / member
        if not path.is_file():
            continue
        payload = json.loads(path.read_text(encoding='utf-8'))
        rows = payload.get(key) if (key and isinstance(payload, dict)) else payload
        if not isinstance(rows, list):
            raise BridgeError(422, f'restore_malformed_json: {member} is not a row list')
        relations[table] = rows
        body[f'relations/{table}.json'] = json.dumps(rows, ensure_ascii=False,
                                                     sort_keys=True).encode('utf-8')

    for name in sorted(digests):
        if name.startswith(('attachments/', 'blobs/')) and not name.endswith('.json'):
            body[name] = (extracted / name).read_bytes()

    view = dict(manifest)
    view['source'] = {'sha256': source_digest, 'bytes': source_size,
                      'backup_id': manifest.get('backup_id'), 'kind': manifest.get('kind'),
                      'schema_version': manifest.get('schema_version'),
                      'created_at': manifest.get('created_at')}
    view['layout'] = 'rc2a-portable'
    view['note'] = _PORTABLE_INTAKE_NOTE
    body['requests.json'] = json.dumps(requests, ensure_ascii=False,
                                       sort_keys=True).encode('utf-8')
    body['manifest.json'] = json.dumps(view, ensure_ascii=False, sort_keys=True).encode('utf-8')

    stamp = time.gmtime(max(int(manifest.get('created_at') or 0), 315532800))[:6]
    target = Path(root) / 'intake.zip'
    temporary = target.with_name(target.name + '.tmp')
    checksums = sorted((name, hashlib.sha256(blob).hexdigest()) for name, blob in body.items())
    with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(body):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, body[name])
        archive.writestr('checksums.sha256',
                         ''.join(f'{value}  {name}\n' for name, value in checksums))
    with open(temporary, 'r+b') as handle:
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)
    shutil.rmtree(extracted, ignore_errors=True)

    report = {
        'layout': 'rc2a-portable', 'converted': True,
        'source': view['source'],
        'derived_sha256': sha256_file(target),
        'requests': len(requests), 'records': len(records_seen), 'refused_records': refused,
        'relations': {table: len(rows) for table, rows in sorted(relations.items())},
        'attachments': len([name for name in body if name.startswith(('attachments/',
                                                                    'blobs/'))]),
        'not_carried': {name: reason for name, reason in sorted(NOT_CARRIED.items())
                        if any(member == name or member.startswith(name.rstrip('.json') + '/')
                               for member in digests)},
        'incremental': manifest.get('incremental'),
        'note': _PORTABLE_INTAKE_NOTE,
    }
    if report['incremental']:
        report['warning'] = (
            'this is an incremental archive: it carries only what changed since its parent. '
            'A complete restore replays the chain from its root, in ascending depth, applying '
            'each increment\'s deletions before its records.')
    return Prepared(target, source, report['derived_sha256'], target.stat().st_size,
                    True, report, workdir=root)
