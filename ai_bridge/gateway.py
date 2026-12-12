"""Owner-controlled gateway: scoped client credentials, audit, controls, rate limits, idempotency.

Everything here is enforced server-side. Tokens are stored as SHA-256 hashes; the plaintext
value is returned once at creation/rotation and never persisted.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from datetime import datetime, timezone

from .store import BridgeError
from .authz import assert_grants

SCOPES = (
    'dashboard.read',
    'rfq.read',
    'rfq.create',
    'rfq.update',
    'rfq.approve',
    'rfq.publish',
    'rfq.unpublish',
    'rfq.delete',
    'rfq.restore',
    'attachments.read',
    'attachments.write',
    'attachments.delete',
    'sectors.read',
    'sectors.write',
    'suppliers.read',
    'customers.read',
    'quotations.read',
    'mail.read',
    'mail.send',
    'mail.hold',
    'mail.approve',
    'reports.read',
    'reports.export',
    'data.export',
    'backup.download',
    'platforms.read',
    'platforms.sync',
    'mcp.access',
    'audit.read',
)

CONTROLS = (
    'kill_switch',
    'enable_crm',
    'enable_gateway',
    'enable_mcp',
    'enable_publish',
    'enable_create',
    'enable_edit',
    'enable_delete',
    'enable_email',
    'enable_sync',
    'enable_platforms',
    'enable_chatgpt',
    'enable_hermes',
)

KINDS = ('owner', 'engineer', 'chatgpt', 'hermes', 'employee', 'reporting', 'platform')

RATE_WINDOW = 60
RATE_LIMIT = 120


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Gateway:
    def __init__(self, store):
        self.store = store
        with store.tx() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS clients (id TEXT PRIMARY KEY, name TEXT NOT NULL, '
                'token_hash TEXT NOT NULL, scopes TEXT NOT NULL, platforms TEXT NOT NULL, '
                'created_at TEXT NOT NULL, expires_at REAL, revoked INTEGER NOT NULL DEFAULT 0, '
                'last_used TEXT, rotated_at TEXT)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'at TEXT NOT NULL, client TEXT NOT NULL, tool TEXT NOT NULL, scope TEXT, '
                'ok INTEGER NOT NULL, detail TEXT, idempotency_key TEXT)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS controls (key TEXT PRIMARY KEY, value TEXT NOT NULL, '
                'updated_at TEXT NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS idempotency (key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, '
                'response TEXT NOT NULL, created_at REAL NOT NULL)'
            )
            for column, ddl in (
                ('kind', "TEXT NOT NULL DEFAULT 'engineer'"),
                ('enabled', 'INTEGER NOT NULL DEFAULT 1'),
                ('rate_limit', f'INTEGER NOT NULL DEFAULT {RATE_LIMIT}'),
                ('request_count', 'INTEGER NOT NULL DEFAULT 0'),
                ('error_count', 'INTEGER NOT NULL DEFAULT 0'),
            ):
                try:
                    db.execute(f'ALTER TABLE clients ADD COLUMN {column} {ddl}')
                except Exception:
                    pass
            for key in CONTROLS:
                db.execute(
                    "INSERT OR IGNORE INTO controls VALUES (?,?,?)",
                    (key, 'true' if key != 'kill_switch' else 'false', now()),
                )

    # ---------- controls ----------
    def controls(self) -> dict:
        with self.store.tx() as db:
            return {key: value == 'true' for key, value in db.execute('SELECT key,value FROM controls')}

    def set_control(self, key: str, value: bool) -> dict:
        if key not in CONTROLS:
            raise BridgeError(422, 'Unknown control')
        if type(value) is not bool:
            raise BridgeError(422, 'Control value must be boolean')
        with self.store.tx() as db:
            db.execute(
                'INSERT INTO controls VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                (key, 'true' if value else 'false', now()),
            )
        return self.controls()

    def ensure_enabled(self, needed: str | None = None):
        state = self.controls()
        if state['kill_switch']:
            raise BridgeError(503, 'Owner emergency switch is on; every operation is paused')
        if needed and not state.get(needed, True):
            raise BridgeError(403, f'Owner disabled {needed}')

    # ---------- clients ----------
    def create_client(self, name, scopes, platforms=None, expires_in_hours=None, kind='engineer', rate_limit=None):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise BridgeError(422, 'Client name required')
        if not isinstance(scopes, list) or not scopes or any(scope not in SCOPES for scope in scopes):
            raise BridgeError(422, 'Invalid scope list')
        if 'mcp.access' not in scopes:
            raise BridgeError(422, 'mcp.access is required for an MCP client')
        platforms = platforms or []
        if not isinstance(platforms, list) or any(not isinstance(p, str) for p in platforms):
            raise BridgeError(422, 'Invalid platform restriction')
        # Stored canonically: a grant that cannot be enforced can never be saved.
        platforms = assert_grants(platforms)
        expires = None
        if expires_in_hours is not None:
            if type(expires_in_hours) not in (int, float) or not 1 <= expires_in_hours <= 24 * 365:
                raise BridgeError(422, 'Invalid expiry')
            expires = time.time() + expires_in_hours * 3600
        if kind not in KINDS:
            raise BridgeError(422, 'Unknown credential kind')
        limit = RATE_LIMIT if rate_limit is None else rate_limit
        if type(limit) is not int or not 1 <= limit <= 100000:
            raise BridgeError(422, 'Invalid rate limit')
        token = secrets.token_urlsafe(32)
        ident = secrets.token_hex(8)
        with self.store.tx() as db:
            db.execute(
                'INSERT INTO clients (id,name,token_hash,scopes,platforms,created_at,expires_at,revoked,last_used,rotated_at,kind,enabled,rate_limit) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (ident, name.strip(), digest(token), json.dumps(sorted(set(scopes))), json.dumps(platforms), now(), expires, 0, None, None, kind, 1, limit),
            )
        return {'id': ident, 'token': token, 'name': name.strip(), 'kind': kind, 'scopes': sorted(set(scopes)), 'platforms': platforms, 'expires_at': expires, 'rate_limit': limit}

    def rotate_client(self, ident):
        token = secrets.token_urlsafe(32)
        with self.store.tx() as db:
            row = db.execute('SELECT id FROM clients WHERE id=? AND revoked=0', (ident,)).fetchone()
            if not row:
                raise BridgeError(404, 'Client not found or revoked')
            db.execute('UPDATE clients SET token_hash=?, rotated_at=? WHERE id=?', (digest(token), now(), ident))
        return {'id': ident, 'token': token}

    def revoke_client(self, ident):
        with self.store.tx() as db:
            changed = db.execute('UPDATE clients SET revoked=1 WHERE id=? AND revoked=0', (ident,)).rowcount
        if not changed:
            raise BridgeError(404, 'Client not found or already revoked')
        return {'id': ident, 'revoked': True}

    def client_by_id(self, ident):
        with self.store.tx() as db:
            row = db.execute(
                'SELECT id,name,scopes,platforms,enabled,kind,rate_limit FROM clients WHERE id=? AND revoked=0',
                (ident,),
            ).fetchone()
        if not row:
            return None
        return dict(id=row[0], name=row[1], scopes=json.loads(row[2]), platforms=json.loads(row[3]),
                    enabled=bool(row[4]), kind=row[5], rate_limit=row[6])

    def set_client_enabled(self, ident, enabled):
        if type(enabled) is not bool:
            raise BridgeError(422, 'enabled must be boolean')
        with self.store.tx() as db:
            changed = db.execute('UPDATE clients SET enabled=? WHERE id=? AND revoked=0', (1 if enabled else 0, ident)).rowcount
        if not changed:
            raise BridgeError(404, 'Client not found or revoked')
        return {'id': ident, 'enabled': enabled}

    def usage(self):
        with self.store.tx() as db:
            rows = db.execute(
                'SELECT client, COUNT(*), SUM(ok), SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) FROM audit GROUP BY client'
            ).fetchall()
        return [dict(client=row[0], requests=row[1] or 0, ok=row[2] or 0, failed=row[3] or 0) for row in rows]

    def create_recovery_code(self):
        code = secrets.token_urlsafe(24)
        self.store.set_setting('recovery_hash', digest(code))
        self.store.set_setting('recovery_until', str(time.time() + 900))
        return {'code': code, 'expires_in_seconds': 900}

    def redeem_recovery(self, code):
        saved = self.store.setting('recovery_hash')
        until = float(self.store.setting('recovery_until', '0') or 0)
        if not saved or not code or until < time.time() or not secrets.compare_digest(saved, digest(code)):
            raise BridgeError(401, 'Invalid or expired recovery code')
        self.store.set_setting('recovery_hash', '')
        self.set_control('kill_switch', False)
        self.set_control('enable_gateway', True)
        self.set_control('enable_mcp', True)
        return {'recovered': True, 'kill_switch': False}

    def clients(self):
        with self.store.tx() as db:
            rows = db.execute(
                'SELECT id,name,scopes,platforms,created_at,expires_at,revoked,last_used,rotated_at,kind,enabled,rate_limit FROM clients ORDER BY created_at DESC'
            ).fetchall()
        return [
            dict(
                id=row[0],
                name=row[1],
                scopes=json.loads(row[2]),
                platforms=json.loads(row[3]),
                created_at=row[4],
                expires_at=row[5],
                revoked=bool(row[6]),
                last_used=row[7],
                rotated_at=row[8],
                kind=row[9],
                enabled=bool(row[10]),
                rate_limit=row[11],
            )
            for row in rows
        ]

    def verify(self, token: str, scope: str | None = None):
        if not token:
            raise BridgeError(401, 'Client credential required')
        with self.store.tx() as db:
            row = db.execute(
                'SELECT id,name,scopes,platforms,expires_at,revoked,enabled,kind,rate_limit FROM clients WHERE token_hash=?',
                (digest(token),),
            ).fetchone()
            if not row or row[5]:
                raise BridgeError(401, 'Unknown or revoked credential')
            if row[4] is not None and float(row[4]) < time.time():
                raise BridgeError(401, 'Credential expired')
            if not row[6]:
                raise BridgeError(403, 'Credential disabled by the owner')
            db.execute('UPDATE clients SET last_used=? WHERE id=?', (now(), row[0]))
        client = {'id': row[0], 'name': row[1], 'scopes': json.loads(row[2]), 'platforms': json.loads(row[3]), 'kind': row[7], 'rate_limit': row[8]}
        state = self.controls()
        if client['kind'] == 'chatgpt' and not state['enable_chatgpt']:
            raise BridgeError(403, 'Owner disabled the ChatGPT integration')
        if client['kind'] == 'hermes' and not state['enable_hermes']:
            raise BridgeError(403, 'Owner disabled the Hermes integration')
        if 'mcp.access' not in client['scopes']:
            raise BridgeError(403, 'mcp.access scope required')
        if scope and scope not in client['scopes']:
            raise BridgeError(403, f'Missing scope {scope}')
        return client

    # ---------- rate limit ----------
    def rate_check(self, client_id: str, limit: int | None = None, at: float | None = None):
        """Count one call against the client's fixed window. `at` exists so the window edge is testable."""
        window = int((time.time() if at is None else at) // RATE_WINDOW)
        key = f'rate:{client_id}:{window}'
        with self.store.tx() as db:
            own = db.execute('SELECT rate_limit FROM clients WHERE id=?', (client_id,)).fetchone()
            limit = limit or (own[0] if own else RATE_LIMIT)
            row = db.execute('SELECT value FROM controls WHERE key=?', (key,)).fetchone()
            count = int(row[0]) if row else 0
            if count >= limit:
                raise BridgeError(429, 'Rate limit exceeded for this client')
            db.execute(
                'INSERT INTO controls VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                (key, str(count + 1), now()),
            )

    # ---------- idempotency ----------
    def remember(self, key: str, fingerprint: str):
        if not key:
            return None
        with self.store.tx() as db:
            row = db.execute('SELECT fingerprint,response FROM idempotency WHERE key=?', (key,)).fetchone()
            if not row:
                return None
            if row[0] != fingerprint:
                raise BridgeError(409, 'Idempotency key reused with a different payload')
            return json.loads(row[1])

    def store_result(self, key: str, fingerprint: str, response):
        if not key:
            return
        with self.store.tx() as db:
            db.execute(
                'INSERT OR REPLACE INTO idempotency VALUES (?,?,?,?)',
                (key, fingerprint, json.dumps(response, ensure_ascii=False), time.time()),
            )

    # ---------- audit ----------
    def audit(self, client, tool, scope, ok, detail='', idempotency_key=None):
        with self.store.tx() as db:
            db.execute(
                'INSERT INTO audit (at,client,tool,scope,ok,detail,idempotency_key) VALUES (?,?,?,?,?,?,?)',
                (now(), client, tool, scope, 1 if ok else 0, str(detail)[:500], idempotency_key),
            )
            column = 'request_count' if ok else 'error_count'
            db.execute(f'UPDATE clients SET {column}={column}+1 WHERE id=?', (client,))

    def audit_logs(self, limit=200):
        limit = max(1, min(int(limit), 500))
        with self.store.tx() as db:
            rows = db.execute(
                'SELECT at,client,tool,scope,ok,detail,idempotency_key FROM audit ORDER BY seq DESC LIMIT ?',
                (limit,),
            ).fetchall()
        return [
            dict(at=r[0], client=r[1], tool=r[2], scope=r[3], ok=bool(r[4]), detail=r[5], idempotency_key=r[6])
            for r in rows
        ]
