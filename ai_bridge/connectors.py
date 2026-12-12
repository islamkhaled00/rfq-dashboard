"""Connector framework: capability routing with explicit integration_unavailable errors."""
from __future__ import annotations

from urllib.parse import urljoin

from . import netguard
from .store import BridgeError


class Unavailable(BridgeError):
    def __init__(self, capability, platform=None):
        super().__init__(503, f'integration_unavailable: {capability} on {platform or "any platform"}')
        self.code = 'integration_unavailable'


class Connectors:
    """Routes operations to registered platforms; no connector implementation ships in-repo."""

    OPS = {
        'list': 'list', 'read': 'read', 'create': 'create', 'update': 'update',
        'approve': 'approve', 'publish': 'publish', 'unpublish': 'unpublish',
        'soft_delete': 'soft_delete', 'restore': 'restore', 'sectors': 'sectors',
        'attachments': 'attachments', 'suppliers': 'suppliers', 'customers': 'customers',
        'quotations': 'quotations', 'email': 'email', 'sync': 'sync', 'export': 'export',
    }

    def __init__(self, platforms, store):
        self.platforms = platforms
        self.store = store
        with store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS connector_ops (at TEXT, platform TEXT, op TEXT, ok INTEGER, detail TEXT)')

    def resolve(self, platform_id, op):
        platform = self.platforms.get(platform_id)
        if not platform['enabled']:
            raise Unavailable(op, platform_id)
        if op not in platform['capabilities']:
            raise Unavailable(op, platform_id)
        raise Unavailable(op, platform_id)

    def run(self, platform_id, op, payload=None):
        try:
            return self.resolve(platform_id, op)
        finally:
            with self.store.tx() as db:
                db.execute('INSERT INTO connector_ops VALUES (?,?,?,?,?)',
                           (__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
                            platform_id, op, 0, 'no connector installed'))

    def fetch(self, platform_id, path='/', method='GET', headers=None, body=None,
              timeout=netguard.DEFAULT_TIMEOUT, max_bytes=netguard.DEFAULT_MAX_BYTES):
        """The only sanctioned outbound call: policy-checked, pinned and audited.

        A connector implementation must use this instead of its own HTTP client, so the
        destination policy (scheme, port, resolved address, redirects, size, timeout) is
        enforced in one place and cannot be skipped by a new connector.
        """
        platform = self.platforms.get(platform_id)
        if not platform['enabled']:
            raise Unavailable('read', platform_id)
        target = urljoin(platform['api_base'].rstrip('/') + '/', str(path).lstrip('/'))
        try:
            result = netguard.fetch(target, method=method, headers=headers, body=body,
                                    timeout=timeout, max_bytes=max_bytes)
        except BridgeError as failure:
            with self.store.tx() as db:
                db.execute('INSERT INTO connector_ops VALUES (?,?,?,?,?)',
                           (__import__('datetime').datetime.now(
                               __import__('datetime').timezone.utc).isoformat(),
                            platform_id, 'fetch', 0, str(failure)[:300]))
            raise
        with self.store.tx() as db:
            db.execute('INSERT INTO connector_ops VALUES (?,?,?,?,?)',
                       (__import__('datetime').datetime.now(
                           __import__('datetime').timezone.utc).isoformat(),
                        platform_id, 'fetch', 1 if result['status'] < 400 else 0,
                        f"status {result['status']} from {result['address']}"))
        return result

    def history(self):
        with self.store.tx() as db:
            rows = db.execute('SELECT at,platform,op,ok,detail FROM connector_ops ORDER BY at DESC LIMIT 100').fetchall()
        return [dict(at=row[0], platform=row[1], op=row[2], ok=bool(row[3]), detail=row[4]) for row in rows]
