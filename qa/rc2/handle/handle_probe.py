"""Instrumentation that names the owner of a SQLite handle outliving a test.

Run it with ``run_with_probe.py`` (never from the production path: it patches
``sqlite3.connect``, ``builtins.open`` and ``TemporaryDirectory.cleanup`` for the process).

It records, for this process:

* every ``sqlite3.connect`` - database path, thread, stack - and whether ``close()`` succeeded;
* every cursor the code obtained, weakly, plus whether it was ever driven to completion, so a
  cursor that outlived its connection can be reported *with the frame that created it*;
* at each ``tempfile.TemporaryDirectory.cleanup``, whether the OS still holds any file under the
  directory about to be deleted (``psutil``), which is the question the failing ``rmtree`` asks.

Why cursors matter on this Python: ``sqlite3.Connection.close()`` here leaves the underlying
``sqlite3_close_v2`` database open when a statement of that connection is not finished, so a
cursor that outlives its ``close()`` keeps ``rfq.sqlite3`` locked with no open connection to
show for it - exactly the "stop() joined every worker and the file is still held" signature.
"""

import builtins
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
import weakref

_RECORDS = []
_OPEN_FILES = []
_INSTALLED = False
_REAL_CONNECT = sqlite3.connect
_REAL_OPEN = builtins.open
_REAL_CLEANUP = tempfile.TemporaryDirectory.cleanup


def _stack(depth=18, skip=1):
    frames = traceback.extract_stack()[:-skip]
    return ''.join(traceback.format_list(frames[-depth:])).rstrip()


def _format_frame(frame, depth=12):
    return ''.join(traceback.format_stack(frame)[-depth:]).rstrip()


class _TrackingCursor(sqlite3.Cursor):
    """A cursor that knows whether it was ever driven to the end of its result set."""

    probe_done = False
    probe_frame = None
    probe_sql = ''

    def fetchall(self):
        rows = super().fetchall()
        self.probe_done = True
        return rows

    def fetchone(self):
        row = super().fetchone()
        if row is None:
            self.probe_done = True
        return row

    def fetchmany(self, size=1):
        rows = super().fetchmany(size)
        if not rows:
            self.probe_done = True
        return rows

    def __next__(self):
        try:
            return super().__next__()
        except StopIteration:
            self.probe_done = True
            raise


class _TrackingConnection(sqlite3.Connection):
    probe_closed_at = None
    probe_close_stack = ''
    probe_close_error = ''

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.probe_cursors = []

    def cursor(self, factory=_TrackingCursor):
        cursor = super().cursor(factory)
        try:
            cursor.probe_frame = sys._getframe(2)
        except Exception:
            cursor.probe_frame = None
        try:
            self.probe_cursors.append(weakref.ref(cursor))
        except TypeError:
            pass
        return cursor

    def execute(self, sql, parameters=()):
        cursor = self.cursor()
        cursor.probe_sql = str(sql)[:120]
        cursor.execute(sql, parameters)
        return cursor

    def executemany(self, sql, seq_of_parameters):
        cursor = self.cursor()
        cursor.probe_sql = str(sql)[:120]
        cursor.executemany(sql, seq_of_parameters)
        return cursor

    def close(self):
        # A close that raises leaves the OS handle open even though the caller asked for it;
        # and on this Python a successful close still defers the release while a statement of
        # the connection is unfinished. Both are recorded, so "closed" never means "released"
        # unless the OS agrees.
        try:
            result = super().close()
        except BaseException as failure:
            self.probe_close_error = repr(failure)
            raise
        self.probe_closed_at = time.time()
        self.probe_close_stack = _stack(depth=6, skip=2)
        return result

    def escaped_cursors(self):
        """Cursors of this connection that are still alive and never reached their end."""
        live = []
        for reference in list(self.probe_cursors):
            cursor = reference()
            if cursor is not None and not cursor.probe_done:
                live.append(cursor)
        return live


def _connect(database, *args, **kwargs):
    kwargs.setdefault('factory', _TrackingConnection)
    entry = {'path': str(database), 'thread': threading.current_thread().name,
             'opened_at': time.time(), 'stack': _stack(depth=18, skip=2), 'connection': None}
    try:
        connection = _REAL_CONNECT(database, *args, **kwargs)
    finally:
        _RECORDS.append(entry)
    entry['connection'] = connection
    return connection


def _open(file, *args, **kwargs):
    handle = _REAL_OPEN(file, *args, **kwargs)
    name = str(file) if isinstance(file, (str, bytes)) else ''
    if name.lower().endswith(('.sqlite3', '.sqlite', '.db')):
        _OPEN_FILES.append({'path': name, 'handle': handle,
                            'thread': threading.current_thread().name,
                            'opened_at': time.time(), 'stack': _stack(depth=12, skip=2)})
    return handle


def install():
    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True
    sqlite3.connect = _connect
    builtins.open = _open
    tempfile.TemporaryDirectory.cleanup = _cleanup


def _under(path, root):
    return str(path).lower().startswith(str(root).lower())


def _records_under(root):
    return [record for record in _RECORDS if _under(record['path'], root)]


def _process_files(root):
    """Files this process really holds open under ``root``, from the OS - not from Python."""
    import os

    try:
        import psutil
    except Exception:
        return ['psutil unavailable']
    try:
        return [f.path for f in psutil.Process(os.getpid()).open_files()
                if _under(f.path, root)]
    except Exception as failure:
        return ['psutil failed: %r' % (failure,)]


def _every_process_holding(root):
    """Which processes hold a file under ``root`` - the answer to 'used by another process'."""
    try:
        import psutil
    except Exception:
        return ['psutil unavailable']
    holders = []
    for process in psutil.process_iter(['pid', 'name']):
        try:
            for handle in process.open_files():
                if _under(handle.path, root):
                    holders.append('%s(%d): %s' % (process.info['name'], process.info['pid'],
                                                   handle.path))
        except Exception:
            continue
    return holders or ['no process on this machine reports a handle under that root']


def _thread_stacks():
    lines = []
    frames = sys._current_frames()
    for thread in threading.enumerate():
        frame = frames.get(thread.ident)
        if frame is None:
            continue
        lines.append('  THREAD ' + thread.name + ' stack (innermost first):')
        lines.append(_format_frame(frame, 10))
    return lines


def report(root, title, handle_exception=None):
    lines = ['', '=== HANDLE PROBE: ' + title + ' ===',
             'root: ' + str(root),
             'threads now: ' + ', '.join(sorted(t.name for t in threading.enumerate())),
             'os-level handles in this process under root: '
             + repr(_process_files(root))]
    lines.extend(_thread_stacks())
    for record in _records_under(root):
        connection = record['connection']
        if connection is None:
            continue
        if connection.probe_closed_at is None:
            lines.append('OPEN CONNECTION  path=' + record['path']
                         + '  thread=' + record['thread']
                         + '  age=%.3fs' % (time.time() - record['opened_at']))
            lines.append(record['stack'])
        elif connection.probe_close_error:
            lines.append('CLOSE FAILED  path=' + record['path'] + '  thread=' + record['thread']
                         + '  error=' + connection.probe_close_error)
            lines.append(record['stack'])
        escaped = connection.escaped_cursors()
        if escaped:
            lines.append('CURSOR OUTLIVED close()  path=' + record['path']
                         + '  thread=' + record['thread']
                         + '  closed_at=%.3fs after open' % (connection.probe_closed_at
                                                             - record['opened_at'])
                         + '  sql=' + repr(escaped[0].probe_sql))
            lines.append('  created by:')
            lines.append(_format_frame(escaped[0].probe_frame, 14)
                         if escaped[0].probe_frame is not None else '  (frame unavailable)')
    for file_entry in _OPEN_FILES:
        if _under(file_entry['path'], root) and not file_entry['handle'].closed:
            lines.append('OPEN PYTHON FILE  path=' + file_entry['path']
                         + '  thread=' + file_entry['thread'])
            lines.append(file_entry['stack'])
    if handle_exception is not None:
        lines.append('cleanup raised: %r' % (handle_exception,))
        lines.append('processes holding a file under this root: '
                     + repr(_every_process_holding(root)))
    lines.append('=== END HANDLE PROBE ===')
    print('\n'.join(lines), file=sys.stderr, flush=True)


def _release_after_failure(failure):
    """Measure whether the hold is transient: is the same file deletable a moment later?"""
    import os
    import re
    lines = []
    match = re.search(r"'([^']*\.sqlite3)'", str(failure))
    if not match:
        return ['no .sqlite3 path in the failure message; deltas not measured']
    path = match.group(1)
    for delay in (0.0, 0.05, 0.10, 0.25):
        time.sleep(delay)
        try:
            os.unlink(path)
        except OSError as refused:
            lines.append('after +%.2fs cumulative: still refused (%s)' % (delay, refused))
        else:
            lines.append('after +%.2fs cumulative: the file deleted' % (delay,))
            return lines
    return lines


def _cleanup(self):
    try:
        # The honest question is not "was close() called" but "does the OS still hold the file".
        held = _process_files(self.name)
        suspects = [record for record in _records_under(self.name)
                    if record['connection'] is not None
                    and (record['connection'].probe_closed_at is None
                         or record['connection'].probe_close_error
                         or record['connection'].escaped_cursors())]
        if held or suspects:
            report(self.name, 'handles still held at cleanup')
            import gc
            gc.collect()
            print('PROBE: after gc.collect(), handles under root: %r'
                  % (_process_files(self.name),), file=sys.stderr, flush=True)
    except Exception:
        pass
    try:
        return _REAL_CLEANUP(self)
    except Exception as failure:
        report(self.name, 'FAILED cleanup', failure)
        print('\n'.join(['MEASURE: ' + str(self.name)] + _release_after_failure(failure)),
              file=sys.stderr, flush=True)
        raise
