"""Server-verified authentication for RFQ Desk (Beta.2, P0-4).

Beta.1.1's sign-in form set `mockUser` / `mock-access-token` in the browser with no server
call: any email and any seven-character password produced an "authenticated" UI. That path
is removed. This module is the only place a human identity is established.

Design (deliberately small, standard mechanisms only):

* **Accounts are provisioned by the owner**, never by public registration. Creating an
  account returns a one-time, short-lived activation code; the account stays
  ``pending`` (cannot log in) until that code is redeemed and a password is set.
* **Passwords** use scrypt (``hashlib.scrypt``, n=2^14, r=8, p=1) with a per-account
  random salt, encoded as ``scrypt$n$r$p$salt$hash``. Verification is constant-time.
* **Sessions** are opaque 32-byte tokens stored as SHA-256 digests, delivered in an
  HttpOnly + SameSite=Strict cookie scoped to ``/api/ai``. They expire absolutely (12 h)
  and on idle (30 min), can be revoked individually or all at once, and every request
  re-reads the account so a disabled account is rejected immediately.
* **CSRF**: every session carries a random token; state-changing requests must echo it in
  ``X-RFQ-CSRF`` (double submit, bound to the session row, not to a cookie an attacker can
  set). Login itself is protected by the exact-Origin check the bridge already enforces.
* **Login throttling** is per (email, client address) with an exponential lockout, so
  guessing is bounded even before any network-level control.
* **Development identities** are created by a CLI against a data directory, never through
  an HTTP route, and the CLI refuses to run when ``APP_ENV=production``.

What this module does NOT do: it does not decide platform or scope authorization. That is
`ai_bridge/authz.py` (platform grants) and the Owner Gateway (authoritative decisions).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time

from .store import BridgeError

SESSION_COOKIE = 'rfq_session'
SESSION_ABSOLUTE_TTL = 12 * 3600
SESSION_IDLE_TTL = 30 * 60
ACTIVATION_TTL = 30 * 60
PASSWORD_MIN = 12
ROLES = ('owner', 'admin', 'member')
FAILED_WINDOW = 15 * 60
MAX_FAILURES = 5
LOCK_BASE = 60
LOCK_MAX = 15 * 60
#: Across every account: a ceiling the caller cannot dodge by rotating identities.
GLOBAL_MAX_FAILURES = 40


def now_iso():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def digest(value: str) -> str:
    return hashlib.sha256((value or '').encode('utf-8')).hexdigest()


def csrf_for(secret: str, session_token: str) -> str:
    """A CSRF token derived from the session, not stored raw.

    The browser can re-fetch it from /api/ai/auth/session after a reload, and an attacker
    cannot forge it without the session cookie, which is HttpOnly.
    """
    return hmac.new(secret.encode('utf-8'), (session_token or '').encode('utf-8'),
                    hashlib.sha256).hexdigest()


# ---------- passwords ----------
def hash_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < PASSWORD_MIN or len(password) > 256:
        raise BridgeError(422, f'Password must be {PASSWORD_MIN}-256 characters')
    n, r, p = 2 ** 14, 8, 1
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=n, r=r, p=p, dklen=32)
    return f'scrypt${n}${r}${p}${salt.hex()}${derived.hex()}'


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, expected = (stored or '').split('$')
        if scheme != 'scrypt':
            return False
        derived = hashlib.scrypt(password.encode('utf-8'), salt=bytes.fromhex(salt_hex),
                                 n=int(n), r=int(r), p=int(p), dklen=len(expected) // 2)
        return hmac.compare_digest(derived.hex(), expected)
    except (ValueError, TypeError, AttributeError):
        return False


def check_password_quality(password: str, email: str):
    if len(password) < PASSWORD_MIN:
        raise BridgeError(422, f'Password must be at least {PASSWORD_MIN} characters')
    lowered = password.lower()
    if lowered == (email or '').lower() or '@' in password:
        raise BridgeError(422, 'Password must not contain the email address')


class Authn:
    def __init__(self, store, *, cookie_secure=None):
        self.store = store
        self.cookie_secure = (os.environ.get('RFQ_COOKIE_SECURE', '') == '1'
                              if cookie_secure is None else cookie_secure)
        # Fail closed: a production process must not hand out session cookies without the
        # Secure attribute. The flag is explicit because TLS may terminate at a reverse proxy
        # the application cannot detect; nothing here reads X-Forwarded-* headers.
        if os.environ.get('APP_ENV', '').strip().lower() in ('production', 'prod') and not self.cookie_secure:
            raise RuntimeError('APP_ENV=production requires RFQ_COOKIE_SECURE=1 for session cookies')
        secret = store.setting('csrf_secret') or ''
        if len(secret) < 32:
            secret = secrets.token_urlsafe(32)
            store.set_setting('csrf_secret', secret)
        self._csrf_secret = secret
        with store.tx() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, '
                'name TEXT NOT NULL, role TEXT NOT NULL, password_hash TEXT, status TEXT NOT NULL, '
                'created_at TEXT NOT NULL, activated_at TEXT, last_login TEXT, failed INTEGER NOT NULL DEFAULT 0, '
                'locked_until REAL NOT NULL DEFAULT 0, activation_hash TEXT, activation_until REAL, '
                'must_change INTEGER NOT NULL DEFAULT 0)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL, '
                'csrf_hash TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL, '
                'last_seen REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, address TEXT, agent TEXT)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS login_attempts (key TEXT PRIMARY KEY, failed INTEGER NOT NULL DEFAULT 0, '
                'first_at REAL NOT NULL, locked_until REAL NOT NULL DEFAULT 0)'
            )
            # Gateway owns this table in the running app; creating it here keeps Authn usable
            # on a bare store (tests, CLI) without duplicating the audit writer.
            db.execute(
                'CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, '
                'client TEXT NOT NULL, tool TEXT NOT NULL, scope TEXT, ok INTEGER NOT NULL, detail TEXT, '
                'idempotency_key TEXT)'
            )

    # ---------- accounts ----------
    @staticmethod
    def _account(row):
        if not row:
            return None
        keys = ('id', 'email', 'name', 'role', 'password_hash', 'status', 'created_at',
                'activated_at', 'last_login', 'failed', 'locked_until', 'activation_hash',
                'activation_until', 'must_change')
        return dict(zip(keys, row))

    @staticmethod
    def _public(account):
        return {key: account[key] for key in ('id', 'email', 'name', 'role', 'status',
                                              'created_at', 'activated_at', 'last_login')}

    def accounts(self):
        with self.store.tx() as db:
            rows = db.execute(
                'SELECT id,email,name,role,password_hash,status,created_at,activated_at,last_login,'
                'failed,locked_until,activation_hash,activation_until,must_change FROM accounts ORDER BY created_at'
            ).fetchall()
        return [self._public(self._account(row)) for row in rows]

    def account(self, ident):
        with self.store.tx() as db:
            row = db.execute(
                'SELECT id,email,name,role,password_hash,status,created_at,activated_at,last_login,'
                'failed,locked_until,activation_hash,activation_until,must_change FROM accounts WHERE id=?',
                (ident,),
            ).fetchone()
        if not row:
            raise BridgeError(404, 'Account not found')
        return self._account(row)

    def by_email(self, email):
        with self.store.tx() as db:
            row = db.execute(
                'SELECT id,email,name,role,password_hash,status,created_at,activated_at,last_login,'
                'failed,locked_until,activation_hash,activation_until,must_change FROM accounts WHERE email=?',
                ((email or '').strip().lower(),),
            ).fetchone()
        return self._account(row)

    def create_account(self, email, name, role='member'):
        email = (email or '').strip().lower()
        if '@' not in email or len(email) > 254 or ' ' in email:
            raise BridgeError(422, 'A valid email address is required')
        if role not in ROLES:
            raise BridgeError(422, 'Unknown role')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise BridgeError(422, 'Account name is required')
        code = 'act_' + secrets.token_urlsafe(24)
        ident = 'acc_' + secrets.token_hex(8)
        with self.store.tx() as db:
            if db.execute('SELECT 1 FROM accounts WHERE email=?', (email,)).fetchone():
                raise BridgeError(409, 'An account with this email already exists')
            db.execute(
                'INSERT INTO accounts (id,email,name,role,password_hash,status,created_at,activated_at,'
                'last_login,failed,locked_until,activation_hash,activation_until,must_change) '
                'VALUES (?,?,?,?,NULL,?,?,NULL,NULL,0,0,?,?,0)',
                (ident, email, name.strip(), role, 'pending', now_iso(), digest(code), time.time() + ACTIVATION_TTL),
            )
            db.execute(
                'INSERT INTO audit (at,client,tool,scope,ok,detail,idempotency_key) VALUES (?,?,?,?,?,?,?)',
                (now_iso(), 'owner', 'account.create', 'auth', 1, f'{email} role={role}', None),
            )
        return {**self._public(self.account(ident)), 'activation_code': code,
                'activation_expires_in': ACTIVATION_TTL}

    def activate(self, code, password, name=None):
        """Redeem a one-time activation code. This is the only public account path."""
        if not code or not isinstance(code, str):
            raise BridgeError(422, 'Activation code required')
        with self.store.tx() as db:
            row = db.execute('SELECT id, email, activation_until, status FROM accounts WHERE activation_hash=?',
                             (digest(code),)).fetchone()
            if not row:
                raise BridgeError(401, 'Invalid or expired activation code')
            ident, email, until, status = row
            if status != 'pending' or not until or float(until) < time.time():
                raise BridgeError(401, 'Invalid or expired activation code')
            check_password_quality(password, email)
            db.execute('UPDATE accounts SET password_hash=?, status=?, activated_at=?, '
                       'activation_hash=NULL, activation_until=NULL, failed=0, locked_until=0 WHERE id=?',
                       (hash_password(password), 'active', now_iso(), ident))
            db.execute(
                'INSERT INTO audit (at,client,tool,scope,ok,detail,idempotency_key) VALUES (?,?,?,?,?,?,?)',
                (now_iso(), ident, 'account.activate', 'auth', 1, email, None),
            )
        return self._public(self.account(ident))

    def set_status(self, ident, status):
        if status not in ('active', 'disabled', 'pending'):
            raise BridgeError(422, 'Unknown account status')
        self.account(ident)
        with self.store.tx() as db:
            db.execute('UPDATE accounts SET status=? WHERE id=?', (status, ident))
            if status != 'active':
                db.execute('UPDATE sessions SET revoked=1 WHERE account_id=?', (ident,))
            db.execute(
                'INSERT INTO audit (at,client,tool,scope,ok,detail,idempotency_key) VALUES (?,?,?,?,?,?,?)',
                (now_iso(), 'owner', 'account.status', 'auth', 1, f'{ident} -> {status}', None),
            )
        return self._public(self.account(ident))

    def reissue_activation(self, ident):
        account = self.account(ident)
        code = 'act_' + secrets.token_urlsafe(24)
        with self.store.tx() as db:
            db.execute('UPDATE accounts SET status=?, password_hash=NULL, activation_hash=?, '
                       'activation_until=?, failed=0, locked_until=0 WHERE id=?',
                       ('pending', digest(code), time.time() + ACTIVATION_TTL, ident))
            db.execute('UPDATE sessions SET revoked=1 WHERE account_id=?', (ident,))
        return {'id': ident, 'email': account['email'], 'activation_code': code,
                'activation_expires_in': ACTIVATION_TTL}

    def change_password(self, ident, current, new, keep_token_hash=None):
        account = self.account(ident)
        if not verify_password(current, account['password_hash'] or ''):
            raise BridgeError(403, 'Current password is incorrect')
        check_password_quality(new, account['email'])
        with self.store.tx() as db:
            db.execute('UPDATE accounts SET password_hash=?, must_change=0 WHERE id=?',
                       (hash_password(new), ident))
            db.execute('UPDATE sessions SET revoked=1 WHERE account_id=? AND token_hash!=?',
                       (ident, keep_token_hash or ''))
            db.execute(
                'INSERT INTO audit (at,client,tool,scope,ok,detail,idempotency_key) VALUES (?,?,?,?,?,?,?)',
                (now_iso(), ident, 'account.password', 'auth', 1, 'rotated', None),
            )
        return {'id': ident, 'changed': True}

    # ---------- throttling ----------
    def _throttle(self, key, now):
        with self.store.tx() as db:
            row = db.execute('SELECT failed, first_at, locked_until FROM login_attempts WHERE key=?',
                             (key,)).fetchone()
        if row and float(row[2]) > now:
            raise BridgeError(429, f'Too many attempts; retry in {int(float(row[2]) - now)}s')
        return row

    def _fail(self, key):
        now = time.time()
        with self.store.tx() as db:
            row = db.execute('SELECT failed, first_at FROM login_attempts WHERE key=?', (key,)).fetchone()
            if not row or now - float(row[1]) > FAILED_WINDOW:
                failed, first_at = 1, now
            else:
                failed, first_at = int(row[0]) + 1, float(row[1])
            locked = 0.0
            if failed >= MAX_FAILURES:
                locked = now + min(LOCK_BASE * (2 ** (failed - MAX_FAILURES)), LOCK_MAX)
            db.execute('INSERT INTO login_attempts VALUES (?,?,?,?) ON CONFLICT(key) DO UPDATE SET '
                       'failed=excluded.failed, first_at=excluded.first_at, locked_until=excluded.locked_until',
                       (key, failed, first_at, locked))
            global_row = db.execute('SELECT failed, first_at FROM login_attempts WHERE key=?',
                                    (self.GLOBAL_KEY,)).fetchone()
            if not global_row or now - float(global_row[1]) > FAILED_WINDOW:
                db.execute('INSERT OR REPLACE INTO login_attempts VALUES (?,?,?,?)',
                           (self.GLOBAL_KEY, 1, now, 0))
            else:
                db.execute('UPDATE login_attempts SET failed=failed+1 WHERE key=?', (self.GLOBAL_KEY,))

    def _clear_failures(self, key):
        with self.store.tx() as db:
            db.execute('DELETE FROM login_attempts WHERE key=?', (key,))

    GLOBAL_KEY = 'global'

    def _global_ceiling(self, now):
        """A ceiling that does not depend on anything the caller controls."""
        with self.store.tx() as db:
            row = db.execute('SELECT failed, first_at FROM login_attempts WHERE key=?',
                             (self.GLOBAL_KEY,)).fetchone()
        if row and float(row[1]) < now - FAILED_WINDOW:
            with self.store.tx() as db:
                db.execute('DELETE FROM login_attempts WHERE key=?', (self.GLOBAL_KEY,))
            return
        if row and int(row[0]) >= GLOBAL_MAX_FAILURES:
            raise BridgeError(429, 'Login is temporarily unavailable; try again later')

    # ---------- sessions ----------
    def login(self, email, password, address='', agent=''):
        email = (email or '').strip().lower()
        # The bucket is the account, never the client address. The bridge does not read
        # X-Forwarded-* headers, and uvicorn's proxy-header middleware would otherwise let a
        # caller choose its own bucket by rotating a forwarded value. `address` is recorded on
        # the session for audit only.
        key = digest(email)[:32]
        now = time.time()
        self._throttle(key, now)
        self._global_ceiling(now)
        account = self.by_email(email)
        # Uniform failure: nothing distinguishes a wrong password from an unknown account.
        if not account or account['status'] != 'active':
            self._fail(key)
            raise BridgeError(401, 'invalid_credentials')
        if float(account['locked_until'] or 0) > now:
            raise BridgeError(429, 'Account temporarily locked')
        if not verify_password(password, account['password_hash'] or ''):
            self._fail(key)
            with self.store.tx() as db:
                db.execute('UPDATE accounts SET failed=failed+1 WHERE id=?', (account['id'],))
            raise BridgeError(401, 'invalid_credentials')
        self._clear_failures(key)
        token = secrets.token_urlsafe(32)
        with self.store.tx() as db:
            db.execute('UPDATE accounts SET last_login=?, failed=0, locked_until=0 WHERE id=?',
                       (now_iso(), account['id']))
            db.execute('UPDATE sessions SET revoked=1 WHERE account_id=? AND revoked=0 AND expires_at<?',
                       (account['id'], now))
            db.execute('INSERT INTO sessions VALUES (?,?,?,?,?,?,0,?,?)',
                       (digest(token), account['id'], digest(csrf_for(self._csrf_secret, token)), now,
                        now + SESSION_ABSOLUTE_TTL, now, address[:120], agent[:200]))
            db.execute(
                'INSERT INTO audit (at,client,tool,scope,ok,detail,idempotency_key) VALUES (?,?,?,?,?,?,?)',
                (now_iso(), account['id'], 'login', 'auth', 1, 'ok', None),
            )
        return {'token': token, 'csrf': csrf_for(self._csrf_secret, token),
                'account': self._public(account), 'expires_at': now + SESSION_ABSOLUTE_TTL}

    def session(self, token):
        """Resolve a session cookie to its account, or refuse."""
        if not token or not isinstance(token, str):
            raise BridgeError(401, 'Authentication required')
        now = time.time()
        with self.store.tx() as db:
            row = db.execute('SELECT account_id, csrf_hash, expires_at, last_seen, revoked FROM sessions '
                             'WHERE token_hash=?', (digest(token),)).fetchone()
            if not row or row[4]:
                raise BridgeError(401, 'Session invalid or revoked')
            account_id, csrf_hash, expires_at, last_seen, _revoked = row
            if float(expires_at) < now or now - float(last_seen) > SESSION_IDLE_TTL:
                db.execute('UPDATE sessions SET revoked=1 WHERE token_hash=?', (digest(token),))
                raise BridgeError(401, 'Session expired')
            db.execute('UPDATE sessions SET last_seen=? WHERE token_hash=?', (now, digest(token)))
            acc = db.execute('SELECT id,email,name,role,status,created_at,activated_at,last_login '
                             'FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not acc or acc[4] != 'active':
            raise BridgeError(403, 'Account is not active')
        return {'account': {'id': acc[0], 'email': acc[1], 'name': acc[2], 'role': acc[3],
                            'status': acc[4], 'created_at': acc[5], 'activated_at': acc[6],
                            'last_login': acc[7]},
                'csrf_hash': csrf_hash}

    def csrf_ok(self, token, presented):
        if not token or not presented:
            return False
        try:
            self.session(token)
        except BridgeError:
            return False
        return hmac.compare_digest(csrf_for(self._csrf_secret, token), presented)

    def csrf_for(self, token):
        return csrf_for(self._csrf_secret, token)

    def logout(self, token=None, account_id=None):
        with self.store.tx() as db:
            if token:
                changed = db.execute('UPDATE sessions SET revoked=1 WHERE token_hash=? AND revoked=0',
                                     (digest(token),)).rowcount
            else:
                changed = db.execute('UPDATE sessions SET revoked=1 WHERE account_id=? AND revoked=0',
                                     (account_id,)).rowcount
        return {'revoked': changed}

    def revoke_all(self, account_id):
        return self.logout(account_id=account_id)
