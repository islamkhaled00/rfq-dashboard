"""RC.2 integration: the JSON REST surface the owner console already calls.

RC.2-D added two panels to the owner console (backup & recovery, server management). They are
served by the Owner Gateway Worker, which holds no RFQ data and reaches the engineer bridge
server-to-server. The MCP tools RC.2-B added are not reachable that way: they speak MCP, not
HTTP JSON. This module is the missing half - the routes the console was written against - and
nothing else:

* **Server-to-server only.** Every call must carry ``x-owner-service-key``, a secret only the
  Worker knows. The header is not a cookie, so no browser can produce it cross-site and the
  CSRF token/origin ceremony that protects the owner's own session does not apply here; when
  the header is present it is the only authority, and an invalid one is refused rather than
  falling back to a session cookie.
* **Same scopes as the tools.** The credential is projected into a client and every route
  delegates to the existing MCP tool function, so ``backup.create``/``read``/``verify``/
  ``download``, ``restore.preview``/``execute`` and ``platforms.read`` are enforced by the same
  ``require()`` the tools use. A credential narrowed with ``OWNER_SERVICE_SCOPES`` gets 403 from
  that call, not from a second copy of the rules.
* **Same refusals.** A full-database backup still needs an owner approval (428), a platform
  outside the grant is still 403, a job of another client is still 403, retention is still 410.
  The routes add no bypass: they translate a request, call the tool, and shape the answer.
* **JSON only, no bytes.** A download route returns a signed, single-use, short-lived link to
  ``/backup/download`` on this origin; the ZIP is streamed by the download route that already
  exists. Nothing here proxies a database copy through the Worker.

The one thing that is genuinely new is the *request* vocabulary: the console speaks
``full``/``selective`` and carries a Cairo date range, while the job store speaks
``database``/``platforms``. The translation is explicit and the range is recorded in the job
history - an archive is a point-in-time snapshot of the whole (or granted) database, so the
range describes the request, it does not filter rows.

RC.2-E widened the same surface from the two backup panels to the rest of the remote
administration the Owner Gateway console offers: RFQ listing/creation/editing/deletion,
publishing, Excel export, audit, email holds and sends, suppliers, quotations, sectors and an
attachment manifest. Nothing about the guarantees above changed:

* every new route names the undecorated tool body it delegates to, so the scope, the control
  switch, the platform grant and the owner approval are the ones that tool already applies -
  there is no second copy of those rules here and no route that skips a tool check;
* a route with no tool behind it (an email released from a hold back to the queue, a sector
  resource this store does not have) still calls ``require()`` through the handler it is
  handed, so an unauthorized caller learns nothing except that it lacks the scope;
* the caller's platform grant is configuration (``OWNER_SERVICE_PLATFORMS``), never a body
  field: a body that names a platform can only narrow what is asked for, and the platform an
  operation executes against is always re-read from the stored record.

RC.2.1 added one family of the same kind: ``/api/ai/supplier-requests…``, the routes the Owner
Gateway console was written against for the supplier-request register. They delegate to the nine
``supplier_request_*`` tools under the ``rfq.*`` scopes those tools already hold
(``SUPPLIER_REQUEST_ROUTE_SCOPES`` names each one), and each handler pins ``request_type`` to
``supplier_request`` so the family can never be used to address the RFQ register - or the RFQ
routes to address this one.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path

from .authz import canonical_target, record_target
from .central import request_type as record_request_type
from .store import BridgeError

#: The header the Owner Gateway presents. Lower-case: Starlette normalises header names.
HEADER = 'x-owner-service-key'

#: What the credential may do. The console needs exactly this; a deployment narrows it with
#: ``OWNER_SERVICE_SCOPES`` (space or comma separated) and nothing is widened by default.
#: RC.2-E added the CRM administration the console offers beyond its two backup panels. Every
#: name is a scope an existing tool already enforces, so this list widens the console's reach
#: over operations that were already defined - it does not define a second set of rules.
DEFAULT_SCOPES = ('mcp.access', 'platforms.read', 'backup.create', 'backup.read',
                  'backup.verify', 'backup.download', 'restore.preview', 'restore.execute',
                  # RC.2-E — remote administration
                  'rfq.read', 'rfq.create', 'rfq.update', 'rfq.delete',
                  'rfq.publish', 'rfq.unpublish', 'rfq.restore',
                  'attachments.read', 'suppliers.read', 'suppliers.write',
                  'quotations.read', 'sectors.read', 'sectors.write',
                  'mail.read', 'mail.hold', 'mail.approve', 'mail.send',
                  'audit.read', 'data.export')

#: How long a signed download link stays valid (seconds).
LINK_TTL = 120

#: The credential is a service identity, not a client row: it owns no jobs and is audited by id.
SERVICE_ID = 'owner-service'
MIN_KEY_LENGTH = 24

_PRESETS = ('today', '7d', '30d', 'current_month', 'previous_month', 'current_year', 'custom')
_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_INSTANT = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?Z$')
_JOB_ID = re.compile(r'^[A-Za-z0-9_-]{6,64}$')

#: The store's states, in the console's vocabulary. An archive that expired completed; an
#: interrupted job did not, so it reads as failed with its own reason attached.
_STATES = {'queued': 'queued', 'running': 'running', 'succeeded': 'completed',
           'failed': 'failed', 'cancelled': 'cancelled', 'interrupted': 'failed',
           'expired': 'completed'}

#: (method, path pattern, route name). Ordered, most specific first.
_ROUTES = (
    ('GET', re.compile(r'^/api/ai/platforms$'), 'platforms'),
    ('GET', re.compile(r'^/api/ai/backups$'), 'list'),
    ('POST', re.compile(r'^/api/ai/backups$'), 'create'),
    ('GET', re.compile(r'^/api/ai/backups/(?P<id>[^/]+)$'), 'status'),
    ('POST', re.compile(r'^/api/ai/backups/(?P<id>[^/]+)/cancel$'), 'cancel'),
    ('POST', re.compile(r'^/api/ai/backups/(?P<id>[^/]+)/verify$'), 'verify'),
    ('POST', re.compile(r'^/api/ai/backups/(?P<id>[^/]+)/download$'), 'download'),
    ('POST', re.compile(r'^/api/ai/backups/(?P<id>[^/]+)/restore/preview$'), 'restore_preview'),
    ('POST', re.compile(r'^/api/ai/backups/(?P<id>[^/]+)/restore$'), 'restore'),
    # ---- RC.2-E: the rest of the console's remote administration. A name below is dispatched
    # to the handler `server.py` registers for it, and that handler delegates to the undecorated
    # tool body (`rfq_list_drafts`, `delete_rfq`, `publish_rfq`, `hold_email`, ...) so the
    # refusal a service call gets is the refusal an MCP client would get.
    ('GET', re.compile(r'^/api/ai/central/requests$'), 'rfq_list'),
    # One stored draft, by id: the console's detail view. It is listed before the delete
    # pattern below so a GET can never be answered by a route that only exists for DELETE.
    ('GET', re.compile(r'^/api/ai/central/requests/(?P<id>[^/]+)$'), 'rfq_get'),
    ('POST', re.compile(r'^/api/ai/central/draft$'), 'rfq_draft'),
    # Soft delete: the REST verb the console uses, and the POST form the gateway documents.
    ('DELETE', re.compile(r'^/api/ai/central/(?P<id>[^/]+)$'), 'rfq_delete'),
    ('POST', re.compile(r'^/api/ai/central/(?P<id>[^/]+)/delete$'), 'rfq_delete'),
    # The counterpart of the soft delete: an archived request is restorable, and the tool that
    # does it (`restore_rfq`) asks for its own single-use owner approval.
    ('POST', re.compile(r'^/api/ai/central/(?P<id>[^/]+)/restore$'), 'rfq_restore'),
    ('POST', re.compile(r'^/api/ai/rfqs/(?P<id>[^/]+)/publish$'), 'rfq_publish'),
    ('POST', re.compile(r'^/api/ai/rfqs/(?P<id>[^/]+)/unpublish$'), 'rfq_unpublish'),
    ('POST', re.compile(r'^/api/ai/export/excel$'), 'export_excel'),
    ('GET', re.compile(r'^/api/ai/audit$'), 'audit'),
    ('GET', re.compile(r'^/api/ai/emails$'), 'email_list'),
    ('POST', re.compile(r'^/api/ai/emails$'), 'email_create'),
    ('GET', re.compile(r'^/api/ai/emails/(?P<id>[^/]+)$'), 'email_get'),
    ('POST', re.compile(r'^/api/ai/emails/(?P<id>[^/]+)/(?P<action>[a-z]+)$'), 'email_action'),
    ('GET', re.compile(r'^/api/ai/suppliers$'), 'supplier_list'),
    ('POST', re.compile(r'^/api/ai/suppliers$'), 'supplier_create'),
    ('GET', re.compile(r'^/api/ai/suppliers/(?P<id>[^/]+)$'), 'supplier_get'),
    ('POST', re.compile(r'^/api/ai/suppliers/(?P<id>[^/]+)/contacts$'), 'supplier_contact'),
    ('POST', re.compile(r'^/api/ai/suppliers/(?P<id>[^/]+)/visibility$'), 'supplier_visibility'),
    ('GET', re.compile(r'^/api/ai/quotations$'), 'quotation_list'),
    ('POST', re.compile(r'^/api/ai/quotations$'), 'quotation_create'),
    ('GET', re.compile(r'^/api/ai/sectors$'), 'sector_list'),
    ('POST', re.compile(r'^/api/ai/sectors$'), 'sector_write'),
    ('PATCH', re.compile(r'^/api/ai/sectors/(?P<id>[^/]+)$'), 'sector_write'),
    ('DELETE', re.compile(r'^/api/ai/sectors/(?P<id>[^/]+)$'), 'sector_delete'),
    ('GET', re.compile(r'^/api/ai/attachments/(?P<rfq>[^/]+)$'), 'attachment_manifest'),
    ('POST', re.compile(r'^/api/ai/attachments/(?P<rfq>[^/]+)/links$'), 'attachment_link'),
    # ---- RC.2.1: supplier requests, the console's own route family ----------------------
    # The Owner Gateway probes `GET /api/ai/supplier-requests` and, when it answers, administers
    # the supplier-request register through these routes instead of the shared
    # `/api/ai/central/...` paths. Each route delegates to the `supplier_request_*` tool named in
    # `SUPPLIER_REQUEST_ROUTE_SCOPES` below, so the scope, the control switch, the platform
    # grant, the owner approval and the audit row are the ones that tool already applies. The
    # category is decided in the handler: this family serves one register, and a caller cannot
    # use it to address the RFQ register (or the reverse).
    ('GET', re.compile(r'^/api/ai/supplier-requests$'), 'supplier_request_list'),
    # One route for both saves, because the console posts `{record, revision}` to the collection
    # and revision 0 is the create: the handler picks `supplier_request_create` or
    # `supplier_request_update` from the revision it was handed.
    ('POST', re.compile(r'^/api/ai/supplier-requests$'), 'supplier_request_draft'),
    # The four actions are registered by name rather than as one `{action}` pattern, so an
    # unknown action is a 404 from this table instead of a handler's `else` branch.
    ('POST', re.compile(r'^/api/ai/supplier-requests/(?P<id>[^/]+)/approve$'),
     'supplier_request_approve'),
    ('POST', re.compile(r'^/api/ai/supplier-requests/(?P<id>[^/]+)/restore$'),
     'supplier_request_restore'),
    ('POST', re.compile(r'^/api/ai/supplier-requests/(?P<id>[^/]+)/publish$'),
     'supplier_request_publish'),
    ('POST', re.compile(r'^/api/ai/supplier-requests/(?P<id>[^/]+)/unpublish$'),
     'supplier_request_unpublish'),
    ('GET', re.compile(r'^/api/ai/supplier-requests/(?P<id>[^/]+)$'), 'supplier_request_get'),
    ('PATCH', re.compile(r'^/api/ai/supplier-requests/(?P<id>[^/]+)$'), 'supplier_request_update'),
    ('DELETE', re.compile(r'^/api/ai/supplier-requests/(?P<id>[^/]+)$'), 'supplier_request_delete'),
)

#: RC.2.1: route name -> (the tool it delegates to, the scope that tool requires).
#:
#: Kept explicit so a deployment's ``OWNER_SERVICE_SCOPES`` narrows the supplier-request family
#: exactly like every other service route, and so the authority of each route is readable without
#: opening the tool. Nothing here is a new scope: a supplier request is a record on the same
#: register as an RFQ, so the ``rfq.*`` authority is the whole of it, and a credential that could
#: not delete an RFQ cannot delete one of these either.
SUPPLIER_REQUEST_ROUTE_SCOPES = {
    'supplier_request_list': ('supplier_request_list', 'rfq.read'),
    # Revision 0 through the collection POST is the create; a later revision is the edit, and
    # the handler applies the `supplier_request_update` entry below to it.
    'supplier_request_draft': ('supplier_request_create', 'rfq.create'),
    'supplier_request_get': ('supplier_request_get', 'rfq.read'),
    'supplier_request_update': ('supplier_request_update', 'rfq.update'),
    'supplier_request_delete': ('supplier_request_delete', 'rfq.delete'),
    'supplier_request_restore': ('supplier_request_restore', 'rfq.restore'),
    'supplier_request_approve': ('supplier_request_approve', 'rfq.approve'),
    'supplier_request_publish': ('supplier_request_publish', 'rfq.publish'),
    'supplier_request_unpublish': ('supplier_request_unpublish', 'rfq.unpublish'),
}

#: Route names whose request body is read; everything else must not carry one.
_BODIES = {'create'}


# ------------------------------------------------------------------------------- credential
def configured_key() -> str:
    return str(os.environ.get('OWNER_SERVICE_KEY')
               or os.environ.get('RFQ_OWNER_SERVICE_KEY') or '').strip()


def configured_scopes():
    raw = str(os.environ.get('OWNER_SERVICE_SCOPES') or '').strip()
    if not raw:
        return DEFAULT_SCOPES
    wanted = [item for item in re.split(r'[\s,]+', raw) if item]
    return tuple(dict.fromkeys(wanted))


def configured_platforms():
    """The service credential's platform grant.

    ``None`` means unset: the console speaks for the owner across the whole installation, which
    is exactly the grant the backup routes already rely on. A deployment that serves several
    tenants from one bridge narrows it with ``OWNER_SERVICE_PLATFORMS`` (publication targets
    such as ``made-eg``). A configured value that resolves to no target denies every platform
    instead of widening back to the owner: a typo must fail closed, never open.
    """
    raw = str(os.environ.get('OWNER_SERVICE_PLATFORMS') or '').strip()
    if not raw:
        return None
    resolved = []
    for item in re.split(r'[\s,]+', raw):
        if not item:
            continue
        target = canonical_target(item)
        if target and target not in resolved:
            resolved.append(target)
    return tuple(resolved)


def service_client(request):
    """The service identity behind this request, or None when it is not a service call.

    A present but wrong credential is refused here and never falls through to the owner
    session: two authorities on one request is how a downgrade happens.
    """
    presented = request.headers.get(HEADER)
    if presented is None:
        return None
    presented = str(presented).strip()
    expected = configured_key()
    if len(expected) < MIN_KEY_LENGTH:
        raise BridgeError(503, 'owner_service_unconfigured: this bridge has no '
                               'OWNER_SERVICE_KEY (>= 24 characters) configured, so the owner '
                               'console cannot call it')
    if not hmac.compare_digest(presented.encode('utf-8'), expected.encode('utf-8')):
        raise BridgeError(403, 'owner_service_denied: the owner service credential was refused')
    targets = configured_platforms()
    if targets is None:
        mode, granted = 'all', []
    else:
        # `selected` with an empty target set is `for_client`'s `none` mode: nothing granted.
        mode, granted = ('selected' if targets else 'none'), list(targets)
    return {'id': SERVICE_ID, 'kind': 'owner', 'platform_mode': mode, 'platforms': granted,
            'scopes': list(configured_scopes()), 'name': 'owner service (Owner Gateway)'}


# ------------------------------------------------------------------- owner-session approvals
#: The header the Owner Gateway signs an owner's decision with. It is *not* the service
#: credential: the two secrets are separate, so a service call can never mint one.
APPROVAL_HEADER = 'x-owner-approval'

#: How long an assertion stays valid, and the shortest secret that may sign one.
APPROVAL_TTL = 120
APPROVAL_KEY_MIN = 24

#: The authorities that may approve. `owner-service` is deliberately absent: the console's
#: backend credential acts for the owner but is not the owner, and an operation it needs
#: approved is exactly the case this route exists for.
APPROVAL_AUTHORITIES = ('owner-session', 'owner-master')

#: The operations an owner session may pre-approve from the console. Kept explicit: a new
#: sensitive tool is not approvable from the console until it is named here.
#:
#: RC.2.1: a supplier-request publication is named here with its unpublish twin. The console
#: could already *ask* for one through `/api/ai/supplier-requests/{id}/publish`, but the approval
#: it refused with could not be filed anywhere, so the operation was unreachable - the approval
#: the refusal described and the approval the console could file were different operations. The
#: payload is never taken from the caller: the bridge rebuilds it from the stored record, so
#: naming the tool here widens no authority beyond the record the owner is looking at.
APPROVABLE_TOOLS = ('backup_create', 'delete_rfq', 'restore_rfq',
                    'supplier_request_delete', 'supplier_request_restore',
                    'supplier_request_publish', 'supplier_request_unpublish')


def configured_approval_key() -> str:
    return str(os.environ.get('OWNER_APPROVAL_KEY') or '').strip()


class OwnerApprovals:
    """The owner session's own signature on a decision, verified by the bridge.

    The split is the point: the Owner Gateway is the only party that can authenticate an owner
    session, and the bridge is the only party that may file an approval for its own service
    identity. Neither half can do the other's job, so the console signs the decision with a
    secret that is neither the service credential nor the Owner Master token, and the bridge
    verifies, in this order:

    1. **the signature** - HMAC-SHA256 over the canonical payload, compared with
       ``hmac.compare_digest``, so a forged or edited assertion is refused;
    2. **the authority** - ``via`` must name an owner session or the owner master credential,
       and a request that presents ``x-owner-service-key`` never reaches this check at all;
    3. **freshness** - an assertion older than ``ttl`` seconds is refused, and one dated in the
       future beyond that window is refused too, so a captured decision has a shelf life;
    4. **a single use** - the nonce can be spent once, so replaying the header cannot file a
       second approval;
    5. **the binding** - the digest the console claims is recomputed here from the params the
       bridge itself normalises; a mismatch is a refusal, not a second approval.

    Nothing about the operation is taken on trust: the payload the approval is filed with is
    built on this side from the same normaliser the tool uses.
    """

    def __init__(self, secret, ttl=APPROVAL_TTL, clock=None):
        self.secret = str(secret or '')
        self.ttl = max(1, int(ttl))
        self.clock = clock or time.time
        self._spent = {}

    def _sign(self, payload):
        return hmac.new(self.secret.encode('utf-8'), payload, hashlib.sha256).digest()

    @staticmethod
    def _encode(body):
        return base64.urlsafe_b64encode(
            json.dumps(body, sort_keys=True, separators=(',', ':'),
                       ensure_ascii=False).encode('utf-8')).decode('ascii').rstrip('=')

    def issue(self, claims):
        """Mint one assertion. Used by the tests and by a Worker that shares the secret."""
        if len(self.secret) < APPROVAL_KEY_MIN:
            raise BridgeError(503, 'owner_approval_unconfigured: this bridge has no '
                                   'OWNER_APPROVAL_KEY (>= 24 characters) configured')
        body = {'issued_at': int(self.clock())}
        body.update(dict(claims))
        body.setdefault('nonce', secrets.token_hex(8))
        payload = self._encode(body)
        return payload + '.' + base64.urlsafe_b64encode(
            self._sign(payload.encode('ascii'))).decode('ascii').rstrip('=')

    def verify(self, token):
        """The claims of one assertion, or the refusal. Spends it, so a replay finds nothing."""
        if len(self.secret) < APPROVAL_KEY_MIN:
            raise BridgeError(503, 'owner_approval_unconfigured: this bridge has no '
                                   'OWNER_APPROVAL_KEY (>= 24 characters) configured, so the '
                                   'owner console cannot file an approval here')
        text = str(token or '').strip()
        if not text or len(text) > 8192 or text.count('.') != 1:
            raise BridgeError(403, 'invalid_owner_approval: the console presented no assertion '
                                   'this bridge can verify')
        encoded, signature = text.split('.')
        try:
            body = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
            presented = base64.urlsafe_b64decode(signature + '=' * (-len(signature) % 4))
        except (ValueError, TypeError, binascii.Error, UnicodeError):
            raise BridgeError(403, 'invalid_owner_approval: the assertion is not one this bridge '
                                   'issued') from None
        if not isinstance(body, dict) or not hmac.compare_digest(
                presented, self._sign(encoded.encode('ascii'))):
            raise BridgeError(403, 'invalid_owner_approval: the assertion signature does not '
                                   'match')
        via = str(body.get('via') or '')
        if via not in APPROVAL_AUTHORITIES:
            raise BridgeError(403, f'owner_approval_not_an_owner_session: via={via!r}; only an '
                                   f'owner session ({", ".join(APPROVAL_AUTHORITIES)}) may '
                                   f'approve, and the service credential never can')
        actor = str(body.get('actor') or '').strip()
        if not actor:
            raise BridgeError(403, 'owner_approval_unattributed: the assertion names no approver')
        now = int(self.clock())
        try:
            issued = int(body.get('issued_at') or 0)
        except (TypeError, ValueError):
            issued = 0
        if not issued or issued > now + self.ttl or (now - issued) > self.ttl:
            raise BridgeError(410, f'owner_approval_stale: the assertion must be used within '
                                   f'{self.ttl}s of being signed')
        nonce = str(body.get('nonce') or '')
        if not nonce:
            raise BridgeError(403, 'owner_approval_unattributed: the assertion carries no nonce')
        if nonce in self._spent:
            raise BridgeError(410, 'owner_approval_already_used: an assertion works once')
        self._spent[nonce] = now + self.ttl + 60
        self._spent = {key: value for key, value in self._spent.items() if value > now}
        body['actor'] = actor
        body['via'] = via
        return body


# ----------------------------------------------------------------------------------- routing
def match(method, path):
    """(route name, path arguments) for a service route, or None."""
    for verb, pattern, name in _ROUTES:
        if verb != method:
            continue
        found = pattern.match(path)
        if found:
            return name, {key: (value or '') for key, value in found.groupdict().items()}
    return None


def job_id(value):
    value = str(value or '').strip()
    if not _JOB_ID.match(value):
        raise BridgeError(422, f'invalid_backup_id: {value[:64]!r} is not a job id')
    return value


# ------------------------------------------------------------------------------ body parsing
def _object(data):
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise BridgeError(422, 'invalid_request: a JSON object is required')
    return data


def _range(requested):
    """Validate and normalise the console's Cairo range, without pretending it filters rows."""
    if requested is None:
        return {}
    if not isinstance(requested, dict):
        raise BridgeError(422, 'invalid_range: range must be an object')
    unknown = set(requested) - {'preset', 'start_date', 'end_date', 'timezone',
                                 'utc_from', 'utc_to'}
    if unknown:
        raise BridgeError(422, f"invalid_range: unknown fields {', '.join(sorted(unknown))}")
    preset = str(requested.get('preset') or '')
    if preset not in _PRESETS:
        raise BridgeError(422, f'invalid_range: preset must be one of {", ".join(_PRESETS)}')
    start = str(requested.get('start_date') or '')
    end = str(requested.get('end_date') or '')
    for label, value in (('start_date', start), ('end_date', end)):
        if value and not _DATE.match(value):
            raise BridgeError(422, f'invalid_range: {label} must be YYYY-MM-DD')
    if start and end and start > end:
        raise BridgeError(422, 'invalid_range: start_date is after end_date')
    zone = str(requested.get('timezone') or 'Africa/Cairo')
    if not re.match(r'^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)?$', zone) or len(zone) > 40:
        raise BridgeError(422, 'invalid_range: timezone must be an IANA zone name')
    instants = {}
    for label in ('utc_from', 'utc_to'):
        value = str(requested.get(label) or '')
        if value and not _INSTANT.match(value):
            raise BridgeError(422, f'invalid_range: {label} must be an ISO-8601 UTC instant')
        instants[label] = value
    if start and end:
        summary = f'{start}..{end} ({zone})'
    else:
        summary = f'preset {preset} ({zone})'
    return {'preset': preset, 'start_date': start, 'end_date': end, 'timezone': zone,
            'utc_from': instants['utc_from'], 'utc_to': instants['utc_to'],
            'summary': summary}


# ---------------------------------------------------------------------------------- shaping
def _iso(moment):
    if moment is None:
        return ''
    try:
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(float(moment)))
    except (TypeError, ValueError, OSError):
        return ''


def _ms(seconds):
    try:
        return int(float(seconds) * 1000)
    except (TypeError, ValueError):
        return None


def _progress(job):
    """The console's progress view: percent, phase and one readable line."""
    state = str(job.get('state') or '')
    percent = int(job.get('progress') or 0)
    if state == 'succeeded':
        percent = 100
    material = str(job.get('error') or '')
    if not material and state == 'succeeded':
        material = 'archive ready'
    elif not material and state == 'running':
        material = f"working: {job.get('stage') or 'running'}"
    return {'percent': max(0, min(100, percent)),
            'phase': str(job.get('stage') or state),
            'message': material[:160]}


def job_view(job, limits=None):
    """One job in the shape the console reads, from the stored row and its result."""
    result = job.get('result') or {}
    state = str(job.get('state') or '')
    request = job.get('request') or {}
    view = {
        'id': str(job.get('id') or ''),
        'state': _STATES.get(state, 'unknown'),
        # Job rows carry 'full' now (the RC.2-A vocabulary); 'database' is the older name for the
        # same thing, kept so history rows written before the change still display correctly.
        'kind': 'full' if request.get('kind') in ('full', 'database') else 'selective',
        'platforms': [str(value) for value in (request.get('platforms') or [])],
        'range': {},
        'size_bytes': result.get('bytes'),
        'sha256': str(result.get('sha256') or ''),
        'verified': bool(result.get('verified')),
        'expires_at': _ms(result.get('expires_at')),
        'created_at': _iso(job.get('created_at')),
        'finished_at': _iso(job.get('finished_at')),
        'progress': _progress(job),
        'error': str(job.get('error') or '')[:200],
        'attempts': int(job.get('attempts') or 0),
        'cancel_requested': bool(job.get('cancel_requested')),
        'expired': bool(job.get('expired')),
        'state_detail': state,
    }
    if view['expired']:
        view['error'] = view['error'] or 'archive expired (retention window elapsed)'
    if limits:
        view['limits'] = limits
    return view


def _archive(jobs, ident):
    """The archive a restore/verify/download may touch, or the same refusal the tool gives."""
    job = jobs.get(job_id(ident))
    path = Path(job.get('archive') or '')
    if job.get('state') != 'succeeded' or job.get('expired_at'):
        raise BridgeError(409, f'job_not_downloadable: {job["id"]} is {job["state"]}')
    if not path.is_file():
        raise BridgeError(410, 'archive_expired: the archive is no longer on this server')
    return job, path


def _restore_selection(body):
    """The console sends a platform list; the engine restores one scope per call."""
    platforms = body.get('platforms')
    if platforms is None:
        return 'full', ''
    if not isinstance(platforms, list) or any(not isinstance(value, str) for value in platforms):
        raise BridgeError(422, 'invalid_restore: platforms must be a list of strings')
    cleaned = [value.strip() for value in platforms if value.strip()]
    if not cleaned:
        return 'full', ''
    if len(cleaned) > 1:
        # One archive, one writable scope: restoring several tenants at once would be a batch
        # whose partial failure cannot be reported per platform.
        raise BridgeError(422, 'restore_one_platform_at_a_time: name a single platform, or '
                               'restore the whole archive')
    return 'platform', cleaned[0]


def _plan_view(ident, plan):
    platforms = plan.get('platforms') or {}
    names = sorted(str(name) for name in platforms) if isinstance(platforms, dict) else []
    totals = plan.get('totals') or {}
    summary = (f"{plan.get('mode', 'full')} restore: {totals.get('create', 0)} create, "
               f"{totals.get('update', 0)} update, {totals.get('skip', 0)} skip")
    conflicts = plan.get('conflicts') or []
    return {
        'id': ident,
        'plan': {'summary': summary, 'platforms': names, 'mode': plan.get('mode'),
                 'selection': plan.get('selection'), 'totals': totals,
                 'archive': plan.get('archive'), 'writes': plan.get('writes', 0)},
        # The engine reports structured conflicts; the page renders a list of lines.
        'conflicts': [str(item.get('detail') or item.get('code') or item)[:160]
                      for item in conflicts][:50],
        'warnings': [str(item.get('code') or item)[:120] for item in (plan.get('warnings') or [])][:50],
        'missing_attachments': len(plan.get('missing_attachments') or []),
        'dependencies': {key: len(value) if isinstance(value, list) else value
                         for key, value in (plan.get('dependencies') or {}).items()},
        'restore': {key: plan.get(key) for key in ('mode', 'selection', 'totals', 'archive')},
    }


# ------------------------------------------------------------------ shared list filtering
#: The record fields the console's free-text search may match. The stored record decides; no
#: value is invented here, and a field the record does not carry simply does not match.
_SEARCH_FIELDS = (('id',), ('reference',), ('expiry',),
                  ('title', 'ar'), ('title', 'en'), ('company', 'ar'), ('company', 'en'),
                  ('sector', 'ar'), ('sector', 'en'), ('location', 'ar'), ('location', 'en'),
                  ('description', 'ar'), ('description', 'en'),
                  ('reporting', 'reference'), ('reporting', 'platformId'),
                  # A supplier request is searched by the person and channel it arrived through:
                  # the shared filter must not silently ignore the fields it carries.
                  ('contact', 'ar'), ('contact', 'en'), ('email',), ('phone',), ('whatsapp',),
                  ('source_platform',), ('products', 'ar'), ('products', 'en'))


def _field(record, path):
    """One field of a stored record as text, or '' when it is absent or not a string."""
    value = record
    for key in path:
        if not isinstance(value, dict):
            return ''
        value = value.get(key)
    return value if isinstance(value, str) else ''


def filter_drafts(items, query=None, platform=None, limit=None, offset=None, status=None,
                  sector=None, from_date=None, to_date=None, collection=None,
                  request_type=None):
    """The one listing filter both authorities use: the owner session and the console.

    RC.2-D measured that ``GET /api/ai/central/requests?q=Cement`` returned every row: the
    route accepted query parameters and ignored them, so the console had to filter in the
    Worker and report ``filtered_by: worker``. The filter lives here instead, so the answer is
    the same whichever credential asks and it says so: ``filtered_by: bridge``.

    RC.2-F added the two things a paged dashboard needs and cannot fabricate: ``offset`` and an
    honest ``total``. The order is always narrow first, then slice - ``total`` is the number of
    rows that matched *before* the window, so page 2 of 25 rows reports ``total: 25`` and not
    the size of the page. ``status`` narrows on the stored item's own status (the state the
    bridge assigns: ``pending_review``/``approved``/``rejected``), never on a request field the
    caller could contradict.

    ``platform`` is resolved with the same :func:`canonical_target` every grant uses, so an
    unresolvable value is a 422 rather than an empty page; whether the caller *may* see that
    platform is decided by the caller's own :class:`PlatformScope`, not here.

    ``request_type`` narrows to one record category (``rfq``/``supplier_request``); absent or
    ``all`` means both, which is what the shared dashboard list has always shown. It is a filter
    over the same rows, not a second listing: the pagination, the search and the ``total`` are
    computed after it, so the two categories page identically.
    """
    items = list(items or [])
    category = str(request_type or '').strip().lower()
    if category in ('', 'all', 'any', 'both'):
        category = ''
    elif category not in ('rfq', 'supplier_request'):
        raise BridgeError(422, f'invalid_request_type: {category[:32]!r} is not rfq, '
                               f'supplier_request or all')
    target = ''
    if platform not in (None, ''):
        target = canonical_target(platform) or ''
        if not target:
            raise BridgeError(422, f'unknown_platform: {str(platform)[:64]!r} is not a '
                                   f'publication target')
    if limit in (None, ''):
        bounded = 100
    else:
        try:
            bounded = int(limit)
        except (TypeError, ValueError):
            raise BridgeError(422, 'invalid_limit: limit must be a number') from None
        if bounded < 1:
            raise BridgeError(422, 'invalid_limit: limit must be at least 1')
        bounded = min(bounded, 200)
    if offset in (None, ''):
        start = 0
    else:
        try:
            start = int(offset)
        except (TypeError, ValueError):
            raise BridgeError(422, 'invalid_offset: offset must be a number') from None
        if start < 0:
            raise BridgeError(422, 'invalid_offset: offset cannot be negative')
    wanted = str(status or '').strip()
    archived = str(collection or '').strip()
    if archived and archived not in ('active', 'archived', 'deleted', 'any'):
        raise BridgeError(422, f'invalid_collection: {archived[:32]!r} is not active, archived, '
                               f'deleted or any')
    label = str(sector or '').strip().casefold()
    since = str(from_date or '').strip()[:10]
    until = str(to_date or '').strip()[:10]
    for name, value in (('from', since), ('to', until)):
        if value and not _DATE.match(value):
            raise BridgeError(422, f'invalid_{name}: {name} must be YYYY-MM-DD')
    needle = str(query or '').strip().casefold()
    rows = []
    for item in items:
        record = (item or {}).get('record') or {}
        if wanted and str((item or {}).get('status') or '') != wanted:
            continue
        if category and record_request_type(record) != category:
            continue
        if archived and archived != 'any' and str(record.get('collection', 'active')) != archived:
            # A soft-deleted request leaves the default list and stays findable under
            # `?collection=archived`, which is what "restorable" means for the dashboard.
            continue
        if target and record_target(record) != target:
            continue
        if label and label not in (_field(record, ('sector', 'ar')).casefold(),
                                   _field(record, ('sector', 'en')).casefold()):
            continue
        if since or until:
            # The console narrows on the instant it displays, which is the stored `updated_at`.
            stamp = str((item or {}).get('updated_at') or '')[:10]
            if not stamp:
                continue
            if since and stamp < since:
                continue
            if until and stamp > until:
                continue
        if needle:
            haystack = [_field(record, path).casefold() for path in _SEARCH_FIELDS]
            if not any(needle in value for value in haystack if value):
                continue
        rows.append(item)
    window = rows[start:start + bounded]
    return {'items': window, 'total': len(rows), 'count': len(window), 'scanned': len(items),
            'limit': bounded, 'offset': start, 'page': (start // bounded) + 1 if bounded else 1,
            'has_more': (start + len(window)) < len(rows),
            'q': str(query or ''), 'platform': target, 'status': wanted,
            'request_type': category or 'all',
            'sector': str(sector or ''), 'from': since, 'to': until,
            'collection': archived, 'filtered_by': 'bridge'}


# ------------------------------------------------------------------------------- links
class Links:
    """Signed, short-lived, single-use links to bytes this bridge already serves itself.

    The Owner Gateway is not a data path: pushing an attachment or a workbook through a Worker
    would make it one, and would put a second copy of the owner's commercial data somewhere
    else. So a route authorises the read (scope, platform, approval) and mints a link that the
    *browser* redeems against this origin. The link names what it may read and the digest the
    bytes must still match, carries its own expiry, and is spent on first use.
    """

    def __init__(self, secret, ttl=LINK_TTL, clock=None):
        self.secret = str(secret or '')
        self.ttl = max(1, int(ttl))
        self.clock = clock or time.time
        self._spent = {}

    def _sign(self, payload):
        return hmac.new(self.secret.encode('utf-8'), payload, hashlib.sha256).digest()

    #: Keys the token itself owns. A claim that collides with one is a bug in the caller, not a
    #: value to drop silently: `n` is the nonce, so a claim for a file *name* is `f`.
    RESERVED = ('k', 'e', 'n')

    def issue(self, kind, claims=None):
        """Mint one link: what it may read, how long it lives, and nothing the caller chooses."""
        if len(self.secret) < 16:
            raise BridgeError(503, 'download_link_unconfigured: this bridge has no signing '
                                   'secret for download links')
        claims = dict(claims or {})
        clash = [key for key in claims if key in self.RESERVED]
        if clash:
            raise BridgeError(500, f'link_claim_reserved: {", ".join(sorted(clash))}')
        body = {'k': str(kind), 'e': int(self.clock()) + self.ttl,
                'n': secrets.token_hex(8)}
        body.update(claims)
        payload = base64.urlsafe_b64encode(
            json.dumps(body, sort_keys=True, separators=(',', ':')).encode('utf-8'))
        token = (payload.decode('ascii').rstrip('=')
                 + '.' + base64.urlsafe_b64encode(self._sign(payload)).decode('ascii').rstrip('='))
        return {'token': token, 'expires_at': int(body['e'] * 1000),
                'expires_in': self.ttl, 'single_use': True}

    def redeem(self, token, kind):
        """The claims of one link, or the refusal. Spends the link, so a replay finds nothing."""
        text = str(token or '').strip()
        if not text or len(text) > 2048 or text.count('.') != 1:
            raise BridgeError(403, 'invalid_link: the download link is not one this bridge '
                                   'issued')
        encoded, signature = text.split('.')
        try:
            padded = encoded + '=' * (-len(encoded) % 4)
            presented = base64.urlsafe_b64decode(signature + '=' * (-len(signature) % 4))
            body = json.loads(base64.urlsafe_b64decode(padded.encode('ascii')))
        except (ValueError, TypeError, binascii.Error, UnicodeError):
            raise BridgeError(403, 'invalid_link: the download link is not one this bridge '
                                   'issued') from None
        if not isinstance(body, dict) or not hmac.compare_digest(
                presented, self._sign(padded.encode('ascii'))):
            raise BridgeError(403, 'invalid_link: the download link signature does not match')
        if str(body.get('k') or '') != str(kind):
            raise BridgeError(403, f"link_wrong_kind: this link is for {body.get('k')!r}, "
                                   f'not {kind!r}')
        now = int(self.clock())
        try:
            expires = int(body.get('e') or 0)
        except (TypeError, ValueError):
            expires = 0
        if expires < now:
            raise BridgeError(410, 'link_expired: the download link has expired; ask for a new one')
        nonce = str(body.get('n') or '')
        if nonce in self._spent:
            raise BridgeError(410, 'link_already_used: the download link works once')
        self._spent[nonce] = expires + 60
        self._spent = {key: value for key, value in self._spent.items() if value > now}
        return body


# --------------------------------------------------------------------------------- dispatch
class BackupApi:
    """Routes over the existing tools. Nothing here reaches a database or a file itself."""

    def __init__(self, jobs, tools, origin='', handlers=None, links=None):
        self.jobs = jobs
        self.tools = tools          # name -> undecorated tool function, filled by server.py
        self.origin = str(origin or '').rstrip('/')
        # RC.2-E: operations with no MCP tool behind them. Each callable receives
        # (params, body, query) and returns (status, payload); it enforces the scope itself
        # through the same `require()` the tools use. This dict is a name table, not an
        # authority list: nothing here is reachable without the credential and the scope.
        self.handlers = dict(handlers or {})
        self.links = links or Links('')

    # -- helpers
    def _call(self, name, **kwargs):
        function = self.tools.get(name)
        if function is None:  # pragma: no cover - the registry is built with the app
            raise BridgeError(503, f'service_route_unavailable: {name} is not registered')
        return function(**kwargs)

    # -- body handling (only the routes that take one)
    def takes_body(self, name):
        return name in _BODIES or name.startswith('restore')

    # -- the routes
    def dispatch(self, name, params, data=None, query=None):
        """Run one route and return (status, payload). Refusals are BridgeError, as everywhere."""
        body = _object(data)
        if name in self.handlers:
            return self.handlers[name](params, body, query or {})
        if name == 'platforms':
            return 200, self._platforms()
        if name == 'list':
            return 200, self._list(body)
        if name == 'create':
            return 202, self._create(body)
        ident = params.get('id') or ''
        if name == 'status':
            return 200, self._status(ident)
        if name == 'cancel':
            return 200, self._cancel(ident)
        if name == 'verify':
            return 200, self._verify(ident)
        if name == 'download':
            return 200, self._download(ident)
        if name == 'restore_preview':
            return 200, self._restore_preview(ident, body)
        if name == 'restore':
            return 200, self._restore(ident, body)
        raise BridgeError(404, f'not_found: no service route named {name}')

    def _platforms(self):
        payload = self._call('list_platforms')
        items = payload.get('items') if isinstance(payload, dict) else payload
        return {'items': list(items or []), 'count': len(items or [])}

    def _list(self, body):
        unknown = set(body) - {'limit'}
        if unknown:
            raise BridgeError(422, f"invalid_request: unknown fields {', '.join(sorted(unknown))}")
        try:
            limit = int(body.get('limit') or 50)
        except (TypeError, ValueError):
            raise BridgeError(422, 'invalid_request: limit must be a number') from None
        payload = self._call('backup_list', limit=max(1, min(limit, 100)))
        return {'items': [job_view(job) for job in payload.get('items') or []],
                'view': payload.get('view'), 'limits': payload.get('limits'),
                'note': payload.get('note')}

    def _create(self, body):
        unknown = set(body) - {'kind', 'platforms', 'range', 'attachments', 'request_type'}
        if unknown:
            raise BridgeError(422, f"invalid_request: unknown fields {', '.join(sorted(unknown))}")
        kind = str(body.get('kind') or '')
        if kind not in ('full', 'selective'):
            raise BridgeError(422, 'unknown_backup_kind: kind must be full or selective')
        platforms = body.get('platforms')
        if platforms is None:
            platforms = []
        if not isinstance(platforms, list) or any(not isinstance(value, str) for value in platforms):
            raise BridgeError(422, 'invalid_request: platforms must be a list of strings')
        platforms = [value.strip() for value in platforms if value.strip()]
        if kind == 'selective' and not platforms:
            raise BridgeError(422, 'platforms_required: a selective backup names its platforms')
        if kind == 'full' and platforms:
            # A full backup is the whole database; naming platforms alongside it would be two
            # different requests in one body, and the approval digest would only cover one.
            raise BridgeError(422, 'invalid_request: a full backup takes no platforms')
        attachments = body.get('attachments', True)
        if type(attachments) is not bool:
            raise BridgeError(422, 'invalid_request: attachments must be boolean')
        requested = _range(body.get('range'))
        note = ('requested range ' + requested['summary']) if requested.get('summary') else ''
        payload = self._call('backup_create', platforms=platforms or None,
                             include_attachments=attachments, note=note,
                             request_type=str(body.get('request_type') or '') or None)
        view = job_view(payload['job'], payload.get('limits'))
        view.update({'range': {key: value for key, value in requested.items()
                               if key != 'summary'},
                     'range_mode': 'snapshot',
                     'note': ('The archive is a point-in-time snapshot of the requested scope; '
                              'the range is recorded in the job history, not used to filter '
                              'rows.')})
        return view

    def _status(self, ident):
        payload = self._call('backup_status', id=job_id(ident))
        view = job_view(payload['job'], payload.get('limits'))
        view['events'] = list(payload.get('events') or [])
        return view

    def _cancel(self, ident):
        return job_view(self._call('backup_cancel', id=job_id(ident)))

    def _verify(self, ident):
        report = self._call('backup_verify', id=job_id(ident))
        self.jobs.record_verification(job_id(ident), report)
        return {'id': str(report.get('id') or ident), 'verified': bool(report.get('ok')),
                'sha256': str(report.get('sha256') or ''),
                'recorded': str(report.get('recorded') or ''),
                'digest_matches': bool(report.get('digest_matches')),
                'bytes': report.get('bytes'), 'corrupt_member': report.get('corrupt_member'),
                'members': len(report.get('members') or []),
                'checked_at': report.get('checked_at')}

    def _download(self, ident):
        issued = self._call('backup_download_link', id=job_id(ident))
        link = str(issued.get('url') or '')
        if not link.startswith(self.origin + '/'):
            raise BridgeError(500, 'download_origin_mismatch: the bridge issued a link '
                                   'outside its own origin')
        return {'id': str(issued.get('id') or ident), 'url': link,
                # Milliseconds, like every other instant the console compares with Date.now().
                'expires_at': _ms(issued.get('expires_at')),
                'expires_in': issued.get('expires_in'), 'single_use': True,
                'sha256': issued.get('sha256'), 'bytes': issued.get('bytes'),
                'served_by': issued.get('served_by', 'engineer-server')}

    def _restore_preview(self, ident, body):
        unknown = set(body) - {'platforms'}
        if unknown:
            raise BridgeError(422, f"invalid_request: unknown fields {', '.join(sorted(unknown))}")
        job, path = _archive(self.jobs, ident)
        mode, platform = _restore_selection(body)
        plan = self._call('restore_preview', path=str(path), mode=mode, platform=platform)
        return _plan_view(str(job['id']), plan)

    def _restore(self, ident, body):
        unknown = set(body) - {'platforms', 'update_existing'}
        if unknown:
            raise BridgeError(422, f"invalid_request: unknown fields {', '.join(sorted(unknown))}")
        job, path = _archive(self.jobs, ident)
        mode, platform = _restore_selection(body)
        update_existing = bool(body.get('update_existing'))
        digest = str((job.get('result') or {}).get('sha256') or '')
        if not digest:
            raise BridgeError(409, 'archive_digest_missing: this job recorded no SHA-256, so a '
                                   'restore cannot be confirmed')
        result = self._call('restore_apply', path=str(path), confirm=digest, mode=mode,
                            platform=platform, update_existing=update_existing)
        return {'id': str(job['id']), 'job_id': str(job['id']),
                'state': 'completed' if result.get('status') == 'complete' else 'failed',
                'restore': {key: result.get(key) for key in
                            ('journal_id', 'status', 'mode', 'selection', 'counts', 'totals',
                             'writes', 'conflicts', 'missing_attachments')},
                'sha256': digest}
