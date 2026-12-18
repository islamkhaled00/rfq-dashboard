"""Attachment byte store: content-addressed blobs with a strict, explicit contract.

Only the SHA-256 of a payload ever becomes a path component, so a hostile filename can never
escape the data directory. Filenames are validated instead of silently rewritten, oversize
payloads are refused, and every read recomputes the digest of the bytes it returns.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from .store import BridgeError

MAX_BYTES = 10 * 1024 * 1024
SLOTS = (0, 1, 2)
LANGUAGES = ('ar', 'en')
#: A supplier request carries one flat, *ordered* attachment list and no document language, so
#: its items are stored under their own namespace: the register tag ``sr`` as the language and
#: the item's position in the record's own list as the slot. The tag is a namespace, not a
#: language claim - an RFQ's ``ar``/``en`` slots are untouched, and the two can never collide.
SUPPLIER_LANGUAGE = 'sr'
#: The bound is ``central.MAX_SUPPLIER_ATTACHMENTS``; it is repeated here because the byte store
#: must refuse an out-of-range ordinal before the record layer is reached, and a test asserts the
#: two numbers agree so they cannot drift.
SUPPLIER_SLOTS = tuple(range(20))
RESERVED = {'CON', 'PRN', 'AUX', 'NUL', 'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7',
            'COM8', 'COM9', 'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9'}
UNSAFE = re.compile(r'[<>:"|?*\x00-\x1f]')
DIGEST = re.compile(r'[a-f0-9]{64}')


def stamp():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def validate_name(name):
    """Reject anything that is not a single plain filename; never rewrite it silently."""
    if not isinstance(name, str) or not name.strip():
        raise BridgeError(422, 'attachment_name_required')
    if len(name) > 256:
        raise BridgeError(422, 'attachment_name_too_long')
    if any(char in name for char in ('/', '\\')) or '..' in name:
        raise BridgeError(422, 'unsafe_attachment_name: path separators or traversal')
    if UNSAFE.search(name):
        raise BridgeError(422, 'unsafe_attachment_name: reserved characters')
    if name != name.strip() or name.endswith('.'):
        raise BridgeError(422, 'unsafe_attachment_name: leading/trailing whitespace or dot')
    if name.startswith('.'):
        raise BridgeError(422, 'unsafe_attachment_name: hidden file')
    if name.split('.')[0].upper() in RESERVED:
        raise BridgeError(422, 'unsafe_attachment_name: reserved device name')
    return name


def validate_type(content_type):
    value = 'application/octet-stream' if content_type is None else content_type
    if not isinstance(value, str) or not value or len(value) > 256 or UNSAFE.search(value):
        raise BridgeError(422, 'invalid_content_type')
    return value


def slots_for(language):
    """The ordinals one language namespace accepts: three document slots, or an ordered list."""
    return SUPPLIER_SLOTS if language == SUPPLIER_LANGUAGE else SLOTS


def valid_key(language, slot):
    """Is ``(language, slot)`` a key this build stores bytes under?

    One predicate for both registers, so the byte store, the restore engine and the archive
    reader cannot disagree about which rows are addressable.
    """
    return (isinstance(language, str)
            and language in LANGUAGES + (SUPPLIER_LANGUAGE,)
            and type(slot) is int
            and slot in slots_for(language))


def check_key(language, slot):
    """Refuse a key this build cannot store, by the name of the part that is wrong."""
    if not isinstance(language, str) or language not in LANGUAGES + (SUPPLIER_LANGUAGE,):
        raise BridgeError(422, 'invalid_language')
    if type(slot) is not int or slot not in slots_for(language):
        raise BridgeError(422, 'invalid_slot')
    return language, slot


class Attachments:
    def __init__(self, store):
        self.store = store
        self.root = store.directory / 'blobs'
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS attachments ('
                       'rfq_id TEXT, language TEXT, slot INTEGER, name TEXT, size INTEGER, '
                       'type TEXT, sha256 TEXT, created_at TEXT, PRIMARY KEY (rfq_id, language, slot))')

    # --- paths -----------------------------------------------------------------
    def path_for(self, digest):
        if not DIGEST.fullmatch(digest or ''):
            raise BridgeError(422, 'invalid_sha256')
        return self.root / digest[:2] / digest

    def _write_blob(self, digest, blob):
        target = self.path_for(digest)
        if target.is_file() and target.stat().st_size == len(blob):
            return target
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = target.with_name(target.name + '.tmp')
        with open(temp, 'wb') as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
        return target

    # --- operations ------------------------------------------------------------
    def save(self, rfq_id, language, slot, name, blob, content_type=None, expected_sha256=None):
        if not isinstance(rfq_id, str) or not rfq_id or len(rfq_id) > 64:
            raise BridgeError(422, 'invalid_rfq_id')
        check_key(language, slot)
        name = validate_name(name)
        content_type = validate_type(content_type)
        if not isinstance(blob, (bytes, bytearray)):
            raise BridgeError(422, 'invalid_payload')
        blob = bytes(blob)
        if not blob:
            raise BridgeError(422, 'empty_payload')
        if len(blob) > MAX_BYTES:
            raise BridgeError(413, f'payload_too_large: {len(blob)} > {MAX_BYTES}')
        digest = hashlib.sha256(blob).hexdigest()
        if expected_sha256 and expected_sha256 != digest:
            raise BridgeError(422, 'sha256_mismatch')
        self._write_blob(digest, blob)
        with self.store.tx() as db:
            db.execute('INSERT INTO attachments VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(rfq_id,language,slot) '
                       'DO UPDATE SET name=excluded.name, size=excluded.size, type=excluded.type, '
                       'sha256=excluded.sha256, created_at=excluded.created_at',
                       (rfq_id, language, slot, name, len(blob), content_type, digest, stamp()))
        return self.get(rfq_id, language, slot)

    def commit_stream(self, rfq_id, language, slot, name, temp_path, size, digest,
                      content_type=None, ceiling=None):
        """Finish a streamed upload: validate, move the temp file into place, then record it.

        The temp file is written and fsynced by the caller (transfers.Transfers.receive); this
        method only renames it under its digest, so a partial transfer can never be published.
        """
        if not isinstance(rfq_id, str) or not rfq_id or len(rfq_id) > 64:
            raise BridgeError(422, 'invalid_rfq_id')
        check_key(language, slot)
        name = validate_name(name)
        content_type = validate_type(content_type)
        if not DIGEST.fullmatch(digest or ''):
            raise BridgeError(422, 'invalid_sha256')
        size = int(size)
        if size <= 0:
            raise BridgeError(422, 'empty_payload')
        if size > (ceiling or MAX_BYTES):
            raise BridgeError(413, f'payload_too_large: {size} > {ceiling or MAX_BYTES}')
        target = self.path_for(digest)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.is_file() and target.stat().st_size == size:
            os.unlink(temp_path)
        else:
            os.replace(temp_path, target)
        with self.store.tx() as db:
            db.execute('INSERT INTO attachments VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(rfq_id,language,slot) '
                       'DO UPDATE SET name=excluded.name, size=excluded.size, type=excluded.type, '
                       'sha256=excluded.sha256, created_at=excluded.created_at',
                       (rfq_id, language, slot, name, size, content_type, digest, stamp()))
        return self.get(rfq_id, language, slot)

    def blob_path(self, record):
        """Path of the stored bytes for an existing record, verified for presence only."""
        path = self.path_for(record['sha256'])
        if not path.is_file():
            raise BridgeError(410, 'attachment_bytes_missing')
        if path.stat().st_size != record['size']:
            raise BridgeError(500, 'attachment_corrupt: stored size does not match the record')
        return path

    def get(self, rfq_id, language, slot):
        with self.store.tx() as db:
            row = db.execute('SELECT rfq_id,language,slot,name,size,type,sha256,created_at FROM attachments '
                             'WHERE rfq_id=? AND language=? AND slot=?', (rfq_id, language, slot)).fetchone()
        if not row:
            raise BridgeError(404, 'attachment_not_found')
        return dict(rfq_id=row[0], language=row[1], slot=row[2], name=row[3], size=row[4],
                    type=row[5], sha256=row[6], created_at=row[7])

    def read(self, rfq_id, language, slot):
        record = self.get(rfq_id, language, slot)
        path = self.path_for(record['sha256'])
        if not path.is_file():
            raise BridgeError(410, 'attachment_bytes_missing')
        blob = path.read_bytes()
        if hashlib.sha256(blob).hexdigest() != record['sha256'] or len(blob) != record['size']:
            raise BridgeError(500, 'attachment_corrupt: stored bytes do not match their digest')
        return record, blob

    def verify(self, rfq_id, language, slot):
        """Check that the stored bytes still hash to the recorded digest, without returning them.

        A publication approval names an attachment set by name and digest; this is what makes
        "the bytes behind that digest are still the approved ones" a checked fact rather than an
        assumption, and it refuses (410/500) before any connector is called.
        """
        record = self.get(rfq_id, language, slot)
        path = self.path_for(record['sha256'])
        if not path.is_file():
            raise BridgeError(410, 'attachment_bytes_missing')
        digest, size = hashlib.sha256(), 0
        with open(path, 'rb') as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(chunk)
                size += len(chunk)
        if size != record['size'] or digest.hexdigest() != record['sha256']:
            raise BridgeError(500, 'attachment_corrupt: stored bytes do not match their digest')
        return record

    def delete(self, rfq_id, language, slot):
        """Remove the metadata row and, if nothing else references it, the stored bytes."""
        record = self.get(rfq_id, language, slot)
        with self.store.tx() as db:
            db.execute('DELETE FROM attachments WHERE rfq_id=? AND language=? AND slot=?',
                       (rfq_id, language, slot))
            still = db.execute('SELECT 1 FROM attachments WHERE sha256=?', (record['sha256'],)).fetchone()
        if not still:
            try:
                self.path_for(record['sha256']).unlink()
            except FileNotFoundError:
                pass
        return {'deleted': record, 'bytes_removed': True}

    def list(self, rfq_id):
        with self.store.tx() as db:
            rows = db.execute('SELECT rfq_id,language,slot,name,size,type,sha256,created_at FROM attachments '
                              'WHERE rfq_id=? ORDER BY language, slot', (rfq_id,)).fetchall()
        return [dict(rfq_id=row[0], language=row[1], slot=row[2], name=row[3], size=row[4],
                     type=row[5], sha256=row[6], created_at=row[7]) for row in rows]

    def all(self):
        with self.store.tx() as db:
            rows = db.execute('SELECT rfq_id,language,slot,name,size,type,sha256,created_at FROM attachments '
                              'ORDER BY rfq_id, language, slot').fetchall()
        return [dict(rfq_id=row[0], language=row[1], slot=row[2], name=row[3], size=row[4],
                     type=row[5], sha256=row[6], created_at=row[7]) for row in rows]

    def archive_entries(self):
        """Relative archive paths plus the bytes, so a ZIP never carries an absolute path."""
        entries = []
        for record in self.all():
            path = self.path_for(record['sha256'])
            if not path.is_file():
                entries.append({'record': record, 'path': None, 'bytes': None})
                continue
            relative = f"attachments/{record['rfq_id']}/{record['language']}-{record['slot']}-{record['name']}"
            entries.append({'record': record, 'path': relative, 'bytes': path.read_bytes()})
        return entries
