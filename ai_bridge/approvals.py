"""Beta.2 P1: single-use approvals for sensitive operations.

An approval is bound to (client, tool, target, params digest) and expires. It is consumed
atomically by the operation it authorises, so it cannot be replayed, and it cannot be reused
for a different record or different parameters. Only an owner credential is exempt; every
other credential - including an engineer key with all-platform access - must obtain one.

Nothing here reads free text from a record: the digest covers the operation's own arguments, so
instructions embedded in an RFQ description, an email body or an attachment cannot authorise
anything.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time

from .store import BridgeError

DEFAULT_TTL = 900

SENSITIVE = {
    'delete_rfq': 'destructive deletion',
    'restore_rfq': 'record restoration',
    # Every tool that can put a message on the wire is listed by its own name: the dispatch
    # helper gates on the tool the caller actually used.
    'send_email': 'external email sending',
    'send_rfq_email': 'external email sending',
    'resume_email_sending': 'resuming external email sending',
    'download_backup': 'full database backup',
    'backup_create': 'full database backup job',
    'delete_attachment': 'attachment deletion',
    'export_sensitive': 'cross-tenant or unrestricted export',
    'publish_rfq': 'publication',
    'unpublish_rfq': 'unpublication',
    # RC.2.1: the supplier-request names owe exactly the consent their RFQ counterparts owe. They
    # are separate entries because an approval is filed against - and spent by - one tool name.
    'supplier_request_delete': 'destructive deletion',
    'supplier_request_restore': 'record restoration',
    'supplier_request_publish': 'publication',
    'supplier_request_unpublish': 'unpublication',
}


def params_digest(tool, target, params):
    """Stable digest of the exact operation; key order must not change the digest."""
    body = json.dumps({'tool': tool, 'target': target, 'params': params or {}},
                      sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


def is_owner(client):
    return bool(client) and client.get('kind') == 'owner' and client.get('platform_mode') == 'all'


class Approvals:
    def __init__(self, store, owner_gateway=None):
        self.store = store
        # In authoritative mode the Worker owns the approval: this process may request and
        # consume, but it can never decide. A local flag is not evidence of owner consent.
        self.remote = owner_gateway if (owner_gateway is not None and owner_gateway.authoritative) else None
        self._init()

    def _init(self):
        with self.store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS approvals (id TEXT PRIMARY KEY, client_id TEXT NOT NULL, '
                       'tool TEXT NOT NULL, target TEXT NOT NULL, params_hash TEXT NOT NULL, reason TEXT, '
                       'created REAL NOT NULL, expires REAL NOT NULL, consumed INTEGER NOT NULL DEFAULT 0, '
                       'approved_by TEXT, approved_at REAL)')
            db.execute('CREATE INDEX IF NOT EXISTS approvals_lookup ON approvals (client_id, tool, target, '
                       'params_hash, consumed)')

    def request(self, client_id, tool, target, params=None, reason='', ttl=DEFAULT_TTL):
        if tool not in SENSITIVE:
            raise BridgeError(422, f'not_a_sensitive_operation: {tool}')
        if self.remote is not None:
            answer = self.remote.request_approval(client_id, tool, str(target),
                                                  params_digest(tool, target, params),
                                                  reason=reason)
            return {'id': answer['id'], 'tool': tool, 'target': target,
                    'expires_in': answer.get('expires_in', ttl), 'status': 'pending',
                    'authority': 'owner_gateway'}
        ident = secrets.token_urlsafe(18)
        now = time.time()
        with self.store.tx() as db:
            db.execute('INSERT INTO approvals (id, client_id, tool, target, params_hash, reason, created, '
                       'expires) VALUES (?,?,?,?,?,?,?,?)',
                       (ident, client_id, tool, str(target), params_digest(tool, target, params),
                        str(reason or '')[:500], now, now + max(1, int(ttl))))
        return {'id': ident, 'tool': tool, 'target': target, 'expires_in': max(1, int(ttl)),
                'status': 'pending', 'params': params or {}}

    def pending(self, limit=100):
        with self.store.tx() as db:
            rows = db.execute('SELECT id, client_id, tool, target, reason, created, expires, approved_at '
                              'FROM approvals WHERE consumed=0 ORDER BY created DESC LIMIT ?',
                              (max(1, min(int(limit), 500)),)).fetchall()
        return [{'id': row[0], 'client_id': row[1], 'tool': row[2], 'target': row[3], 'reason': row[4],
                 'created_at': row[5], 'expires_at': row[6], 'approved': row[7] is not None}
                for row in rows]

    def decide(self, ident, approved, owner='owner'):
        """Owner decision on a pending request. Denials are recorded, not silently dropped."""
        if self.remote is not None:
            # The whole point of B1: the engineer-hosted backend cannot approve its own request.
            raise BridgeError(403, 'owner_gateway_decision_required: approve this operation in '
                                   'the owner console on the gateway origin')
        now = time.time()
        with self.store.tx() as db:
            row = db.execute('SELECT id, expires, consumed FROM approvals WHERE id=?', (ident,)).fetchone()
            if not row:
                raise BridgeError(404, 'unknown_approval')
            if row[2]:
                raise BridgeError(409, 'approval_already_consumed')
            if row[1] < now:
                raise BridgeError(410, 'approval_expired')
            if approved:
                db.execute('UPDATE approvals SET approved_by=?, approved_at=? WHERE id=?', (owner, now, ident))
            else:
                db.execute('UPDATE approvals SET consumed=1, approved_by=?, approved_at=? WHERE id=?',
                           ('rejected:' + owner, now, ident))
        return {'id': ident, 'approved': bool(approved)}

    def assert_granted(self, client, tool, target, params=None):
        """Require a granted approval *without* spending it.

        Used by operations that are authorised now but cannot complete yet (no transport):
        burning the owner's approval on a call that fails would be worse than refusing it.
        """
        if is_owner(client):
            return None
        client_id = (client or {}).get('id') or ''
        # The request and the operation must agree on the payload; the default binding is the
        # target itself, exactly as consume() does.
        params = {'id': target} if params is None else params
        digest = params_digest(tool, target, params)
        if self.remote is not None:
            return self.remote.check_approval(client_id, tool, str(target), digest)
        now = time.time()
        with self.store.tx() as db:
            row = db.execute('SELECT id FROM approvals WHERE client_id=? AND tool=? AND target=? '
                             'AND params_hash=? AND consumed=0 AND approved_at IS NOT NULL '
                             'AND expires>=? ORDER BY created LIMIT 1',
                             (client_id, tool, str(target), digest, now)).fetchone()
        if not row:
            raise BridgeError(428, f'approval_required: {tool} on {target} needs an owner approval '
                                   f'(request one for params {digest[:12]})')
        return row[0]

    def consume(self, client, tool, target, params=None, exempt_owner=True):
        """Spend the matching approval, or refuse. Atomic: one operation, one approval.

        `exempt_owner=False` is for operations where even an owner-kind credential is still a
        backend credential - a full database copy, for instance - so only the independent owner
        gateway can authorise it.
        """
        if exempt_owner and is_owner(client):
            return None
        client_id = (client or {}).get('id') or ''
        digest = params_digest(tool, target, params)
        if self.remote is not None:
            # The Worker matches the binding itself, consumes it atomically, and re-reads the
            # client's current state and the kill switch at this moment. Nothing is cached here.
            try:
                decision = self.remote.verify_approval('', client_id, tool, str(target), digest)
            except BridgeError as refusal:
                if refusal.status == 403:
                    raise BridgeError(428, f'approval_required: {tool} on {target} needs an owner '
                                           f'approval on the gateway origin ({refusal})') from None
                raise
            return decision.get('id') or 'gateway-approved'
        now = time.time()
        with self.store.tx() as db:
            row = db.execute('SELECT id FROM approvals WHERE client_id=? AND tool=? AND target=? '
                             'AND params_hash=? AND consumed=0 AND approved_at IS NOT NULL AND expires>=? '
                             'ORDER BY created LIMIT 1',
                             (client_id, tool, str(target), digest, now)).fetchone()
            if not row:
                raise BridgeError(428, f'approval_required: {tool} on {target} needs an owner approval '
                                       f'(request one for params {digest[:12]})')
            db.execute('UPDATE approvals SET consumed=1 WHERE id=?', (row[0],))
        return row[0]
