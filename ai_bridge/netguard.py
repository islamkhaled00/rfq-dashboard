"""Outbound request policy (Beta.2, P0-3).

Beta.1.1 had URL-string validation only: HTTPS, ports 443/8443, no userinfo, a short
blocklist of names, and literal private IPs refused. That cannot stop the actual attack,
because the name is resolved *later*, by the HTTP client, at call time:

* a public name that resolves to ``127.0.0.1`` or ``169.254.169.254`` (DNS rebinding),
* a redirect to an internal host,
* a numeric/encoded host (``2130706433``, ``%31%32%37.0.0.1``, ``localhost.``),
* a URL whose authority the client and this validator parse differently.

This module is the single sanctioned way for the bridge (or a connector it hosts) to make
an outbound request. It enforces, in this order:

1. **Parse the URL into one authority.** Scheme must be ``https`` (``http`` only under an
   explicit, non-production development switch), no userinfo/fragment/query-as-authority,
   no percent-encoded or backslash-obfuscated authority, no trailing dot.
2. **Port allow-list.** ``443``/``8443`` (the two approved HTTPS ports) in production;
   development fixtures may add their own port explicitly, never through wildcards.
3. **Resolve once, then decide.** Every address the name resolves to (IPv4 *and* IPv6) is
   checked against the refused ranges. If any answer is refused, the request is refused -
   a name with a mixed answer set is not "mostly public".
4. **Connect to the validated address, not to the name.** The socket is opened to the
   resolved IP and TLS is negotiated with the *hostname* (SNI + certificate check), which
   removes the time-of-check/time-of-use gap that a second lookup would reopen.
5. **Redirects are re-validated hop by hop** against the same policy, with a hop limit;
   ``Authorization``/``Cookie`` headers are dropped as soon as the host changes.
6. **Bounded responses.** A wall-clock timeout and a byte cap, enforced while reading.

Residual risk that no application-level code can remove is listed in
``docs/security/SSRF_RESIDUAL_RISK.md``; egress firewalling at the host is still required.
"""
from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
from urllib.parse import urlsplit, urljoin

from .store import BridgeError

#: Ports allowed for a production destination.
PRODUCTION_PORTS = (443, 8443)
DEFAULT_TIMEOUT = 10.0
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 3

#: Every range that is not a public destination. Covers IPv4 and IPv6, including the
#: IPv4-mapped and cloud-metadata forms.
REFUSED_NETWORKS = tuple(
    ipaddress.ip_network(net) for net in (
        '0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
        '172.16.0.0/12', '192.0.0.0/24', '192.0.2.0/24', '192.168.0.0/16',
        '198.18.0.0/15', '198.51.100.0/24', '203.0.113.0/24', '224.0.0.0/4',
        '240.0.0.0/4', '255.255.255.255/32',
        '::/128', '::1/128', '::ffff:0:0/96', '64:ff9b::/96', '100::/64',
        '2001:db8::/32', 'fc00::/7', 'fe80::/10', 'ff00::/8', 'fd00:ec2::254/128',
    )
)
REFUSED_NAMES = {
    'localhost', 'localhost.localdomain', 'metadata', 'metadata.google.internal',
    'instance-data', 'metadata.azure.internal',
}
#: Suffixes that are never a public destination, even though they resolve.
REFUSED_SUFFIXES = ('.localhost', '.local', '.internal', '.localdomain', '.home.arpa')
#: Formats a browser/client may normalise differently from this parser.
_ENCODING_MARKERS = ('%', '\\', '@', '\x00', ' ')


class OutboundRefused(BridgeError):
    """A refusal: the destination is not an approved public HTTPS endpoint."""

    def __init__(self, reason, message):
        super().__init__(403, f'outbound_refused ({reason}): {message}')
        self.reason = reason


class OutboundLimit(BridgeError):
    """The destination was approved but the exchange broke a limit."""

    def __init__(self, message, status=504):
        super().__init__(status, f'outbound_failed: {message}')


LOOPBACK_NETWORKS = (ipaddress.ip_network('127.0.0.0/8'), ipaddress.ip_network('::1/128'))


def _refused_address(text, allow_development=False):
    """Is this address a non-public destination?

    Loopback is the *only* exception the development switch can open, because the
    fixtures and the mock connector live on 127.0.0.1. Private LAN ranges, cloud
    metadata and every other reserved block stay refused even in development.
    """
    try:
        address = ipaddress.ip_address(text.split('%', 1)[0])
    except ValueError:
        return True  # an unparseable answer is not a public destination
    if any(address in network for network in LOOPBACK_NETWORKS):
        return not allow_development
    return any(address in network for network in REFUSED_NETWORKS)


def _check_host_text(host, hostname_raw):
    if any(marker in hostname_raw for marker in _ENCODING_MARKERS):
        raise OutboundRefused('encoded_authority', 'host must be a plain ASCII name or address')
    if host != host.lower() or host.endswith('.'):
        raise OutboundRefused('ambiguous_host', f'"{host or hostname_raw}" is not a canonical host')
    if host in REFUSED_NAMES or any(host.endswith(suffix) for suffix in REFUSED_SUFFIXES):
        raise OutboundRefused('reserved_name', f'"{host}" is a reserved or internal name')
    if not host:
        raise OutboundRefused('missing_host', 'no destination host')


def resolve_hosts(host, port):
    """All addresses a host resolves to. Injected in tests to model DNS answers."""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as failure:
        raise OutboundRefused('unresolvable', f'"{host}" did not resolve ({failure})') from None
    addresses = []
    for info in infos:
        address = info[4][0]
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise OutboundRefused('unresolvable', f'"{host}" returned no address')
    return addresses


class ApprovedTarget:
    """One validated destination: the URL, its host, and the address to connect to."""

    def __init__(self, url, scheme, host, port, address):
        self.url = url
        self.scheme = scheme
        self.host = host
        self.port = port
        self.address = address

    def __repr__(self):
        return f'ApprovedTarget({self.scheme}://{self.host}:{self.port} -> {self.address})'


def approve(url, *, allow_development=False, allowed_ports=None, resolver=None):
    """Validate one outbound URL and pin it to a checked address.

    ``allow_development`` is the *only* way to reach http or a non-443 port, and it is
    refused whenever ``RFQ_ENV=production`` is set in the environment - so a development
    fixture cannot be enabled by accident in a production process.
    """
    import os

    if os.environ.get('RFQ_ENV', '').strip().lower() == 'production':
        allow_development = False
    if not isinstance(url, str) or not 8 <= len(url) <= 2048:
        raise OutboundRefused('invalid_url', 'destination must be a URL string')
    parts = urlsplit(url)
    scheme = (parts.scheme or '').lower()
    if scheme not in ('https', 'http'):
        raise OutboundRefused('scheme', f'scheme "{scheme or "none"}" is not allowed')
    if scheme == 'http' and not allow_development:
        raise OutboundRefused('scheme', 'only https destinations are allowed in production')
    if parts.fragment or parts.username or parts.password:
        raise OutboundRefused('authority', 'URL must not embed credentials or a fragment')
    raw_host = parts.netloc.rsplit(':', 1)[0] if parts.netloc.count(':') == 1 else parts.netloc
    if parts.netloc.startswith('[') and ']' in parts.netloc:
        raw_host = parts.netloc[1:parts.netloc.index(']')]
    host = (parts.hostname or '').lower()
    _check_host_text(host, raw_host)
    try:
        port = parts.port
    except ValueError:
        raise OutboundRefused('port', 'destination port is not a number') from None
    ports = allowed_ports if allowed_ports is not None else (
        PRODUCTION_PORTS if not allow_development else PRODUCTION_PORTS + (80,)
    )
    port = port or (443 if scheme == 'https' else 80)
    if port not in ports:
        raise OutboundRefused('port', f'port {port} is not in the allowed set {sorted(ports)}')

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if _refused_address(str(literal), allow_development):
            raise OutboundRefused('private_address', f'"{host}" is a non-public address')
        return ApprovedTarget(url, scheme, host, port, str(literal))

    addresses = (resolver or resolve_hosts)(host, port)
    if not addresses:
        raise OutboundRefused('unresolvable', f'"{host}" returned no address')
    for address in addresses:
        if _refused_address(address, allow_development):
            raise OutboundRefused(
                'rebinding',
                f'"{host}" resolves to {address}, which is not a public destination',
            )
    return ApprovedTarget(url, scheme, host, port, addresses[0])


class _PinnedConnection(http.client.HTTPConnection):
    """A connection that dials the validated address while presenting the real hostname."""

    def __init__(self, host, address, port, timeout, context):
        super().__init__(host, port, timeout=timeout)
        self._address = address
        self._context = context

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout)
        if self._context is not None:
            sock = self._context.wrap_socket(sock, server_hostname=self.host)
        self.sock = sock


def _connection(target, timeout, context):
    if target.scheme == 'https':
        return _PinnedConnection(target.host, target.address, target.port, timeout, context)
    return _PinnedConnection(target.host, target.address, target.port, timeout, None)


def fetch(url, *, method='GET', headers=None, body=None, timeout=DEFAULT_TIMEOUT,
          max_bytes=DEFAULT_MAX_BYTES, max_redirects=DEFAULT_MAX_REDIRECTS,
          allow_development=False, allowed_ports=None, resolver=None,
          connector=None, context=None):
    """Perform one bounded, policy-checked request and return the real response.

    Returns ``{'status', 'headers', 'body', 'url', 'final_url', 'address', 'redirects'}``.
    Raises :class:`OutboundRefused` before any socket is opened when the destination is
    not approved, and :class:`OutboundLimit` when the exchange exceeds a limit.
    """
    if method not in ('GET', 'HEAD', 'POST', 'PUT', 'PATCH'):
        raise OutboundLimit(f'method {method} is not allowed', 422)
    if not isinstance(max_bytes, int) or not 1024 <= max_bytes <= 64 * 1024 * 1024:
        raise OutboundLimit('max_bytes is out of range', 422)
    if not isinstance(max_redirects, int) or not 0 <= max_redirects <= 5:
        raise OutboundLimit('max_redirects is out of range', 422)
    ssl_context = context if context is not None else ssl.create_default_context()
    outgoing = dict(headers or {})
    current = url
    redirects = 0
    while True:
        target = approve(current, allow_development=allow_development,
                         allowed_ports=allowed_ports, resolver=resolver)
        connection = (connector or _connection)(target, timeout, ssl_context)
        path = urlsplit(target.url).path or '/'
        if urlsplit(target.url).query:
            path += '?' + urlsplit(target.url).query
        try:
            connection.request(method, path, body=body, headers=outgoing)
            response = connection.getresponse()
            status = response.status
            response_headers = {key.lower(): value for key, value in response.getheaders()}
            payload = b'' if method == 'HEAD' else response.read(max_bytes + 1)
        except (socket.timeout, TimeoutError):
            raise OutboundLimit(f'{target.host} timed out after {timeout}s') from None
        except ssl.SSLError as failure:
            raise OutboundLimit(f'TLS validation failed for {target.host}: {failure}', 502) from None
        except OSError as failure:
            raise OutboundLimit(f'{target.host} failed: {failure}', 502) from None
        finally:
            connection.close()
        if len(payload) > max_bytes:
            raise OutboundLimit(f'response exceeds {max_bytes} bytes', 413)
        location = response_headers.get('location')
        if status in (301, 302, 303, 307, 308) and location:
            if redirects >= max_redirects:
                raise OutboundLimit(f'more than {max_redirects} redirects')
            following = urljoin(target.url, location)
            if urlsplit(following).hostname != target.host:
                outgoing.pop('Authorization', None)
                outgoing.pop('authorization', None)
                outgoing.pop('Cookie', None)
                outgoing.pop('cookie', None)
            current = following
            redirects += 1
            if status == 303 or (status in (301, 302) and method == 'POST'):
                method, body = 'GET', None
            continue
        return {'status': status, 'headers': response_headers, 'body': payload,
                'url': url, 'final_url': target.url, 'address': target.address,
                'redirects': redirects}
