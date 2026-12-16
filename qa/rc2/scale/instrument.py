"""Runtime instrumentation installed *inside* a bridge subprocess.

The scale simulation must prove that a restore sends no email and calls no platform. That proof
has to be taken inside the process that would do the sending, not from the harness: a subprocess
boundary hides every outbound call.

Nothing in ``ai_bridge/`` is edited. This module patches the transport layer at import time:

* ``smtplib.SMTP`` / ``SMTP_SSL`` / ``LMTP`` - any email transport construction;
* ``ai_bridge.mailer.Mailer.send`` - a send attempt, recorded before the transport refuses;
* ``ai_bridge.connectors.Connectors.fetch`` / ``PublicationTransport.post`` - any publication;
* ``socket.create_connection`` and ``http.client.*Connection.connect`` - every outbound TCP
  connection the process tries to open.

Each attempt is appended to a ledger JSON file (rewritten atomically, so a killed process still
leaves a readable ledger) and, unless ``RFQ_SCALE_BLOCK_OUTBOUND`` is ``0``, refused. Refusing
turns an accidental side effect into a loud failure instead of a silent success: a run that
somehow tried to send mail would fail here and be reported, rather than quietly delivering it.
"""
from __future__ import annotations

import http.client
import json
import os
import smtplib
import socket
import threading
import time

LOCK = threading.Lock()
COUNTS: dict[str, int] = {}
EVENTS: list[dict] = []
MAX_EVENTS = 200
LABEL = ''
INSTALLED = False
RSS_PEAK = {'bytes': 0}


def _ledger_path():
    return os.environ.get('RFQ_SCALE_LEDGER') or ''


def _flush():
    path = _ledger_path()
    if not path:
        return
    payload = {'label': LABEL, 'pid': os.getpid(), 'installed': INSTALLED,
               'blocking': blocking(), 'counts': dict(COUNTS),
               'events': EVENTS[:MAX_EVENTS]}
    temporary = path + '.tmp'
    try:
        with open(temporary, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, indent=1, sort_keys=True)
        os.replace(temporary, path)
    except OSError:
        pass


def record(kind, detail=''):
    """Count one outbound attempt. Never raises: instrumentation must not change behaviour."""
    with LOCK:
        COUNTS[kind] = COUNTS.get(kind, 0) + 1
        if len(EVENTS) < MAX_EVENTS:
            EVENTS.append({'call': kind, 'detail': str(detail)[:300]})
        _flush()


def blocking():
    return os.environ.get('RFQ_SCALE_BLOCK_OUTBOUND', '1') != '0'


class OutboundBlocked(RuntimeError):
    """Raised instead of opening a connection, so the attempt is impossible to miss."""


def _start_rss_sampler():
    """Measure this process's own peak working set, from inside it.

    The harness cannot do this reliably: on this host ``python.exe`` is a launcher that starts
    the real interpreter as a child, so the pid it spawns is a few megabytes that never grows.
    Sampling from inside the interpreter that holds the records is the only honest number.
    """
    path = os.environ.get('RFQ_SCALE_RSS')
    if not path:
        return
    try:
        import psutil
    except Exception:  # pragma: no cover - psutil is optional for the bridge itself
        return

    def loop():
        try:
            handle = psutil.Process()
        except Exception:
            return
        while True:
            try:
                rss = handle.memory_info().rss
            except Exception:
                return
            if rss > RSS_PEAK['bytes']:
                RSS_PEAK['bytes'] = rss
                temporary = path + '.tmp'
                try:
                    with open(temporary, 'w', encoding='utf-8') as handle_out:
                        json.dump({'peak_rss': rss, 'pid': os.getpid()}, handle_out)
                    os.replace(temporary, path)
                except OSError:
                    pass
            time.sleep(0.15)

    threading.Thread(target=loop, name='rss-self', daemon=True).start()


def _block(kind, detail):
    record(kind, detail)
    if blocking():
        raise OutboundBlocked(f'rc2_scale: blocked outbound {kind} ({detail})')


def install(label=''):
    """Patch the transport layer. Idempotent."""
    global INSTALLED, LABEL
    LABEL = str(label)
    if INSTALLED:
        return COUNTS
    INSTALLED = True
    _flush()
    _start_rss_sampler()

    for name in ('SMTP', 'SMTP_SSL', 'LMTP'):
        original = getattr(smtplib, name, None)
        if original is None:
            continue

        def factory(*args, _name=name, **kwargs):
            _block('smtp_connect', f'{_name}{args[:2]}')

        factory.__name__ = name
        setattr(smtplib, name, factory)

    def connect_factory(original, kind):
        def connect(self, *args, **kwargs):
            host = getattr(self, 'host', '')
            _block(kind, f'{host}:{getattr(self, "port", "")}')
        return connect

    http.client.HTTPConnection.connect = connect_factory(
        http.client.HTTPConnection.connect, 'http_connect')
    http.client.HTTPSConnection.connect = connect_factory(
        http.client.HTTPSConnection.connect, 'https_connect')

    original_create = socket.create_connection

    def create_connection(address, *args, **kwargs):
        _block('socket_create_connection', f'{address}')
    socket.create_connection = create_connection

    try:
        from ai_bridge import connectors

        original_fetch = connectors.Connectors.fetch

        def fetch(self, *args, **kwargs):
            record('connector_fetch', f'{args[:2]}')
            return original_fetch(self, *args, **kwargs)
        connectors.Connectors.fetch = fetch

        for name in ('post', 'send'):
            original = getattr(connectors.PublicationTransport, name, None)
            if original is None:
                continue

            def transport(self, *args, _name=name, **kwargs):
                _block(f'publication_{_name}', f'{args[:1]}')
            setattr(connectors.PublicationTransport, name, transport)
    except Exception as failure:  # pragma: no cover - instrumentation must not stop a bridge
        record('instrument_error', f'connectors: {failure}')

    try:
        from ai_bridge import mailer

        original_send = mailer.Mailer.send

        def send(self, *args, **kwargs):
            record('mailer_send', f'{args[:1]}')
            return original_send(self, *args, **kwargs)
        mailer.Mailer.send = send
    except Exception as failure:  # pragma: no cover
        record('instrument_error', f'mailer: {failure}')

    del original_create
    _flush()
    return COUNTS
