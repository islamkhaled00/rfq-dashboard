"""Platform connection registry with SSRF-resistant validation (no network calls here)."""
from __future__ import annotations

import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit

from .store import BridgeError

BLOCKED_HOSTS = {'localhost', 'metadata.google.internal', '169.254.169.254'}
#: Hosts that only exist for the isolated mock connector. They are refused outright in a
#: production process so a mock endpoint can never be registered as a real platform.
MOCK_HOSTS = {'mock.invalid', 'mock.local', 'connector.mock'}
PRODUCTION_ENVIRONMENTS = ('production', 'prod')


def _production() -> bool:
    import os
    return os.environ.get('APP_ENV', '').strip().lower() in PRODUCTION_ENVIRONMENTS
ALLOWED_PORTS = {443, 8443}
PRIVATE = (
    ipaddress.ip_network('10.0.0.0/8'),
    ipaddress.ip_network('172.16.0.0/12'),
    ipaddress.ip_network('192.168.0.0/16'),
    ipaddress.ip_network('127.0.0.0/8'),
    ipaddress.ip_network('169.254.0.0/16'),
    ipaddress.ip_network('::1/128'),
    ipaddress.ip_network('fc00::/7'),
    ipaddress.ip_network('fe80::/10'),
)
CAPABILITIES = (
    'list', 'read', 'create', 'update', 'approve', 'publish', 'unpublish',
    'soft_delete', 'restore', 'sectors', 'attachments', 'suppliers', 'customers',
    'quotations', 'email', 'sync', 'export',
    # RC.2.1: a platform that accepts *supplier requests* declares this, separately from
    # `publish` (which is the RFQ category). A registry entry without it refuses a supplier
    # request by name instead of accepting it as an RFQ.
    'supplier_requests',
)


def validate_base_url(url: str) -> str:
    """Only public HTTPS endpoints on 443/8443; blocks loopback, private ranges and metadata IPs."""
    if not isinstance(url, str) or len(url) > 300:
        raise BridgeError(422, 'Invalid API base URL')
    parts = urlsplit(url)
    if parts.scheme != 'https':
        raise BridgeError(422, 'Connector URLs must use HTTPS')
    if parts.username or parts.password or parts.query or parts.fragment:
        raise BridgeError(422, 'Connector URL must not embed credentials or query data')
    host = (parts.hostname or '').lower()
    if not host or host in BLOCKED_HOSTS or host.endswith(('.local', '.internal', '.localhost')):
        raise BridgeError(422, 'Private or reserved host is not allowed')
    if host in MOCK_HOSTS or host.endswith('.invalid'):
        if _production():
            raise BridgeError(422, 'The mock connector cannot be registered in production')
        raise BridgeError(422, 'Mock destinations are only available to the isolated test connector')
    port = parts.port or 443
    if port not in ALLOWED_PORTS:
        raise BridgeError(422, 'Only 443 or 8443 are allowed')
    try:
        address = ipaddress.ip_address(host)
        if any(address in network for network in PRIVATE):
            raise BridgeError(422, 'Private address is not allowed')
    except ValueError:
        if not re.fullmatch(r'[a-z0-9.-]{3,253}', host) or '.' not in host:
            raise BridgeError(422, 'Invalid host name')
    return f'https://{host}' + ('' if port == 443 else f':{port}')


class Platforms:
    def __init__(self, store):
        self.store = store
        with store.tx() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS platforms (id TEXT PRIMARY KEY, name TEXT NOT NULL, '
                'site_url TEXT, api_base TEXT NOT NULL, auth_method TEXT NOT NULL, capabilities TEXT NOT NULL, '
                'enabled INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT "never_tested", '
                'last_sync TEXT, last_error TEXT, created_at TEXT NOT NULL)'
            )

    def add(self, ident, name, api_base, auth_method='oauth2', capabilities=(), site_url=None, enabled=True):
        if not isinstance(ident, str) or not re.fullmatch(r'[a-z0-9-]{2,40}', ident):
            raise BridgeError(422, 'Platform id must be a short slug')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise BridgeError(422, 'Platform name required')
        if auth_method not in ('oauth2', 'api_key', 'hmac', 'mtls'):
            raise BridgeError(422, 'Unsupported auth method')
        caps = [cap for cap in capabilities if cap in CAPABILITIES]
        if any(cap not in CAPABILITIES for cap in capabilities):
            raise BridgeError(422, 'Unknown capability')
        base = validate_base_url(api_base)
        with self.store.tx() as db:
            db.execute(
                'INSERT OR REPLACE INTO platforms VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (ident, name.strip(), site_url, base, auth_method, json.dumps(sorted(caps)), 1 if enabled else 0,
                 'never_tested', None, None, __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat()),
            )
        return self.get(ident)

    def get(self, ident):
        with self.store.tx() as db:
            row = db.execute('SELECT * FROM platforms WHERE id=?', (ident,)).fetchone()
        if not row:
            raise BridgeError(404, 'Platform not found')
        return self._row(row)

    @staticmethod
    def _row(row):
        return dict(
            id=row[0], name=row[1], site_url=row[2], api_base=row[3], auth_method=row[4],
            capabilities=json.loads(row[5]), enabled=bool(row[6]), status=row[7],
            last_sync=row[8], last_error=row[9], created_at=row[10],
        )

    def list(self):
        with self.store.tx() as db:
            return [self._row(row) for row in db.execute('SELECT * FROM platforms ORDER BY created_at DESC')]

    def set_enabled(self, ident, enabled):
        with self.store.tx() as db:
            changed = db.execute('UPDATE platforms SET enabled=? WHERE id=?', (1 if enabled else 0, ident)).rowcount
        if not changed:
            raise BridgeError(404, 'Platform not found')
        return self.get(ident)

    def record_sync(self, ident, ok, error=None):
        stamp = __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat()
        with self.store.tx() as db:
            db.execute(
                'UPDATE platforms SET status=?, last_sync=?, last_error=? WHERE id=?',
                ('connected' if ok else 'error', stamp if ok else None, None if ok else str(error)[:300], ident),
            )
        return self.get(ident)

    def test(self, ident):
        """No connector ships with this build, so this never claims a live connection."""
        platform = self.get(ident)
        if not platform['enabled']:
            raise BridgeError(409, 'Platform disabled by the owner')
        return {'id': ident, 'tested': False, 'status': platform['status'],
                'detail': 'No connector implementation is installed; nothing was called.'}
