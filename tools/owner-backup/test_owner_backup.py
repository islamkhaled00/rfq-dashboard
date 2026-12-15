#!/usr/bin/env python3
"""RC.2-E tests for the owner's local backup utility. Standard library only.

The bridge is faked by a real HTTP server bound to 127.0.0.1, so the transport code under test
is the same code that runs in production: MCP JSON-RPC over POST /mcp, a signed download link,
Range handling and a streaming body. No test touches any host other than loopback, no test runs
schtasks, and no test needs the engineer server.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import owner_backup as ob  # noqa: E402

SCRIPT = HERE / 'owner_backup.py'
TOKEN = 'owner-backup-credential-0123456789abcdef'
JOB_ID = 'job-0123456789abcdef'


# --------------------------------------------------------------------------- fixtures
def digest(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def build_archive(extra_manifest: dict | None = None, *, omit_checksums: bool = False,
                  break_member: bool = False) -> bytes:
    """A minimal archive with the RC.2 layout: payload, manifest.json, checksums.sha256."""
    manifest = {'kind': 'full', 'backup_id': 'bk-1', 'schema_version': 1,
                'counts': {'requests': 3, 'attachments': 1},
                'platforms': ['made-eg'], 'created_at_utc': '2026-12-15T00:00:00Z'}
    manifest.update(extra_manifest or {})
    payload = b'[{"id": "RFQ-1"}, {"id": "RFQ-2"}, {"id": "RFQ-3"}]'
    files = [('requests.json', payload),
             ('attachments/RFQ-1/spec.pdf', b'%PDF-1.4 test bytes' * 100),
             ('manifest.json', json.dumps(manifest).encode('utf-8'))]
    checksums = ''.join(f'{digest(blob)}  {name}\n' for name, blob in files)
    body = [(name, b'[{"id": "EVIL"}]' if (break_member and name == 'requests.json') else blob)
            for name, blob in files]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, blob in body:
            archive.writestr(name, blob)
        if not omit_checksums:
            archive.writestr('checksums.sha256', checksums.encode('utf-8'))
    return buffer.getvalue()


class FakeBridge:
    """State for the fake engineer server."""

    def __init__(self, archive: bytes | None = None):
        self.archive = archive if archive is not None else build_archive()
        self.token = TOKEN
        self.job_id = JOB_ID
        self.state = 'queued'
        self.polls_before_success = 1
        self.polls = 0
        self.fail_reason = None
        self.result_bytes = len(self.archive)
        self.result_sha = digest(self.archive)
        self.link_bytes = None
        self.link_sha = None
        self.range_supported = True
        self.truncate_once = 0
        self.fail_download = False
        self.cut_at = max(1, len(self.archive) // 3)
        self.server_kind = 'full'
        self.requests = []
        self.tool_calls = []
        self.deny_scope = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):  # silence the test output
        pass

    # -- helpers -----------------------------------------------------------
    @property
    def fake(self) -> FakeBridge:
        return self.server.fake

    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self) -> bool:
        header = self.headers.get('authorization', '')
        if header != f'Bearer {self.fake.token}':
            self._send_json(401, {'error': 'client credential required'})
            return False
        return True

    # -- POST /mcp ---------------------------------------------------------
    def do_POST(self):
        if self.path != '/mcp':
            self._send_json(404, {'error': 'not found'})
            return
        length = int(self.headers.get('content-length') or 0)
        message = json.loads(self.rfile.read(length) or b'{}')
        if not self._authorised():
            return
        method = message.get('method')
        if method == 'initialize':
            self._send_json(200, {'jsonrpc': '2.0', 'id': message.get('id'),
                                  'result': {'protocolVersion': '2025-06-18',
                                             'capabilities': {'tools': {}},
                                             'serverInfo': {'name': 'fake-bridge',
                                                            'version': 'rc.2'}}})
            return
        if method != 'tools/call':
            self._send_json(200, {'jsonrpc': '2.0', 'id': message.get('id'),
                                  'error': {'message': f'unknown method {method}'}})
            return
        name = (message.get('params') or {}).get('name')
        arguments = (message.get('params') or {}).get('arguments') or {}
        self.fake.tool_calls.append({'name': name, 'arguments': arguments})
        result = self._tool(name, arguments)
        self._send_json(200, {'jsonrpc': '2.0', 'id': message.get('id'), 'result': result})

    def _tool(self, name: str, arguments: dict) -> dict:
        fake = self.fake
        if name == 'backup_create':
            fake.polls = 0
            fake.state = 'queued'
            return {'content': [], 'isError': False,
                    'structuredContent': {'job': {'id': fake.job_id, 'state': 'queued',
                                                  'progress': 0, 'kind': fake.server_kind,
                                                  'request': {'kind': fake.server_kind,
                                                              'platforms': [],
                                                              'include_attachments': True}}}}
        if name == 'backup_status':
            fake.polls += 1
            if fake.fail_reason:
                job = {'id': fake.job_id, 'state': 'failed', 'progress': 40,
                       'error': fake.fail_reason}
            elif fake.polls <= fake.polls_before_success:
                job = {'id': fake.job_id, 'state': 'running', 'progress': 35,
                       'stage': 'pack', 'request': {'kind': fake.server_kind}, 'result': None}
            else:
                job = {'id': fake.job_id, 'state': 'succeeded', 'progress': 100,
                       'stage': 'finalize', 'request': {'kind': fake.server_kind},
                       'result': {'bytes': fake.result_bytes, 'sha256': fake.result_sha,
                                  'files': 4, 'expires_at': int(time.time()) + 3600}}
            return {'isError': False, 'content': [], 'structuredContent': {'job': job}}
        if name == 'backup_download_link':
            return {'isError': False, 'content': [], 'structuredContent': {
                'id': fake.job_id,
                'url': f'http://127.0.0.1:{self.server.server_port}/backup/download?t={fake.token}',
                'token': fake.token, 'expires_in': 600, 'single_use': True,
                'bytes': fake.link_bytes if fake.link_bytes is not None else fake.result_bytes,
                'sha256': fake.link_sha if fake.link_sha is not None else fake.result_sha}}
        return {'isError': True, 'content': [{'type': 'text',
                                              'text': f'unknown tool {name}'}]}

    # -- GET /backup/download ---------------------------------------------
    def do_GET(self):
        if not self.path.startswith('/backup/download'):
            self._send_json(404, {'error': 'not found'})
            return
        if not self._authorised():
            return
        fake = self.fake
        if fake.fail_download:
            # A download that never gets anywhere: the caller must retry, give up, discard the
            # partial file and leave the previous good backup alone.
            fake.requests.append({'range': self.headers.get('range'), 'path': self.path,
                                  'status': 503})
            self._send_json(503, {'error': 'archive_temporarily_unavailable'})
            return
        blob = fake.archive
        asked = self.headers.get('range')
        fake.requests.append({'range': asked, 'path': self.path})
        start = 0
        match = re.match(r'bytes=(\d+)-', asked or '')
        if asked and match and fake.range_supported:
            start = int(match.group(1))
            if start >= len(blob):
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{len(blob)}')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            body = blob[start:]
            self.send_response(206)
            self.send_header('Content-Type', 'application/zip')
            self.send_header('Content-Range', f'bytes {start}-{len(blob) - 1}/{len(blob)}')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('X-RFQ-SHA256', fake.result_sha)
            self.end_headers()
        else:
            body = blob
            self.send_response(200)
            self.send_header('Content-Type', 'application/zip')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('X-RFQ-SHA256', fake.result_sha)
            self.end_headers()
        if fake.truncate_once > 0:
            fake.truncate_once -= 1
            # Announce the full body, write only part of it, and close: a dropped connection.
            self.wfile.write(body[:max(1, min(len(body) - 1, fake.cut_at))])
            self.wfile.flush()
            self.close_connection = True
            return
        self.wfile.write(body)


class Server:
    def __init__(self, fake: FakeBridge | None = None):
        self.fake = fake or FakeBridge()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.httpd.fake = self.fake
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    @property
    def port(self) -> int:
        return self.httpd.server_port

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.port}'


class Base(unittest.TestCase):
    def setUp(self):
        ob.reset_secrets()
        self.tmp = Path(tempfile.mkdtemp(prefix='ob-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.backup_dir = self.tmp / 'backups'
        self.log_dir = self.tmp / 'logs'
        self.key_file = self.tmp / 'keys' / 'backup.key'

    def config(self, server: Server | None = None, **overrides) -> dict:
        config = {'base_url': server.url if server else 'https://bridge.example.invalid',
                  'backup_dir': str(self.backup_dir),
                  'log_dir': str(self.log_dir),
                  'key_file': str(self.key_file),
                  'encrypt': False,
                  'poll': {'interval': 0.01, 'timeout': 30},
                  'download_backoff': 0.01,
                  'retention': {'full': 2, 'incremental': 2}}
        config.update(overrides)
        return config

    def write_config(self, config: dict) -> Path:
        path = self.tmp / 'config.json'
        payload = dict(config)
        path.write_text(json.dumps(payload, indent=1), encoding='utf-8')
        return path

    def env(self, token: str = TOKEN) -> dict:
        env = dict(os.environ)
        env['OWNER_BACKUP_TOKEN'] = token
        env.pop('OWNER_BACKUP_CONFIG', None)
        return env

    def run_cli(self, args: list[str], *, token: str = TOKEN, timeout: float = 90):
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                              text=True, env=self.env(token), timeout=timeout)

    def log_lines(self) -> list[str]:
        path = self.log_dir / 'owner-backup.jsonl'
        if not path.is_file():
            return []
        return [line for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]

    def log_events(self, name: str | None = None) -> list[dict]:
        records = [json.loads(line) for line in self.log_lines()]
        return [record for record in records if name is None or record.get('event') == name]


# --------------------------------------------------------------------------- retention
class RetentionTests(Base):
    def entry(self, name: str, *, verified: bool = True, stamp: str | None = None):
        match = ob.NAME_RE.match(name)
        return {'name': name, 'path': str(self.backup_dir / name),
                'class': match.group(1), 'stamp': stamp or match.group(2),
                'encrypted': bool(match.group(3)), 'verified': verified,
                'bytes': 10, 'has_meta': True}

    def test_keeps_last_n_per_class_and_deletes_the_rest(self):
        entries = [self.entry(f'owner-backup-incremental-2026121{i}T000000Z.zip.enc')
                   for i in range(1, 6)]
        plan = ob.plan_retention(entries, {'incremental': 2, 'full': 2})
        self.assertEqual([item['name'] for item in plan['keep']],
                         ['owner-backup-incremental-20261215T000000Z.zip.enc',
                          'owner-backup-incremental-20261214T000000Z.zip.enc'])
        self.assertEqual(len(plan['delete']), 3)

    def test_never_deletes_the_last_known_good_backup(self):
        # The newest full copy failed verification; the only *good* full copy is older.
        # Keep-last-1 naively deletes the good one, which would leave nothing to restore.
        good = self.entry('owner-backup-full-20261210T000000Z.zip.enc', verified=True)
        unverified = self.entry('owner-backup-full-20261214T000000Z.zip.enc', verified=False)
        plan = ob.plan_retention([unverified, good], {'full': 1})
        self.assertEqual(plan['delete'], [])
        self.assertTrue(plan['saved_last_good'])
        self.assertEqual(sorted(item['name'] for item in plan['keep']),
                         sorted([good['name'], unverified['name']]))

    def test_retention_can_never_empty_the_folder(self):
        # A typo'd retention value must not be able to empty the folder. Two independent
        # mechanisms guarantee it: the clamp on N, and the last-known-good guard.
        entries = [self.entry('owner-backup-full-20261210T000000Z.zip.enc'),
                   self.entry('owner-backup-full-20261211T000000Z.zip.enc'),
                   self.entry('owner-backup-full-20261212T000000Z.zip.enc')]
        plan = ob.plan_retention(entries, {'full': 0, 'incremental': 0})
        self.assertEqual([item['name'] for item in plan['keep']],
                         ['owner-backup-full-20261212T000000Z.zip.enc'])
        self.assertEqual(len(plan['delete']), 2)

    def test_archive_class_is_never_deleted_automatically(self):
        entries = [self.entry(f'owner-backup-archive-20261{i}01T000000Z.zip.enc')
                   for i in (1, 2, 3)]
        plan = ob.plan_retention(entries, {'archive': 1, 'full': 1})
        self.assertEqual(plan['delete'], [])
        self.assertEqual(len(plan['keep']), 3)

    def test_unverified_files_are_not_deleted(self):
        entries = [self.entry(f'owner-backup-full-2026121{i}T000000Z.zip.enc', verified=False)
                   for i in range(1, 5)]
        plan = ob.plan_retention(entries, {'full': 1})
        self.assertEqual(plan['delete'], [],
                         'a file the tool cannot prove is redundant must not be deleted')

    def test_apply_retention_removes_archive_and_sidecar(self):
        os.makedirs(self.backup_dir, exist_ok=True)
        names = [f'owner-backup-full-2026121{i}T000000Z.zip.enc' for i in range(1, 4)]
        for name in names:
            path = self.backup_dir / name
            path.write_bytes(b'x')
            path.with_name(name + '.json').write_text(
                json.dumps({'class': 'full', 'stamp': ob.NAME_RE.match(name).group(2),
                            'verified': True}), encoding='utf-8')
        log = ob.Logger(self.log_dir / 'owner-backup.jsonl')
        result = ob.apply_retention(self.backup_dir, {'full': 1}, log=log)
        self.assertEqual(len(result['deleted']), 2)
        remaining = sorted(path.name for path in self.backup_dir.iterdir())
        self.assertEqual(remaining, [names[2], names[2] + '.json'])
        self.assertEqual(len(self.log_events('retention_deleted')), 2)


# --------------------------------------------------------------------------- encryption
class EncryptionTests(Base):
    def test_round_trip_is_byte_exact(self):
        source = self.tmp / 'plain.zip'
        source.write_bytes(build_archive())
        key_path = ob.create_key(self.key_file)
        key = ob.load_key(key_path)
        container = self.tmp / 'plain.zip.enc'
        header = ob.encrypt_file(source, container, key, chunk=1024)
        target = self.tmp / 'roundtrip.zip'
        recovered = ob.decrypt_file(container, target, key)
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(recovered['plain_sha256'], digest(source.read_bytes()))
        self.assertEqual(ob.read_container(container)['frames'], header['frames'])
        self.assertIsNone(ob.read_container(source))
        shutil.rmtree(self.tmp / 'roundtrip.zip', ignore_errors=True)

    def test_tampered_ciphertext_is_refused(self):
        source = self.tmp / 'plain.zip'
        source.write_bytes(build_archive())
        key = ob.load_key(ob.create_key(self.key_file))
        container = self.tmp / 'plain.zip.enc'
        ob.encrypt_file(source, container, key, chunk=1024)
        blob = bytearray(container.read_bytes())
        blob[-1] ^= 0x40  # flip one bit of the last frame
        container.write_bytes(bytes(blob))
        with self.assertRaisesRegex(ob.VerifyError, 'container_auth_failed|digest_mismatch'):
            ob.decrypt_file(container, self.tmp / 'out.zip', key)

    def test_key_file_is_owner_only(self):
        path = ob.create_key(self.key_file)
        self.assertTrue(ob.file_is_owner_only(path))
        if os.name != 'nt':
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        payload = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(payload['algorithm'], 'AES-256-GCM')
        self.assertEqual(len(base64.b64decode(payload['key'])), 32)

    def test_group_readable_key_is_refused(self):
        path = ob.create_key(self.key_file)
        if os.name == 'nt':
            widened = subprocess.run(['icacls', str(path), '/grant', 'BUILTIN\\Users:(R)'],
                                     capture_output=True, text=True)
            if widened.returncode != 0:
                self.skipTest(f'could not widen the ACL: {widened.stderr or widened.stdout}')
        else:
            os.chmod(path, 0o644)
        self.assertFalse(ob.file_is_owner_only(path))
        with self.assertRaisesRegex(ob.ConfigError, 'key_permissions'):
            ob.load_key(path)
        with Server() as server:
            config = self.config(server, encrypt=True)
            cli = self.run_cli(['run', '--mode', 'full', '--config', str(self.write_config(config))])
        self.assertEqual(cli.returncode, ob.EXIT_REFUSED)
        self.assertIn('key_permissions', cli.stderr)
        self.assertEqual(list(self.backup_dir.glob('*')), [])

    def test_missing_key_refuses_the_run(self):
        with Server() as server:
            config = self.config(server, encrypt=True)
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'incremental', '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_REFUSED, result.stderr)
        self.assertIn('key_missing', result.stderr)
        self.assertEqual(list(self.backup_dir.glob('*')) if self.backup_dir.exists() else [], [],
                         'nothing may be written when the key is missing')
        self.assertEqual(server.fake.tool_calls, [],
                         'the bridge must not even be asked for a job')

    def test_key_inside_backup_folder_is_refused(self):
        self.backup_dir.mkdir(parents=True)
        ob.create_key(self.backup_dir / 'backup.key')
        with Server() as server:
            config = self.config(server, encrypt=True,
                                 key_file=str(self.backup_dir / 'backup.key'))
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'full', '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_REFUSED)
        self.assertIn('key_inside_backup_dir', result.stderr)

    def test_plaintext_selected_explicitly_is_labelled_not_encrypted(self):
        with Server() as server:
            config = self.config(server, encrypt=False)
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'full', '--config', str(path), '--json'])
        self.assertEqual(result.returncode, ob.EXIT_OK, result.stderr)
        events = self.log_events('encryption_declined')
        self.assertTrue(events)
        self.assertEqual(events[0]['archive_state'], 'NOT ENCRYPTED')
        stored = list(self.backup_dir.glob('owner-backup-full-*.zip'))
        self.assertEqual(len(stored), 1)
        self.assertFalse(list(self.backup_dir.glob('*.enc')))
        meta = json.loads(stored[0].with_name(stored[0].name + '.json').read_text())
        self.assertFalse(meta['encrypted'])

    def test_encryption_unavailable_refuses_instead_of_pretending(self):
        original = ob.encryption_available
        ob.encryption_available = lambda: False
        self.addCleanup(setattr, ob, 'encryption_available', original)
        config = self.config(encrypt=True)
        log = ob.Logger(self.log_dir / 'owner-backup.jsonl')

        class NoBridge:
            def create_job(self, *a, **k):
                raise AssertionError('no job may be requested without a key')

        config['_path'] = str(self.tmp / 'config.json')
        with self.assertRaises(ob.EncryptionUnavailable) as caught:
            ob.run_backup('full', config, log, bridge=NoBridge())
        self.assertIn('Refusing to write a plaintext archive', str(caught.exception))


# --------------------------------------------------------------------------- download
class DownloadTests(Base):
    def test_range_resume_assembles_the_archive_correctly(self):
        with Server() as server:
            server.fake.truncate_once = 1
            log = ob.Logger(self.log_dir / 'owner-backup.jsonl')
            link = ob.Bridge(server.url, TOKEN).download_link(JOB_ID)
            part = self.backup_dir / 'resume.zip.part'
            result = ob.download_file(link['url'], TOKEN, part,
                                      expected_bytes=len(server.fake.archive),
                                      resume_key=JOB_ID, log=log, sleep=lambda _s: None,
                                      attempts=4)
        self.assertEqual(result['bytes'], len(server.fake.archive))
        self.assertEqual(part.read_bytes(), server.fake.archive)
        ranges = [item['range'] for item in server.fake.requests]
        self.assertIsNone(ranges[0])
        self.assertIsNotNone(ranges[1], 'the retry must ask for a Range')
        self.assertRegex(ranges[1], r'^bytes=[1-9]\d*-$')
        resumed = int(ranges[1][6:-1])
        self.assertEqual(resumed, server.fake.cut_at)
        self.assertEqual(self.log_events('download_complete')[0]['resumed_from'], resumed)

    def test_no_range_support_restarts_from_zero(self):
        with Server() as server:
            server.fake.range_supported = False
            server.fake.truncate_once = 1
            log = ob.Logger(self.log_dir / 'owner-backup.jsonl')
            link = ob.Bridge(server.url, TOKEN).download_link(JOB_ID)
            part = self.backup_dir / 'restart.zip.part'
            ob.download_file(link['url'], TOKEN, part,
                             expected_bytes=len(server.fake.archive), resume_key=JOB_ID,
                             log=log, sleep=lambda _s: None, attempts=4)
        self.assertEqual(part.read_bytes(), server.fake.archive)
        self.assertTrue(self.log_events('download_range_unsupported'),
                        'ignoring the Range must be recorded, not hidden')
        self.assertEqual(self.log_events('download_complete')[0]['resumed_from'], 0)

    def test_checksum_mismatch_is_refused_and_the_partial_discarded(self):
        with Server() as server:
            server.fake.result_sha = '0' * 64
            server.fake.link_sha = '0' * 64
            config = self.config(server)
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'full', '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_FAIL, result.stdout + result.stderr)
        self.assertIn('sha256_mismatch', result.stderr)
        self.assertEqual(list(self.backup_dir.glob('*.part')), [])
        self.assertEqual(list(self.backup_dir.glob('*.zip')), [])
        self.assertTrue((self.log_dir / 'NOTIFY.txt').is_file())
        events = [event['event'] for event in self.log_events()]
        self.assertIn('backup_failed', events)
        self.assertIn('download_complete', events)
        self.assertNotIn('archive_verified', events,
                         'a file whose digest does not match must never be read as an archive')

    def test_failed_download_never_replaces_a_good_backup(self):
        good_name = 'owner-backup-full-20261210T000000Z-abcd1234.zip.enc'
        self.backup_dir.mkdir(parents=True)
        good = self.backup_dir / good_name
        good.write_bytes(b'the good copy')
        good.with_name(good_name + '.json').write_text(json.dumps(
            {'class': 'full', 'stamp': '20261210T000000Z', 'verified': True,
             'encrypted': True}), encoding='utf-8')
        with Server() as server:
            server.fake.fail_download = True
            config = self.config(server, encrypt=False)
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'full', '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_FAIL)
        self.assertEqual(good.read_bytes(), b'the good copy',
                         'the previous good backup must be untouched')
        self.assertEqual([path.name for path in self.backup_dir.glob('owner-backup-*')],
                         [good_name, good_name + '.json'])
        self.assertEqual(list(self.backup_dir.glob('*.part')), [])
        self.assertTrue((self.log_dir / 'NOTIFY.txt').is_file())


# --------------------------------------------------------------------------- scheduling
class ScheduleTests(Base):
    class FakeRunner:
        def __init__(self, returncode: int = 0, stdout: str = 'SUCCESS'):
            self.calls = []
            self.returncode = returncode
            self.stdout = stdout

        def __call__(self, argv, **kwargs):
            self.calls.append(list(argv))

            class Result:
                pass

            result = Result()
            result.returncode = self.returncode
            result.stdout = self.stdout
            result.stderr = ''
            return result

    def test_install_prints_every_command_and_only_uses_the_injected_runner(self):
        config = self.config()
        config['_path'] = str(self.tmp / 'config.json')
        runner = self.FakeRunner()
        printed: list[str] = []
        outcome = ob.install_schedule(config, runner=runner, out=printed.append)
        self.assertEqual(len(runner.calls), 3)
        self.assertEqual([call[:5] for call in runner.calls],
                         [['schtasks', '/Create', '/F', '/TN', 'RFQ Owner Backup\\Incremental'],
                          ['schtasks', '/Create', '/F', '/TN', 'RFQ Owner Backup\\Full'],
                          ['schtasks', '/Create', '/F', '/TN', 'RFQ Owner Backup\\Archive']])
        modes = [' '.join(call) for call in runner.calls]
        self.assertTrue(any('/SC DAILY /ST 02:15' in line for line in modes))
        self.assertTrue(any('/SC WEEKLY /D SUN /ST 03:15' in line for line in modes))
        self.assertTrue(any('/SC MONTHLY /D 1 /ST 04:15' in line for line in modes))
        self.assertTrue(any('run --mode archive --config' in line for line in modes))
        self.assertTrue(any('schtasks /Create' in line for line in printed))
        self.assertTrue(all('run --mode' in line for line in printed if 'schtasks' in line))
        self.assertTrue(outcome['executed'])
        self.assertTrue((self.log_dir / 'schedule.json').is_file())

    def test_dry_run_executes_nothing_and_writes_no_schedule_state(self):
        config = self.config()
        config['_path'] = str(self.tmp / 'config.json')
        runner = self.FakeRunner()
        printed: list[str] = []
        outcome = ob.install_schedule(config, runner=runner, execute=False,
                                      out=printed.append)
        self.assertEqual(runner.calls, [])
        self.assertFalse(outcome['executed'])
        self.assertIn('dry run', printed[-1])
        self.assertFalse((self.log_dir / 'schedule.json').exists())

    def test_remove_prints_delete_commands(self):
        config = self.config()
        runner = self.FakeRunner()
        printed: list[str] = []
        outcome = ob.remove_schedule(config, runner=runner, out=printed.append)
        self.assertEqual(len(runner.calls), 3)
        self.assertTrue(all(call[1] == '/Delete' for call in runner.calls))
        self.assertTrue(all(call[4].startswith('RFQ Owner Backup\\') for call in runner.calls))
        self.assertTrue(outcome['executed'])

    def test_failed_schtasks_is_reported_not_swallowed(self):
        config = self.config()
        config['_path'] = str(self.tmp / 'config.json')
        runner = self.FakeRunner(returncode=1, stdout='ERROR: Access is denied.')
        with self.assertRaises(ob.ScheduleError) as caught:
            ob.install_schedule(config, runner=runner, out=lambda _line: None)
        self.assertIn('Access is denied', str(caught.exception))

    def test_cli_dry_run_prints_and_does_not_create_tasks(self):
        config = self.config()
        path = self.write_config(config)
        result = self.run_cli(['schedule', 'install', '--dry-run', '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_OK, result.stderr)
        self.assertIn('schtasks /Create', result.stdout)
        self.assertIn('--mode incremental', result.stdout)
        self.assertIn('--mode archive', result.stdout)
        self.assertIn('nothing was executed', result.stdout)


# --------------------------------------------------------------------------- status / logs
class StatusTests(Base):
    def seed_log(self, events: list[dict]) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_dir / 'owner-backup.jsonl', 'w', encoding='utf-8') as handle:
            for event in events:
                handle.write(json.dumps(event) + '\n')

    def test_missed_schedule_is_detected_from_the_log(self):
        now = time.time()
        self.seed_log([
            {'ts': ob._iso(now - 30 * 3600), 'unix': int(now - 30 * 3600),
             'event': 'backup_ok', 'mode': 'incremental', 'file': 'a.zip', 'bytes': 1},
        ])
        (self.log_dir / 'schedule.json').write_text(json.dumps(
            {'entries': [{'class': 'incremental', 'task': 'X'},
                         {'class': 'archive', 'task': 'Y'}]}))
        config = self.config()
        status = ob.build_status(config, now=now)
        missed = {item['class']: item for item in status['missed']}
        self.assertTrue(missed['incremental']['missed'])
        self.assertGreater(missed['incremental']['age_seconds'], 28 * 3600)
        self.assertTrue(missed['archive']['missed'])
        self.assertIn('MISSED', ob.format_status(status))

    def test_fresh_success_is_not_reported_as_missed(self):
        now = time.time()
        self.seed_log([{'ts': ob._iso(now - 3600), 'unix': int(now - 3600),
                        'event': 'backup_ok', 'mode': 'incremental', 'file': 'a.zip'}])
        (self.log_dir / 'schedule.json').write_text(
            json.dumps({'entries': [{'class': 'incremental', 'task': 'X'}]}))
        status = ob.build_status(self.config(), now=now)
        self.assertFalse(status['missed'][0]['missed'])
        self.assertIn('missed          none', ob.format_status(status))

    def test_status_reports_last_success_and_last_failure(self):
        now = time.time()
        self.seed_log([
            {'ts': ob._iso(now - 7200), 'unix': int(now - 7200), 'event': 'backup_ok',
             'mode': 'full', 'file': 'ok.zip.enc', 'bytes': 2048},
            {'ts': ob._iso(now - 3600), 'unix': int(now - 3600), 'event': 'backup_failed',
             'mode': 'full', 'error': 'job_failed: disk full on the server'},
            {'ts': ob._iso(now - 1800), 'unix': int(now - 1800),
             'event': 'notify_written', 'path': 'NOTIFY.txt'},
        ])
        status = ob.build_status(self.config(), now=now)
        self.assertEqual(status['last_success']['full']['file'], 'ok.zip.enc')
        self.assertIn('disk full', status['last_failure']['error'])
        self.assertEqual(len(status['notifications']), 1)
        text = ob.format_status(status)
        self.assertIn('last full', text)
        self.assertIn('disk full', text)
        self.assertIn('not installed', text)
        self.assertIn('last success', text)

    def test_detect_missed_handles_never_succeeded(self):
        findings = ob.detect_missed({}, installed=['incremental', 'full'],
                                    now=time.time())
        self.assertEqual(len(findings), 2)
        self.assertTrue(all(item['missed'] for item in findings))
        self.assertIn('never', findings[0]['reason'])


# --------------------------------------------------------------------------- secrets
class SecretTests(Base):
    def test_credential_and_link_token_are_scrubbed(self):
        ob.reset_secrets()
        ob.register_secret(TOKEN)
        text = (f'Authorization: Bearer {TOKEN} https://x/backup/download?t={TOKEN} '
                f'{{"token": "{TOKEN}"}}')
        cleaned = ob.scrub(text)
        self.assertNotIn(TOKEN, cleaned)
        self.assertIn('[redacted]', cleaned)
        self.assertEqual(ob.scrub('no secrets here'), 'no secrets here')
        # Patterns must work on a secret the process never registered: log lines can quote a
        # link or an Authorization header the tool did not itself build.
        ob.reset_secrets()
        unregistered = 'Bearer abcdef0123456789abcdef https://h/backup/download?t=99887766554433'
        hidden = ob.scrub(unregistered)
        self.assertNotIn('abcdef0123456789abcdef', hidden)
        self.assertNotIn('99887766554433', hidden)
        self.assertIn('?t=[redacted]', hidden)

    def test_no_log_line_or_notification_contains_the_credential(self):
        with Server() as server:
            server.fake.fail_reason = f'approval refused for token {TOKEN}'
            config = self.config(server)
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'incremental', '--config', str(path)])
            log_text = (self.log_dir / 'owner-backup.jsonl').read_text(encoding='utf-8')
            notify_text = (self.log_dir / 'NOTIFY.txt').read_text(encoding='utf-8')
        self.assertEqual(result.returncode, ob.EXIT_FAIL)
        self.assertNotIn(TOKEN, log_text, 'the credential must never reach the log')
        self.assertNotIn(TOKEN, notify_text, 'the credential must never reach NOTIFY.txt')
        self.assertNotIn(TOKEN, result.stdout + result.stderr)
        self.assertIn('[redacted]', log_text)
        for line in log_text.splitlines():
            json.loads(line)  # every line stays valid JSON after scrubbing

    def test_group_readable_credential_file_is_refused(self):
        token_file = self.tmp / 'credential.txt'
        token_file.write_text(TOKEN + '\n', encoding='utf-8')
        ob.restrict_permissions(token_file)
        if os.name == 'nt':
            widened = subprocess.run(['icacls', str(token_file), '/grant', 'BUILTIN\\Users:(R)'],
                                     capture_output=True, text=True)
            if widened.returncode != 0:
                self.skipTest(f'could not widen the ACL: {widened.stderr or widened.stdout}')
        else:
            os.chmod(token_file, 0o644)
        config = self.config(token_file=str(token_file))
        path = self.write_config(config)
        result = subprocess.run([sys.executable, str(SCRIPT), 'run', '--mode', 'full',
                                 '--config', str(path)],
                                capture_output=True, text=True,
                                env={k: v for k, v in os.environ.items()
                                     if k != 'OWNER_BACKUP_TOKEN'})
        self.assertEqual(result.returncode, ob.EXIT_REFUSED, result.stderr)
        self.assertIn('credential_permissions', result.stderr)

    def test_failure_exits_two_and_writes_notify(self):
        with Server() as server:
            server.fake.fail_reason = 'archive_too_large: 9 GB exceeds the limit'
            config = self.config(server)
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'archive', '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_FAIL, result.stderr)
        notify = (self.log_dir / 'NOTIFY.txt').read_text(encoding='utf-8')
        self.assertIn('FAILED', notify)
        self.assertIn('archive_too_large', notify)
        self.assertIn('previous good backup was left untouched', notify)
        events = [event['event'] for event in self.log_events()]
        self.assertIn('backup_failed', events)
        self.assertIn('notify_written', events)
        self.assertEqual(list(self.backup_dir.glob('*.zip*')), [])


# --------------------------------------------------------------------------- end to end
class EndToEndTests(Base):
    def test_encrypted_full_run_stores_and_verifies(self):
        ob.create_key(self.key_file)
        with Server() as server:
            config = self.config(server, encrypt=True)
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'full', '--config', str(path), '--json'])
            self.assertEqual(result.returncode, ob.EXIT_OK, result.stdout + result.stderr)
            stored = list(self.backup_dir.glob('owner-backup-full-*.zip.enc'))
            self.assertEqual(len(stored), 1)
            self.assertEqual(sorted(item.name for item in self.backup_dir.iterdir()),
                             sorted([stored[0].name, stored[0].name + '.json']),
                             'a finished run leaves the archive and its metadata, nothing else')
            self.assertEqual(stored[0].read_bytes()[:8], ob.MAGIC)
            self.assertTrue(ob.file_is_owner_only(stored[0]))
            meta = json.loads(stored[0].with_name(stored[0].name + '.json').read_text())
            self.assertTrue(meta['verified'])
            self.assertTrue(meta['encrypted'])
            self.assertEqual(meta['plain_sha256'], digest(server.fake.archive))
            self.assertEqual(meta['job_id'], JOB_ID)
            second = self.run_cli(['verify', str(stored[0]), '--config', str(path)])
            self.assertEqual(second.returncode, ob.EXIT_OK, second.stdout + second.stderr)
            self.assertIn('AES-256-GCM', second.stdout)
            self.assertIn('checksums.sha256', second.stdout)
            plan = self.run_cli(['restore-plan', str(stored[0]), '--config', str(path)])
            self.assertEqual(plan.returncode, ob.EXIT_OK, plan.stdout + plan.stderr)
            self.assertIn('Restore plan for', plan.stdout)
            self.assertIn('before-restore', plan.stdout)
            self.assertIn('verify', plan.stdout)
        events = [event['event'] for event in self.log_events()]
        for expected in ('backup_started', 'job_created', 'job_succeeded',
                         'download_link_issued', 'download_complete', 'download_verified',
                         'archive_verified', 'archive_encrypted', 'backup_ok'):
            self.assertIn(expected, events)
        accepted = self.log_events('job_payload_accepted')
        self.assertEqual(accepted[0]['payload'], {'kind': 'full', 'include_attachments': True})

    def test_archive_mode_is_retained_while_incrementals_are_pruned(self):
        # Three existing verified incrementals, keep-last-2: the new one makes four, so the
        # oldest goes. The archive file from an earlier month must survive untouched.
        self.backup_dir.mkdir(parents=True)
        archive_name = 'owner-backup-archive-20261101T000000Z-aaaaaaaa.zip.enc'
        (self.backup_dir / archive_name).write_bytes(b'monthly')
        (self.backup_dir / (archive_name + '.json')).write_text(json.dumps(
            {'class': 'archive', 'stamp': '20261101T000000Z', 'verified': True,
             'encrypted': True}))
        for day in ('01', '02', '03'):
            name = f'owner-backup-incremental-202612{day}T000000Z-bbbbbbbb.zip.enc'
            (self.backup_dir / name).write_bytes(b'old')
            (self.backup_dir / (name + '.json')).write_text(json.dumps(
                {'class': 'incremental', 'stamp': f'202612{day}T000000Z', 'verified': True,
                 'encrypted': True}))
        with Server() as server:
            config = self.config(server, encrypt=False,
                                 retention={'incremental': 2, 'full': 2})
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'incremental', '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_OK, result.stdout + result.stderr)
        remaining = sorted(item.name for item in self.backup_dir.iterdir())
        self.assertIn(archive_name, remaining)
        incrementals = [name for name in remaining
                        if name.startswith('owner-backup-incremental-')
                        and name.endswith(('.zip', '.zip.enc'))]
        self.assertEqual(len(incrementals), 2)
        self.assertNotIn('owner-backup-incremental-20261201T000000Z-bbbbbbbb.zip.enc',
                         remaining)

    def test_incremental_is_not_claimed_when_the_server_builds_a_full_copy(self):
        with Server() as server:
            server.fake.server_kind = 'database'       # what RC.2-B really builds
            path = self.write_config(self.config(server))
            result = self.run_cli(['run', '--mode', 'incremental', '--config', str(path),
                                   '--json'])
            self.assertEqual(result.returncode, ob.EXIT_OK, result.stderr)
            self.assertIn('WARNING', result.stdout)
            stored = list(self.backup_dir.glob('owner-backup-incremental-*.zip'))
            meta = json.loads(stored[0].with_name(stored[0].name + '.json').read_text())
        self.assertFalse(meta['mode_honoured'])
        self.assertEqual(meta['server_kind'], 'database')
        self.assertEqual(meta['class'], 'incremental')
        downgrade = self.log_events('mode_downgraded')
        self.assertEqual(len(downgrade), 1)
        self.assertIn('not an incremental backup', downgrade[0]['note'])

    def test_incremental_is_marked_honoured_when_the_server_supports_it(self):
        with Server() as server:
            server.fake.server_kind = 'incremental'
            path = self.write_config(self.config(server))
            result = self.run_cli(['run', '--mode', 'incremental', '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_OK, result.stderr)
        self.assertNotIn('cannot build', result.stdout)
        stored = list(self.backup_dir.glob('owner-backup-incremental-*.zip'))
        meta = json.loads(stored[0].with_name(stored[0].name + '.json').read_text())
        self.assertTrue(meta['mode_honoured'])
        self.assertEqual(self.log_events('mode_downgraded'), [])

    def test_incremental_job_kind_is_sent(self):
        with Server() as server:
            config = self.config(server)
            path = self.write_config(config)
            result = self.run_cli(['run', '--mode', 'incremental', '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_OK, result.stderr)
        create = [call for call in server.fake.tool_calls if call['name'] == 'backup_create']
        self.assertEqual(create[0]['arguments'],
                         {'kind': 'incremental', 'include_attachments': True})

    def test_payload_negotiation_falls_back_and_is_logged(self):
        class StrictBridge:
            def __init__(self):
                self.calls = []

            def call(self, tool, arguments=None):
                self.calls.append(dict(arguments or {}))
                if 'kind' in (arguments or {}):
                    raise ob.BridgeError('bridge_error: unexpected keyword argument kind')
                return {'job': {'id': JOB_ID, 'state': 'queued'}}

        strict = StrictBridge()
        log = ob.Logger(self.log_dir / 'owner-backup.jsonl')
        job = ob.Bridge.create_job(strict, 'incremental', log=log)
        self.assertEqual(job['id'], JOB_ID)
        self.assertEqual(strict.calls, [{'kind': 'incremental', 'include_attachments': True},
                                        {'include_attachments': True}])
        self.assertEqual(len(self.log_events('job_payload_retry')), 1)

    def test_verify_refuses_an_archive_whose_member_does_not_match(self):
        archive = self.backup_dir / 'owner-backup-full-20260101T000000Z-cccccccc.zip'
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(build_archive(break_member=True))
        config = self.config()
        path = self.write_config(config)
        result = self.run_cli(['verify', str(archive), '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_FAIL, result.stdout + result.stderr)
        self.assertIn('archive_member_mismatch', result.stderr)

    def test_verify_refuses_an_archive_without_checksums(self):
        archive = self.backup_dir / 'owner-backup-full-20260101T000000Z-dddddddd.zip'
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(build_archive(omit_checksums=True))
        path = self.write_config(self.config())
        result = self.run_cli(['verify', str(archive), '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_FAIL)
        self.assertIn('archive_checksums_missing', result.stderr)

    def test_verify_missing_file_fails_cleanly(self):
        path = self.write_config(self.config())
        result = self.run_cli(['verify', str(self.tmp / 'nope.zip'), '--config', str(path)])
        self.assertEqual(result.returncode, ob.EXIT_FAIL)
        self.assertIn('archive_missing', result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_status_cli_reads_a_real_run(self):
        with Server() as server:
            config = self.config(server)
            path = self.write_config(config)
            run = self.run_cli(['run', '--mode', 'full', '--config', str(path)])
            self.assertEqual(run.returncode, ob.EXIT_OK, run.stderr)
            status = self.run_cli(['status', '--config', str(path), '--json'])
        self.assertEqual(status.returncode, ob.EXIT_OK, status.stderr)
        payload = json.loads(status.stdout)
        self.assertEqual(payload['backups'], 1)
        self.assertIn('full', payload['last_success'])
        self.assertFalse(payload['schedule']['installed'])
        self.assertTrue(payload['encryption'].startswith('AES-256-GCM')
                        or 'unavailable' in payload['encryption'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
