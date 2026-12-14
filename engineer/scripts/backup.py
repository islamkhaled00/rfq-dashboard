#!/usr/bin/env python3
"""Consistent backup of the bridge data directory. Standard library only.

    python3 scripts/backup.py --data-dir /srv/rfq-data
    python3 scripts/backup.py --data-dir /srv/rfq-data --out /srv/rfq-backups

What is copied:

* `rfq.sqlite3` — through SQLite's own backup API, which produces a consistent snapshot even
  while the bridge is running (no file copy of a live database, no torn pages);
* `blobs/` — the content-addressed attachment store, byte for byte;
* `manifest.json` — per-file size and SHA-256, table count and a timestamp.

What is deliberately **not** copied: `owner-access.html`. It holds a live single-use owner
bootstrap code and expires in minutes; the bridge writes a fresh one on the next start.

The archive contains the credential and audit tables (hashed values only, no raw secrets).
Treat it as sensitive: the file is written with mode 600 on POSIX, and it belongs on the
engineer's own storage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

SKIP_NAMES = {'owner-access.html'}
ARCHIVE_PREFIX = 'data/'
MANIFEST_NAME = 'manifest.json'


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot_database(source, target):
    """SQLite backup API: consistent even while the bridge has the database open."""
    origin = sqlite3.connect(str(source))
    try:
        origin.execute('PRAGMA query_only=ON')
        copy = sqlite3.connect(str(target))
        try:
            origin.backup(copy)
            tables = copy.execute(
                "select count(*) from sqlite_master where type='table' "
                "and name not like 'sqlite_%'").fetchone()[0]
            integrity = copy.execute('PRAGMA integrity_check').fetchone()[0]
        finally:
            copy.close()
    finally:
        origin.close()
    return tables, integrity


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--out', default='backups')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    data = Path(args.data_dir).expanduser().resolve()
    if not (data / 'rfq.sqlite3').is_file():
        raise SystemExit(f'error: no store at {data / "rfq.sqlite3"}')
    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    archive_path = out / f'rfq-backup-{stamp}.zip'

    files = []
    with tempfile.TemporaryDirectory(prefix='rfq-backup-') as scratch:
        snapshot = Path(scratch) / 'rfq.sqlite3'
        tables, integrity = snapshot_database(data / 'rfq.sqlite3', snapshot)
        if integrity != 'ok':
            raise SystemExit(f'error: refusing to archive a corrupt store (integrity {integrity})')
        files.append((ARCHIVE_PREFIX + 'rfq.sqlite3', snapshot, snapshot.stat().st_size))
        blobs = data / 'blobs'
        if blobs.is_dir():
            for path in sorted(blobs.rglob('*')):
                if path.is_file():
                    files.append((ARCHIVE_PREFIX + path.relative_to(data).as_posix(), path,
                                  path.stat().st_size))

        entries = []
        for name, path, size in files:
            entries.append({'path': name, 'bytes': size, 'sha256': sha256_file(path)})
        manifest = {
            'format': 'rfq-desk-backup/1',
            'created_at': datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            'source': str(data),
            'tables': tables,
            'files': entries,
            'excluded': sorted(SKIP_NAMES),
            'note': 'Contains hashed credential rows and audit data; storage must stay with the '
                    'engineer. owner-access.html is intentionally absent: the bridge regenerates '
                    'a fresh single-use code on the next start.',
        }
        with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2) + '\n')
            for name, path, _ in files:
                archive.write(path, name)

    try:
        os.chmod(archive_path, 0o600)
    except OSError:
        pass
    digest = sha256_file(archive_path)
    result = {
        'archive': str(archive_path),
        'bytes': archive_path.stat().st_size,
        'sha256': digest,
        'files': len(entries) + 1,
        'tables': tables,
        'integrity': integrity,
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f'backup written : {result["archive"]}')
        print(f'size / sha256  : {result["bytes"]} bytes  {digest}')
        print(f'contents       : {result["files"]} files, {tables} tables, integrity {integrity}')
        print('store this archive on the engineer side; it contains credential rows (hashed)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
