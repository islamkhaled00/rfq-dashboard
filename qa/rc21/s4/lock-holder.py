#!/usr/bin/env python3
"""Hold the bridge's SQLite write lock for a fixed time, to test one failure mode by itself.

Every ``Store.tx()`` in this codebase opens with ``BEGIN IMMEDIATE``, so a status read takes the
*write* lock. ``sqlite3.connect(path, timeout=10)`` means a reader that cannot get that lock
raises ``sqlite3.OperationalError: database is locked`` after ten seconds - and nothing in the
bridge maps that exception to a refusal, so it surfaces as an HTTP 500.

This script provides the one input that experiment needs: a write transaction held for N seconds
in a separate connection, exactly as a slow writer (a long archive pass, a snapshot, an antivirus
scanner holding the file) would.

    <pkg>/.venv/Scripts/python.exe qa/rc21/s4/lock-holder.py --db <data-dir>/rfq.sqlite3 \\
        --seconds 14
"""
from __future__ import annotations

import argparse
import sqlite3
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--db', required=True)
    parser.add_argument('--seconds', type=float, default=12.0)
    parser.add_argument('--statement', default='UPDATE settings SET value=value WHERE key=?')
    args = parser.parse_args()

    connection = sqlite3.connect(args.db, timeout=10, isolation_level=None)
    connection.execute('BEGIN IMMEDIATE')
    started = time.time()
    print(f'lock held from {time.strftime("%H:%M:%S")} for {args.seconds}s', flush=True)
    try:
        connection.execute('SELECT COUNT(*) FROM backup_jobs').fetchone()
        time.sleep(args.seconds)
    finally:
        connection.execute('COMMIT')
        connection.close()
        print(f'lock released after {time.time() - started:.1f}s', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
