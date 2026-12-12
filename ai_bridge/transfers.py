"""Dedicated binary transfer endpoints for attachments (Beta.2 P1).

The JSON API keeps its 256 KiB body cap; large files travel through these routes instead:

    POST /api/ai/attachments/tickets   -> short-lived, single-use upload ticket
    POST /api/ai/attachments/upload    -> raw octet-stream body, streamed to disk
    GET  /api/ai/attachments/blob/...  -> authorized download of the stored bytes

Nothing here trusts a client-supplied path: the blob path is the SHA-256 of the bytes, the
original filename is metadata only, and every route re-checks record/platform authorization
immediately before touching a file. Bytes are written to a temp file, hashed while streaming,
and only renamed into place after the digest matches; the DB row is inserted last.
"""
from __future__ import annotations

import hashlib
import os
import time

from . import attachments as attachments_mod
from .store import BridgeError

CHUNK = 64 * 1024
TICKET_TTL = 120
DEFAULT_MAX = 26 * 1024 * 1024
DEFAULT_QUOTA = 200 * 1024 * 1024


def _int_env(name, default):
    try:
        value = int(os.environ.get(name, '') or default)
    except ValueError:
        value = default
    return max(0, value)


def max_bytes():
    """Per-attachment ceiling; the operator can raise it, never above what disk allows."""
    return min(_int_env('RFQ_ATTACHMENT_MAX_BYTES', DEFAULT_MAX), 200 * 1024 * 1024)


def daily_quota():
    return _int_env('RFQ_ATTACHMENT_DAILY_QUOTA', DEFAULT_QUOTA)


def today():
    return time.strftime('%Y-%m-%d', time.gmtime())


class Transfers:
    def __init__(self, store, blobs, resolve, authorize, audit):
        """`resolve(raw_token)` -> client dict, `authorize(client, tool, record=None)` -> None."""
        self.store = store
        self.blobs = blobs
        self.resolve = resolve
        self.authorize = authorize
        self.audit = audit
        self._init()

    def _init(self):
        with self.store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS transfer_tickets (id TEXT PRIMARY KEY, '
                       'client_id TEXT NOT NULL, rfq_id TEXT NOT NULL, language TEXT NOT NULL, '
                       'slot INTEGER NOT NULL, name TEXT NOT NULL, content_type TEXT NOT NULL, '
                       'size INTEGER NOT NULL, expires REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS transfer_usage (client_id TEXT NOT NULL, '
                       'day TEXT NOT NULL, bytes INTEGER NOT NULL DEFAULT 0, '
                       'PRIMARY KEY (client_id, day))')

    # -- tickets ---------------------------------------------------------------------------
    def issue(self, client_id, rfq_id, language, slot, name, content_type, size):
        size = int(size or 0)
        ceiling = max_bytes()
        if size <= 0:
            raise BridgeError(422, 'attachment_size_required')
        if size > ceiling:
            raise BridgeError(413, f'attachment_too_large: {size} > {ceiling}')
        attachments_mod.validate_name(name)
        attachments_mod.validate_type(content_type)
        if language not in attachments_mod.LANGUAGES or int(slot) not in attachments_mod.SLOTS:
            raise BridgeError(422, 'invalid_attachment_slot')
        used = self.usage(client_id)
        if used + size > daily_quota():
            raise BridgeError(429, f'daily_transfer_quota_exceeded: {used}+{size} > {daily_quota()}')
        import secrets
        ident = secrets.token_urlsafe(24)
        expires = time.time() + TICKET_TTL
        with self.store.tx() as db:
            db.execute('INSERT INTO transfer_tickets (id, client_id, rfq_id, language, slot, name, '
                       'content_type, size, expires) VALUES (?,?,?,?,?,?,?,?,?)',
                       (ident, client_id, rfq_id, language, int(slot), name, content_type, size, expires))
        return {'ticket': ident, 'expires_in': TICKET_TTL, 'max_bytes': ceiling,
                'upload_url': '/api/ai/attachments/upload'}

    def usage(self, client_id):
        with self.store.tx() as db:
            row = db.execute('SELECT bytes FROM transfer_usage WHERE client_id=? AND day=?',
                             (client_id, today())).fetchone()
        return int(row[0]) if row else 0

    def consume(self, ticket_id, client_id):
        """Spend a ticket exactly once. Two concurrent uploads cannot both succeed."""
        now = time.time()
        with self.store.tx() as db:
            row = db.execute('SELECT id, rfq_id, language, slot, name, content_type, size, expires '
                             'FROM transfer_tickets WHERE id=? AND client_id=?',
                             (ticket_id, client_id)).fetchone()
            if not row:
                raise BridgeError(403, 'unknown_transfer_ticket')
            db.execute('DELETE FROM transfer_tickets WHERE id=?', (ticket_id,))
        if row[7] < now:
            raise BridgeError(403, 'transfer_ticket_expired')
        return dict(rfq_id=row[1], language=row[2], slot=row[3], name=row[4],
                    content_type=row[5], size=row[6])

    def _charge(self, client_id, size):
        """Reserve quota atomically; two concurrent uploads cannot both pass the same limit."""
        limit = daily_quota()
        size = int(size)
        with self.store.tx() as db:
            row = db.execute('SELECT bytes FROM transfer_usage WHERE client_id=? AND day=?',
                             (client_id, today())).fetchone()
            used = int(row[0]) if row else 0
            if used + size > limit:
                raise BridgeError(429, f'daily_transfer_quota_exceeded: {used}+{size} > {limit}')
            db.execute('INSERT INTO transfer_usage (client_id, day, bytes) VALUES (?,?,?) '
                       'ON CONFLICT(client_id, day) DO UPDATE SET bytes = bytes + excluded.bytes',
                       (client_id, today(), size))

    def _refund(self, client_id, size):
        with self.store.tx() as db:
            db.execute('UPDATE transfer_usage SET bytes = MAX(bytes - ?, 0) '
                       'WHERE client_id=? AND day=?', (int(size), client_id, today()))

    # -- transfer --------------------------------------------------------------------------
    async def receive(self, request, ticket, client_id, expected_sha=None, confirm=None):
        """Stream the request body to the blob store; abort cleanly on any failure."""
        ceiling = min(max_bytes(), int(ticket['size']))
        staging = self.blobs.root / 'incoming'
        staging.mkdir(parents=True, exist_ok=True)
        temp = staging / (ticket['rfq_id'].replace('/', '_') + '-' + str(int(time.time() * 1000)) + '.part')
        digest = hashlib.sha256()
        written = 0
        try:
            with open(temp, 'wb') as handle:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > ceiling:
                        raise BridgeError(413, f'attachment_exceeds_ticket: {written} > {ceiling}')
                    digest.update(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            if written == 0:
                raise BridgeError(422, 'empty_upload')
            sha = digest.hexdigest()
            if expected_sha and sha != expected_sha:
                raise BridgeError(422, 'sha256_mismatch')
            # Authorization is re-checked *after* the bytes exist but before they are stored:
            # a credential revoked, a client disabled or a platform narrowed while the body was
            # streaming wins, and the temp file is removed below.
            if confirm is not None:
                await confirm()
            # Quota is reserved before the bytes become visible, and refunded if the commit
            # itself fails, so a rejected upload never counts against the day.
            self._charge(client_id, written)
            try:
                record = self.blobs.commit_stream(ticket['rfq_id'], ticket['language'], ticket['slot'],
                                                  ticket['name'], temp, written, sha,
                                                  ticket['content_type'], ceiling=ceiling)
            except BaseException:
                self._refund(client_id, written)
                raise
        except BaseException:
            try:
                temp.unlink()
            except OSError:
                pass
            raise
        self.audit(client_id, 'attachment_upload', 'attachments.write', True,
                   f"{ticket['rfq_id']}:{ticket['slot']}:{written} bytes {sha[:12]}")
        return {'attachment': record, 'sha256': sha, 'size': written}
