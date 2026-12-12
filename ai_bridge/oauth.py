"""OAuth 2.1 + PKCE authorization server for remote MCP clients (ChatGPT, Hermes, others).

Local/isolated use only until a public HTTPS deployment exists. Tokens are opaque, stored as
SHA-256, audience-bound, scope-bound and revocable.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlencode, urlsplit

from .gateway import SCOPES
from .store import BridgeError

TX_TTL = 300
CODE_TTL = 300
ACCESS_TTL = 3600
REFRESH_TTL = 60 * 60 * 24 * 30


def now_iso():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class OAuth:
    def __init__(self, store, issuer: str, gateway, owner_gateway=None):
        self.tx_ttl = TX_TTL
        self.owner_gateway = owner_gateway
        self.store = store
        self.issuer = issuer.rstrip('/')
        self.gateway = gateway
        with store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS oauth_clients (client_id TEXT PRIMARY KEY, name TEXT, redirect_uris TEXT, scopes TEXT, created_at TEXT, token_endpoint_auth_method TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS oauth_codes (code_hash TEXT PRIMARY KEY, client_id TEXT, redirect_uri TEXT, scopes TEXT, audience TEXT, challenge TEXT, expires_at REAL, used INTEGER DEFAULT 0)')
            db.execute('CREATE TABLE IF NOT EXISTS oauth_tokens (token_hash TEXT PRIMARY KEY, client_id TEXT, kind TEXT, scopes TEXT, audience TEXT, expires_at REAL, revoked INTEGER DEFAULT 0, created_at TEXT, rotated_from TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS oauth_tx (tx TEXT PRIMARY KEY, client_id TEXT, '
                       'redirect_uri TEXT, scopes TEXT, audience TEXT, challenge TEXT, state TEXT, '
                       'created_at REAL, expires_at REAL, status TEXT, grant_id TEXT)')
        self._ensure_columns()

    # ---- metadata -------------------------------------------------------
    def authorization_server_metadata(self):
        return {
            'issuer': self.issuer,
            'authorization_endpoint': f'{self.issuer}/api/ai/oauth/authorize',
            'token_endpoint': f'{self.issuer}/api/ai/oauth/token',
            'registration_endpoint': f'{self.issuer}/api/ai/oauth/register',
            'revocation_endpoint': f'{self.issuer}/api/ai/oauth/revoke',
            'response_types_supported': ['code'],
            'grant_types_supported': ['authorization_code', 'refresh_token'],
            'code_challenge_methods_supported': ['S256'],
            'token_endpoint_auth_methods_supported': ['none'],
            'scopes_supported': sorted(SCOPES),
        }

    def protected_resource_metadata(self):
        return {'resource': f'{self.issuer}/mcp', 'authorization_servers': [self.issuer],
                'bearer_methods_supported': ['header'], 'scopes_supported': sorted(SCOPES)}

    # ---- dynamic client registration -----------------------------------
    def register(self, payload):
        uris = payload.get('redirect_uris') or []
        if not isinstance(uris, list) or not 1 <= len(uris) <= 5:
            raise BridgeError(422, 'redirect_uris required')
        for uri in uris:
            parts = urlsplit(uri)
            if parts.scheme not in ('https', 'http') or not parts.netloc:
                raise BridgeError(422, 'Invalid redirect URI')
            if parts.scheme == 'http' and parts.hostname not in ('127.0.0.1', 'localhost'):
                raise BridgeError(422, 'Plain HTTP redirect is only allowed on loopback')
            if parts.fragment or parts.username:
                raise BridgeError(422, 'Redirect URI must not carry fragments or credentials')
        scopes = [scope for scope in (payload.get('scope') or '').split() if scope]
        unknown = set(scopes) - set(SCOPES)
        if unknown:
            raise BridgeError(422, f'Unknown scopes: {sorted(unknown)}')
        if not scopes:
            # A client with no registered scope must not be able to request one later.
            raise BridgeError(422, 'At least one scope must be registered')
        client_id = 'rfq_' + secrets.token_hex(12)
        with self.store.tx() as db:
            db.execute('INSERT INTO oauth_clients VALUES (?,?,?,?,?,?)',
                       (client_id, (payload.get('client_name') or 'MCP client')[:60], json.dumps(uris),
                        json.dumps(scopes), now_iso(), 'none'))
        result = {'client_id': client_id, 'client_id_issued_at': int(time.time()),
                  'redirect_uris': uris, 'grant_types': ['authorization_code', 'refresh_token'],
                  'response_types': ['code'], 'token_endpoint_auth_method': 'none',
                  'scope': ' '.join(scopes)}
        if self.owner_gateway is not None and self.owner_gateway.authoritative:
            # The Worker holds the authoritative row; it starts inactive so the owner must
            # enable it before a single token can be issued.
            self.owner_gateway.register_oauth_client(
                client_id, (payload.get('client_name') or 'MCP client')[:60], scopes, uris)
            result['owner_activation_required'] = True
        return result

    def _ensure_columns(self):
        with self.store.tx() as db:
            for table, column, ddl in (('oauth_codes', 'grant_id', 'TEXT'),
                                       ('oauth_tokens', 'fam', 'TEXT')):
                try:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {ddl}')
                except Exception:
                    pass

    def client(self, client_id):
        with self.store.tx() as db:
            row = db.execute('SELECT * FROM oauth_clients WHERE client_id=?', (client_id,)).fetchone()
        if not row:
            raise BridgeError(401, 'Unknown client')
        return dict(id=row[0], name=row[1], redirect_uris=json.loads(row[2]), scopes=json.loads(row[3]))

    # ---- authorize ------------------------------------------------------
    def authorize(self, client_id, redirect_uri, scope, challenge, state=None, audience=None):
        client = self.client(client_id)
        if redirect_uri not in client['redirect_uris']:
            raise BridgeError(400, 'redirect_uri mismatch')
        if not challenge or len(challenge) < 43:
            raise BridgeError(400, 'PKCE S256 challenge required')
        requested = [item for item in (scope or '').split() if item]
        unknown = set(requested) - set(SCOPES)
        if unknown:
            raise BridgeError(400, f'Unknown scopes: {sorted(unknown)}')
        if not client['scopes']:
            raise BridgeError(400, 'This client has no registered scope')
        granted = sorted(set(requested) & set(client['scopes']))
        if not granted:
            raise BridgeError(400, 'No scope granted to this client')
        audience = audience or f'{self.issuer}/mcp'
        if self.owner_gateway is not None and self.owner_gateway.authoritative:
            # The backend cannot approve: it records the transaction and sends the owner to the
            # independent Worker origin, which authenticates them, re-validates every field
            # against its own registry, and only then creates the grant.
            if not self.owner_gateway.url:
                raise BridgeError(503, 'owner gateway URL is not configured')
            transaction = secrets.token_urlsafe(24)
            with self.store.tx() as db:
                db.execute('INSERT INTO oauth_tx (tx,client_id,redirect_uri,scopes,audience,'
                           'challenge,state,created_at,expires_at,status,grant_id) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?,NULL)',
                           (transaction, client_id, redirect_uri, json.dumps(granted), audience,
                            challenge, state, time.time(), time.time() + TX_TTL, 'pending'))
            params = {'tx': transaction, 'client_id': client_id, 'redirect_uri': redirect_uri,
                      'scopes': ' '.join(granted), 'challenge': challenge, 'audience': audience}
            if state:
                params['state'] = state
            return f'{self.owner_gateway.url}/owner/consent?{urlencode(params)}'
        code = secrets.token_urlsafe(32)
        with self.store.tx() as db:
            db.execute(
                'INSERT INTO oauth_codes (code_hash,client_id,redirect_uri,scopes,audience,'
                'challenge,expires_at,grant_id) VALUES (?,?,?,?,?,?,?,?)',
                (digest(code), client_id, redirect_uri, json.dumps(granted), audience,
                 challenge, time.time() + CODE_TTL, None))
        params = {'code': code}
        if state:
            params['state'] = state
        return f'{redirect_uri}{"&" if "?" in redirect_uri else "?"}{urlencode(params)}'

    def consent_callback(self, tx, grant=None, state=None, error=None, client=None):
        """Finish a transaction after the owner decided on the Worker origin.

        Everything that matters is read from the stored transaction, not from the query: the
        Worker only creates a grant for an approval it authenticated itself, and this method
        spends the transaction exactly once.
        """
        with self.store.tx() as db:
            row = db.execute('SELECT tx,client_id,redirect_uri,scopes,audience,challenge,state,'
                             'created_at,expires_at,status,grant_id FROM oauth_tx WHERE tx=?',
                             (tx or '',)).fetchone()
            if not row:
                raise BridgeError(400, 'unknown_transaction')
            (stored_tx, client_id, redirect_uri, scopes_json, audience, challenge,
             stored_state, _created, expires, status, _grant) = row
            if status != 'pending':
                raise BridgeError(409, 'transaction_already_used')
            if float(expires) < time.time():
                raise BridgeError(400, 'transaction_expired')
            if error:
                db.execute("UPDATE oauth_tx SET status='denied' WHERE tx=?", (stored_tx,))
                return self._redirect(redirect_uri, {'error': str(error)[:64], 'state': stored_state})
            if not grant or not re.fullmatch(r'g_[A-Za-z0-9_-]{8,64}', str(grant)):
                raise BridgeError(400, 'invalid_grant')
            if client and client != client_id:
                # The Worker approved for a different client than this transaction records.
                raise BridgeError(400, 'client_binding_mismatch')
            code = secrets.token_urlsafe(32)
            db.execute('INSERT INTO oauth_codes (code_hash,client_id,redirect_uri,scopes,audience,'
                       'challenge,expires_at,grant_id) VALUES (?,?,?,?,?,?,?,?)',
                       (digest(code), client_id, redirect_uri, scopes_json, audience,
                        challenge, time.time() + CODE_TTL, grant))
            db.execute("UPDATE oauth_tx SET status='issued', grant_id=? WHERE tx=?",
                       (grant, stored_tx))
        return self._redirect(redirect_uri, {'code': code, 'state': stored_state})

    @staticmethod
    def _redirect(uri, params):
        clean = {key: value for key, value in params.items() if value}
        separator = '&' if '?' in uri else '?'
        return f'{uri}{separator}{urlencode(clean)}'

    # ---- token ----------------------------------------------------------
    def _issue(self, client_id, scopes, audience, kind, parent=None, fam=None):
        token = secrets.token_urlsafe(32)
        with self.store.tx() as db:
            db.execute(
                'INSERT INTO oauth_tokens (token_hash,client_id,kind,scopes,audience,expires_at,'
                'revoked,created_at,rotated_from,fam) VALUES (?,?,?,?,?,?,?,?,?,?)',
                (digest(token), client_id, kind, json.dumps(scopes), audience,
                 time.time() + (ACCESS_TTL if kind == 'access' else REFRESH_TTL), 0, now_iso(),
                 parent, fam))
        return token

    def _access(self, client_id, scopes, audience, grant_id=None, fam=None):
        """Mint an access token.

        In authoritative mode the Worker signs it: from a one-shot grant for a code exchange,
        or inside an existing family for a refresh. Locally (development) it stays opaque.
        """
        if self.owner_gateway is not None and self.owner_gateway.authoritative:
            if fam:
                issued = self.owner_gateway.refresh_oauth_token(client_id, fam, ACCESS_TTL)
            else:
                issued = self.owner_gateway.issue_oauth_token(client_id, grant_id, scopes, ACCESS_TTL)
            return issued['access_token']
        return self._issue(client_id, scopes, audience, 'access')

    def token(self, form):
        grant = form.get('grant_type')
        if grant == 'authorization_code':
            code, verifier = form.get('code'), form.get('code_verifier')
            if not code or not verifier:
                raise BridgeError(400, 'code and code_verifier required')
            with self.store.tx() as db:
                row = db.execute('SELECT * FROM oauth_codes WHERE code_hash=?', (digest(code),)).fetchone()
                if not row or row[7]:
                    raise BridgeError(400, 'Invalid or used authorization code')
                if row[6] < time.time():
                    raise BridgeError(400, 'Authorization code expired')
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
                if not secrets.compare_digest(challenge, row[5]):
                    raise BridgeError(400, 'PKCE verification failed')
                if form.get('client_id') and form['client_id'] != row[1]:
                    raise BridgeError(400, 'client_id mismatch')
                db.execute('UPDATE oauth_codes SET used=1 WHERE code_hash=?', (digest(code),))
            scopes, audience, client_id, grant_id = json.loads(row[3]), row[4], row[1], row[8]
            access = self._access(client_id, scopes, audience, grant_id=grant_id)
            refresh = self._issue(client_id, scopes, audience, 'refresh', fam=grant_id)
            return {'access_token': access, 'token_type': 'Bearer', 'expires_in': ACCESS_TTL,
                    'refresh_token': refresh, 'scope': ' '.join(scopes)}
        if grant == 'refresh_token':
            token = form.get('refresh_token')
            with self.store.tx() as db:
                row = db.execute('SELECT * FROM oauth_tokens WHERE token_hash=? AND kind="refresh"', (digest(token or ''),)).fetchone()
                if not row:
                    raise BridgeError(400, 'Invalid refresh token')
                if row[5] < time.time() and not row[6]:
                    raise BridgeError(400, 'Refresh token expired')
                if not row[6]:
                    db.execute('UPDATE oauth_tokens SET revoked=1 WHERE token_hash=?', (digest(token),))
            scopes, audience, client_id = json.loads(row[3]), row[4], row[1]
            fam = row[9] if len(row) > 9 else None
            if row[6]:
                # A rotated refresh token was presented again: treat it as a compromise and
                # kill the family everywhere - locally, and at the Worker, because the access
                # tokens that family already produced are signed there and would otherwise
                # stay valid until their own expiry.
                if fam and self.owner_gateway is not None and self.owner_gateway.authoritative:
                    self.owner_gateway.revoke_oauth_token(fam=fam)
                with self.store.tx() as db:
                    db.execute('UPDATE oauth_tokens SET revoked=1 WHERE client_id=?', (row[1],))
                raise BridgeError(400, 'refresh_token_reuse')
            access = self._access(client_id, scopes, audience, fam=fam)
            refresh = self._issue(client_id, scopes, audience, 'refresh', parent=digest(token), fam=fam)
            return {'access_token': access, 'token_type': 'Bearer', 'expires_in': ACCESS_TTL,
                    'refresh_token': refresh, 'scope': ' '.join(scopes)}
        raise BridgeError(400, 'Unsupported grant_type')

    def revoke(self, token, include_family=False):
        """RFC 7009. In authoritative mode the Worker must confirm the revocation.

        An access token is revoked on its own; a refresh token revokes its whole family, since
        every access token that family produced is still valid at the Worker until it expires.
        The response never reveals whether the token existed.
        """
        if self.owner_gateway is not None and self.owner_gateway.authoritative:
            result = self.owner_gateway.revoke_oauth_token(token=token,
                                                           include_family=bool(include_family))
            return {'revoked': bool(result.get('revoked'))}
        with self.store.tx() as db:
            return {'revoked': db.execute('UPDATE oauth_tokens SET revoked=1 WHERE token_hash=?',
                                          (digest(token or ''),)).rowcount}

    def verify(self, token, audience=None):
        with self.store.tx() as db:
            row = db.execute('SELECT * FROM oauth_tokens WHERE token_hash=? AND kind="access"', (digest(token),)).fetchone()
        if not row or row[6] or row[5] < time.time():
            raise BridgeError(401, 'Invalid access token')
        if audience and not row[4].startswith(audience.rstrip('/')):
            raise BridgeError(401, 'Token audience mismatch')
        client = self.gateway.client_by_id(row[1]) if hasattr(self.gateway, 'client_by_id') else None
        scopes = json.loads(row[3])
        return {'client_id': row[1], 'scopes': scopes, 'audience': row[4],
                'kind': (client or {}).get('kind', 'chatgpt'),
                'platforms': (client or {}).get('platforms'),
                'id': row[1]}
