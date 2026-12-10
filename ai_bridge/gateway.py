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
    'enable_publish',
    'enable_edit',
    'enable_delete',
    'enable_email',
    'enable_sync',
    'enable_chatgpt',
    'enable_hermes',
)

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
    def create_client(self, name, scopes, platforms=None, expires_in_hours=None):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise BridgeError(422, 'Client name required')
        if not isinstance(scopes, list) or not scopes or any(scope not in SCOPES for scope in scopes):
            raise BridgeError(422, 'Invalid scope list')
        if 'mcp.access' not in scopes:
            raise BridgeError(422, 'mcp.access is required for an MCP client')
        platforms = platforms or []
        if not isinstance(platforms, list) or any(not isinstance(p, str) for p in platforms):
            raise BridgeError(422, 'Invalid platform restriction')
        expires = None
        if expires_in_hours is not None:
            if type(expires_in_hours) not in (int, float) or not 1 <= expires_in_hours <= 24 * 365:
                raise BridgeError(422, 'Invalid expiry')
            expires = time.time() + expires_in_hours * 3600
        token = secrets.token_urlsafe(32)
        ident = secrets.token_hex(8)
        with self.store.tx() as db:
            db.execute(
                'INSERT INTO clients VALUES (?,?,?,?,?,?,?,?,?,?)',
                (ident, name.strip(), digest(token), json.dumps(sorted(set(scopes))), json.dumps(platforms), now(), expires, 0, None, None),
            )
        return {'id': ident, 'token': token, 'name': name.strip(), 'scopes': sorted(set(scopes)), 'platforms': platforms, 'expires_at': expires}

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

    def clients(self):
        with self.store.tx() as db:
            rows = db.execute(
                'SELECT id,name,scopes,platforms,created_at,expires_at,revoked,last_used,rotated_at FROM clients ORDER BY created_at DESC'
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
            )
            for row in rows
        ]

    def verify(self, token: str, scope: str | None = None):
        if not token:
            raise BridgeError(401, 'Client credential required')
        with self.store.tx() as db:
            row = db.execute(
                'SELECT id,name,scopes,platforms,expires_at,revoked FROM clients WHERE token_hash=?',
                (digest(token),),
            ).fetchone()
            if not row or row[5]:
                raise BridgeError(401, 'Unknown or revoked credential')
            if row[4] is not None and float(row[4]) < time.time():
                raise BridgeError(401, 'Credential expired')
            db.execute('UPDATE clients SET last_used=? WHERE id=?', (now(), row[0]))
        client = {'id': row[0], 'name': row[1], 'scopes': json.loads(row[2]), 'platforms': json.loads(row[3])}
        if 'mcp.access' not in client['scopes']:
            raise BridgeError(403, 'mcp.access scope required')
        if scope and scope not in client['scopes']:
            raise BridgeError(403, f'Missing scope {scope}')
        return client

    # ---------- rate limit ----------
    def rate_check(self, client_id: str):
        window = int(time.time() // RATE_WINDOW)
        key = f'rate:{client_id}:{window}'
        with self.store.tx() as db:
            row = db.execute('SELECT value FROM controls WHERE key=?', (key,)).fetchone()
            count = int(row[0]) if row else 0
            if count >= RATE_LIMIT:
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
