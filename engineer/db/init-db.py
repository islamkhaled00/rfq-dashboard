#!/usr/bin/env python3
"""Initialise or verify the bridge SQLite store without starting the service.

    python3 db/init-db.py --schema-only --data-dir /srv/rfq-data
    python3 db/init-db.py --data-dir /srv/rfq-data          # via the application itself
    python3 db/init-db.py --check --data-dir /srv/rfq-data

`schema.sql` in this directory is a snapshot dumped from a live application instance at
build time. It is **not** an owner-gateway migration: the Cloudflare Worker + D1 schema and
`owner-gateway/migrations/` belong to the owner and are deliberately absent from this package.

Two modes exist because they answer two different questions:

* `--schema-only` uses only Python's bundled sqlite3 — no third-party imports, so it works
  before `pip install` has ever run. Idempotent: `CREATE TABLE IF NOT EXISTS` everywhere.
* the default mode imports the bridge and lets it create its own store, which is exactly
  what happens on a normal first start.

`--check` opens an existing store read-only and reports tables and integrity.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCHEMA = HERE / 'schema.sql'
EXPECTED_MIN_TABLES = 25


def apply_schema(database):
    statement = SCHEMA.read_text(encoding='utf-8')
    with sqlite3.connect(database) as db:
        db.executescript(statement)
    return describe(database)


def describe(database):
    db = sqlite3.connect(str(database))
    db.execute('PRAGMA query_only=ON')
    try:
        tables = db.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%' "
            "order by name").fetchall()
        integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
    finally:
        db.close()      # Windows locks the file while a connection object is alive
    return {'tables': [row[0] for row in tables], 'integrity': integrity}


def guarded_directory(candidate):
    path = Path(candidate).expanduser()
    try:
        path = path.resolve()
    except OSError:
        pass
    backend = (ROOT / 'app' / 'backend').resolve()
    if path == backend or backend in path.parents:
        raise SystemExit(f'error: the data directory must be outside app/backend: {path}')
    path.mkdir(parents=True, exist_ok=True)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--schema-only', action='store_true',
                        help='apply db/schema.sql with the stdlib only')
    parser.add_argument('--check', action='store_true', help='inspect an existing store, change nothing')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    data = guarded_directory(args.data_dir)
    database = data / 'rfq.sqlite3'

    if args.check:
        if not database.is_file():
            raise SystemExit(f'error: no store at {database}')
        info = describe(database)
        ok = info['integrity'] == 'ok' and len(info['tables']) >= EXPECTED_MIN_TABLES
    elif args.schema_only:
        if not SCHEMA.is_file():
            raise SystemExit(f'error: {SCHEMA} is missing')
        info = apply_schema(database)
        ok = info['integrity'] == 'ok' and len(info['tables']) >= EXPECTED_MIN_TABLES
    else:
        # Let the application create exactly the schema it expects. Requires the runtime
        # dependencies, which is the normal post-install path.
        sys.path.insert(0, str(ROOT / 'app' / 'backend'))
        from ai_bridge.server import create_app  # noqa: PLC0415 - deliberately late
        create_app(data, 8798, 'http://127.0.0.1:8788')
        info = describe(database)
        ok = info['integrity'] == 'ok' and len(info['tables']) >= EXPECTED_MIN_TABLES

    result = {'data_dir': str(data), 'database': str(database), 'mode':
              'check' if args.check else ('schema-only' if args.schema_only else 'application'),
              'tables': len(info['tables']), 'integrity': info['integrity'], 'ok': ok}
    if args.json:
        print(json.dumps({**result, 'table_names': info['tables']}, indent=2))
    else:
        print(f'database : {database}')
        print(f'tables   : {len(info["tables"])} (expected at least {EXPECTED_MIN_TABLES})')
        print(f'integrity: {info["integrity"]}')
        print(f'result   : {"ok" if ok else "MISMATCH"}')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
