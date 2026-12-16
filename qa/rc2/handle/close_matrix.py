"""Which statement state keeps ``rfq.sqlite3`` locked after ``Connection.close()``?

On CPython 3.14 / SQLite 3.53 a ``close()`` that returns normally does not always release the
file: it behaves like ``sqlite3_close_v2`` and defers the real release until the last statement
of that connection is finalized or collected. The table below is the measurement, one fresh
store per row (``python qa/rc2/handle/close_matrix.py``):

    close with no statement at all                  released
    cursor created, never stepped (kept)            STILL HELD
    cursor partially read (kept)                    STILL HELD
    cursor fully read (kept)                        released
    cursor + uncommitted insert (kept)              STILL HELD
    cursor partially read, dropped                  released
    BEGIN IMMEDIATE + INSERT, no commit             released

So the handle outlives a correctly closed connection exactly when a cursor of it is still alive
and unfinished - not when a connection was forgotten, and not because a transaction was open.
That is the shape a teardown can trip over, and the reason "Store.tx closes in finally" was true
but not sufficient.
"""
import gc
import os
import sqlite3
import tempfile
from pathlib import Path

SCRATCH = Path(__file__).resolve().parents[3].parent / 'rfq-ai-test-scratch'
SCRATCH.mkdir(exist_ok=True)

KEPT = []


def attempt(label, setup):
    folder = tempfile.mkdtemp(dir=SCRATCH)
    path = Path(folder) / 'rfq.sqlite3'
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE t (a INTEGER)')
    db.executemany('INSERT INTO t VALUES (?)', [(1,), (2,), (3,)])
    db.commit()
    KEPT.append(setup(db))
    db.close()
    try:
        os.unlink(path)
        result = 'released'
    except PermissionError:
        gc.collect()
        try:
            os.unlink(path)
            result = 'held until gc.collect()'
        except PermissionError:
            result = 'STILL HELD after gc'
    print('%-46s %s' % (label, result))


def never_stepped(db):
    return db.execute('SELECT a FROM t')


def partially_read(db):
    cursor = db.execute('SELECT a FROM t')
    cursor.fetchone()
    return cursor


def fully_read(db):
    cursor = db.execute('SELECT a FROM t')
    cursor.fetchall()
    return cursor


def uncommitted_insert(db):
    cursor = db.execute('SELECT a FROM t')
    cursor.fetchone()
    db.execute('INSERT INTO t VALUES (99)')
    return cursor


def dropped(db):
    db.execute('SELECT a FROM t').fetchone()
    return None


def open_transaction(db):
    db.execute('BEGIN IMMEDIATE')
    db.execute('INSERT INTO t VALUES (99)')


if __name__ == '__main__':
    attempt('close with no statement at all', lambda db: None)
    attempt('cursor created, never stepped (kept)', never_stepped)
    attempt('cursor partially read (kept)', partially_read)
    attempt('cursor fully read (kept)', fully_read)
    attempt('cursor + uncommitted insert (kept)', uncommitted_insert)
    attempt('cursor partially read, dropped', dropped)
    attempt('BEGIN IMMEDIATE + INSERT, no commit', open_transaction)
