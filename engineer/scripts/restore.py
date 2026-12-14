#!/usr/bin/env python3
"""Verify and restore a backup produced by scripts/backup.py. Standard library only.

    python3 scripts/restore.py --archive /srv/rfq-backups/rfq-backup-20261214T220000Z.zip \
                               --data-dir /srv/rfq-data-restored

The restore is real: every member is checked against the archive's own manifest, path
traversal is refused, and the restored database is opened and integrity-checked before the
command reports success. Nothing is merged: the target directory must be absent or empty
unless `--force` is given.

Stop the bridge before restoring into a live data directory. Restoring into a *new*
directory (a drill, or a migration) is safe while the bridge runs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import zipfile
from pathlib import Path, PurePosixPath

MANIFEST_NAME = 'manifest.json'


def unsafe(name):
    path = PurePosixPath(name)
    return (path.is_absolute() or '..' in path.parts or ':' in name.split('/')[0]
            or name.startswith('/'))


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--archive', required=True)
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--force', action='store_true',
                        help='restore into a non-empty directory')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    archive_path = Path(args.archive).expanduser().resolve()
    target = Path(args.data_dir).expanduser().resolve()
    if not archive_path.is_file():
        raise SystemExit(f'error: no archive at {archive_path}')
    if target.exists() and any(target.iterdir()) and not args.force:
        raise SystemExit(f'error: {target} is not empty (use --force to restore over it)')

    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        bad = [name for name in names if unsafe(name)]
        if bad:
            raise SystemExit(f'error: refusing unsafe archive members: {bad[:5]}')
        if MANIFEST_NAME not in names:
            raise SystemExit('error: archive has no manifest.json; not a RFQ Desk backup')
        manifest = json.loads(archive.read(MANIFEST_NAME).decode('utf-8'))
        entries = {entry['path']: entry for entry in manifest.get('files', [])}
        missing = sorted(set(entries) - set(names))
        if missing:
            raise SystemExit(f'error: archive is incomplete, missing {missing[:5]}')

        checked = 0
        for name, entry in entries.items():
            digest = hashlib.sha256(archive.read(name)).hexdigest()
            if digest != entry['sha256'] or len(archive.read(name)) != entry['bytes']:
                raise SystemExit(f'error: digest mismatch for {name}; archive is damaged')
            checked += 1

        target.mkdir(parents=True, exist_ok=True)
        for name in entries:
            relative = PurePosixPath(name)
            parts = list(relative.parts)
            if parts and parts[0] == 'data':
                parts = parts[1:]
            destination = target.joinpath(*parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as source, destination.open('wb') as sink:
                sink.write(source.read())

    try:
        os.chmod(target, 0o700)
    except OSError:
        pass

    database = target / 'rfq.sqlite3'
    if not database.is_file():
        raise SystemExit('error: archive contained no rfq.sqlite3')
    db = sqlite3.connect(str(database))
    try:
        db.execute('PRAGMA query_only=ON')
        integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
        tables = db.execute(
            "select count(*) from sqlite_master where type='table' "
            "and name not like 'sqlite_%'").fetchone()[0]
    finally:
        db.close()      # Windows locks the file while a connection object is alive
    if integrity != 'ok':
        raise SystemExit(f'error: restored store failed integrity check: {integrity}')
    if tables < 25:
        raise SystemExit(f'error: restored store has only {tables} tables; expected the full schema')

    result = {
        'archive': str(archive_path),
        'data_dir': str(target),
        'verified_members': checked,
        'tables': tables,
        'integrity': integrity,
        'owner_access_file': False,
        'next': 'start the bridge; it writes a fresh owner-access.html with a new single-use code',
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f'restored       : {target}')
        print(f'verified       : {checked} members, {tables} tables, integrity {integrity}')
        print('note           : owner-access.html is not restored; the bridge issues a new code')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
