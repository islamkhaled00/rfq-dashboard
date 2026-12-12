"""Beta.2 P0-3: outbound (SSRF) policy regression tests.

Two layers, both real:

* policy decisions over injected DNS answers (no sockets), including the rebinding case
  where a public name answers with a private address, and the mixed-answer case;
* an isolated local fixture server reached through the development switch, which is the
  only place http and loopback are allowed - and which a ``RFQ_ENV=production`` process
  refuses even when the caller asks for it.

Nothing here contacts the internet.
"""
import json
import os
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PUBLIC_V4 = '93.184.216.34'
PUBLIC_V6 = '2606:2800:220:1:248:1893:25c8:1946'


def resolver(answers=()):
    def resolve(host, port):
        return list(answers)
    return resolve


class PolicyTests(unittest.TestCase):
    def approve(self, url, **kwargs):
        from ai_bridge.netguard import approve
        kwargs.setdefault('resolver', resolver([PUBLIC_V4]))
        return approve(url, **kwargs)

    def test_public_https_is_pinned_to_the_validated_address(self):
        target = self.approve('https://api.example.com/v1/rfqs')
        self.assertEqual((target.host, target.port, target.scheme), ('api.example.com', 443, 'https'))
        self.assertEqual(target.address, PUBLIC_V4)
        self.assertEqual(self.approve('https://api.example.com:443').address, PUBLIC_V4)

    def test_non_https_and_odd_ports_are_refused(self):
        from ai_bridge.netguard import OutboundRefused
        for url in ('http://api.example.com', 'ftp://api.example.com', 'file:///etc/passwd',
                    'javascript:alert(1)', 'https://api.example.com:22',
                    'https://api.example.com:4433', 'https://api.example.com:80'):
            with self.subTest(url=url):
                with self.assertRaises(OutboundRefused) as caught:
                    self.approve(url)
                self.assertIn(caught.exception.reason, ('scheme', 'port'))

    def test_embedded_credentials_and_obfuscated_authorities_are_refused(self):
        from ai_bridge.netguard import OutboundRefused
        for url, reason in [
            ('https://user:secret@api.example.com', 'authority'),
            ('https://api.example.com#frag', 'authority'),
            ('https://%31%32%37.0.0.1', 'encoded_authority'),
            ('https://api.example.com./v1', 'ambiguous_host'),
            ('https://api.example.com\\@evil.example', 'authority'),
            ('https://localhost', 'reserved_name'),
            ('https://metadata.google.internal', 'reserved_name'),
            ('https://printer.local', 'reserved_name'),
        ]:
            with self.subTest(url=url):
                with self.assertRaises(OutboundRefused) as caught:
                    self.approve(url)
                self.assertEqual(caught.exception.reason, reason)

    def test_private_literal_addresses_are_refused(self):
        from ai_bridge.netguard import OutboundRefused
        for url in ('https://127.0.0.1', 'https://169.254.169.254/latest/meta-data/',
                    'https://10.1.2.3', 'https://192.168.1.1', 'https://[::1]',
                    'https://[fd00:ec2::254]', 'https://100.64.0.1', 'https://0.0.0.0'):
            with self.subTest(url=url):
                with self.assertRaises(OutboundRefused) as caught:
                    self.approve(url)
                self.assertEqual(caught.exception.reason, 'private_address')

    def test_dns_rebinding_is_refused_in_both_shapes(self):
        from ai_bridge.netguard import OutboundRefused, approve
        # A public name that answers with an internal address.
        for answers in (['127.0.0.1'], ['169.254.169.254'], ['10.0.0.7'],
                        [PUBLIC_V4, '192.168.0.10']):  # mixed answers are not "mostly public"
            with self.subTest(answers=answers):
                with self.assertRaises(OutboundRefused) as caught:
                    approve('https://api.example.com', resolver=resolver(answers))
                self.assertEqual(caught.exception.reason, 'rebinding')
        # Numeric and IPv6 forms that a resolver would turn into loopback.
        for answers in (['2130706433'], ['::ffff:127.0.0.1']):
            with self.subTest(answers=answers):
                with self.assertRaises(OutboundRefused):
                    approve('https://rebind.example.com', resolver=resolver(answers))
        # A public IPv6 answer is accepted and pinned.
        pinned = approve('https://api.example.com', resolver=resolver([PUBLIC_V6]))
        self.assertEqual(pinned.address, PUBLIC_V6)

    def test_unresolvable_host_is_refused_not_guessed(self):
        from ai_bridge.netguard import OutboundRefused, approve
        with self.assertRaises(OutboundRefused) as caught:
            approve('https://api.example.com', resolver=resolver([]))
        self.assertEqual(caught.exception.reason, 'unresolvable')

    def test_development_switch_is_narrow_and_cannot_survive_production(self):
        from ai_bridge.netguard import OutboundRefused, approve
        dev = approve('http://127.0.0.1:8899/health', allow_development=True,
                      allowed_ports=(8899,))
        self.assertEqual((dev.scheme, dev.address, dev.port), ('http', '127.0.0.1', 8899))
        # Private LAN and cloud metadata stay refused even in development.
        for url in ('http://10.0.0.5:8899/', 'http://169.254.169.254:8899/'):
            with self.subTest(url=url):
                with self.assertRaises(OutboundRefused):
                    approve(url, allow_development=True, allowed_ports=(8899,))
        # And the switch itself dies in a production process.
        previous = os.environ.get('RFQ_ENV')
        os.environ['RFQ_ENV'] = 'production'
        try:
            with self.assertRaises(OutboundRefused) as caught:
                approve('http://127.0.0.1:8899/health', allow_development=True,
                        allowed_ports=(8899,))
            self.assertEqual(caught.exception.reason, 'scheme')
        finally:
            if previous is None:
                os.environ.pop('RFQ_ENV', None)
            else:
                os.environ['RFQ_ENV'] = previous

    def test_request_limits_are_validated_before_any_socket(self):
        from ai_bridge.netguard import OutboundLimit, fetch
        for kwargs in ({'method': 'DELETE'}, {'max_bytes': 10}, {'max_redirects': 9}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(OutboundLimit):
                    fetch('https://api.example.com', resolver=resolver([PUBLIC_V4]), **kwargs)


class _Fixture(BaseHTTPRequestHandler):
    """A local server that behaves like the hostile cases the policy must survive."""

    def log_message(self, *args):
        pass

    def _send(self, body=b'', status=200, headers=None):
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header('content-length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_GET(self):
        if self.path == '/ok':
            self._send(json.dumps({'ok': True}).encode())
        elif self.path == '/ok2':
            self._send(b'second')
        elif self.path == '/echo-auth':
            self._send(json.dumps({'authorization': self.headers.get('authorization', '')}).encode())
        elif self.path == '/jump':
            self._send(b'', 302, {'location': '/echo-auth'})
        elif self.path == '/offsite':
            self._send(b'', 302, {'location': f'http://127.0.0.1:{self.server.other_port}/ok'})
        elif self.path == '/loop':
            self._send(b'', 302, {'location': '/loop'})
        elif self.path == '/big':
            self._send(b'x' * (2 * 1024 * 1024))
        elif self.path == '/slow':
            time.sleep(2)
            self._send(b'late')
        else:
            self._send(b'missing', 404)


class DevFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servers = []
        cls.port = cls._serve()
        cls.other_port = cls._serve()
        for server in cls.servers:
            server.other_port = cls.other_port if server.server_address[1] == cls.port else cls.port

    @classmethod
    def _serve(cls):
        server = ThreadingHTTPServer(('127.0.0.1', 0), _Fixture)
        server.other_port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.servers.append(server)
        return server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers:
            server.shutdown()
            server.server_close()

    def url(self, path, port=None):
        return f'http://127.0.0.1:{port or self.port}{path}'

    def test_approved_local_request_returns_real_bytes(self):
        from ai_bridge.netguard import fetch
        result = fetch(self.url('/ok'), allow_development=True,
                       allowed_ports=(self.port,))
        self.assertEqual(result['status'], 200)
        self.assertEqual(json.loads(result['body']), {'ok': True})
        self.assertEqual(result['address'], '127.0.0.1')
        self.assertEqual(result['redirects'], 0)

    def test_same_host_redirect_is_followed_with_headers(self):
        from ai_bridge.netguard import fetch
        result = fetch(self.url('/jump'), allow_development=True, allowed_ports=(self.port,),
                       headers={'Authorization': 'Bearer synthetic'})
        self.assertEqual(result['redirects'], 1)
        self.assertEqual(json.loads(result['body'])['authorization'], 'Bearer synthetic')

    def test_redirect_to_another_port_is_refused(self):
        from ai_bridge.netguard import OutboundRefused, fetch
        with self.assertRaises(OutboundRefused) as caught:
            fetch(self.url('/offsite'), allow_development=True, allowed_ports=(self.port,))
        self.assertEqual(caught.exception.reason, 'port')

    def test_redirect_loop_and_oversize_are_refused(self):
        from ai_bridge.netguard import OutboundLimit, fetch
        with self.assertRaises(OutboundLimit):
            fetch(self.url('/loop'), allow_development=True, allowed_ports=(self.port,),
                  max_redirects=2)
        with self.assertRaises(OutboundLimit) as caught:
            fetch(self.url('/big'), allow_development=True, allowed_ports=(self.port,),
                  max_bytes=4096)
        self.assertEqual(caught.exception.status, 413)

    def test_slow_destination_times_out(self):
        from ai_bridge.netguard import OutboundLimit, fetch
        with self.assertRaises(OutboundLimit) as caught:
            fetch(self.url('/slow'), allow_development=True, allowed_ports=(self.port,),
                  timeout=0.3)
        self.assertEqual(caught.exception.status, 504)

    def test_the_same_destination_is_refused_without_the_dev_switch(self):
        from ai_bridge.netguard import OutboundRefused, fetch
        with self.assertRaises(OutboundRefused) as caught:
            fetch(self.url('/ok'), allowed_ports=(self.port,))
        self.assertEqual(caught.exception.reason, 'scheme')

    def test_connection_uses_the_validated_address_not_the_name(self):
        """The pinning contract: whatever the resolver said is what gets dialled."""
        from ai_bridge.netguard import fetch
        seen = {}

        class Recorder:
            def request(self, method, path, body=None, headers=None):
                seen['path'] = path

            def getresponse(self):
                class R:
                    status = 200
                    def getheaders(self):
                        return []
                    def read(self, size):
                        return b''
                return R()

            def close(self):
                pass

        def connector(target, timeout, context):
            seen['address'] = target.address
            return Recorder()

        fetch('https://api.example.com/thing?x=1', resolver=resolver([PUBLIC_V4]),
              connector=connector)
        self.assertEqual(seen['address'], PUBLIC_V4)
        self.assertEqual(seen['path'], '/thing?x=1')


class ConnectorFetchTests(unittest.TestCase):
    """The guard is not advisory: the connector entry point uses it and logs refusals."""

    def test_connector_fetch_refuses_internal_resolution_and_records_the_attempt(self):
        import tempfile
        from pathlib import Path
        from ai_bridge import netguard
        from ai_bridge.connectors import Connectors
        from ai_bridge.platforms import Platforms
        from ai_bridge.store import Store

        scratch = Path(__file__).resolve().parents[2] / 'platform-qa-scratch'
        scratch.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=scratch)
        try:
            store = Store(Path(tmp.name))
            platforms = Platforms(store)
            platforms.add('made-in-egypt', 'Made in Egypt', 'https://api.example.com',
                          'oauth2', ['read'])
            connectors = Connectors(platforms, store)
            original = netguard.resolve_hosts
            netguard.resolve_hosts = lambda host, port: ['169.254.169.254']
            try:
                with self.assertRaises(netguard.OutboundRefused) as caught:
                    connectors.fetch('made-in-egypt', '/v1/rfqs')
            finally:
                netguard.resolve_hosts = original
            self.assertEqual(caught.exception.reason, 'rebinding')
            history = connectors.history()
            self.assertEqual(history[0]['op'], 'fetch')
            self.assertFalse(history[0]['ok'])
            self.assertIn('outbound_refused', history[0]['detail'])
        finally:
            tmp.cleanup()


if __name__ == '__main__':
    unittest.main()
