"""Authoritative owner-gateway client (Beta.2, P0-2).

The approved architecture: the Cloudflare Worker + D1 is the authorization service for
every protected production operation. The bridge keeps no authorization cache and never
falls back to its local SQLite view in production.

Three configuration states, all explicit:

* **authoritative** - ``OWNER_GATEWAY_URL`` and ``OWNER_GATEWAY_VERIFY_SECRET`` are set
  (or ``OWNER_GATEWAY_REQUIRED`` forces it). Every protected call posts one decision
  request and fails closed on any transport, shape or freshness problem.
* **local development** - no URL/secret and not production. The SQLite credential stays
  the authority, and the mode is reported as ``local_development`` in ``/api/ai/status``
  and audited once at startup so it can never be mistaken for production.
* **misconfigured** - production without the gateway, or ``REQUIRED`` without a URL: the
  constructor raises and the bridge refuses to start.

Requests are bound to (client token, operation, scope, target platform, target record,
audience, request id, nonce, issue time) and the response must echo every one of those
fields, be fresh, and carry an unseen request id. The Worker rejects a replayed request id,
so a captured decision cannot be reused.

The service credential is symmetric and is deliberately *not* the Owner Master token and
*not* the token-signing key: it can request decisions and nothing else (it is accepted only
on ``/v1/authorize``, which never exposes owner administration). Its limits are documented
in ``docs/security/SECURITY_HARDENING_REPORT.md``.
"""
from __future__ import annotations

import json
import os
import secrets
import time
from urllib.parse import urlsplit

from . import netguard
from .store import BridgeError

PRODUCTION_ENVIRONMENTS = ('production', 'prod')
FRESHNESS_SECONDS = 30
DECISION_LIFETIME_SLACK = 5


def _as_bool(value, default=False):
    if value is None or value == '':
        return default
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


class OwnerGateway:
    def __init__(self, audience='', env=None, url=None, secret=None, timeout_ms=None,
                 required=None, app_env=None):
        env = os.environ if env is None else env
        self.audience = audience
        self.url = (url if url is not None else env.get('OWNER_GATEWAY_URL', '') or '').strip().rstrip('/')
        self.secret = secret if secret is not None else env.get('OWNER_GATEWAY_VERIFY_SECRET', '') or ''
        raw_timeout = timeout_ms if timeout_ms is not None else env.get('OWNER_GATEWAY_TIMEOUT_MS', 1500)
        try:
            self.timeout = max(0.2, min(float(raw_timeout) / 1000.0, 10.0))
        except (TypeError, ValueError):
            self.timeout = 1.5
        self.app_env = str(app_env if app_env is not None else env.get('APP_ENV', '')).strip().lower()
        self.production = self.app_env in PRODUCTION_ENVIRONMENTS
        self.required = _as_bool(required if required is not None
                                 else env.get('OWNER_GATEWAY_REQUIRED'), default=self.production)
        if self.production and not self.required:
            # Production may not opt out of authoritative authorization.
            self.required = True
        if self.required and not (self.url and self.secret):
            raise RuntimeError(
                'authoritative owner gateway required but OWNER_GATEWAY_URL / '
                'OWNER_GATEWAY_VERIFY_SECRET are missing: refusing to start'
            )
        if self.url and urlsplit(self.url).scheme not in ('http', 'https'):
            raise RuntimeError('OWNER_GATEWAY_URL must be an absolute http(s) URL')
        # The service credential must be its own secret, never the owner token.
        owner_token = env.get('OWNER_TOKEN')
        if self.secret and owner_token and self.secret == owner_token:
            raise RuntimeError(
                'OWNER_GATEWAY_VERIFY_SECRET must not be the Owner Master token'
            )

    # ---------- reporting ----------
    @property
    def authoritative(self) -> bool:
        return self.required

    def describe(self) -> dict:
        return {
            'mode': 'authoritative' if self.required else 'local_development',
            'url_configured': bool(self.url),
            'secret_configured': bool(self.secret),
            'timeout_ms': int(self.timeout * 1000),
            'app_env': self.app_env or 'development',
            'cache': 'none',
        }

    # ---------- delegated OAuth issuance ----------
    def _post(self, path, payload, what):
        parts = urlsplit(self.url)
        ports = (443, 8443) if self.production else ((parts.port or 80),)
        try:
            response = netguard.fetch(
                self.url + path, method='POST',
                headers={'content-type': 'application/json', 'x-service-key': self.secret},
                body=json.dumps(payload).encode('utf-8'), timeout=self.timeout,
                max_bytes=64 * 1024, max_redirects=0,
                allow_development=not self.production, allowed_ports=ports,
            )
        except BridgeError as failure:
            raise BridgeError(503, f'gateway_unavailable: {failure}') from None
        try:
            data = json.loads(response['body'].decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise BridgeError(503, f'gateway_invalid_response: {what} not JSON') from None
        if response['status'] == 200 or response['status'] == 201:
            return data
        if response['status'] == 503:
            raise BridgeError(503, 'gateway_unavailable: worker refuses while the kill switch is on')
        if response['status'] in (401, 403, 409, 422):
            raise BridgeError(403, f"gateway_denied: {data.get('error', 'denied')}")
        raise BridgeError(503, f"gateway_invalid_response: {what} status {response['status']}")

    def _post_raw(self, path, payload):
        """POST without interpreting the status: the caller decides what a refusal means."""
        parts = urlsplit(self.url)
        ports = (443, 8443) if self.production else ((parts.port or 80),)
        try:
            response = netguard.fetch(
                self.url + path, method='POST',
                headers={'content-type': 'application/json', 'x-service-key': self.secret},
                body=json.dumps(payload).encode('utf-8'), timeout=self.timeout,
                max_bytes=64 * 1024, max_redirects=0,
                allow_development=not self.production, allowed_ports=ports,
            )
        except BridgeError as failure:
            raise BridgeError(503, f'gateway_unavailable: {failure}') from None
        try:
            data = json.loads(response['body'].decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise BridgeError(503, 'gateway_invalid_response: not JSON') from None
        return response['status'], data

    def request_approval(self, client_id, tool, target, params_hash, platform='', reason=''):
        """Create the authoritative pending approval. Only the Worker may approve it."""
        return self._post('/v1/approvals/request',
                          {'client_id': client_id, 'tool': tool, 'target': target,
                           'params_hash': params_hash, 'platform': platform, 'reason': reason},
                          'approval request')

    def check_approval(self, client_id, tool, target, params_hash):
        """Confirm a granted approval without spending it (for paths that cannot complete)."""
        status, data = self._post_raw('/v1/approvals/check',
                                      {'client_id': client_id, 'tool': tool, 'target': target,
                                       'params_hash': params_hash})
        if status == 200 and data.get('allowed'):
            return data
        if status == 503:
            raise BridgeError(503, f"gateway_unavailable: {data.get('error', 'worker refused')}")
        raise BridgeError(428, f"approval_required: {data.get('error', 'denied')}")

    def verify_approval(self, ident, client_id, tool, target, params_hash):
        """Consume the authoritative approval, or explain why it cannot be consumed."""
        status, data = self._post_raw('/v1/approvals/verify',
                                      {'id': ident, 'client_id': client_id, 'tool': tool,
                                       'target': target, 'params_hash': params_hash})
        if status == 200 and data.get('allowed'):
            return data
        if status == 503:
            raise BridgeError(503, f"gateway_unavailable: {data.get('error', 'worker refused')}")
        if status == 410:
            raise BridgeError(403, f"approval_expired: {data.get('error')}")
        if status == 409:
            raise BridgeError(409, f"approval_already_consumed: {data.get('error')}")
        raise BridgeError(403, f"approval_rejected: {data.get('error', 'denied')}")

    def rate(self, key, limit, window=60):
        """Ask the Worker to count one call in the shared limiter.

        Returns the decision dict, or raises 503 when the Worker cannot answer: a shared
        limiter that silently stops counting is worse than a refused request.
        """
        return self._post('/v1/ratelimit', {'key': key, 'limit': limit, 'window': window},
                          'rate limit decision')

    def register_oauth_client(self, client_id, name, scopes, redirect_uris):
        """Mirror the client's exact redirect URIs into the authoritative registry.

        The Worker verifies a consent request against them itself, so a tampered authorization
        request cannot point the code at an unregistered destination.
        """
        return self._post('/v1/oauth/register',
                          {'client_id': client_id, 'name': name, 'scopes': list(scopes),
                           'redirect_uris': list(redirect_uris)},
                          'oauth register')

    def issue_oauth_token(self, client_id, grant_id, scopes, ttl):
        return self._post('/v1/oauth/issue',
                          {'client_id': client_id, 'grant_id': grant_id,
                           'requested_scopes': list(scopes), 'ttl': int(ttl)},
                          'oauth issue')

    def refresh_oauth_token(self, client_id, fam, ttl):
        return self._post('/v1/oauth/refresh',
                          {'client_id': client_id, 'fam': fam, 'ttl': int(ttl)},
                          'oauth refresh')

    def revoke_oauth_token(self, token=None, fam=None, include_family=False):
        """Authoritative revocation: one access token, or a whole refresh family."""
        payload = {}
        if token:
            payload['token'] = token
        if fam:
            payload['fam'] = fam
        if include_family:
            payload['include_family'] = True
        return self._post('/v1/oauth/revoke', payload, 'oauth revoke')

    # ---------- decision ----------
    def authorize(self, token, operation, scope='', control=None, platform=None, record=None):
        """Ask the Worker for one decision. Returns the decision dict on allow."""
        if not self.required:
            raise BridgeError(500, 'owner gateway is not configured for authoritative mode')
        request_id = secrets.token_hex(16)
        nonce = secrets.token_hex(16)
        issued_at = int(time.time())
        payload = {
            'request_id': request_id, 'nonce': nonce, 'issued_at': issued_at,
            'token': token or '', 'operation': operation, 'scope': scope or '',
            'platform': platform or '', 'record': record or '', 'audience': self.audience,
        }
        body = json.dumps(payload).encode('utf-8')
        parts = urlsplit(self.url)
        ports = (443, 8443) if self.production else ((parts.port or 80),)
        try:
            response = netguard.fetch(
                self.url + '/v1/authorize', method='POST',
                headers={'content-type': 'application/json', 'x-service-key': self.secret},
                body=body, timeout=self.timeout, max_bytes=64 * 1024, max_redirects=0,
                allow_development=not self.production, allowed_ports=ports,
            )
        except BridgeError as failure:
            raise BridgeError(503, f'gateway_unavailable: {failure}') from None
        status = response['status']
        try:
            data = json.loads(response['body'].decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise BridgeError(503, 'gateway_invalid_response: not JSON') from None
        if not isinstance(data, dict):
            raise BridgeError(503, 'gateway_invalid_response: not an object')
        if status == 503:
            raise BridgeError(503, "gateway_unavailable: worker reports kill_switch_active or an internal failure")
        if status in (401, 403, 422):
            raise BridgeError(403, f"gateway_denied: {data.get('error', 'denied')}"
                                   + (f" ({data.get('scope')})" if data.get('scope') else ''))
        if status == 409:
            raise BridgeError(503, 'gateway_replay_rejected: this request identity was already used')
        if status != 200 or not data.get('ok'):
            raise BridgeError(503, f"gateway_invalid_response: status {status} {data.get('error', '')}".strip())
        decision = data.get('decision')
        if not isinstance(decision, dict):
            raise BridgeError(503, 'gateway_invalid_response: missing decision')
        return self._validate(decision, payload)

    def _validate(self, decision, sent):
        """Bind the response to the request that produced it; anything else is invalid."""
        for field in ('request_id', 'nonce', 'audience', 'operation'):
            if decision.get(field) != sent[field]:
                raise BridgeError(503, f'gateway_invalid_response: {field} mismatch')
        for field in ('platform', 'record'):
            if (decision.get(field) or '') != (sent[field] or ''):
                raise BridgeError(503, f'gateway_invalid_response: {field} mismatch')
        if (decision.get('scope') or '') != (sent.get('scope') or ''):
            raise BridgeError(503, 'gateway_invalid_response: scope mismatch')
        try:
            expires = int(decision.get('expires_at') or 0)
        except (TypeError, ValueError):
            raise BridgeError(503, 'gateway_invalid_response: bad expiry') from None
        if expires < time.time() - DECISION_LIFETIME_SLACK:
            raise BridgeError(503, 'gateway_invalid_response: decision already expired')
        if not decision.get('client_id') or not isinstance(decision.get('scopes'), list):
            raise BridgeError(503, 'gateway_invalid_response: incomplete client')
        if decision.get('platform_mode') not in ('none', 'selected', 'all'):
            raise BridgeError(503, 'gateway_invalid_response: unknown platform mode')
        return decision

    @staticmethod
    def client_from(decision) -> dict:
        """The effective credential, exactly as the authoritative service described it."""
        return {
            'id': decision['client_id'], 'kind': decision.get('kind'),
            'scopes': list(decision.get('scopes') or []),
            'platforms': list(decision.get('platforms') or []),
            'platform_mode': decision['platform_mode'],
            'authoritative': True,
        }
