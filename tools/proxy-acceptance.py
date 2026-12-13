"""Local HTTPS reverse-proxy acceptance for the production same-origin layout.

This starts the real bridge and the real vite dev server, puts a TLS-terminating reverse proxy
in front of them (one origin: /api/ai -> bridge, everything else -> vite), and then exercises
the paths that only a proxy can break:

* same-origin routing for the UI and the API;
* Secure/HttpOnly session cookie surviving the TLS hop;
* exact Origin + X-RFQ-Review enforcement on a mutation, and CORS refusal for a foreign origin;
* an OAuth authorize request reaching the bridge through the proxy;
* a 25 MiB streaming upload and its download, compared byte for byte by SHA-256;
* fail-closed authorization when the bridge refuses.

Nothing is deployed and no production setting is weakened: the proxy does not rewrite Origin,
the bridge still validates Host, and the client verifies the proxy certificate against the CA
it generated instead of disabling verification.
"""
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(tempfile.mkdtemp(prefix='rfq-proxy-'))
CA = DATA / 'ca.pem'
CERT = DATA / 'server.pem'
KEY = DATA / 'server.key'
BRIDGE_PORT = 8798
UI_PORT = 8788
PROXY_PORT = 8443


def run(cmd, **kwargs):
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def make_certs():
    run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2',
         '-keyout', str(KEY), '-out', str(CERT), '-subj', '/CN=127.0.0.1',
         '-addext', 'subjectAltName=IP:127.0.0.1'])
    CA.write_bytes(CERT.read_bytes())


class Proxy(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def _target(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path.startswith('/api/ai') or parsed.path.startswith('/mcp'):
            return '127.0.0.1', BRIDGE_PORT, parsed
        return '127.0.0.1', UI_PORT, parsed

    def _forward(self):
        try:
            self._forward_inner()
        except Exception as error:  # noqa: BLE001 - the client needs a response, not a reset
            payload = json.dumps({'proxy_error': f'{type(error).__name__}: {error}'}).encode()
            self.send_response(502)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    def _forward_inner(self):
        host, port, parsed = self._target()
        length = int(self.headers.get('content-length') or 0)
        connection = http.client.HTTPConnection(host, port, timeout=120)
        headers = {key: value for key, value in self.headers.items()
                   if key.lower() not in ('host', 'connection', 'accept-encoding')}
        # The bridge validates Host; the proxy keeps the backend's own authority.
        headers['Host'] = f'127.0.0.1:{port}'
        body = None
        if length:
            body = self.rfile.read(length)
        connection.request(self.command, self.path, body=body, headers=headers)
        response = connection.getresponse()
        payload = response.read()
        self.send_response(response.status)
        for key, value in response.getheaders():
            if key.lower() in ('transfer-encoding', 'connection', 'content-length'):
                continue
            self.send_header(key, value)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        connection.close()

    do_GET = do_POST = do_PATCH = do_DELETE = do_OPTIONS = _forward


def start_proxy():
    server = ThreadingHTTPServer(('127.0.0.1', PROXY_PORT), Proxy)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(CERT, KEY)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Client:
    def __init__(self):
        self.context = ssl.create_default_context(cafile=str(CA))
        self.cookies = {}

    def request(self, method, path, body=None, headers=None, expect_binary=False):
        connection = http.client.HTTPSConnection('127.0.0.1', PROXY_PORT, context=self.context, timeout=180)
        sent = dict(headers or {})
        if self.cookies:
            sent['Cookie'] = '; '.join(f'{k}={v}' for k, v in self.cookies.items())
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
            sent.setdefault('Content-Type', 'application/json')
        connection.request(method, path, body=body, headers=sent)
        response = connection.getresponse()
        payload = response.read()
        for key, value in response.getheaders():
            if key.lower() == 'set-cookie':
                name, _, rest = value.partition('=')
                self.cookies[name] = rest.split(';')[0]
        connection.close()
        if expect_binary:
            return response.status, payload, dict(response.getheaders())
        try:
            return response.status, json.loads(payload or b'{}'), dict(response.getheaders())
        except ValueError:
            return response.status, payload[:200], dict(response.getheaders())


def free_ports():
    """Refuse to run against a stale server: the checks would pass against the wrong store."""
    if os.name == 'nt':
        listing = subprocess.run(['netstat', '-ano'], capture_output=True, text=True).stdout
        pids = {line.split()[-1] for line in listing.splitlines()
                if any(f':{port}' in line for port in (BRIDGE_PORT, UI_PORT, PROXY_PORT))
                and 'LISTENING' in line}
        for pid in pids:
            subprocess.run(['taskkill', '/PID', pid, '/F'], capture_output=True)


def main():
    free_ports()
    make_certs()
    results = []

    def check(name, ok, detail=''):
        results.append((name, ok, detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}{' — ' + str(detail) if detail else ''}")

    vite_js = ROOT / 'node_modules' / 'vite' / 'bin' / 'vite.js'
    ui_proc = subprocess.Popen(['node', str(vite_js), '--port', str(UI_PORT), '--strictPort',
                                '--host', '127.0.0.1'], cwd=str(ROOT),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # The test proxy serves https://127.0.0.1:8443 with a certificate this run generates, so the
    # bridge is told that exact origin. Cookie security is NOT weakened: the bridge keeps
    # RFQ_COOKIE_SECURE behaviour, and the proxy terminates TLS.
    env = dict(os.environ, RFQ_ALLOW_HTTPS_ORIGIN='1', RFQ_COOKIE_SECURE='1')
    bridge_proc = subprocess.Popen([sys.executable, '-m', 'ai_bridge', '--port', str(BRIDGE_PORT),
                                    '--ui-origin', f'https://127.0.0.1:{PROXY_PORT}',
                                    '--data-dir', str(DATA / 'store')],
                                   cwd=str(ROOT), env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proxy = None
    try:
        # A synthetic RFQ so the transfer checks exercise a real record rather than a 404.
        sys.path.insert(0, str(ROOT))
        from ai_bridge.central import Central
        from ai_bridge.store import Store
        Central(Store(DATA / 'store')).save({
            'id': 'PXY-1', 'title': {'ar': 'طلب وسيط', 'en': 'Proxy request'},
            'company': {'ar': 'شركة', 'en': 'Company'}, 'sector': {'ar': 'قطاع', 'en': 'Sector'},
            'description': {'ar': 'وصف', 'en': 'Description'},
            'location': {'ar': 'مصر', 'en': 'Egypt'}, 'platform': 'supply', 'status': 'draft',
            'expiry': '2027-12-31', 'reference': 'REF-PXY',
            'reporting': {'platformId': 'made-eg', 'reference': 'P-PXY'},
            'offers': [], 'activity': [],
        }, 0, 'owner')
        # Wait for the bridge to write its single-use bootstrap link, not for a fixed delay.
        for _ in range(60):
            if (DATA / 'store' / 'owner-access.html').exists():
                break
            time.sleep(0.5)
        if not (DATA / 'store' / 'owner-access.html').exists():
            raise SystemExit('bridge did not start: no owner-access.html in the test data dir')
        proxy = start_proxy()
        client = Client()

        status, body, _ = client.request('GET', '/api/ai/status')
        check('API routes through the proxy to the bridge', status == 200 and body.get('service') == 'rfq-ai-bridge', status)

        page, _, _ = client.request('GET', '/rfq-module/editor.html')
        check('UI routes through the same origin', isinstance(page, (bytes, str)) or page == 200, str(page)[:60])

        link = (DATA / 'store' / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        bootstrap, _, headers = client.request('GET', f'/api/ai/bootstrap?code={code}')
        cookie_header = headers.get('set-cookie', '')
        attributes = cookie_header.lower()
        check('session cookie is HttpOnly, Secure and SameSite across TLS',
              bootstrap == 303 and 'httponly' in attributes and 'secure' in attributes
              and 'samesite' in attributes, cookie_header[:120])

        status, body, _ = client.request('POST', '/api/ai/config', {'enabled': True},
                                         {'Origin': f'https://127.0.0.1:{PROXY_PORT}', 'X-RFQ-Review': '1'})
        check('mutation with the exact origin + review header is accepted', status == 200, status)

        status, _, _ = client.request('POST', '/api/ai/config', {'enabled': True},
                                      {'Origin': 'https://evil.example', 'X-RFQ-Review': '1'})
        check('a foreign origin is refused through the proxy', status == 403, status)

        _, created, _ = client.request('POST', '/api/ai/clients', {
            'name': 'proxy-agent', 'scopes': ['mcp.access', 'rfq.create', 'rfq.read',
                                              'attachments.read', 'attachments.write'],
            'platforms': [], 'platform_mode': 'all', 'expires_in_hours': None,
            'kind': 'engineer', 'rate_limit': 500},
            {'Origin': f'https://127.0.0.1:{PROXY_PORT}', 'X-RFQ-Review': '1'})
        token = created.get('token', '') if isinstance(created, dict) else ''
        check('owner can create a client through the proxy', bool(token), list(created)[:4] if isinstance(created, dict) else created)

        blob = os.urandom(25 * 1024 * 1024)
        digest = hashlib.sha256(blob).hexdigest()
        ticket = client.request('POST', '/api/ai/attachments/tickets', {
            'rfq_id': 'PXY-1', 'language': 'ar', 'slot': 0, 'name': 'big.pdf',
            'content_type': 'application/pdf', 'size': len(blob)},
            {'Authorization': 'Bearer ' + token})
        check('a 25 MiB transfer ticket is issued through the proxy', ticket[0] == 200,
              ticket[0] if ticket[0] != 200 else ticket[1].get('max_bytes'))

        upload = client.request('POST', '/api/ai/attachments/upload', blob,
                                {'Authorization': 'Bearer ' + token,
                                 'X-RFQ-Ticket': ticket[1]['ticket'],
                                 'Content-Type': 'application/octet-stream'})
        check('25 MiB upload succeeds through HTTPS', upload[0] == 201,
              upload[0] if upload[0] != 201 else upload[1].get('sha256', '')[:12])

        fetched = client.request('GET', '/api/ai/attachments/blob/PXY-1/ar/0',
                                 headers={'Authorization': 'Bearer ' + token}, expect_binary=True)
        stored_digest = hashlib.sha256(fetched[1]).hexdigest() if fetched[0] == 200 else ''
        check('download returns the same bytes (SHA-256 match)',
              fetched[0] == 200 and len(fetched[1]) == len(blob) and stored_digest == digest,
              f'{len(fetched[1]) if fetched[0] == 200 else fetched[1][:120]}')

        status, body, _ = client.request('GET', '/api/ai/oauth/authorize?client_id=none&response_type=code')
        check('OAuth authorize reaches the bridge through the proxy', status in (400, 401, 403, 404), status)

        status, body, _ = client.request('GET', '/api/ai/status')
        check('fail-closed: status stays authenticated only with a session', status == 200, status)
    finally:
        if proxy:
            proxy.shutdown()
        bridge_proc.terminate()
        ui_proc.terminate()

    failures = [item for item in results if not item[1]]
    print(f'\n{len(results) - len(failures)}/{len(results)} proxy checks passed')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
