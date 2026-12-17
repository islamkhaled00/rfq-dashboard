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

Two facts a chain restore needs travel with the view and are **not** dropped any more:

* **soft deletions.** ``deleted.json`` is the producer's evidence of every request that was
  soft-deleted at the moment the archive was taken; the increment's
  ``manifest.incremental.deletions`` is the subset that *changed state in this link*. Only the
  second is an instruction - applying the whole of ``deleted.json`` per increment would delete
  records the chain never deleted - so the view carries ``deletions.json``: one entry per id in
  ``manifest.incremental.deletions``, with the timestamp and revision the source recorded.
* **the archive's own record count**, from the manifest, so an archive that no selection could
  ever be planned from is refused before 46 seconds of extraction (``restore.preflight``).

Nothing is buffered whole: attachments are streamed from the extraction into the intake ZIP, and
``requests.json`` is generated record by record into a file that is then streamed in, so the
adapter's memory does not track the size of the archive.

It is deliberately *not* a new archive format: nothing here is stored or served. The bytes the
owner holds stay the RC.2-A artifact, unchanged; this is a view prepared for one restore call and
deleted when that call returns. An archive already in the intake layout is passed through
untouched, so the adapter can sit on the restore path without altering any existing behaviour.

**Encrypted owner archives are not unpacked here.** The owner's tool writes an AES-256-GCM
container (magic ``RFQBK01``) whose key deliberately lives outside the backup folder and outside
this process: a bridge that could decrypt an owner archive would be holding the owner's key
material, which is the one thing that format is designed to prevent. Such an archive is refused
by name, with the exact decryption step in the error and in ``docs/rc2/SCALE_SIMULATION.md``
(§ Restore contract, L3).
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

#: First bytes of an encrypted owner container (``owner_backup.MAGIC``). A plain ZIP never
#: starts with these, so the two are told apart by looking, not by trying and catching.
CONTAINER_MAGIC = b'RFQBK01\n'

#: The exact command that turns one encrypted owner archive into the plain ZIP this adapter
#: reads. It is the owner's own tool, run by the owner, with the owner's key: the bridge is not
#: in the loop, and no key material is ever handed to it.
DECRYPT_STEP = (
    'python -c "import sys;from pathlib import Path;sys.path.insert(0,\'tools/owner-backup\');'
    'import owner_backup as ob;ob.decrypt_file(Path(\'<archive>.zip.enc\'),'
    'Path(\'<archive>.zip\'),ob.load_key(Path(\'<owner-key>.json\')))"')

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
    'publications.json': "a *derived report* of each record's delivery list, and not the copy of "
                         "record: it falls back to reporting.reference when an entry has no "
                         "external id, so it is reported as not carried while the verbatim "
                         "delivery list travels inside each record entry and is what a restore "
                         "writes back. Nothing is republished",
    'platforms.json': 'the connector registry is operator configuration, not data',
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


def is_encrypted_container(path):
    """True when ``path`` is an AES-GCM owner container rather than a ZIP."""
    try:
        with open(path, 'rb') as handle:
            return handle.read(len(CONTAINER_MAGIC)) == CONTAINER_MAGIC
    except FileNotFoundError:
        raise BridgeError(404, f'restore_archive_missing: {path}') from None
    except OSError as failure:
        raise BridgeError(422, f'restore_invalid_archive: {failure}') from None


def encrypted_refusal(path):
    """The refusal for an encrypted container: what it is, and the exact step that opens it."""
    return BridgeError(
        422,
        f'restore_encrypted_archive: {Path(path).name} is an AES-256-GCM owner container '
        f'(magic {CONTAINER_MAGIC.decode("ascii").strip()}), not a ZIP, so the restore engine '
        f'cannot read it. The owner key is not available to the bridge and must not be. '
        f'Decrypt first, then restore the plain archive: {DECRYPT_STEP} '
        f'(docs/rc2/SCALE_SIMULATION.md, L3)')


def _manifest_of(path):
    """The archive's manifest, or a refusal. Never guesses at a missing member."""
    if is_encrypted_container(path):
        raise encrypted_refusal(path)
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
    if is_encrypted_container(source):
        raise encrypted_refusal(source)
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
    # Manifest-level refusals cost a manifest read instead of a full extraction: an archive whose
    # own counts say no selection could be planned from it, or that names a credential table, is
    # refused here rather than after 46 seconds of unzip and re-zip.
    restore_module.preflight(source, mode='any')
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


def _deletions_of(manifest, extracted):
    """The ids this archive deleted, with the timestamp and revision the source recorded.

    ``manifest.incremental.deletions`` is the instruction; ``deleted.json`` is the evidence that
    supplies when and at which revision the deletion happened (and is *not* itself the list -
    it holds every record soft-deleted at snapshot time, which is a different set).
    """
    incremental = manifest.get('incremental') if isinstance(manifest.get('incremental'),
                                                            dict) else {}
    ids = [str(value) for value in (incremental.get('deletions') or [])
           if isinstance(value, str) and value]
    evidence = {}
    deleted_file = extracted / 'deleted.json'
    if deleted_file.is_file():
        try:
            rows = json.loads(deleted_file.read_text(encoding='utf-8'))
        except (UnicodeError, ValueError):
            rows = []
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get('id'), str):
                evidence[row['id']] = row
    stamp = str(manifest.get('created_at_utc') or '')
    if not stamp and manifest.get('created_at'):
        try:
            stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                  time.gmtime(int(manifest['created_at'])))
        except (TypeError, ValueError, OSError):
            stamp = str(manifest.get('created_at'))[:64]
    deletions = []
    for ident in ids:
        row = evidence.get(ident) or {}
        deletions.append({'id': ident,
                          'deleted_at': str(row.get('updated_at') or stamp or '')[:64],
                          'revision': row.get('revision'),
                          'reason': 'soft_deleted_on_source'})
    return deletions, len(evidence)


def _add_stream(archive, arcname, path, stamp):
    """Add one file to the ZIP by streaming it, with a fixed timestamp."""
    info = zipfile.ZipInfo(arcname, date_time=stamp)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    with archive.open(info, 'w', force_zip64=True) as writer, open(path, 'rb') as reader:
        shutil.copyfileobj(reader, writer, 1024 * 1024)


def _add_bytes(archive, arcname, blob, stamp):
    info = zipfile.ZipInfo(arcname, date_time=stamp)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    archive.writestr(info, blob)


def _write_view(source, extracted, root, manifest, source_digest, source_size, digests):
    """Assemble the intake members from the verified portable ones, streaming the bulk."""
    extracted = Path(extracted)
    stamp = time.gmtime(max(int(manifest.get('created_at') or 0), 315532800))[:6]
    checksums = {}
    records_seen, refused = [], []

    # ``requests.json`` is generated one record at a time into a file, then streamed into the
    # ZIP: neither the record set nor the encoded string is held in memory here.
    requests_path = Path(root) / 'requests.json'
    stored = 0
    with open(requests_path, 'w', encoding='utf-8', newline='') as writer:
        writer.write('[')
        for name in sorted(digests):
            if not (name.startswith('records/') and name.endswith('.json')):
                continue
            entry = json.loads((extracted / name).read_text(encoding='utf-8'))
            record = entry.get('record') if isinstance(entry, dict) else None
            if not isinstance(record, dict) or not isinstance(record.get('id'), str):
                refused.append(name)
                continue
            item = {'id': entry['id'], 'record': record,
                    'revision': entry.get('revision'), 'status': entry.get('status'),
                    'updated_at': entry.get('updated_at'),
                    'platforms': entry.get('platforms') or [],
                    # Publication provenance travels verbatim: the per-platform external ids,
                    # urls, statuses and publish instants a restore used to lose. The derived
                    # ``publications.json`` report is *not* used because it falls back to
                    # ``reporting.reference`` for an entry with no external id.
                    'delivery': entry.get('delivery') or [],
                    'source_ids': entry.get('source_ids') or [entry['id']]}
            if stored:
                writer.write(',')
            writer.write(json.dumps(item, ensure_ascii=False, sort_keys=True))
            stored += 1
            records_seen.append(entry['id'])
        writer.write(']')

    payloads = {}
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
        payloads[f'relations/{table}.json'] = json.dumps(
            rows, ensure_ascii=False, sort_keys=True).encode('utf-8')

    deletions, soft_deleted_in_archive = _deletions_of(manifest, extracted)
    if deletions:
        payloads['deletions.json'] = json.dumps(deletions, ensure_ascii=False,
                                                sort_keys=True).encode('utf-8')

    view = dict(manifest)
    view['source'] = {'sha256': source_digest, 'bytes': source_size,
                      'backup_id': manifest.get('backup_id'), 'kind': manifest.get('kind'),
                      'schema_version': manifest.get('schema_version'),
                      'created_at': manifest.get('created_at')}
    view['layout'] = 'rc2a-portable'
    view['note'] = _PORTABLE_INTAKE_NOTE
    if deletions:
        # The engine reads the ids from here as well; both spellings of the same fact travel.
        view['deletions'] = [item['id'] for item in deletions]
    payloads['manifest.json'] = json.dumps(view, ensure_ascii=False,
                                           sort_keys=True).encode('utf-8')

    target = Path(root) / 'intake.zip'
    temporary = target.with_name(target.name + '.tmp')
    with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
        _add_stream(archive, 'requests.json', requests_path, stamp)
        checksums['requests.json'] = sha256_file(requests_path)
        for name in sorted(payloads):
            _add_bytes(archive, name, payloads[name], stamp)
            checksums[name] = hashlib.sha256(payloads[name]).hexdigest()
        for name in sorted(digests):
            if name.startswith(('attachments/', 'blobs/')) and not name.endswith('.json'):
                _add_stream(archive, name, extracted / name, stamp)
                # The extraction already hashed these bytes; hashing the copy again would be a
                # second read of every attachment for no new information.
                checksums[name] = digests[name]
        ordered = sorted(checksums)
        _add_bytes(archive, 'checksums.sha256',
                   ''.join(f'{checksums[name]}  {name}\n' for name in ordered).encode('utf-8'),
                   stamp)
    with open(temporary, 'r+b') as handle:
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)
    shutil.rmtree(extracted, ignore_errors=True)
    requests_path.unlink(missing_ok=True)

    report = {
        'layout': 'rc2a-portable', 'converted': True,
        'source': view['source'],
        'derived_sha256': sha256_file(target),
        'requests': stored, 'records': len(records_seen), 'refused_records': refused,
        'relations': {table: len(rows) for table, rows in sorted(relations.items())},
        'attachments': len([name for name in digests
                            if name.startswith(('attachments/', 'blobs/'))
                            and not name.endswith('.json')]),
        'deletions': {'count': len(deletions), 'ids': [item['id'] for item in deletions][:200],
                      'carried': bool(deletions),
                      'source': 'manifest.incremental.deletions (timestamps from deleted.json)'
                                if deletions else None,
                      'soft_deleted_in_archive': soft_deleted_in_archive},
        'not_carried': {name: reason for name, reason in sorted(NOT_CARRIED.items())
                        if any(member == name or member.startswith(name.rstrip('.json') + '/')
                               for member in digests)},
        'incremental': manifest.get('incremental'),
        'note': _PORTABLE_INTAKE_NOTE,
    }
    if report['incremental']:
        report['warning'] = (
            'this is an incremental archive: it carries only what changed since its parent. '
            'A complete restore replays the chain from its root, in ascending depth; each link '
            "writes its records, then applies its own deletions (soft: collection='deleted'), "
            'so a record re-added by a later link wins.')
    return Prepared(target, source, report['derived_sha256'], target.stat().st_size,
                    True, report, workdir=root)
