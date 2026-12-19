"""Official SDK v2 MCP transport and separately authenticated human-review API."""
from __future__ import annotations
import base64
import binascii
import csv
import functools
import hashlib
import hmac
import io
import json
import os
import sqlite3
import time
import zipfile
from collections import Counter
from pathlib import Path
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, quote, urlsplit
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.responses import StreamingResponse  # RC.2-B: /backup/download streams the archive
from starlette.routing import Route
from .store import BridgeError, LIMIT, Store, Submission, encode, now
from .backup_jobs import (BACKUP_SCOPES, BackupJobs, canonical_request,  # RC.2-B: backup jobs
                          is_owner_credential)
from . import backup_api  # RC.2 integration: the owner console's REST surface (additive)
from . import backup_intake  # RC.2 integration: portable archive -> restore intake (additive)
from .central import (Central, PLATFORMS, REQUEST_TYPES, Sectors,
                      request_type as record_type)
from .gateway import Gateway, SCOPES, KINDS, PLATFORM_MODES, RATE_WINDOW
from .authz import (PlatformScope, canonical_target, enforcement_environment, record_target,
                    worker_switch)
from .owngateway import OwnerGateway
from .authn import Authn, SESSION_COOKIE, digest as session_digest
from .platforms import Platforms
from .oauth import OAuth, resolve_public_origin
from .connectors import Connectors, Unavailable, delivery_entry
from .mailer import Mailer
from .directory import Directory
from .spreadsheet import MASTER_COLUMNS, build_master_workbook, html_to_text, NOT_PROVIDED
from .pdf_report import build_pdf_report
from .attachments import (Attachments, LANGUAGES, SLOTS, SUPPLIER_LANGUAGE, SUPPLIER_SLOTS)
from .transfers import Transfers
from .approvals import Approvals, SENSITIVE as SENSITIVE_OPERATIONS, params_digest
import contextvars

TOOLS = [
    'get_dashboard', 'list_rfqs', 'get_rfq', 'search_rfqs', 'get_audit_logs',
    'get_published_links', 'get_platform_status',
    'rfq_list_requests', 'rfq_get_request', 'rfq_submit_request', 'rfq_update_request',
    'rfq_list_drafts', 'rfq_get_draft', 'rfq_update_draft',
    'list_platforms', 'test_platform_connection', 'list_connector_operations', 'sync_platform',
    'list_suppliers', 'get_supplier', 'list_quotations', 'get_rfq_recipients',
    'get_email_status', 'hold_email', 'publish_rfq',
    'create_rfq', 'update_rfq', 'delete_rfq', 'restore_rfq', 'add_supplier', 'add_quotation',
    'approve_email', 'send_email',
    # Email pipeline aliases over the same Mailer engine (audit + scopes per name).
    'send_rfq_email', 'resume_email_sending', 'cancel_email',
    # Task 2 coverage — every one of these reads or writes real stored rows, or
    # raises integration_unavailable where this build has no implementation.
    'approve_rfq', 'unpublish_rfq', 'list_sectors',
    'get_attachments', 'upload_attachment', 'download_attachment', 'delete_attachment',
    'export_json', 'export_csv', 'export_archive', 'export_excel', 'export_pdf',
    'download_backup', 'generate_report', 'get_dashboard_stats',
    'search_suppliers', 'get_quotation', 'get_email_delivery_report', 'sync_all_platforms',
]
TOOL_SCOPES = {
    'get_dashboard': 'dashboard.read', 'list_rfqs': 'rfq.read', 'get_rfq': 'rfq.read',
    'search_rfqs': 'rfq.read', 'get_audit_logs': 'audit.read',
    'get_published_links': 'dashboard.read', 'get_platform_status': 'platforms.read',
    'rfq_list_requests': 'rfq.read', 'rfq_get_request': 'rfq.read',
    'rfq_submit_request': 'rfq.create', 'rfq_update_request': 'rfq.update',
    'rfq_list_drafts': 'rfq.read', 'rfq_get_draft': 'rfq.read', 'rfq_update_draft': 'rfq.update',
    'list_platforms': 'platforms.read', 'test_platform_connection': 'platforms.read',
    'list_connector_operations': 'platforms.read', 'sync_platform': 'platforms.sync',
    'list_suppliers': 'suppliers.read', 'get_supplier': 'suppliers.read',
    'list_quotations': 'quotations.read', 'get_rfq_recipients': 'quotations.read',
    'get_email_status': 'mail.read', 'hold_email': 'mail.hold',
    'publish_rfq': 'rfq.publish', 'create_rfq': 'rfq.create', 'update_rfq': 'rfq.update',
    'delete_rfq': 'rfq.delete', 'restore_rfq': 'rfq.restore', 'add_supplier': 'rfq.update',
    'add_quotation': 'rfq.update', 'approve_email': 'mail.approve', 'send_email': 'mail.send',
    'send_rfq_email': 'mail.send', 'resume_email_sending': 'mail.send', 'cancel_email': 'mail.send',
    'approve_rfq': 'rfq.approve', 'unpublish_rfq': 'rfq.unpublish',
    'list_sectors': 'sectors.read', 'get_attachments': 'attachments.read',
    'upload_attachment': 'attachments.write', 'download_attachment': 'attachments.read',
    'delete_attachment': 'attachments.delete',
    'export_json': 'data.export', 'export_csv': 'data.export', 'export_archive': 'data.export',
    'export_excel': 'data.export', 'export_pdf': 'data.export',
    'download_backup': 'backup.download', 'generate_report': 'reports.read',
    'get_dashboard_stats': 'dashboard.read', 'search_suppliers': 'suppliers.read',
    'get_quotation': 'quotations.read', 'get_email_delivery_report': 'mail.read',
    'sync_all_platforms': 'platforms.sync',
}
# ==========================================================================================
# RC.2-B addition — backup job scopes and tools. Owner: ai_bridge/backup_jobs.py.
# The backup.* scopes are declared with the feature. `Gateway.create_client` validates a new
# credential against the gateway module's own allow-list, so that tuple is extended here,
# additively and without reordering anything, rather than editing gateway.py (which this
# change does not own). No existing scope or tool changes meaning.
# ==========================================================================================
if not set(BACKUP_SCOPES) <= set(SCOPES):
    from . import gateway as _gateway_scopes
    _gateway_scopes.SCOPES = tuple(_gateway_scopes.SCOPES) + tuple(
        scope for scope in BACKUP_SCOPES if scope not in _gateway_scopes.SCOPES)
    SCOPES = _gateway_scopes.SCOPES
TOOLS = TOOLS + ['backup_create', 'backup_list', 'backup_status', 'backup_cancel',
                 'backup_verify', 'backup_download_link']
TOOL_SCOPES.update({
    'backup_create': 'backup.create', 'backup_list': 'backup.read',
    'backup_status': 'backup.read', 'backup_cancel': 'backup.create',
    'backup_verify': 'backup.verify', 'backup_download_link': 'backup.download',
})
# ============================== RC.2-C restore engine (additive) ==============================
# Restoring an archive is a different authority from editing: preview only reads, execute
# writes a whole batch. Both are new scopes, so no existing credential gains either one by
# reusing a scope it already holds.
RESTORE_TOOL_SCOPES = {'restore_preview': 'restore.preview',
                       'restore_apply': 'restore.execute'}
TOOLS = TOOLS + [name for name in RESTORE_TOOL_SCOPES if name not in TOOLS]
TOOL_SCOPES.update(RESTORE_TOOL_SCOPES)
# gateway.SCOPES is the allow-list that credential creation validates against, and gateway.py
# is owned by another session, so the two names are added to the live tuple here. An unknown
# scope is still refused: this widens the vocabulary and nothing else.
import ai_bridge.gateway as _gateway_module  # noqa: E402  (deliberate late import)
SCOPES = tuple(dict.fromkeys(tuple(SCOPES) + tuple(RESTORE_TOOL_SCOPES.values())))
_gateway_module.SCOPES = SCOPES
# An authoritative restore needs a single-use owner approval, exactly like a full backup, so
# the operation is named in approvals.SENSITIVE (that module's own dict, extended in place).
SENSITIVE_OPERATIONS.setdefault('restore_apply',
                                'restoring an archive onto this installation')
from .restore import Restore  # noqa: E402  (the engine itself imports nothing that sends)
# ============================ end RC.2-C module registration ============================
# ========================== RC.2.1 supplier requests (additive) ==========================
# A supplier request is a first-class record on the same pipeline: same store, same validation
# skeleton, same revisions, same approvals, same platform isolation and the same publication
# path. Its tools therefore reuse the ``rfq.*`` scopes: the authority is over the same table, and
# a new scope would be a new thing to grant for no additional boundary. Nothing here is granted
# automatically - a credential that could not delete an RFQ cannot delete a supplier request.
SUPPLIER_REQUEST_TOOL_SCOPES = {
    'supplier_request_create': 'rfq.create',
    'supplier_request_update': 'rfq.update',
    'supplier_request_get': 'rfq.read',
    'supplier_request_list': 'rfq.read',
    'supplier_request_delete': 'rfq.delete',
    'supplier_request_restore': 'rfq.restore',
    'supplier_request_approve': 'rfq.approve',
    'supplier_request_publish': 'rfq.publish',
    'supplier_request_unpublish': 'rfq.unpublish',
}
TOOLS = TOOLS + [name for name in SUPPLIER_REQUEST_TOOL_SCOPES if name not in TOOLS]
TOOL_SCOPES.update(SUPPLIER_REQUEST_TOOL_SCOPES)
# ======================== end RC.2.1 tool registration ==================================
COOKIE = 'rfq_owner'


def valid_ui_origin(ui_origin, allow_https=None):
    """Accept the loopback development origin, or an explicit HTTPS production origin.

    A same-origin production deployment terminates TLS at the reverse proxy, so the bridge has
    to know the browser-facing HTTPS origin exactly. Anything else - plain http on a non-loopback
    host, a path, a query, embedded credentials - is refused.
    """
    origin = urlsplit(ui_origin or '')
    if origin.path or origin.query or origin.fragment or origin.username or origin.password:
        return False
    if origin.scheme == 'http':
        return origin.hostname == '127.0.0.1' and bool(origin.port)
    if origin.scheme == 'https':
        if allow_https is None:
            allow_https = str(os.environ.get('RFQ_ALLOW_HTTPS_ORIGIN', '')).lower() in ('1', 'true')
        host = (origin.hostname or '').strip('.')
        return bool(allow_https and host) and bool(origin.port or True)
    return False


def attachment_manifest(record):
    """Every attachment a record declares, as ``(language, slot, entry)`` triples.

    Both registers declare their attachments in the record itself; only the shape differs. An
    RFQ carries them per document language in ``documents.<lang>.attachmentManifest``, with the
    slot written into each entry. A supplier request carries one flat, ordered list, so the
    entry's position *is* its slot and the register tag ``sr`` is its namespace. One reader, so
    the two shapes cannot be read differently by two callers.
    """
    if record_type(record) == 'supplier_request':
        return [(SUPPLIER_LANGUAGE, index, entry)
                for index, entry in enumerate(record.get('attachments') or [])
                if isinstance(entry, dict)]
    found = []
    for language, document in (record.get('documents') or {}).items():
        manifest = document.get('attachmentManifest') if isinstance(document, dict) else None
        for entry in manifest or []:
            if isinstance(entry, dict):
                found.append((language, entry.get('slot'), entry))
    return found


def attachment_key(record, language, slot):
    """The store key a caller's ``(language, slot)`` addresses on this record.

    An RFQ addresses one slot of its own document manifest. A supplier request has no language
    dimension, so every language label names the same ordinal in the ``sr`` namespace - the key
    the listing reports back, so a client round-trips exactly what it was shown. An ordinal the
    register cannot hold, or a language this build does not store, is refused by name before any
    byte is touched, and a supplier request can never address an RFQ's ``ar``/``en`` slot.
    """
    if record_type(record) == 'supplier_request':
        named = '' if language is None else language
        if named not in ('', SUPPLIER_LANGUAGE) and named not in LANGUAGES:
            raise BridgeError(422, f"invalid_language: a supplier request's attachments are "
                                   f"addressed as language='{SUPPLIER_LANGUAGE}' and "
                                   f'slot=<position in the record>')
        if type(slot) is not int or slot not in SUPPLIER_SLOTS:
            raise BridgeError(422, f'invalid_slot: a supplier request stores at most '
                                   f'{len(SUPPLIER_SLOTS)} attachments, addressed 0 to '
                                   f'{SUPPLIER_SLOTS[-1]}')
        return SUPPLIER_LANGUAGE, slot
    if language not in LANGUAGES:
        raise BridgeError(422, 'invalid_language')
    if type(slot) is not int or slot not in SLOTS:
        raise BridgeError(422, 'invalid_slot')
    return language, slot


def create_app(data_dir, port=8791, ui_origin='http://127.0.0.1:8788'):
    if not valid_ui_origin(ui_origin):
        raise ValueError('ui-origin must be an exact http://127.0.0.1:PORT origin, or an '
                         'explicit https origin with RFQ_ALLOW_HTTPS_ORIGIN=1')
    store = Store(data_dir)
    central = Central(store)
    gateway = Gateway(store)
    authn = Authn(store)
    platforms = Platforms(store)
    issuer = resolve_public_origin(port=port)
    # The Host header may name either the socket this process listens on or the configured
    # public origin - an allow-list read from configuration, not a value that decides what the
    # issuer is. X-Forwarded-Host/Proto are never read at all.
    allowed_hosts = {f'127.0.0.1:{port}', urlsplit(issuer).netloc.lower()}
    # RFQ_PUBLIC_ORIGIN drives the issuer, both /.well-known documents, the advertised
    # endpoints, the resource and the token audience. It is configuration, never the Host
    # header or X-Forwarded-*, both of which the caller controls.
    try:
        owner_gateway = OwnerGateway(audience=f'{issuer}/mcp', env=enforcement_environment())
    except RuntimeError as failure:
        if worker_switch():
            raise RuntimeError(f'RFQ_REQUIRE_WORKER: {failure}') from None
        raise
    if not owner_gateway.authoritative:
        gateway.audit('bridge', 'authorization_mode', '', True,
                      'local_development: OWNER_GATEWAY_* unset, SQLite credentials are the '
                      'authority in this process; production refuses to start without them')
    oauth = OAuth(store, issuer=issuer, gateway=gateway, owner_gateway=owner_gateway)
    connectors = Connectors(platforms, store)
    mailer = Mailer(store)
    # RC.2-F: the sector resource. It is built here, next to the store it lives in, and it is
    # handed the draft store so a reassignment is a real revision-bumping edit.
    sectors = Sectors(store, central=central)
    directory = Directory(store)
    attachments_store = Attachments(store)

    # ==== RC.2-A backup foundation (begin) — added by the RC.2-A work stream ==========
    # The backup metadata and portable-archive layer lives in ai_bridge/backup.py. It is built
    # here so exactly one owner (this process) creates its table in the live store, and it is
    # exposed on the ASGI object as `app.backups` for the RC.2-B surface to bind. RC.2-A adds
    # no MCP tool: RC.1's policy contract fixes the tool registry at 55 entries, so nothing in
    # TOOLS/TOOL_SCOPES changes here.
    from .backup import BackupService
    backups = BackupService(store, platforms=platforms, attachments=attachments_store)
    # ==== RC.2-A backup foundation (end) ==============================================

    CURRENT = contextvars.ContextVar('rfq_client', default=None)
    OP_CONTEXT = contextvars.ContextVar('rfq_operation_context', default={})
    RAW_TOKEN = contextvars.ContextVar('rfq_raw_token', default=None)
    # RC.2 integration (additive): the identity the Owner Gateway's service credential resolves
    # to for the duration of one REST call. Only a route that verified ``x-owner-service-key``
    # ever sets it, and only `require()` reads it.
    SERVICE = contextvars.ContextVar('rfq_owner_service', default=None)

    # ============================ RC.2-E addition (begin) ============================
    def approval_client():
        """The identity an owner approval is judged against.

        `approvals` exempts an owner-kind credential with an all-platform grant, because a
        human owner is the authority. The Owner Gateway's service credential *is* owner-kind -
        it acts for the owner across the console - but it is still a backend credential held by
        a Worker, so it never takes that exemption. `download_backup` and `backup_create`
        already say so for a whole-database copy (`exempt_owner=False`); this makes the same
        statement for every tool a service route delegates to, in one place.

        The id is unchanged, so the approval a route consumes is filed against
        `owner-service` and the audit row still names the call.
        """
        client = CURRENT.get() or {}
        if SERVICE.get() is None:
            return client
        return {**client, 'kind': 'service'}
    # ============================= RC.2-E addition (end) =============================

    def zscope():
        """Effective platform authority of the current call.

        Built from the *stored* credential row and compared against the *stored* record's
        own platform id. Nothing a caller puts in a request body is trusted here.
        """
        return (PlatformScope.for_client(CURRENT.get(), audit=gateway.audit)
                .bind_records(central.get)
                .bind_verifier(verify_target))

    def allowed_platforms(request=None):
        """None for the owner, otherwise the set of platforms this call may see.

        A REST call from the owner console carries no client context, so the session itself
        decides; MCP calls have already put their client into CURRENT via require().
        """
        if request is not None and owner(request):
            return None
        scope = zscope()
        return None if not scope.restricted else set(scope.targets)

    def verify_target(tool, target=None, record=None):
        """Authoritative revalidation immediately before a targeted operation.

        Called from PlatformScope for every single-target read/write, so a revocation or a
        narrowed grant applies to the very next operation rather than to the next session.
        """
        if not owner_gateway.authoritative:
            return None
        decision = owner_gateway.authorize(RAW_TOKEN.get(), tool, TOOL_SCOPES.get(tool, ''),
                                           None, target, record)
        CURRENT.set(OwnerGateway.client_from(decision))
        return decision

    # Route-backed operations that are not MCP tools still declare their scope here.
    INTERNAL_SCOPES = {'request_approval': 'mcp.access'}

    def bearer_client(request, tool):
        """Resolve a bearer credential for a non-/mcp route and apply the tool's scope."""
        header = request.headers.get('authorization', '')
        if not header.startswith('Bearer '):
            raise BridgeError(401, 'client credential required')
        token = header[7:]
        RAW_TOKEN.set(token)
        if owner_gateway.authoritative:
            decision = owner_gateway.authorize(
                token, tool, TOOL_SCOPES.get(tool) or INTERNAL_SCOPES.get(tool, ''))
            client = OwnerGateway.client_from(decision)
        else:
            try:
                client = gateway.verify(token)
            except BridgeError:
                client = oauth.verify(token, audience=issuer)
            gateway.ensure_enabled()
            needed = TOOL_SCOPES.get(tool) or INTERNAL_SCOPES.get(tool, '')
            if 'mcp.access' not in client['scopes'] or needed not in client['scopes']:
                raise BridgeError(403, f'Missing scope {needed or tool}')
            gateway.rate_check(client['id'])
        CURRENT.set(client)
        return client

    def transfer_client(request, tool, csrf=True):
        """A transfer caller is either a bearer client or the owner's own browser session.

        Mutations from the browser are cookie-authenticated, so they never get an Origin
        exception: exact UI origin plus X-RFQ-Review, like every other owner mutation. A GET
        download cannot set a custom header, so it is accepted only when the request itself
        proves it came from the UI origin (Origin, Referer or Sec-Fetch-Site), and the response
        stays unreadable to any other origin because CORS allows one origin only.
        """
        if request.headers.get('authorization', '').startswith('Bearer '):
            return bearer_client(request, tool), False
        if csrf:
            if request.headers.get('origin') != ui_origin or request.headers.get('x-rfq-review') != '1':
                raise BridgeError(403, 'Owner Origin and review header required')
        else:
            origin = request.headers.get('origin')
            referer = request.headers.get('referer') or ''
            fetch_site = request.headers.get('sec-fetch-site')
            same = (origin == ui_origin or referer.startswith(ui_origin + '/')
                    or fetch_site in ('same-origin', 'same-site'))
            if not same:
                raise BridgeError(403, 'Owner Origin required for downloads')
        if not owner(request):
            raise BridgeError(401, 'owner session required')
        return {'id': 'owner-ui', 'scopes': list(SCOPES), 'platforms': [],
                'platform_mode': 'all'}, True

    def transfer_authorize(client, tool, record=None):
        """Record/platform authorization for the bytes themselves (never the id alone)."""
        scope = zscope()
        if record is not None:
            scope.require_record(record, tool)
        elif owner_gateway.authoritative:
            verify_target(tool)
        return None

    transfers = Transfers(store, attachments_store, resolve=bearer_client,
                          authorize=transfer_authorize, audit=gateway.audit)
    approvals = Approvals(store, owner_gateway=owner_gateway)

    # ======================================================================================
    # RC.2-B addition — persistent backup jobs: store, worker pool, download tokens, retention.
    # The signing secret is the bridge's existing service secret; RFQ_BACKUP_TOKEN_SECRET
    # rotates just the download links. The worker pool and the cleanup pass are daemon threads:
    # a stopped process leaves `running` rows behind, and the next start marks them interrupted.
    # ======================================================================================
    backup_origin = str(os.environ.get('RFQ_BACKUP_ORIGIN') or f'http://127.0.0.1:{port}').rstrip('/')
    if not (backup_origin.startswith('https://') or valid_ui_origin(backup_origin)):
        raise RuntimeError('RFQ_BACKUP_ORIGIN must be an https origin, or http://127.0.0.1:PORT')
    backup_jobs = BackupJobs(store, secret=(str(os.environ.get('RFQ_BACKUP_TOKEN_SECRET') or '')
                                            or store.setting('csrf_secret')),
                             backup_service=backups, auto_start=True,
                             maintenance_seconds=int(os.environ.get(
                                 'RFQ_BACKUP_CLEANUP_SECONDS') or 300))
    # Nothing starts here. The pool is lazy (BackupJobs.ensure_started): the first submitted
    # job or the first status poll arms it, and the ASGI lifespan closes it. Building the app
    # must not own a thread that holds this store - on Windows that thread outlives the tests
    # and scripts that never submit a job, and the data directory becomes undeletable.

    # Shared enforcement: in production the count lives in the Worker's D1, not in each
    # process, so N instances cannot multiply a client's allowance.
    if str(os.environ.get('RATE_LIMIT_BACKEND', '')).lower() == 'worker':
        if not owner_gateway.authoritative:
            raise RuntimeError('RATE_LIMIT_BACKEND=worker requires OWNER_GATEWAY_URL and '
                               'OWNER_GATEWAY_VERIFY_SECRET: a shared limiter needs a shared store')

        def shared_rate(client_id, limit):
            decision = owner_gateway.rate(f'client:{client_id}', limit or RATE_WINDOW,
                                          RATE_WINDOW)
            if decision.get('allowed'):
                return decision
            raise BridgeError(429, f"shared_rate_limit: {decision.get('used')} > "
                                   f"{decision.get('limit')} in {decision.get('window')}s",
                              retry_after=int(decision.get('retry_after') or 1),
                              limit=int(decision.get('limit') or 0),
                              window=int(decision.get('window') or RATE_WINDOW))

        gateway.use_shared_limiter(shared_rate)

    def approval_gate(tool, target, params=None):
        """Sensitive operations need a single-use owner approval bound to this exact call."""
        client = approval_client() or {'id': 'legacy', 'scopes': list(SCOPES), 'platforms': [],
                                       'platform_mode': 'none'}
        granted = approvals.consume(client, tool, target,
                                    params if params is not None else {'id': target})
        if granted:
            gateway.audit(client.get('id') or 'unknown', tool, TOOL_SCOPES.get(tool, ''), True,
                          f'approval {granted} consumed')
        return granted

    def scoped_mail(scope, ident, tool):
        """Load one stored email and refuse unless its RFQ's platform is granted."""
        mail = mailer.get(ident)
        if scope.restricted:
            rfq_id = mail.get('rfq_id') or ''
            record = (central.get(rfq_id).get('record') or {}) if rfq_id else {}
            scope.require_record(record, tool)
        return mail

    def operation_context(kwargs):
        """The record and platform this call actually touches, resolved from stored data.

        The caller never supplies its own authorisation context: the platform comes from the
        stored record (or an explicit record payload), which is what makes "omitted platform" a
        denial rather than an unrestricted grant.
        """
        record, platform = '', ''
        candidate = kwargs.get('record')
        if isinstance(candidate, dict):
            record = str(candidate.get('id') or '')
            platform = canonical_target(candidate.get('platform') or '') or record_target(candidate) or ''
        ident = kwargs.get('id') or kwargs.get('rfq_id')
        if ident:
            record = record or str(ident)
            if not platform:
                try:
                    platform = record_target(central.get(str(ident)).get('record') or {}) or ''
                except BridgeError:
                    platform = ''
        return {'record': record, 'platform': platform}

    def require(name, control=None, scope=None):
        """Authorise one operation by scope.

        ``scope`` is only for a route-backed operation whose scope the tool table does not
        carry (a supplier write is ``suppliers.write``, not the ``rfq.update`` the MCP alias
        uses). It changes which scope is required - never whether one is: `name` still picks
        the audit row and the authoritative decision's operation.
        """
        client = CURRENT.get() or {'id': 'legacy', 'scopes': list(SCOPES),
                                   'platforms': [], 'platform_mode': 'none'}
        scope = TOOL_SCOPES.get(name, '') if scope is None else scope
        service = SERVICE.get()
        if service is not None:
            # The Owner Gateway's service credential was verified at the transport boundary,
            # so it is a local identity: its scopes are its authority, exactly like a stored
            # client's. It is not a bearer token, so there is nothing for the Worker to
            # re-decide here - and it can never inherit an owner session cookie.
            try:
                # The bridge's own switch still applies: the console is not a way around the
                # maintenance controls the owner set on this installation.
                gateway.ensure_enabled(control)
                if 'mcp.access' not in service['scopes']:
                    raise BridgeError(403, 'mcp.access scope required')
                if scope and scope not in service['scopes']:
                    raise BridgeError(403, f'Missing scope {scope}')
                gateway.rate_check(service['id'])
            except BridgeError as failure:
                gateway.audit(service['id'], name, scope, False, str(failure))
                raise
            gateway.audit(service['id'], name, scope, True, 'ok (owner service)')
            return service
        try:
            if owner_gateway.authoritative:
                # One direct decision per protected operation: no cache, no fallback.
                context = OP_CONTEXT.get() or {}
                decision = owner_gateway.authorize(RAW_TOKEN.get(), name, scope, control,
                                                   context.get('platform') or None,
                                                   context.get('record') or None)
                client = OwnerGateway.client_from(decision)
                CURRENT.set(client)
                if control and not gateway.controls().get(control, True):
                    raise BridgeError(403, f'Owner disabled {control}')
                gateway.rate_check(client['id'])
            else:
                gateway.ensure_enabled(control)
                if 'mcp.access' not in client['scopes']:
                    raise BridgeError(403, 'mcp.access scope required')
                if scope and scope not in client['scopes']:
                    raise BridgeError(403, f'Missing scope {scope}')
                gateway.rate_check(client['id'])
        except BridgeError as failure:
            gateway.audit(client.get('id') or 'unknown', name, scope, False, str(failure))
            raise
        gateway.audit(client['id'], name, scope, True,
                      'ok (authoritative)' if owner_gateway.authoritative else 'ok')
        return client
    endpoint = f'{issuer}/mcp'
    private_file = store.bootstrap(endpoint, ui_origin)
    server = MCPServer('rfq-ai-bridge', instructions='Use rfq_list_drafts/rfq_get_draft/rfq_update_draft for the central dashboard. All draft edits revoke owner approval. The four *_request tools retain the separate legacy proposal API for compatibility only. Source labels are caller-declared. Publishing and unpublishing run through a connected platform connector, execute only the stored revision the owner approved, and refuse with integration_unavailable when no connector is registered; binary attachment transfer, Excel and PDF writing are unavailable and return integration_unavailable; approve_rfq only records an owner-scope decision and never publishes. Supplier requests are first-class records on the same pipeline: create/list/get them with supplier_request_create/_list/_get under the same rfq.* scopes, and publish one only to a platform whose registry entry declares the supplier_requests capability - it is never published as an RFQ.', log_level='CRITICAL')

    # RC.2 integration (additive): the tool bodies before MCP's ToolError translation. The
    # REST surface calls these so a refusal keeps its own HTTP status (403/404/409/410/428)
    # instead of being flattened into an MCP error string. `functools.wraps` keeps the name.
    RAW_TOOLS = {}

    def tool():
        """Register a tool whose anticipated refusals stay readable to the calling model.

        MCPServer converts anything that is not a ToolError into the generic text
        `Error executing tool <name>`, so a refused call would reach ChatGPT with no
        reason at all. BridgeError is always an anticipated refusal (missing scope,
        kill switch, invalid_transition, integration_unavailable, ...), so it is
        re-raised as a ToolError carrying the same message and status.
        """
        def decorate(function):
            @functools.wraps(function)
            def guarded(*args, **kwargs):
                token = OP_CONTEXT.set(operation_context(kwargs))
                try:
                    return function(*args, **kwargs)
                except BridgeError as failure:
                    raise ToolError(f'{failure} (refused {failure.status})') from None
                finally:
                    OP_CONTEXT.reset(token)
            RAW_TOOLS[function.__name__] = function
            return server.tool()(guarded)
        return decorate

    # RC.2 integration (additive): the routes the owner console already calls. It delegates to
    # the tools above, so scopes, approvals, owner-only rules and platform isolation are the
    # same code path an MCP client gets.
    #
    # ================================================================================
    # RC.2-E addition — the console's remote administration, as service routes.
    # Every handler below runs inside a request that already verified `x-owner-service-key`
    # and set CURRENT/SERVICE to that service identity, so `require()` applies the narrowed
    # OWNER_SERVICE_SCOPES allow-list and audits the call under the service id. Each handler
    # then delegates to the same function the MCP tool calls: scope, control switch, platform
    # grant, approval and audit stay one code path, and a refusal keeps its own HTTP status
    # instead of being flattened into a generic error. Nothing here is a new authority - it is
    # a second transport over the rules that already exist.
    # ================================================================================
    def service_tool(name, **kwargs):
        """Call an undecorated tool body: its own require(), platform check and approval."""
        function = RAW_TOOLS.get(name)
        if function is None:  # pragma: no cover - the registry is built with the app
            raise BridgeError(503, f'service_route_unavailable: {name} is not registered')
        return function(**kwargs)

    def service_audit(operation, scope, detail):
        """One audit row per service operation: the operation, its scope and this identity."""
        gateway.audit(backup_api.SERVICE_ID, operation, scope, True, str(detail)[:500])

    def service_query(query, name):
        return str((query.get(name) if hasattr(query, 'get') else '') or '').strip()

    def service_limit(query, default=100):
        raw = service_query(query, 'limit')
        if not raw:
            return default
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise BridgeError(422, 'invalid_limit: limit must be a number') from None
        if value < 1:
            raise BridgeError(422, 'invalid_limit: limit must be at least 1')
        return min(value, 200)

    def service_target(value, tool):
        """Resolve a platform the caller named, then refuse it unless the grant holds it.

        Resolution is the same :func:`canonical_target` a grant uses, so an unknown id is a 422
        about the vocabulary; whether this credential may see that platform is the 403 its own
        grant decides. A body can only ever narrow what is asked for.
        """
        target = canonical_target(value)
        if not target:
            raise BridgeError(422, f'unknown_platform: {str(value)[:64]!r} is not a publication '
                                   f'target')
        zscope().require_target(target, tool)
        return target

    # ---- RFQ listing, creation, editing, deletion -------------------------------------
    def rfq_register(requested):
        """The category the base `/central/...` family serves: `rfq`, or the shared `all` view.

        RC.2.1 gave the supplier-request register its own twin routes (`/central/supplier/...`
        and `/api/ai/supplier-requests...`). So the base family answers for RFQs, and a caller
        that names the other category is refused instead of quietly handed rows from a register
        whose own route exists: one route addresses one register. `all` stays available because
        it is what the shared dashboard listing always offered, and it is now named by the
        caller rather than assumed.
        """
        wanted = str(requested or '').strip().lower()
        if wanted in ('', 'rfq', 'all'):
            return wanted or 'rfq'
        raise BridgeError(422, f'invalid_request_type: {wanted[:32]!r}; the /central family '
                               f'serves the rfq register - a supplier request is listed by '
                               f'/api/ai/supplier-requests (or /central/supplier/requests)')

    def service_rfq_list(params, body, query):
        """GET /api/ai/central/requests — rfq.read, the caller's tenants, the shared filter."""
        payload = service_tool('rfq_list_drafts')
        items = payload.get('items') if isinstance(payload, dict) else payload
        platform = service_query(query, 'platform')
        if platform:
            service_target(platform, 'rfq_list_drafts')
        return 200, backup_api.filter_drafts(items, query=service_query(query, 'q'),
                                             platform=platform,
                                             limit=service_query(query, 'limit') or None,
                                             offset=service_query(query, 'offset') or None,
                                             status=service_query(query, 'status') or None,
                                             sector=service_query(query, 'sector') or None,
                                             from_date=service_query(query, 'from') or None,
                                             to_date=service_query(query, 'to') or None,
                                             collection=service_query(query, 'collection') or None,
                                             request_type=rfq_register(
                                                 service_query(query, 'request_type')))

    def service_rfq_draft(params, body, query):
        """POST /api/ai/central/draft — rfq.create at revision 0, rfq.update afterwards."""
        record = body.get('record')
        revision = body.get('revision')
        if not isinstance(record, dict) or not record:
            raise BridgeError(422, 'invalid_request: record must be an object')
        if type(revision) is not int or revision < 0:
            raise BridgeError(422, 'invalid_revision: revision must be a nonnegative integer')
        reporting = record.get('reporting')
        named = reporting.get('platformId') if isinstance(reporting, dict) else ''
        if named and not canonical_target(named):
            raise BridgeError(422, f'unknown_platform: {str(named)[:64]!r} is not a publication '
                                   f'target')
        if revision == 0:
            item = service_tool('create_rfq', record=record)
            status = 201
        else:
            ident = str(record.get('id') or '')
            if not ident:
                raise BridgeError(422, 'invalid_rfq_id: an edit names the record it edits')
            stored = central.get(ident).get('record') or {}
            if record_target(stored) != record_target(record):
                # A service edit never moves a record between tenants: the stored record owns
                # its platform, and a body may only narrow what is asked for.
                raise BridgeError(403, 'platform_change_denied: a service edit cannot move a '
                                       'record between publication platforms')
            item = service_tool('update_rfq', id=ident, patch=record, revision=revision)
            status = 200
        operation = 'rfq.create' if revision == 0 else 'rfq.update'
        service_audit(operation, operation,
                      f"{item.get('id')} r{item.get('revision')} "
                      f"{record_target(item.get('record') or {}) or 'no platform'}")
        return status, item

    def service_rfq_get(params, body, query):
        """GET /api/ai/central/requests/{id} — rfq.read, one stored draft for the detail view."""
        ident = str(params.get('id') or '')
        if not ident:
            raise BridgeError(422, 'invalid_rfq_id: the route names the record to read')
        item = service_tool('rfq_get_draft', id=ident)
        return 200, item

    def service_rfq_delete(params, body, query):
        """DELETE|POST /api/ai/central/{id}[/delete] — rfq.delete, with its own approval."""
        ident = str(params.get('id') or '')
        if not ident:
            raise BridgeError(422, 'invalid_rfq_id: the route names the record to delete')
        item = service_tool('delete_rfq', id=ident)
        service_audit('rfq.delete', 'rfq.delete',
                      f"{ident} archived at revision {item.get('revision')}")
        return 200, {**item, 'deleted': True, 'collection': 'archived'}

    def service_rfq_restore(params, body, query):
        """POST /api/ai/central/{id}/restore — the counterpart of the soft delete."""
        ident = str(params.get('id') or '')
        if not ident:
            raise BridgeError(422, 'invalid_rfq_id: the route names the record to restore')
        item = service_tool('restore_rfq', id=ident)
        service_audit('rfq.restore', 'rfq.restore',
                      f"{ident} restored at revision {item.get('revision')}")
        return 200, {**item, 'restored': True, 'collection': 'active'}

    # ---- publishing and unpublishing --------------------------------------------------
    def service_publication(params, tool, operation):
        """The stored record is the intent: no body field can redirect the platform."""
        ident = str(params.get('id') or '')
        if not ident:
            raise BridgeError(422, 'invalid_rfq_id: the route names the record to publish')
        result = (service_tool('publish_rfq', record={'id': ident}) if operation == 'publish'
                  else service_tool('unpublish_rfq', id=ident))
        service_audit(operation, TOOL_SCOPES.get(tool, ''),
                      f"{ident} {result.get('outcome')} on {result.get('platform')} "
                      f"(approval {result.get('approval_id')})")
        return 200, result

    def service_rfq_publish(params, body, query):
        return service_publication(params, 'publish_rfq', 'publish')

    def service_rfq_unpublish(params, body, query):
        return service_publication(params, 'unpublish_rfq', 'unpublish')

    # ---- export, audit ---------------------------------------------------------------
    def service_export_excel(params, body, query):
        """POST /api/ai/export/excel — the twelve-column master report, as a signed link."""
        result = service_tool('export_excel', language=str(body.get('language') or 'ar'))
        name = Path(result['path']).name
        issued = service_api.links.issue('excel', {'f': name, 'd': result['sha256'],
                                                   'b': int(result['bytes'])})
        service_audit('data.export', 'data.export',
                      f"{name}: {result['count']} row(s), {result['bytes']} bytes, "
                      f"sha256 {result['sha256'][:12]}")
        return 200, {'format': 'xlsx', 'language': result['language'], 'count': result['count'],
                     'columns': result['columns'], 'bytes': result['bytes'],
                     'sha256': result['sha256'], 'file': name,
                     'download': {'url': (f'{service_api.origin}/api/ai/downloads/excel'
                                          f"?t={issued['token']}"),
                                  'expires_at': issued['expires_at'],
                                  'expires_in': issued['expires_in'], 'single_use': True},
                     'served_by': 'engineer-server',
                     'note': 'The workbook stays on this bridge; that link works once.'}

    def service_audit_log(params, body, query):
        return 200, service_tool('get_audit_logs', limit=service_limit(query, 100))

    # ---- the email pipeline, with an explicit hold ------------------------------------
    def service_email_list(params, body, query):
        """GET /api/ai/emails — mail.read, through the RFQ that owns each message."""
        require('get_email_status')
        candidates = [mailer.get(ident) for ident in _email_ids(store)]
        items = zscope().visible_emails(candidates)
        rfq_id = service_query(query, 'rfq')
        state = service_query(query, 'state')
        if rfq_id:
            items = [item for item in items if item.get('rfq_id') == rfq_id]
        if state:
            items = [item for item in items if item.get('state') == state]
        limit = service_limit(query, 50)
        return 200, {'items': items[:limit], 'total': len(items), 'scanned': len(candidates)}

    def service_email_get(params, body, query):
        return 200, service_tool('get_email_status', id=str(params.get('id') or ''))

    def service_email_create(params, body, query):
        require('send_email', 'enable_email')
        rfq_id = str(body.get('rfq_id') or '')
        subject = body.get('subject')
        content = body.get('body')
        recipients = body.get('recipients')
        if not rfq_id or not isinstance(subject, str) or not isinstance(content, str):
            raise BridgeError(422, 'invalid_request: rfq_id, subject and body are required')
        if (not isinstance(recipients, list) or not recipients
                or any(not isinstance(item, str) or '@' not in item for item in recipients)):
            raise BridgeError(422, 'invalid_request: recipients must be email addresses')
        zscope().require_rfq(rfq_id, 'send_email')
        mail = mailer.create('mail-' + __import__('secrets').token_hex(6), rfq_id, subject,
                             content, recipients, body.get('cc') or [], body.get('bcc') or [])
        service_audit('mail.create', 'mail.send', f"{mail['id']} for {rfq_id} ({mail['state']})")
        return 201, mail

    _EMAIL_ACTIONS = {'hold': 'hold_email', 'release': 'hold_email', 'send': 'send_email',
                      'resume': 'resume_email_sending', 'approve': 'approve_email',
                      'cancel': 'cancel_email', 'submit': 'send_email'}

    def service_email_action(params, body, query):
        """POST /api/ai/emails/{id}/{action} — a real state change, never a display flag."""
        ident = str(params.get('id') or '')
        action = str(params.get('action') or '')
        tool = _EMAIL_ACTIONS.get(action)
        if tool is None:
            raise BridgeError(422, f"unknown_email_action: {action!r}; this bridge accepts "
                                   f"{', '.join(sorted(_EMAIL_ACTIONS))}")
        if action == 'hold':
            item = service_tool('hold_email', id=ident)
        elif action == 'release':
            # Releasing a hold puts the message back in the queue. Sending is still its own
            # operation with its own owner approval, so a release can never deliver anything.
            require('hold_email', 'enable_email')
            scoped_mail(zscope(), ident, 'hold_email')
            item = mailer.transition(ident, 'queued', 'agent')
        elif action == 'send':
            item = service_tool('send_email', id=ident)
        elif action == 'resume':
            item = service_tool('resume_email_sending', id=ident)
        elif action == 'approve':
            item = service_tool('approve_email', id=ident)
        elif action == 'cancel':
            item = service_tool('cancel_email', id=ident)
        else:  # submit: the pipeline's own first step, still short of anything leaving
            require('send_email', 'enable_email')
            scoped_mail(zscope(), ident, 'send_email')
            item = mailer.transition(ident, 'pending_approval', 'agent')
        service_audit(f'mail.{action}', TOOL_SCOPES.get(tool, ''),
                      f"{ident} -> {item.get('state')}")
        return 200, item

    # ---- the supplier directory and quotations ---------------------------------------
    def service_supplier_list(params, body, query):
        return 200, service_tool('list_suppliers', query=service_query(query, 'q') or None)

    def service_supplier_get(params, body, query):
        return 200, service_tool('get_supplier', id=str(params.get('id') or ''))

    def service_supplier_create(params, body, query):
        require('add_supplier', scope='suppliers.write')
        ident = str(body.get('id') or '')
        name = body.get('name')
        if not ident or not isinstance(name, str) or not name.strip():
            raise BridgeError(422, 'invalid_request: id and name are required')
        collections = {}
        for label in ('sectors', 'categories'):
            values = body.get(label) or []
            if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
                raise BridgeError(422, f'invalid_request: {label} must be a list of strings')
            collections[label] = values
        platform = body.get('platform') or None
        if platform:
            platform = service_target(platform, 'add_supplier')
        record = directory.add_supplier(ident, name, body.get('country'), collections['sectors'],
                                        collections['categories'], platform=platform,
                                        visibility=str(body.get('visibility') or 'private'))
        service_audit('supplier.create', 'suppliers.write',
                      f"{ident} ({record['visibility']}, {record['platform'] or 'no platform'})")
        return 201, record

    def service_supplier_contact(params, body, query):
        require('add_supplier', scope='suppliers.write')
        ident = str(params.get('id') or '')
        current = directory.supplier(ident)
        if current.get('platform'):
            service_target(current['platform'], 'add_supplier')
        contact = directory.add_contact(ident, body.get('email'), body.get('name'),
                                        body.get('phone'))
        service_audit('supplier.contact', 'suppliers.write', f"{ident}: {contact['id']}")
        return 201, contact

    def service_supplier_visibility(params, body, query):
        require('add_supplier', scope='suppliers.write')
        ident = str(params.get('id') or '')
        visibility = str(body.get('visibility') or '')
        if visibility not in ('shared', 'private'):
            raise BridgeError(422, 'invalid_request: visibility must be shared or private')
        platform = body.get('platform') or None
        if platform:
            platform = service_target(platform, 'add_supplier')
        record = directory.set_classification(ident, visibility, platform)
        service_audit('supplier.visibility', 'suppliers.write',
                      f"{ident} -> {record['visibility']} "
                      f"({record['platform'] or 'no platform'})")
        return 200, record

    def service_quotation_list(params, body, query):
        rfq_id = service_query(query, 'rfq')
        if rfq_id:
            return 200, service_tool('list_quotations', rfq_id=rfq_id)
        require('list_quotations')
        items = []
        for item in zscope().visible_drafts(central.list())[:100]:
            items.extend(directory.quotations(item.get('id') or ''))
        return 200, {'items': items, 'total': len(items)}

    def service_quotation_create(params, body, query):
        require('add_quotation')      # rfq.update — the scope the tool itself enforces
        ident = str(body.get('id') or '')
        rfq_id = str(body.get('rfq_id') or '')
        supplier_id = str(body.get('supplier_id') or '')
        zscope().require_rfq(rfq_id, 'add_quotation')
        record = directory.add_quotation(ident, rfq_id, supplier_id,
                                         str(body.get('status') or 'received'),
                                         body.get('amount'), body.get('currency'),
                                         body.get('attachments') or [])
        service_audit('quotation.create', 'rfq.update', f"{ident} for {rfq_id}")
        return 201, record

    # ---- sectors: a real resource, seeded from the requests that already carry a label -----
    #: The approval each sensitive service tool binds, and the payload the bridge itself builds
    #: for it. This table is the single source of truth for both halves of the owner-approval
    #: path: the 428 a route answers carries the same digest this table computes, and the
    #: `POST /api/ai/owner/approvals` route files the approval from the same builder. A console
    #: therefore cannot approve a different request from the one that was refused.
    def approval_params():
        """tool -> builder(body, target) for the operations the console can approve."""
        def backup(body, target):
            platforms = body.get('platforms')
            platforms = [] if platforms is None else [str(value).strip() for value in platforms
                                                      if str(value).strip()]
            attachments = body.get('attachments', True)
            if type(attachments) is not bool:
                raise BridgeError(422, 'invalid_request: attachments must be boolean')
            # Exactly the call `backup_api._create` makes: the kind is derived from the platform
            # list by `canonical_request`, so the digest describes the job that will be created
            # and nothing the caller merely claims.
            return 'database', _backup_request(platforms or None, attachments,
                                               request_type=body.get('request_type'))

        def by_id(body, target):
            return str(target), {'id': str(target)}

        def publication(operation, kind):
            """The publication intent, rebuilt from the STORED record - never from the body.

            This is the canonical normalisation for a publication approval, and it is the same
            builder the executor recomputes at execution time (:func:`publish_payload`): the
            stored record id, its category, the platform its own metadata names, the operation,
            the content revision digest and the attachment digests. `body` is ignored on purpose -
            an approval may name a record, and the record decides everything else, so a console
            cannot file consent for a payload that differs from the one dispatched.
            """
            def build(body, target):
                ident = str(target or '').strip()
                if not ident:
                    raise BridgeError(422, 'invalid_rfq_id: the record to publish is named '
                                           'by its id')
                item = central.get(ident)
                found = record_type(item.get('record') or {})
                if found != kind:
                    raise BridgeError(404, f'record_type_mismatch: {ident[:64]} is a {found} '
                                           f'record, and {operation} of a {kind} is what was '
                                           f'approved')
                return ident, publish_payload(item.get('record') or {}, operation)
            return build

        return {'backup_create': backup, 'delete_rfq': by_id, 'restore_rfq': by_id,
                # RC.2.1: a supplier request owes its own approval - the tool that spends it
                # names the operation, so the console files exactly what will be executed.
                'supplier_request_delete': by_id, 'supplier_request_restore': by_id,
                'supplier_request_publish': publication('publish', 'supplier_request'),
                'supplier_request_unpublish': publication('unpublish', 'supplier_request')}

    #: route name -> (tool, target source) for the routes that answer a structured 428.
    APPROVAL_ROUTES = {'create': ('backup_create', 'database'),
                       'rfq_delete': ('delete_rfq', 'id'),
                       'rfq_restore': ('restore_rfq', 'id'),
                       'supplier_request_delete': ('supplier_request_delete', 'id'),
                       'supplier_request_restore': ('supplier_request_restore', 'id'),
                       # A supplier publication is refused with the exact intent it needs, so
                       # the console can approve the operation itself - not a paraphrase.
                       'supplier_request_publish': ('supplier_request_publish', 'id'),
                       'supplier_request_unpublish': ('supplier_request_unpublish', 'id')}

    def service_sector_list(params, body, query):
        """GET /api/ai/sectors — sectors.read, from the resource, seeded from the requests."""
        require('list_sectors')
        payload = sectors.list(zscope().visible_drafts(central.list()))
        payload['note'] = ('Sectors are stored rows now: the counts come from the requests that '
                           'reference each label, and a label no request uses still exists until '
                           'it is deleted.')
        return 200, payload

    def service_sector_write(params, body, query):
        """POST|PATCH /api/ai/sectors[/{id}] — sectors.write, with an audit row."""
        require('list_sectors', scope='sectors.write')
        ident = str(params.get('id') or '')
        if not ident:
            created = sectors.create(body.get('ar'), body.get('en'))
            service_audit('sector.create', 'sectors.write',
                          f"{created['id']} {created['en']!r}")
            return 201, created
        current = sectors.get(ident)
        if not any(key in body for key in ('ar', 'en')):
            raise BridgeError(422, 'invalid_request: a rename names ar and/or en')
        renamed = sectors.rename(ident, body.get('ar'), body.get('en'))
        service_audit('sector.update', 'sectors.write',
                      f"{renamed['id']} {current['en']!r} -> {renamed['en']!r}")
        return 200, renamed

    def service_sector_delete(params, body, query):
        """DELETE /api/ai/sectors/{id} — refused while a live request uses it, or reassigned."""
        require('list_sectors', scope='sectors.write')
        removed = sectors.delete(str(params.get('id') or ''),
                                 zscope().visible_drafts(central.list()),
                                 reassign_to=body.get('reassign_to'))
        service_audit('sector.delete', 'sectors.write',
                      f"{removed['id']} reassigned={removed['reassigned']}")
        return 200, removed

    # ---- attachments: a manifest and single-use links, never bytes through the Worker ---
    def service_attachment_manifest(params, body, query):
        rfq_id = str(params.get('rfq') or '')
        payload = service_tool('get_attachments', id=rfq_id)
        links = []
        for item in payload.get('items') or []:
            if not item.get('bytes_stored') or len(links) >= 12:
                continue
            issued = service_api.links.issue('attachment', {
                'r': rfq_id, 'l': item['language'], 's': int(item['slot']),
                'd': item['sha256'], 'b': int(item.get('size') or 0)})
            links.append({'language': item['language'], 'slot': int(item['slot']),
                          'name': item.get('name'), 'sha256': item['sha256'],
                          'bytes': int(item.get('size') or 0),
                          'url': (f'{service_api.origin}/api/ai/downloads/attachment'
                                  f"?t={issued['token']}"),
                          'expires_at': issued['expires_at'],
                          'expires_in': issued['expires_in'], 'single_use': True})
        payload['downloads'] = links
        payload['note'] = ('The bytes stay on this bridge; each link is single-use and names the '
                           'digest it will serve.')
        return 200, payload

    def service_attachment_link(params, body, query):
        rfq_id = str(params.get('rfq') or '')
        require('download_attachment')        # attachments.read
        zscope().require_rfq(rfq_id, 'download_attachment')
        slot = body.get('slot')
        if type(slot) is not int:
            raise BridgeError(422, 'invalid_request: slot must be an integer')
        language = str(body.get('language') or '')
        language, slot = attachment_key(_stored_or_empty(rfq_id), language, slot)
        meta = attachments_store.get(rfq_id, language, slot)
        issued = service_api.links.issue('attachment', {
            'r': rfq_id, 'l': language, 's': slot, 'd': meta['sha256'],
            'b': int(meta['size'])})
        return 200, {'rfq_id': rfq_id, 'language': language, 'slot': slot, 'name': meta['name'],
                     'type': meta['type'], 'bytes': int(meta['size']),
                     'sha256': meta['sha256'],
                     'url': (f'{service_api.origin}/api/ai/downloads/attachment'
                             f"?t={issued['token']}"),
                     'expires_at': issued['expires_at'], 'expires_in': issued['expires_in'],
                     'single_use': True, 'served_by': 'engineer-server'}

    # ---- RC.2.1: supplier requests, the console's own route family ----------------------
    # `GET /api/ai/supplier-requests` and its siblings are the routes the Owner Gateway probes
    # and then administers the register through. Each handler is a thin delegation: the scope is
    # the one `backup_api.SUPPLIER_REQUEST_ROUTE_SCOPES` names for the route (so
    # `OWNER_SERVICE_SCOPES` narrows it like the rest), and everything after that - the control
    # switch, the platform grant, the owner approval, the revision and the publication executor -
    # is the `supplier_request_*` tool's own code path. `request_type` is decided here: this
    # family serves one register, and a body or a query cannot ask it for the other.
    def supplier_scope(name):
        """Authorise one route by the scope its table entry declares; returns the tool."""
        entry = backup_api.SUPPLIER_REQUEST_ROUTE_SCOPES.get(name)
        if entry is None:  # pragma: no cover - the table is written next to the routes
            raise BridgeError(500, f'service_route_scope_missing: {name} declares no scope')
        tool, scope = entry
        require(tool, scope=scope)
        return tool

    def supplier_request_body(body):
        """The `{record, revision}` pair both save routes take, refused by name when malformed."""
        record = body.get('record') if isinstance(body.get('record'), dict) else body.get('patch')
        revision = body.get('revision')
        if not isinstance(record, dict) or not record:
            raise BridgeError(422, 'invalid_request: record (or patch) must be an object')
        if type(revision) is not int or revision < 0:
            raise BridgeError(422, 'invalid_revision: revision must be a nonnegative integer')
        return record, revision

    def service_supplier_request_list(params, body, query):
        """GET /api/ai/supplier-requests — rfq.read, one register, the shared filter."""
        supplier_scope('supplier_request_list')
        category = service_query(query, 'request_type').lower()
        if category not in ('', 'supplier_request'):
            raise BridgeError(422, f'invalid_request_type: {category[:32]!r}; this route family '
                                   f'serves the supplier_request register only, so it cannot be '
                                   f'used to read the rfq register')
        platform = service_query(query, 'platform')
        if platform:
            # Resolution and the grant are the tool's own rules; asking for a platform the
            # credential was not granted is a 403 here, before any row is read.
            service_target(platform, 'supplier_request_list')
        payload = service_tool('supplier_request_list',
                               request_type='supplier_request',
                               platform=platform or 'all',
                               status=service_query(query, 'status') or 'all',
                               sector=service_query(query, 'sector'),
                               collection=service_query(query, 'collection') or 'active',
                               q=service_query(query, 'q'),
                               date_from=service_query(query, 'from'),
                               date_to=service_query(query, 'to'),
                               limit=service_query(query, 'limit') or 50,
                               offset=service_query(query, 'offset') or 0)
        payload['request_type'] = 'supplier_request'
        return 200, payload

    def service_supplier_request_draft(params, body, query):
        """POST /api/ai/supplier-requests — rfq.create at revision 0, rfq.update afterwards."""
        record, revision = supplier_request_body(body)
        if revision == 0:
            supplier_scope('supplier_request_draft')
            item = service_tool('supplier_request_create', record=record)
            operation, scope, status = 'supplier_request.create', 'rfq.create', 201
        else:
            ident = str(record.get('id') or '')
            if not ident:
                raise BridgeError(422, 'invalid_supplier_request_id: an edit names the record '
                                       'it edits')
            supplier_scope('supplier_request_update')
            item = service_tool('supplier_request_update', id=ident, patch=record,
                                revision=revision)
            operation, scope, status = 'supplier_request.update', 'rfq.update', 200
        service_audit(operation, scope,
                      f"{item.get('id')} r{item.get('revision')} "
                      f"{record_target(item.get('record') or {}) or 'no platform'}")
        return status, item

    def service_supplier_request_get(params, body, query):
        """GET /api/ai/supplier-requests/{id} — rfq.read, one stored request."""
        supplier_scope('supplier_request_get')
        return 200, service_tool('supplier_request_get', id=str(params.get('id') or ''))

    def service_supplier_request_update(params, body, query):
        """PATCH /api/ai/supplier-requests/{id} — rfq.update; the edit revokes the approval."""
        ident = str(params.get('id') or '')
        record, revision = supplier_request_body(body)
        supplier_scope('supplier_request_update')
        item = service_tool('supplier_request_update', id=ident, patch=record, revision=revision)
        service_audit('supplier_request.update', 'rfq.update',
                      f"{item.get('id')} r{item.get('revision')} "
                      f"{record_target(item.get('record') or {}) or 'no platform'}")
        return 200, item

    def service_supplier_request_delete(params, body, query):
        """DELETE /api/ai/supplier-requests/{id} — rfq.delete, under its own approval."""
        ident = str(params.get('id') or '')
        supplier_scope('supplier_request_delete')
        item = service_tool('supplier_request_delete', id=ident)
        service_audit('supplier_request.delete', 'rfq.delete',
                      f"{ident} archived at revision {item.get('revision')}")
        return 200, {**item, 'deleted': True, 'collection': 'archived'}

    def service_supplier_request_restore(params, body, query):
        """POST /api/ai/supplier-requests/{id}/restore — the counterpart of the soft delete."""
        ident = str(params.get('id') or '')
        supplier_scope('supplier_request_restore')
        item = service_tool('supplier_request_restore', id=ident)
        service_audit('supplier_request.restore', 'rfq.restore',
                      f"{ident} restored at revision {item.get('revision')}")
        return 200, {**item, 'restored': True, 'collection': 'active'}

    def service_supplier_request_approve(params, body, query):
        """POST /api/ai/supplier-requests/{id}/approve — rfq.approve of one exact revision."""
        ident = str(params.get('id') or '')
        revision = body.get('revision')
        targets = body.get('targets')
        if type(revision) is not int or revision < 0:
            raise BridgeError(422, 'invalid_revision: revision must be a nonnegative integer')
        if not isinstance(targets, list) or any(not isinstance(value, str) for value in targets):
            raise BridgeError(422, 'invalid_targets: targets must be a list of platform ids')
        supplier_scope('supplier_request_approve')
        item = service_tool('supplier_request_approve', id=ident, revision=revision,
                            targets=targets)
        service_audit('supplier_request.approve', 'rfq.approve',
                      f"{ident} r{item.get('revision')} targets {', '.join(targets) or 'none'}")
        return 200, item

    def service_supplier_request_publish(params, body, query):
        """POST /api/ai/supplier-requests/{id}/publish — the stored record is the intent."""
        ident = str(params.get('id') or '')
        supplier_scope('supplier_request_publish')
        result = service_tool('supplier_request_publish', record={'id': ident})
        service_audit('supplier_request.publish', 'rfq.publish',
                      f"{ident} {result.get('outcome')} on {result.get('platform')} "
                      f"(approval {result.get('approval_id')})")
        return 200, result

    def service_supplier_request_unpublish(params, body, query):
        """POST /api/ai/supplier-requests/{id}/unpublish — the same executor, one attempt."""
        ident = str(params.get('id') or '')
        supplier_scope('supplier_request_unpublish')
        result = service_tool('supplier_request_unpublish', id=ident)
        service_audit('supplier_request.unpublish', 'rfq.unpublish',
                      f"{ident} {result.get('outcome')} on {result.get('platform')} "
                      f"(approval {result.get('approval_id')})")
        return 200, result

    service_handlers = {
        'rfq_list': service_rfq_list, 'rfq_draft': service_rfq_draft,
        'rfq_get': service_rfq_get,
        'rfq_delete': service_rfq_delete, 'rfq_restore': service_rfq_restore,
        'rfq_publish': service_rfq_publish,
        'rfq_unpublish': service_rfq_unpublish, 'export_excel': service_export_excel,
        'audit': service_audit_log, 'email_list': service_email_list,
        'email_create': service_email_create, 'email_get': service_email_get,
        'email_action': service_email_action, 'supplier_list': service_supplier_list,
        'supplier_get': service_supplier_get, 'supplier_create': service_supplier_create,
        'supplier_contact': service_supplier_contact,
        'supplier_visibility': service_supplier_visibility,
        'quotation_list': service_quotation_list, 'quotation_create': service_quotation_create,
        'sector_list': service_sector_list, 'sector_write': service_sector_write,
        'sector_delete': service_sector_delete,
        'attachment_manifest': service_attachment_manifest,
        'attachment_link': service_attachment_link,
        'supplier_request_list': service_supplier_request_list,
        'supplier_request_draft': service_supplier_request_draft,
        'supplier_request_get': service_supplier_request_get,
        'supplier_request_update': service_supplier_request_update,
        'supplier_request_delete': service_supplier_request_delete,
        'supplier_request_restore': service_supplier_request_restore,
        'supplier_request_approve': service_supplier_request_approve,
        'supplier_request_publish': service_supplier_request_publish,
        'supplier_request_unpublish': service_supplier_request_unpublish,
    }
    # A download link is signed with this installation's own secret: it cannot be minted
    # anywhere else, and a restart invalidates the links that were in flight.
    download_links = backup_api.Links(store.setting('csrf_secret'))
    service_api = backup_api.BackupApi(backup_jobs, RAW_TOOLS, backup_origin,
                                       handlers=service_handlers, links=download_links)

    # ======================= RC.2-F addition — owner-session approvals (begin) ==========
    # The measured gap: the console's service identity can *create* a job, but a job that needs
    # the owner's approval (a full database copy, a deletion, a restore) answered 428 and there
    # was no way to grant it from the dashboard. The one operation the console must never be
    # able to do for itself is approve itself, so this route is deliberately outside the
    # service-credential table: `x-owner-service-key` is refused here outright, and the caller
    # must present a decision the Owner Gateway signed *after* it authenticated an owner
    # session. The bridge still builds the payload from its own normaliser, so what is approved
    # is the operation as this bridge will execute it.
    owner_assertions = backup_api.OwnerApprovals(backup_api.configured_approval_key())

    def approval_requirement(route, params, body, failure):
        """A refusal that names the exact approval it needs, or None.

        Returning structured data instead of a sentence is what lets the dashboard offer an
        'approve' control: the digest below is computed by the same builder the tool uses, so
        the approval the console files and the operation it retries cannot disagree.
        """
        if failure.status != 428:
            return None
        entry = APPROVAL_ROUTES.get(route)
        if entry is None:
            return None
        tool, source = entry
        target = str(params.get(source) or '') if source in params else source
        try:
            target, payload = approval_params()[tool](body or {}, target)
        except BridgeError:
            return None
        digest = params_digest(tool, target, payload)
        return {'error': str(failure), 'approval_required': True, 'tool': tool,
                'target': target, 'scope': TOOL_SCOPES.get(tool, ''),
                'params_digest': digest, 'params': payload, 'single_use': True,
                'approvable_from_console': tool in backup_api.APPROVABLE_TOOLS,
                'approve_via': 'POST /v1/owner/approvals'}

    def owner_approval(request):
        """POST /api/ai/owner/approvals — an owner session files one single-use approval."""
        if request.headers.get(backup_api.HEADER) is not None:
            gateway.audit(backup_api.SERVICE_ID, 'owner_approval', 'approval.request', False,
                          'the service credential may not approve its own operation')
            raise BridgeError(403, 'owner_approval_service_refused: x-owner-service-key is not an '
                                   'owner session, and the identity that needs an approval can '
                                   'never grant it')
        claims = owner_assertions.verify(request.headers.get(backup_api.APPROVAL_HEADER))
        tool = str(claims.get('tool') or '')
        if tool not in backup_api.APPROVABLE_TOOLS:
            raise BridgeError(422, f'not_approvable_from_console: {tool[:64]!r}; this bridge '
                                   f'accepts {", ".join(backup_api.APPROVABLE_TOOLS)}')
        decision = str(claims.get('decision') or 'approve')
        if decision not in ('approve', 'reject'):
            raise BridgeError(422, 'invalid_decision: decision must be approve or reject')
        params = claims.get('params')
        if not isinstance(params, dict):
            raise BridgeError(422, 'invalid_request: an approval carries the operation params')
        target, payload = approval_params()[tool](params, str(claims.get('target') or ''))
        digest = params_digest(tool, target, payload)
        claimed = str(claims.get('params_digest') or '')
        if claimed and not hmac.compare_digest(claimed, digest):
            raise BridgeError(409, f'approval_digest_mismatch: the console approved '
                                   f'{claimed[:12]} but this operation is {digest[:12]}; nothing '
                                   f'was filed')
        if approvals.remote is not None:
            # Authoritative mode keeps the queue on the gateway. A second copy here would be a
            # second authority, so the answer is the route the owner should use.
            raise BridgeError(409, 'approval_authority_is_gateway: this bridge delegates '
                                   'approvals to the Owner Gateway; decide it there with '
                                   'POST /v1/owner/approvals/decide')
        client_id = str(claims.get('client_id') or backup_api.SERVICE_ID)
        asked = approvals.request(client_id, tool, target, payload)
        actor = f"{claims['via']}:{claims['actor']}"
        decided = approvals.decide(asked['id'], decision == 'approve', owner=actor)
        gateway.audit(client_id, 'owner_approval', 'approval.request', True,
                      f'{tool} on {target} {decision}d by {actor} (params {digest[:12]})')
        return JSONResponse({'id': asked['id'], 'tool': tool, 'target': target,
                             'params_digest': digest, 'params': payload,
                             'approved': bool(decided.get('approved')),
                             'approved_by': actor, 'expires_in': asked.get('expires_in'),
                             'single_use': True, 'authority': 'bridge'},
                            status_code=201, headers={'Cache-Control': 'no-store'})
    # ======================= RC.2-F addition — owner-session approvals (end) ============
    # ============================= RC.2-E addition (end) =============================

    @tool()
    def list_platforms() -> dict:
        """Registered platforms with capabilities and status; no live connection is implied."""
        require('list_platforms')
        scope = zscope()
        items = [row for row in platforms.list() if scope.allows(canonical_target(row['id']))]
        return {'items': items}

    @tool()
    def test_platform_connection(id: str) -> dict:
        """Never returns success without a connector implementation."""
        require('test_platform_connection')
        zscope().require_target(id, 'test_platform_connection')
        return platforms.test(id)

    @tool()
    def list_suppliers(query: str | None = None) -> dict:
        """Supplier directory entries actually stored in this deployment."""
        require('list_suppliers')
        return {'items': directory.suppliers(query, allowed_platforms())}

    @tool()
    def get_supplier(id: str) -> dict:
        """One supplier record."""
        require('list_suppliers')
        return directory.supplier(id, allowed_platforms())

    @tool()
    def list_quotations(rfq_id: str) -> dict:
        """Quotations actually recorded for an RFQ."""
        require('list_quotations')
        zscope().require_rfq(rfq_id, 'list_quotations')
        return {'items': directory.quotations(rfq_id)}

    @tool()
    def get_rfq_recipients(rfq_id: str) -> dict:
        """Suppliers actually dispatched to, not suggestions."""
        require('list_quotations')
        zscope().require_rfq(rfq_id, 'get_rfq_recipients')
        return directory.counts(rfq_id)

    @tool()
    def get_email_status(id: str) -> dict:
        """Email state and provider events."""
        require('get_email_status')
        return scoped_mail(zscope(), id, 'get_email_status')

    @tool()
    def hold_email(id: str) -> dict:
        """Place a pending email on hold (owner approval still required to send)."""
        require('hold_email')
        scoped_mail(zscope(), id, 'hold_email')
        return mailer.transition(id, 'held', 'agent')

    @tool()
    def list_connector_operations(platform_id: str) -> dict:
        """Connector operation log; every entry is a real attempt."""
        require('list_platforms')
        zscope().require_target(platform_id, 'list_connector_operations')
        return {'items': [row for row in connectors.history() if row['platform'] == platform_id]}

    @tool()
    def sync_platform(id: str) -> dict:
        """Returns integration_unavailable until a connector exists."""
        require('sync_platform', 'enable_sync')
        zscope().require_target(id, 'sync_platform')
        try:
            return connectors.run(id, 'sync')
        except Unavailable:
            raise BridgeError(503, f'integration_unavailable: sync on {id}')

    @tool()
    def publish_rfq(record: dict) -> dict:
        """Publish the stored revision of this request to the platform its record names.

        The caller's `record` selects the request and is used for authorization only: the intent
        that is actually executed - platform, revision digest and attachment set - is rebuilt
        from the stored row, so a caller cannot redirect a publication, describe a different
        revision, or name a platform the owner did not approve. One owner approval buys one
        attempt, and a refusal spends nothing and opens no connection.
        """
        return _publication('publish_rfq', record)

    @tool()
    def create_rfq(record: dict) -> dict:
        """Create a pending draft (never published); every create needs owner approval later."""
        return _creation('create_rfq', record, 'rfq')

    @tool()
    def update_rfq(id: str, patch: dict, revision: int) -> dict:
        """Edit revokes any previous approval; revision required."""
        return _update_request('update_rfq', id, patch, revision)

    @tool()
    def delete_rfq(id: str) -> dict:
        """Soft delete only; the record stays restorable."""
        return _delete_request('delete_rfq', id)

    @tool()
    def restore_rfq(id: str) -> dict:
        """Restore a soft-deleted record."""
        return _restore_request('restore_rfq', id)

    # ======================================================================================
    # RC.2.1 addition - supplier requests on the same pipeline.
    #
    # Every operation below is one code path with the RFQ surface above: the same `require()`
    # (scope + control switch + audit), the same `PlatformScope` checks against the *stored*
    # record, the same owner approval gate, the same `Central.save` (revision, content hash,
    # revoked approvals), the same publication executor and the same store. Nothing is
    # reimplemented; `request_type` is the only extra parameter, and the helpers below are what
    # the RFQ tools call too, so the two names cannot drift apart.
    # ======================================================================================
    def _require_type(item, kind, tool):
        """A supplier-request tool acts on supplier requests and on nothing else.

        The RFQ tools stay generic on purpose: a supplier request is a first-class record, so
        the console's existing detail/delete/restore/publish routes must keep working on it. The
        *supplier-request* names are the ones that must not silently act on an RFQ.
        """
        if kind is None:
            return item
        found = record_type((item or {}).get('record') or {})
        if found != kind:
            raise BridgeError(404, f'record_type_mismatch: {str((item or {}).get("id") or "")[:64]} '
                                   f'is a {found} record, and {tool} acts on {kind} records')
        return item

    def _request_payload(record, kind):
        """The category a create writes: decided by the tool, never by the caller for a supplier
        request, and refused when an RFQ tool is handed another category."""
        if not isinstance(record, dict) or not record:
            raise BridgeError(422, 'invalid_request: record must be an object')
        payload = dict(record)
        if kind == 'supplier_request':
            payload['request_type'] = kind
            return payload
        found = record_type(record)
        if found != 'rfq':
            raise BridgeError(422, f'record_type_mismatch: create_rfq writes rfq records; use '
                                   f'supplier_request_create for a {found}')
        return payload

    def _related_rfq(record):
        """An optional related RFQ must resolve - by record id or by its own reference.

        Optional because a supplier request often arrives before any RFQ exists; required to
        resolve when present, so a dangler is refused instead of stored. Resolution goes through
        the caller's own scope, so a restricted credential cannot learn that a foreign RFQ
        exists.
        """
        related = str((record or {}).get('related_rfq') or '').strip()
        if not related:
            return None
        found = None
        for candidate in zscope().visible_drafts(central.list()):
            stored = candidate.get('record') or {}
            if record_type(stored) != 'rfq':
                continue
            if candidate.get('id') == related or str(stored.get('reference') or '') == related:
                found = candidate
                break
        if found is None:
            raise BridgeError(422, f'unknown_related_rfq: {related[:64]!r} is not a stored RFQ id '
                                   f'or reference this credential can see')
        return found['id']

    def _creation(tool, record, kind):
        """Create one pending draft in ``kind``: scope, tenant, related RFQ, then the store."""
        require(tool, 'enable_create')
        payload = _request_payload(record, kind)
        scope = zscope()
        scope.require_new_record(payload, tool)
        if kind == 'supplier_request':
            _related_rfq(payload)
        return central.save(payload, 0, 'agent')

    def _update_request(tool, ident, patch, revision, kind=None):
        """Edit one stored draft; a revision is required and the edit revokes any approval."""
        require(tool, 'enable_edit')
        scope = zscope()
        current = _require_type(central.get(ident), kind, tool)
        stored = current.get('record') or {}
        scope.require_record(stored, tool)
        merged = {**stored, **patch}
        if kind == 'supplier_request':
            _related_rfq(merged)
        scope.require_same_tenant(stored, merged, tool)
        scope.require_new_record(merged, tool)
        return central.save(merged, revision, 'agent')

    def _delete_request(tool, ident, kind=None):
        """Soft delete one record under its own single-use owner approval."""
        require(tool, 'enable_delete')
        item = _require_type(central.get(ident), kind, tool)
        zscope().require_record(item.get('record') or {}, tool)
        approval_gate(tool, ident)
        # Archiving is an owner act: the agent actor is structurally barred from moving a
        # request out of the active collection, and the approval above is the authority.
        return central.archive(ident, 'owner')

    def _restore_request(tool, ident, kind=None):
        """Restore one soft-deleted record under its own single-use owner approval."""
        require(tool)
        item = _require_type(central.get(ident), kind, tool)
        zscope().require_record(item.get('record') or {}, tool)
        approval_gate(tool, ident)
        return central.restore(ident, 'owner')

    def _approve_request(tool, ident, revision, targets, kind=None):
        """Record an owner-scope approval of the exact current revision for named platforms."""
        require(tool, 'enable_crm')
        scope = zscope()
        item = _require_type(central.get(ident), kind, tool)
        scope.require_record(item.get('record') or {}, tool)
        scope.require_targets(targets, tool)
        return central.review([{'id': ident, 'revision': revision}], targets, 'approve')[0]

    def record_delivery(ident, entry):
        """Write one per-platform publication entry onto the stored record.

        ``delivery[]`` is bookkeeping, not content: the entry is upserted by platform, and the
        record's revision, content hash, status and approved hash are left exactly as they were.
        That separation is deliberate - a publication has already obeyed the approval bound to
        the content, so writing its result back must not invalidate that approval binding or bump
        the revision a caller is holding. Nothing here is dispatched; this records an attempt that
        already happened.
        """
        platform = str(entry.get('platformId') or '')
        if not platform:
            return None
        with store.tx() as db:
            row = db.execute('SELECT payload FROM central_drafts WHERE id=?', (ident,)).fetchone()
            if not row:
                return None
            item = json.loads(row[0])
            kept = [value for value in item.get('delivery') or []
                    if not (isinstance(value, dict) and value.get('platformId') == platform)]
            kept.append(entry)
            item['delivery'] = kept[-32:]
            db.execute('UPDATE central_drafts SET payload=? WHERE id=?', (encode(item), ident))
            db.execute('INSERT INTO central_events(payload) VALUES (?)',
                       (encode(dict(id=ident, action='publication_' + str(entry.get('status')),
                                    revision=item.get('revision'), actor='owner', at=now())),))
        return item

    def publication_attempt(tool, record, kind=None):
        """Run the one executor and write what the connector answered back into the record.

        The approval is consumed inside the executor, before the transport is touched, so an
        attempt that reaches a connector is recorded even when that connector refused or never
        answered. A refusal *before* the attempt (missing approval, platform or capability) has no
        entry: nothing was published, and ``delivery[]`` may not claim otherwise.
        """
        require(tool, 'enable_publish')
        ident = record.get('id') if isinstance(record, dict) else record
        ident = str(ident or '')
        if not ident:
            raise BridgeError(422, 'invalid_rfq_id: the record to publish is named by its id')
        item = _require_type(central.get(ident), kind, tool)
        zscope().require_record(item.get('record') or {}, tool)
        revision = int(item.get('revision') or 0)
        executor = publication_executor()
        try:
            result = executor.execute(approval_client() or {}, tool, ident)
        except BridgeError as failure:
            attempt = executor.calls[-1] if executor.calls else None
            if attempt is not None and attempt.get('outcome') == 'unknown':
                record_delivery(ident, delivery_entry(
                    attempt['platform'], attempt['operation'], revision, error=str(failure)))
            raise
        record_delivery(ident, delivery_entry(result['platform'], result['operation'], revision,
                                              result.get('response_status'), result.get('response')))
        return result

    def _publication(tool, record, kind=None):
        """Publish/unpublish through the one executor; the stored record is the intent.

        RC.2-E: an owner approval is owed even when the caller is the console's service
        credential (approval_client()); the executor peeks before it spends. The record's own
        category decides the capability the platform must declare and the collection the
        connector receives, so a supplier request is never dispatched as an RFQ.
        """
        return publication_attempt(tool, (record or {}).get('id')
                                  if isinstance(record, dict) else record, kind)

    def _unpublication(tool, ident, kind=None):
        return publication_attempt(tool, ident, kind)

    def _request_list(tool, kind, platform='all', status='all', sector='', collection='',
                      q='', date_from='', date_to='', limit=50, offset=0):
        """The shared listing filter, narrowed to one category (``all`` narrows nothing).

        `backup_api.filter_drafts` is the same filter the console's RFQ list route uses, so the
        pagination (`limit`/`offset`, `total` before the window, `has_more`), the search and the
        date bounds are literally the same code - the category is one more narrowing on it.
        """
        require(tool)
        scope = zscope()
        category = None if kind == 'all' else kind
        rows = [item for item in scope.visible_drafts(central.list())
                if category is None or record_type(item.get('record') or {}) == category]
        chosen = None if platform in ('all', '', None) else platform
        if chosen is not None:
            scope.require_target(chosen, tool)
        return backup_api.filter_drafts(
            rows, query=q, platform=chosen, limit=limit, offset=offset,
            status=None if status in ('', 'all') else status, sector=sector or None,
            from_date=date_from or None, to_date=date_to or None,
            collection=collection or None, request_type=category)

    @tool()
    def supplier_request_create(record: dict) -> dict:
        """Create a pending supplier request; publishing it still needs an owner approval.

        The record carries the request's own fields on the shared draft skeleton: `company` is
        the supplier's name, `contact` the person, `location` the country, `products` what the
        supplier offers. `reference` is allocated from the independent `SR-` series when the
        caller does not supply one.
        """
        return _creation('supplier_request_create', record, 'supplier_request')

    @tool()
    def supplier_request_update(id: str, patch: dict, revision: int) -> dict:
        """Edit a supplier request; the edit revokes any previous owner approval."""
        return _update_request('supplier_request_update', id, patch, revision,
                               'supplier_request')

    @tool()
    def supplier_request_get(id: str) -> dict:
        """Read one supplier request, with its reference, fields and attachments."""
        require('supplier_request_get')
        item = _require_type(central.get(id), 'supplier_request', 'supplier_request_get')
        zscope().require_record(item.get('record') or {}, 'supplier_request_get')
        return item

    @tool()
    def supplier_request_list(platform: str = 'all', status: str = 'all', sector: str = '',
                              collection: str = 'active', q: str = '', date_from: str = '',
                              date_to: str = '', request_type: str = 'supplier_request',
                              limit: int = 50, offset: int = 0) -> dict:
        """List/search requests with the RFQ list's filters and pagination.

        `request_type` selects the category the list is about - `supplier_request` (the default),
        `rfq`, or `all` for the shared table - and `q` searches the record's own fields,
        including the contact person, email, phone and source platform of a supplier request.
        """
        category = str(request_type or 'supplier_request').strip().lower()
        if category not in REQUEST_TYPES and category != 'all':
            raise BridgeError(422, f'invalid_request_type: {category[:32]!r} is not one of '
                                   + ', '.join(REQUEST_TYPES + ('all',)))
        return _request_list('supplier_request_list', category, platform=platform,
                             status=status, sector=sector, collection=collection, q=q,
                             date_from=date_from, date_to=date_to, limit=limit, offset=offset)

    @tool()
    def supplier_request_delete(id: str) -> dict:
        """Soft delete a supplier request (owner approval required; nothing is erased)."""
        return _delete_request('supplier_request_delete', id, 'supplier_request')

    @tool()
    def supplier_request_restore(id: str) -> dict:
        """Restore a soft-deleted supplier request."""
        return _restore_request('supplier_request_restore', id, 'supplier_request')

    @tool()
    def supplier_request_approve(id: str, revision: int, targets: list[str]) -> dict:
        """Approve the exact current revision for the named platforms; publishing is separate."""
        return _approve_request('supplier_request_approve', id, revision, targets,
                                'supplier_request')

    @tool()
    def supplier_request_publish(record: dict) -> dict:
        """Publish a supplier request through the RFQ publication path and approval binding.

        The platform's registry entry must declare `supplier_requests`; otherwise the refusal
        names that platform and nothing is dispatched, spent or silently published as an RFQ.
        """
        return _publication('supplier_request_publish', record, 'supplier_request')

    @tool()
    def supplier_request_unpublish(id: str) -> dict:
        """Withdraw a supplier request's publication, under the same approval and capability."""
        return _unpublication('supplier_request_unpublish', id, 'supplier_request')

    @tool()
    def add_supplier(id: str, name: str, country: str | None = None) -> dict:
        """Add a supplier record; counts come only from real rows."""
        require('add_supplier')
        scope = zscope()
        # A restricted caller may only add suppliers for a platform it holds, and only as
        # private records; shared directory entries are an owner decision.
        platform = None if not scope.restricted else (sorted(scope.targets)[0] if scope.targets else None)
        if scope.restricted and platform is None:
            raise BridgeError(403, 'platform_required')
        return directory.add_supplier(id, name, country, [], [], platform=platform,
                                      visibility='private' if scope.restricted else 'shared')

    @tool()
    def add_quotation(id: str, rfq_id: str, supplier_id: str, amount: str | None = None) -> dict:
        """Record a received quotation."""
        require('add_quotation')
        zscope().require_rfq(rfq_id, 'add_quotation')
        return directory.add_quotation(id, rfq_id, supplier_id, 'received', amount, None, [])

    @tool()
    def approve_email(id: str) -> dict:
        """Approve a pending email (sending still requires a separate authorized send)."""
        require('approve_email')
        scoped_mail(zscope(), id, 'approve_email')
        return mailer.transition(id, 'approved', 'agent')

    def _stored_record(ident):
        return central.get(ident).get('record') or {}

    def _stored_or_empty(ident):
        """The stored record, or ``{}`` when this bridge holds no row for it.

        Used where "no such record" is already answered by the next lookup (an attachment read
        answers 404 itself), so an id that is not a draft keeps the behaviour it had before the
        key became category-dependent. Only a *missing* row is absorbed; any other failure is
        raised, because a store that cannot be read is not an RFQ.
        """
        try:
            return _stored_record(ident)
        except BridgeError as failure:
            if failure.status != 404:
                raise
            return {}

    def email_payload(ident):
        """Everything that defines *this* email send, canonicalised for the approval digest.

        The approval is bound to the recipients, subject, body, the exact attachment digests and
        the content revision of the RFQ the message is about (title, description, sector,
        deadline, platform, dispatched supplier set, attachment names and hashes), so editing
        any of them - or replacing a stored attachment - invalidates it. Bookkeeping (row
        ``updated_at``, revisions, status and send fields) is deliberately outside the payload:
        it cannot invalidate an approval that is still true, nor re-open one that is not.
        """
        mail = mailer.get(ident)
        try:
            record = _stored_record(mail['rfq_id'])
        except BridgeError:
            # A message whose request no longer exists is approved against empty content, so a
            # request that comes back cannot silently reuse that approval.
            record = {}
        return mailer.approval_view(mail, record, directory.recipients(mail['rfq_id']))

    def publication_transport():
        """The connector transport publications are dispatched through.

        Production default: the connector registry only - no loopback, no development switch.
        The isolated fixture connector is reachable only when the operator names its ports *and*
        the process is not marked production by either marker. ``netguard`` independently refuses
        the switch and loopback under RFQ_ENV=production, so two independent guards stand between
        a test fixture and a deployment. A deployment with a real connector supplies its own
        platform credential resolver here.
        """
        production = (str(os.environ.get('RFQ_ENV') or '').strip().lower() == 'production'
                      or str(os.environ.get('APP_ENV') or '').strip().lower()
                      in ('production', 'prod'))
        ports = {int(item) for item in
                 str(os.environ.get('RFQ_PUBLICATION_DEV_PORTS') or '').split(',')
                 if item.strip().isdigit()}
        from .connectors import PublicationTransport
        if not ports or production:
            return PublicationTransport(connectors)
        token = str(os.environ.get('RFQ_PUBLICATION_DEV_TOKEN') or '')
        return PublicationTransport(connectors, credential=(lambda _pid: token) if token else None,
                                    allow_development=True, allowed_ports=ports)

    def publication_executor():
        """The publication path for one call: stored record -> consumed approval -> one call.

        Built per call rather than cached, so the transport's development switch is read at the
        moment of dispatch: a process marked production cannot keep a fixture transport that an
        earlier call happened to build. The audit trail is the connector table, not this object.
        """
        from .connectors import PublicationExecutor
        return PublicationExecutor(connectors, approvals, records=_stored_record,
                                   attachments=attachments_store,
                                   dispatch=publication_transport())

    def publish_payload(record, operation, platform=None):
        """The exact publication intent: target platform, record revision and attachment set.

        Delegated to the connector module's own builder, so the approval filed here and the
        intent the executor recomputes at execution time are the same shape by construction.
        """
        from .connectors import publication_payload
        record = record or {}
        return publication_payload(record, operation, platform=platform,
                                   attachments=attachments_store.list(record.get('id') or ''))

    def _dispatch_email(tool, id):
        """Queue and send one stored email through the configured Mailer provider.

        Shared by send_email / send_rfq_email / resume_email_sending so all three obey
        the same state machine, the same control key and the same audit row (per tool name).
        Nothing here may claim delivery: the returned state is whatever the provider reported.
        """
        require(tool, 'enable_email')
        mail = scoped_mail(zscope(), id, tool)
        state = mail['state']
        if state == 'draft':
            # A draft was never submitted for owner approval, so there is nothing to send.
            raise BridgeError(409, 'email_not_submitted')
        if state == 'sending':
            # The engine recorded an in-flight attempt and never wrote a result; resending
            # could duplicate a real delivery, so this is refused instead of guessed.
            raise BridgeError(409, 'email_in_flight')
        if state == 'pending_approval':
            raise BridgeError(409, 'email_not_approved')
        if state in ('sent', 'delivered'):
            raise BridgeError(409, 'email_already_sent')
        if state == 'cancelled':
            raise BridgeError(409, 'email_cancelled')
        if state in ('approved', 'held', 'failed'):
            # The preconditions are satisfied and this sends for real: spend the owner's
            # single-use approval now, immediately before the provider call.
            approval_gate(tool, id, email_payload(id))
            mailer.transition(id, 'queued', 'agent')
        elif state == 'queued' and SERVICE.get() is not None:
            # RC.2-E: a message already in the queue owes the same consent when the console
            # sends it. Releasing a hold returns a message to the queue, so without this a
            # hold could be cleared and the message sent with no owner approval at all.
            approval_gate(tool, id, email_payload(id))
        return mailer.send(id)

    @tool()
    def send_email(id: str) -> dict:
        """Queue then send through the configured provider; never claims delivery."""
        return _dispatch_email('send_email', id)

    @tool()
    def send_rfq_email(id: str) -> dict:
        """Send an approved RFQ email through the mail engine (owner approval still required)."""
        return _dispatch_email('send_rfq_email', id)

    @tool()
    def resume_email_sending(id: str) -> dict:
        """Resume an approved/held/failed email; an in-flight 'sending' row is refused, not resent."""
        return _dispatch_email('resume_email_sending', id)

    @tool()
    def cancel_email(id: str) -> dict:
        """Cancel a not-yet-sent email. Sent/in-flight rows cannot be cancelled."""
        require('cancel_email', 'enable_email')
        scoped_mail(zscope(), id, 'cancel_email')
        return mailer.transition(id, 'cancelled', 'agent')

    def attachment_approval_params(rfq_id, language, slot):
        """Bind an approval to the exact attachment that exists right now.

        The digest is part of the binding, so an approval granted for one file cannot delete a
        replacement that was uploaded afterwards.
        """
        meta = attachments_store.get(rfq_id, language, int(slot))
        return {'rfq_id': rfq_id, 'language': language, 'slot': int(slot),
                'sha256': meta['sha256']}

    def export_binding(fmt, rfq_id=None):
        scope = zscope()
        return ('export:' + fmt,
                {'format': fmt, 'rfq_id': rfq_id or '',
                 'platforms': 'all' if not scope.restricted else sorted(scope.targets)})

    def require_sensitive_export(fmt, rfq_id=None):
        """Consume one authoritative approval for this exact export, before it runs."""
        if not export_is_sensitive():
            return None
        target, params = export_binding(fmt, rfq_id)
        return approvals.consume(approval_client() or {}, 'export_sensitive', target, params)

    def export_is_sensitive():
        """Server-side classification, not a caller flag.

        An export is sensitive when the caller sees across tenants (unrestricted platform
        mode) or when the visible set actually spans more than one platform. A normal
        platform-scoped commercial export stays usable without an extra approval.
        """
        scope = zscope()
        if not scope.restricted:
            return True
        targets = set()
        for entry in scope.visible_drafts(central.list()):
            target = record_target(entry.get('record') or {})
            if target:
                targets.add(target)
        return len(targets) > 1

    def _record_rows():
        """Flat rows built only from drafts that actually exist in this store."""
        rows = []
        for item in zscope().visible_drafts(central.list()):
            record = item.get('record') or {}
            title = record.get('title') or {}
            company = record.get('company') or {}
            sector = record.get('sector') or {}
            rows.append({
                'id': item.get('id'), 'revision': item.get('revision'), 'status': item.get('status'),
                'title_ar': title.get('ar', ''), 'title_en': title.get('en', ''),
                'company_ar': company.get('ar', ''), 'company_en': company.get('en', ''),
                'sector_ar': sector.get('ar', ''), 'sector_en': sector.get('en', ''),
                'platform': record.get('platform', ''), 'expiry': record.get('expiry', ''),
                'collection': record.get('collection', 'active'), 'updated_at': item.get('updated_at', ''),
                # RC.2.1: a first-class record states its own category, so an export of the
                # shared table can never look like a list of RFQs only.
                'request_type': record_type(record),
            })
        return rows

    CSV_FIELDS = ['id', 'revision', 'status', 'title_ar', 'title_en', 'company_ar', 'company_en',
                  'sector_ar', 'sector_en', 'platform', 'expiry', 'collection', 'updated_at',
                  'request_type']

    @tool()
    def approve_rfq(id: str, revision: int, targets: list[str]) -> dict:
        """Approve the exact current revision for the given platform targets. Publishing is a separate operation."""
        return _approve_request('approve_rfq', id, revision, targets)

    @tool()
    def unpublish_rfq(id: str) -> dict:
        """Withdraw the stored revision's publication from the platform its record names.

        Same binding as publishing, under its own approval: the platform and revision come from
        the stored record, the approval must cover that exact withdrawal, and at most one
        attempt is made.
        """
        return _unpublication('unpublish_rfq', id)

    @tool()
    def list_sectors() -> dict:
        """Sectors aggregated from stored requests; empty sectors are ignored, nothing is invented."""
        require('list_sectors')
        counts = Counter()
        for item in zscope().visible_drafts(central.list()):
            sector = (item.get('record') or {}).get('sector') or {}
            ar, en = sector.get('ar', ''), sector.get('en', '')
            if ar or en:
                counts[(ar, en)] += 1
        items = [{'ar': ar, 'en': en, 'requests': total} for (ar, en), total in sorted(counts.items())]
        return {'items': items, 'total': len(items)}

    @tool()
    def get_attachments(id: str) -> dict:
        """Attachment manifests plus the bytes this bridge actually stores for the request.

        One listing for both registers: every declared attachment (an RFQ's per-language
        document manifest, a supplier request's ordered list) with the stored row that holds its
        bytes when there is one, so ``bytes_stored`` is a measurement rather than a category
        claim. A stored row the record does not declare is still reported, marked
        ``manifest: False``, instead of being hidden from the caller who owns it.
        """
        require('get_attachments')
        record = central.get(id).get('record') or {}
        zscope().require_record(record, 'get_attachments')
        stored = {(row['language'], row['slot']): row for row in attachments_store.list(id)}
        items = []
        for language, slot, entry in attachment_manifest(record):
            row = stored.pop((language, slot), None)
            items.append({'rfq_id': id, 'language': language, 'slot': slot, **entry,
                          'bytes_stored': bool(row), 'stored': row, 'manifest': True})
        for row in stored.values():
            items.append({'rfq_id': id, 'language': row['language'], 'slot': row['slot'],
                          'name': row['name'], 'size': row['size'], 'type': row['type'],
                          'sha256': row['sha256'], 'bytes_stored': True, 'stored': row,
                          'manifest': False})
        return {'items': items, 'total': len(items),
                'stored_total': sum(1 for item in items if item['bytes_stored']),
                'request_type': record_type(record)}

    @tool()
    def upload_attachment(rfq_id: str, language: str, slot: int, name: str,
                          content_base64: str, content_type: str | None = None,
                          sha256: str | None = None) -> dict:
        """Store one attachment's bytes (base64) for a request; the digest is verified, nothing faked."""
        require('upload_attachment', 'enable_edit')
        record = central.get(rfq_id).get('record') or {}
        zscope().require_record(record, 'upload_attachment')
        # The record's own category decides the key: an RFQ a document slot, a supplier request
        # the position in its ordered list. Refused by name before any byte is decoded.
        language, slot = attachment_key(record, language, slot)
        try:
            blob = base64.b64decode(content_base64, validate=True)
        except (binascii.Error, ValueError, TypeError):
            raise BridgeError(422, 'invalid_base64_payload') from None
        stored = attachments_store.save(rfq_id, language, slot, name, blob, content_type, sha256)
        return {'format': 'binary', 'stored': stored, 'bytes': len(blob),
                'sha256': stored['sha256'], 'bytes_stored': True}

    @tool()
    def download_attachment(rfq_id: str, language: str, slot: int) -> dict:
        """Return the stored bytes as base64 after re-verifying their SHA-256."""
        require('download_attachment')
        zscope().require_rfq(rfq_id, 'download_attachment')
        # Same key resolution as the upload: a supplier request's ordinal lives in its own
        # namespace, so one record's bytes can never be addressed through another's id and an
        # RFQ's ar/en slot can never be reclaimed by a supplier request. A record this bridge
        # does not hold keeps the pre-existing behaviour (the lookup itself answers 404).
        record = _stored_or_empty(rfq_id)
        language, slot = attachment_key(record, language, slot)
        stored, blob = attachments_store.read(rfq_id, language, slot)
        return {'format': 'binary', 'attachment': stored, 'bytes': len(blob),
                'content_base64': base64.b64encode(blob).decode('ascii'),
                'sha256': stored['sha256'], 'request_type': record_type(record)}

    @tool()
    def delete_attachment(rfq_id: str, language: str, slot: int) -> dict:
        """Delete one stored attachment; the blob is removed only when nothing else references it."""
        require('delete_attachment', 'enable_delete')
        zscope().require_rfq(rfq_id, 'delete_attachment')
        language, slot = attachment_key(_stored_or_empty(rfq_id), language, slot)
        # Same policy as the HTTP route: a client needs a single-use owner approval bound to
        # this exact attachment (language, slot and the digest that is stored now).
        approvals.consume(CURRENT.get() or {}, 'delete_attachment', rfq_id,
                          attachment_approval_params(rfq_id, language, slot))
        return attachments_store.delete(rfq_id, language, slot)

    @tool()
    def export_json() -> dict:
        """Every stored request as JSON text, exactly as stored."""
        require('export_json')
        require_sensitive_export('json')
        rows = _record_rows()
        return {'format': 'json', 'count': len(rows), 'content': json.dumps(rows, ensure_ascii=False)}

    @tool()
    def export_csv() -> dict:
        """Every stored request as CSV text with a fixed header."""
        require('export_csv')
        require_sensitive_export('csv')
        rows = _record_rows()
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
        return {'format': 'csv', 'count': len(rows), 'content': buffer.getvalue()}

    @tool()
    def export_archive() -> dict:
        """Write a real ZIP: records, links, attachment bytes at relative paths, manifest, digest."""
        require('export_archive')
        require_sensitive_export('zip')
        rows = _record_rows()
        entries = _master_entries('ar')
        stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        folder = store.directory / 'exports'
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / f'rfq-export-{stamp}.zip'
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
        links = [{'id': entry['id'], 'url': entry['link']} for entry in entries if entry['link'] != NOT_PROVIDED]
        allowed_ids = {item['id'] for item in zscope().visible_drafts(central.list())}
        packed = [entry for entry in attachments_store.archive_entries()
                  if entry['record']['rfq_id'] in allowed_ids]
        stored = [entry for entry in packed if entry['bytes'] is not None]
        missing = [entry for entry in packed if entry['bytes'] is None]
        manifest = {
            'created_at': stamp,
            'requests': len(rows),
            'links': links,
            'attachments': [{'rfq_id': entry['record']['rfq_id'], 'language': entry['record']['language'],
                             'slot': entry['record']['slot'], 'name': entry['record']['name'],
                             'size': entry['record']['size'], 'type': entry['record']['type'],
                             'sha256': entry['record']['sha256'], 'path': entry['path'],
                             'stored': entry['bytes'] is not None} for entry in packed],
            'completeness': {
                'attachments': len(packed),
                'stored': len(stored),
                'missing': [{'rfq_id': entry['record']['rfq_id'], 'language': entry['record']['language'],
                             'slot': entry['record']['slot'], 'sha256': entry['record']['sha256']}
                            for entry in missing],
                'complete': not missing,
                'note': 'Manifest entries without bytes are listed in completeness.missing; '
                        'this archive never substitutes an empty file for a missing attachment.',
            },
        }
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('requests.json', json.dumps(rows, ensure_ascii=False, indent=1))
            archive.writestr('requests.csv', buffer.getvalue())
            archive.writestr('links.json', json.dumps(links, ensure_ascii=False, indent=1))
            archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=1))
            for entry in stored:
                safe_rfq = ''.join(char for char in entry['record']['rfq_id'] if char.isalnum() or char in '-_')
                archive.writestr(f"attachments/{safe_rfq}/{entry['record']['language']}-"
                                 f"{entry['record']['slot']}-{entry['record']['name']}", entry['bytes'])
        blob = path.read_bytes()
        return {'format': 'zip', 'count': len(rows), 'path': str(path), 'bytes': len(blob),
                'sha256': hashlib.sha256(blob).hexdigest(), 'attachments': len(stored),
                'completeness': manifest['completeness']}

    COUNTRY_BY_PLATFORM = {'eg': 'Egypt', 'sa': 'Saudi Arabia', 'ae': 'United Arab Emirates',
                           'qa': 'Qatar', 'bh': 'Bahrain', 'kw': 'Kuwait', 'om': 'Oman'}

    def _received_dates():
        """First `submitted` event per draft: the only real receipt timestamp in this store."""
        received = {}
        with store.tx() as db:
            events = db.execute('SELECT payload FROM central_events ORDER BY seq ASC').fetchall()
        for (payload,) in events:
            event = json.loads(payload)
            if event.get('action') == 'submitted' and event.get('id') not in received:
                received[event['id']] = event.get('at', '')
        return received

    def _email_states():
        """Latest stored email state per RFQ; an absent row means no email was ever created."""
        with store.tx() as db:
            rows = db.execute('SELECT rfq_id, state FROM emails ORDER BY created_at ASC').fetchall()
        return {rfq: state for rfq, state in rows if rfq}

    def _master_entries(language='ar'):
        """One dict per stored request; every value read from a stored row or reported as absent."""
        lang = 'en' if language == 'en' else 'ar'
        received = _received_dates()
        email_state = _email_states()
        entries = []
        for item in zscope().visible_drafts(central.list()):
            record = item.get('record') or {}
            ident = item.get('id')
            reporting = record.get('reporting') or {}
            documents = (record.get('documents') or {}).get(lang) or {}
            description = html_to_text(documents.get('html') or '') or (record.get('description') or {}).get(lang, '')
            published = [entry.get('url') for entry in item.get('delivery') or []
                         if entry.get('published') and entry.get('url')]
            platform = reporting.get('platformId') or ''
            country = (record.get('location') or {}).get(lang) or COUNTRY_BY_PLATFORM.get(platform.rsplit('-', 1)[-1], '')
            counts = directory.counts(ident)
            manifest = [entry.get('name', '') for entry in documents.get('attachmentManifest') or []
                        if entry.get('name')]
            entries.append({
                'id': ident,
                'name': (record.get('title') or {}).get(lang) or NOT_PROVIDED,
                'link': published[0] if published else NOT_PROVIDED,
                'reference': reporting.get('reference') or record.get('reference') or ident,
                'deadline': reporting.get('expiresAt') or record.get('expiry') or NOT_PROVIDED,
                'country': country or NOT_PROVIDED,
                'sector': (record.get('sector') or {}).get(lang) or NOT_PROVIDED,
                'description': description or NOT_PROVIDED,
                'received': received.get(ident) or NOT_PROVIDED,
                'email': email_state.get(ident) or 'No email',
                'suppliers': counts['suppliers_count'],
                'quotations': counts['quotations_count'],
                'attachments': ' | '.join(manifest) if manifest else NOT_PROVIDED,
                'platform': platform or record.get('platform', '') or NOT_PROVIDED,
                'status': record.get('status', '') or NOT_PROVIDED,
                'company': (record.get('company') or {}).get(lang) or NOT_PROVIDED,
                'location': (record.get('location') or {}).get(lang) or NOT_PROVIDED,
            })
        return entries

    def _master_rows(language='ar'):
        """The twelve master columns in the frozen order shared with master-export.ts."""
        return [[entry['name'], entry['link'], entry['reference'], entry['deadline'], entry['country'],
                 entry['sector'], entry['description'], entry['received'], entry['email'],
                 entry['suppliers'], entry['quotations'], entry['attachments']]
                for entry in _master_entries(language)]

    @tool()
    def export_excel(language: str = 'ar') -> dict:
        """Write RFQ_Master_Report.xlsx from stored rows and return its path, size and SHA-256."""
        require('export_excel')
        require_sensitive_export('xlsx')
        lang = 'en' if language == 'en' else 'ar'
        rows = _master_rows(lang)
        blob = build_master_workbook(rows, lang)
        folder = store.directory / 'exports'
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / 'RFQ_Master_Report.xlsx'
        path.write_bytes(blob)
        return {'format': 'xlsx', 'language': lang, 'count': len(rows), 'columns': list(MASTER_COLUMNS),
                'path': str(path), 'bytes': len(blob), 'sha256': hashlib.sha256(blob).hexdigest()}

    @tool()
    def export_pdf(language: str = 'ar', rfq_id: str | None = None) -> dict:
        """Write a shaped, RTL-aware PDF analysis report; returns path, size and SHA-256."""
        require('export_pdf')
        require_sensitive_export('pdf', rfq_id)
        lang = 'en' if language == 'en' else 'ar'
        entries = _master_entries(lang)
        if rfq_id:
            zscope().require_rfq(rfq_id, 'export_pdf')
            entries = [entry for entry in entries if entry['id'] == rfq_id]
            if not entries:
                raise BridgeError(404, 'Draft not found')
        # Statistics must describe the caller's authorized set, not the whole database: the
        # previous queries aggregated every email and quotation regardless of platform.
        authorized = ([rfq_id] if rfq_id else
                      [item['id'] for item in zscope().visible_drafts(central.list())])
        with store.tx() as db:
            if authorized:
                marks = ','.join('?' for _ in authorized)
                emails = dict(db.execute(f'SELECT state, COUNT(*) FROM emails WHERE rfq_id IN ({marks}) '
                                         'GROUP BY state', authorized).fetchall())
                quotes_total = db.execute(f'SELECT COUNT(*) FROM quotations WHERE rfq_id IN ({marks})',
                                          authorized).fetchone()[0]
            else:
                emails, quotes_total = {}, 0
        suppliers_total = len(directory.suppliers(None, allowed_platforms()))
        email_summary = ', '.join(f'{state}: {total}' for state, total in sorted(emails.items())) or '0'
        report = {
            'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'stats': [len(entries), suppliers_total, quotes_total, email_summary],
            'rfqs': entries,
            'links': [entry['link'] for entry in entries if entry['link'] != NOT_PROVIDED],
        }
        if rfq_id:
            quotes = directory.quotations(rfq_id)
            amounts = []
            for quote in quotes:
                try:
                    amounts.append(float(quote['amount']))
                except (TypeError, ValueError):
                    continue
            report['rfq'] = {'suppliers_count': entries[0]['suppliers'],
                             'quotations_count': entries[0]['quotations'],
                             'quotations': {'priced': len(amounts),
                                            'lowest': min(amounts) if amounts else None,
                                            'highest': max(amounts) if amounts else None}}
            report['specs'] = [['Name', entries[0]['name']], ['Company', entries[0]['company']],
                               ['Sector', entries[0]['sector']], ['Country', entries[0]['location']],
                               ['Platform', entries[0]['platform']], ['RFQ-number', entries[0]['reference']],
                               ['RFQ last date', entries[0]['deadline']], ['Status', entries[0]['status']]]
        blob = build_pdf_report(report, lang)
        if not blob.startswith(b'%PDF'):
            raise BridgeError(500, 'pdf writer produced no document')
        folder = store.directory / 'exports'
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / ('RFQ_Analysis_Report_' + rfq_id + '.pdf' if rfq_id else 'RFQ_Analysis_Report.pdf')
        path.write_bytes(blob)
        return {'format': 'pdf', 'language': lang, 'rfq_id': rfq_id, 'requests': len(entries),
                'path': str(path), 'bytes': len(blob), 'sha256': hashlib.sha256(blob).hexdigest()}

    @tool()
    def download_backup() -> dict:
        """Consistent SQLite backup plus a manifest, zipped with its SHA-256. Owner credentials only."""
        client = require('download_backup')
        # Owner identity is not inferred from a kind string: it needs the owner kind *and*
        # an explicit all-platform grant, so the legacy agent key and every scoped client
        # are refused a full database copy.
        if client.get('kind') != 'owner' or client.get('platform_mode') != 'all':
            raise BridgeError(403, 'backup_owner_only: a full database copy requires an owner '
                                   'credential with an explicit all-platform grant')
        if owner_gateway.authoritative:
            # An owner-kind API key is still a credential held by the backend. In authoritative
            # mode the independent gateway must have approved this exact copy.
            approvals.consume(client, 'download_backup', 'database', {'format': 'sqlite'},
                              exempt_owner=False)
        stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        folder = store.directory / 'backups'
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        snapshot = folder / f'.snapshot-{stamp}.sqlite3'
        source = sqlite3.connect(str(store.path))
        target = sqlite3.connect(str(snapshot))
        try:
            with target:
                source.backup(target)
        finally:
            target.close()
            source.close()
        manifest = {
            'created_at': stamp,
            'database': 'rfq.sqlite3',
            'requests': len(_record_rows()),
            'platforms': len(platforms.list()),
        }
        # A database dump alone cannot restore attachments, so the stored bytes travel in the
        # same archive under their digest path: extracting it reproduces the blob layout.
        packed = attachments_store.archive_entries()
        stored = [entry for entry in packed if entry['bytes'] is not None]
        missing = [entry for entry in packed if entry['bytes'] is None]
        manifest['attachments'] = {
            'total': len(packed),
            'stored': len(stored),
            'missing': [{'rfq_id': entry['record']['rfq_id'], 'language': entry['record']['language'],
                         'slot': entry['record']['slot'], 'sha256': entry['record']['sha256']}
                        for entry in missing],
            'complete': not missing,
        }
        path = folder / f'rfq-backup-{stamp}.zip'
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot, 'rfq.sqlite3')
            for entry in stored:
                digest = entry['record']['sha256']
                archive.writestr(f'blobs/{digest[:2]}/{digest}', entry['bytes'])
            archive.writestr('manifest.json', json.dumps(manifest, indent=1))
        snapshot.unlink()
        blob = path.read_bytes()
        return {'path': str(path), 'bytes': len(blob), 'sha256': hashlib.sha256(blob).hexdigest(),
                'manifest': manifest}

    # ======================================================================================
    # RC.2-B addition — backup job tools. The job system, its store, its worker pool, its
    # signed links and its retention pass live in ai_bridge/backup_jobs.py; what follows is
    # only the scope wiring every tool in this file has, plus the two authorisation rules that
    # belong to this surface: a full-database job is owner work approved like a download, and a
    # caller may only request platforms its stored credential is granted.
    # ======================================================================================
    def _backup_request(platforms=None, include_attachments=True, kind=None, date_field=None,
                        preset=None, date_from=None, date_to=None, parent_id=None,
                        request_type=None):
        """Normalise the request, resolving platform slugs to canonical publication targets.

        Accepting ``made-in-egypt`` here is not a widening: the value is resolved to a target
        and then authorised against the stored grant, exactly like every other tool. ``kind``
        and the range parameters are the RC.2-A builder's own vocabulary, passed through the
        one normaliser the approval digest also uses - so the approved job and the built job
        cannot disagree about what was asked for.
        """
        if isinstance(platforms, (list, tuple)):
            platforms = [canonical_target(value) or str(value) for value in platforms]
        return canonical_request({'kind': kind, 'platforms': platforms,
                                  'attachments': bool(include_attachments),
                                  'date_field': date_field, 'preset': preset,
                                  'date_from': date_from, 'date_to': date_to,
                                  'parent_id': parent_id,
                                  'request_type': request_type}, PLATFORMS)

    def _backup_limits():
        return {'concurrent': backup_jobs.max_concurrent, 'queued': backup_jobs.max_queue,
                'max_archive_mb': backup_jobs.max_archive_bytes // (1024 * 1024),
                'retention_hours': int(backup_jobs.retention_hours),
                'link_ttl_seconds': backup_jobs.token_ttl}

    @tool()
    def backup_create(platforms: list[str] | None = None, include_attachments: bool = True,
                      kind: str | None = None, date_field: str | None = None,
                      preset: str | None = None, date_from: str | None = None,
                      date_to: str | None = None, parent_id: str | None = None,
                      note: str = '', request_type: str | None = None) -> dict:
        """Queue a background backup job of the kind and record category the caller asked for.

        ``kind`` is honoured, not inferred and not ignored: ``full`` covers every platform and
        all time, ``selective`` narrows platforms and/or an Africa/Cairo date range, and
        ``incremental`` continues the chain of its parent (named by ``parent_id``, or the newest
        finished backup). An incremental with nothing to continue is refused by the job runner
        rather than silently built as a full copy.

        ``request_type`` is the record category (``rfq``, ``supplier_request`` or ``all``, the
        default): a full backup can be narrowed to one category, and the manifest records the
        choice so a narrowed archive never looks like the whole database.
        """
        client = require('backup_create')
        request = _backup_request(platforms, include_attachments, kind, date_field, preset,
                                  date_from, date_to, parent_id, request_type)
        if request['kind'] in ('full', 'incremental'):
            # The same rule download_backup applies: a copy of the whole database - or a delta
            # of one, which inherits its parent's selection - is owner work, not something a
            # scoped credential can ask for by omitting `platforms`.
            if not is_owner_credential(client):
                raise BridgeError(403, 'backup_owner_only: a full database backup requires an '
                                       'owner credential with an explicit all-platform grant; '
                                       'name the platforms you are granted instead')
            # And it is approved like a download: the credential alone cannot authorise a full
            # copy, so the owner gateway (or the owner console) must have granted this exact job.
            approvals.consume(client, 'backup_create', 'database', request, exempt_owner=False)
        else:
            scope = zscope()
            for platform in request['platforms']:
                scope.require_target(platform, 'backup_create')
        job = backup_jobs.submit(request, client.get('id') or '', PLATFORMS, note=note)
        gateway.audit(client['id'], 'backup_create', 'backup.create', True,
                      f"{job['id']}: {request['kind']} "
                      f"{','.join(request['platforms']) or 'all platforms'}")
        return {'job': backup_jobs.summary(job), 'limits': _backup_limits()}

    @tool()
    def backup_list(limit: int = 20) -> dict:
        """Recent backup jobs: this credential's own, or every job for an owner credential."""
        client = require('backup_list')
        owner_view = is_owner_credential(client)
        items = backup_jobs.list(None if owner_view else (client.get('id') or ''), limit)
        return {'items': [backup_jobs.summary(job) for job in items],
                'view': 'all' if owner_view else 'own',
                'limits': _backup_limits(),
                'note': 'A job is not a download: backup_download_link issues a single-use link.'}

    @tool()
    def backup_status(id: str) -> dict:
        """One job with its stage history, progress and the failure reason if it failed."""
        client = require('backup_status')
        job = backup_jobs.owned(id, client.get('id') or '', owner=is_owner_credential(client))
        return {'job': backup_jobs.summary(job), 'events': backup_jobs.events(id, 40),
                'limits': _backup_limits()}

    @tool()
    def backup_cancel(id: str) -> dict:
        """Cooperatively cancel a job: it stops between stages, never mid-archive."""
        client = require('backup_cancel')
        job = backup_jobs.cancel(id, client.get('id') or '', owner=is_owner_credential(client))
        gateway.audit(client['id'], 'backup_cancel', 'backup.create', True,
                      f"{job['id']} is {job['state']}")
        return backup_jobs.summary(job)

    @tool()
    def backup_verify(id: str) -> dict:
        """Re-read a finished archive: every member's CRC, and the advertised SHA-256."""
        client = require('backup_verify')
        owner = is_owner_credential(client)
        job = backup_jobs.owned(id, client.get('id') or '', owner=owner)
        report = backup_jobs.verify(job['id'])
        gateway.audit(client['id'], 'backup_verify', 'backup.verify', report['ok'],
                      f"{job['id']}: {report['sha256'][:12]}")
        return report

    @tool()
    def backup_download_link(id: str) -> dict:
        """A single-use, short-lived link bound to this credential; served by this server."""
        client = require('backup_download_link')
        owner = is_owner_credential(client)
        job = backup_jobs.owned(id, client.get('id') or '', owner=owner)
        issued = backup_jobs.issue_token(job['id'], client.get('id') or '')
        gateway.audit(client['id'], 'backup_download_link', 'backup.download', True,
                      f"{job['id']}: link valid {issued['expires_in']}s, single use")
        return {'id': job['id'], 'url': f"{backup_origin}/backup/download?t={issued['token']}",
                'token': issued['token'], 'expires_at': issued['expires_at'],
                'expires_in': issued['expires_in'], 'single_use': True,
                'sha256': issued['sha256'], 'bytes': issued['bytes'],
                'served_by': 'engineer-server',
                'note': 'The link expires and works once; ask again for another one.'}

    @tool()
    def generate_report(rfq_id: str | None = None) -> dict:
        """Numbers computed from stored rows: statuses, and per-RFQ counts/quotation range."""
        require('generate_report')
        rows = _record_rows()
        report = {
            'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'requests': {'total': len(rows), 'by_status': dict(Counter(row['status'] for row in rows))},
        }
        if rfq_id:
            zscope().require_rfq(rfq_id, 'generate_report')
            quotes = directory.quotations(rfq_id)
            amounts = []
            for quote in quotes:
                try:
                    amounts.append(float(quote['amount']))
                except (TypeError, ValueError):
                    continue
            report['rfq'] = {
                **directory.counts(rfq_id),
                'quotations': {'count': len(quotes), 'priced': len(amounts),
                               'lowest': min(amounts) if amounts else None,
                               'highest': max(amounts) if amounts else None},
            }
        return report

    @tool()
    def get_dashboard_stats() -> dict:
        """Live counters straight from the stores; nothing is estimated."""
        require('get_dashboard_stats')
        scope = zscope()
        rows = _record_rows()
        allowed_ids = {item['id'] for item in scope.visible_drafts(central.list())}
        with store.tx() as db:
            email_rows = db.execute('SELECT rfq_id, state FROM emails').fetchall()
            quotation_rows = db.execute('SELECT rfq_id FROM quotations').fetchall()
        email_states = dict(Counter(state for rfq_id, state in email_rows
                                    if not scope.restricted or rfq_id in allowed_ids))
        quotation_total = sum(1 for (rfq_id,) in quotation_rows
                              if not scope.restricted or rfq_id in allowed_ids)
        granted_platforms = [row for row in platforms.list() if scope.allows(canonical_target(row['id']))]
        logs = gateway.audit_logs(500)
        return {
            'requests': {'total': len(rows),
                         'by_status': dict(Counter(row['status'] for row in rows)),
                         'by_platform': dict(Counter(row['platform'] for row in rows)),
                         'by_tenant': dict(Counter(record_target(item.get('record') or {}) or 'unscoped'
                                                   for item in scope.visible_drafts(central.list())))},
            'platforms': {'total': len(granted_platforms),
                          'enabled': sum(1 for p in granted_platforms if p['enabled']),
                          'never_tested': sum(1 for p in granted_platforms if p['status'] == 'never_tested'),
                          'scope': scope.describe()},
            'suppliers': len(directory.suppliers(None, allowed_platforms())),
            'quotations': quotation_total,
            'emails': {'by_state': email_states},
            'audit': {'sampled': len(logs), 'ok': sum(1 for row in logs if row['ok']),
                      'failed': sum(1 for row in logs if not row['ok'])},
        }

    @tool()
    def search_suppliers(query: str, limit: int = 50) -> dict:
        """Name search over stored suppliers, bounded."""
        require('search_suppliers')
        limit = max(1, min(int(limit), 200))
        found = directory.suppliers(query, allowed_platforms())
        return {'items': found[:limit], 'total': len(found)}

    @tool()
    def get_quotation(id: str) -> dict:
        """One recorded quotation."""
        require('get_quotation')
        quote = directory.quotation(id)
        scope = zscope()
        if scope.restricted:
            record = (central.get(quote.get('rfq_id') or '').get('record') or {}) if quote.get('rfq_id') else {}
            scope.require_record(record, 'get_quotation')
        return quote

    @tool()
    def get_email_delivery_report(id: str | None = None) -> dict:
        """Delivery facts from the engine: one message, or state totals across stored messages."""
        require('get_email_delivery_report')
        if id:
            mail = mailer.get(id)
            return {'id': id, 'state': mail['state'], 'provider': mail['provider'],
                    'provider_id': mail['provider_id'], 'error': mail['error'],
                    'events': mail['events']}
        scope = zscope()

        def in_scope(mail):
            if not scope.restricted:
                return True
            try:
                return scope.allows_record(central.get(mail.get('rfq_id') or '').get('record') or {})
            except BridgeError:
                return False

        messages = [mail for mail in (mailer.get(mail_id) for mail_id in _email_ids(store)) if in_scope(mail)]
        return {'total': len(messages),
                'by_state': dict(Counter(mail['state'] for mail in messages)),
                'delivered_or_sent': sum(1 for mail in messages if mail['state'] in ('sent', 'delivered')),
                'failed_ids': [mail['id'] for mail in messages if mail['state'] == 'failed']}

    @tool()
    def sync_all_platforms() -> dict:
        """Attempts sync on every registered platform; reports each real failure."""
        require('sync_all_platforms', 'enable_sync')
        scope = zscope()
        results = []
        for platform in platforms.list():
            if not scope.allows(canonical_target(platform['id'])):
                continue
            try:
                connectors.run(platform['id'], 'sync')
                results.append({'platform': platform['id'], 'ok': True})
            except Unavailable as failure:
                results.append({'platform': platform['id'], 'ok': False,
                                'code': failure.code, 'error': str(failure)})
        return {'attempted': len(results),
                'connected': sum(1 for row in results if row['ok']),
                'results': results}

    @tool()
    def rfq_list_requests() -> dict:
        """List this local integration's proposals, not browser records."""
        require('rfq_list_requests')
        zscope().require_tenant_wide('rfq_list_requests')
        return {'items': store.list()}

    @tool()
    def rfq_get_request(id: str) -> dict:
        """Read one proposal from this integration."""
        require('rfq_get_request')
        zscope().require_tenant_wide('rfq_get_request')
        return store.get(id)

    @tool()
    def rfq_submit_request(data: Submission) -> dict:
        """Submit plain bilingual text for human review; external_id is idempotent."""
        require('rfq_submit_request', 'enable_crm')
        zscope().require_tenant_wide('rfq_submit_request')
        return store.submit(data.model_dump())

    @tool()
    def rfq_update_request(id: str, revision: int, data: Submission) -> dict:
        """Optimistically update a pending proposal only. Cannot change decisions."""
        require('rfq_update_request', 'enable_edit')
        zscope().require_tenant_wide('rfq_update_request')
        return store.update(id, revision, data.model_dump(), 'agent')

    @tool()
    def rfq_list_drafts() -> dict:
        """List central draft snapshots; no approval or distribution capability."""
        require('rfq_list_drafts')
        return {'items': zscope().visible_drafts(central.list())}

    @tool()
    def rfq_get_draft(id: str) -> dict:
        """Read a versioned central draft."""
        require('rfq_get_draft')
        item = central.get(id)
        zscope().require_record(item.get('record') or {}, 'rfq_get_draft')
        return item

    @tool()
    def rfq_update_draft(record: dict, revision: int) -> dict:
        """Create/update pending central draft; every edit revokes approval."""
        require('rfq_update_draft', 'enable_edit')
        scope = zscope()
        scope.require_new_record(record, 'rfq_update_draft')
        try:
            stored = central.get(record.get('id') or '').get('record') or {}
        except BridgeError:
            stored = None
        if stored is not None:
            scope.require_record(stored, 'rfq_update_draft')
            scope.require_same_tenant(stored, record, 'rfq_update_draft')
        return central.save(record, revision, 'agent')

    # ---------- v18 gateway tools ----------
    @tool()
    def get_dashboard() -> dict:
        """Totals plus platform connection state."""
        require('get_dashboard')
        items = zscope().visible_drafts(central.list())
        return {'total': len(items), 'pending': sum(1 for i in items if i['status'] == 'pending_review'), 'approved': sum(1 for i in items if i['status'] == 'approved'), 'publish_connected': False, 'controls': gateway.controls()}

    @tool()
    def list_rfqs(platform: str = 'all', status: str = 'all', limit: int = 50) -> dict:
        """List drafts with optional platform/status filters."""
        require('list_rfqs')
        limit = max(1, min(int(limit), 200))
        scope = zscope()
        wanted = None if platform in ('all', '', None) else canonical_target(platform)
        if platform not in ('all', '', None):
            scope.require_target(platform, 'list_rfqs')
        items = [i for i in scope.visible_drafts(central.list())
                 if (wanted is None or record_target(i['record']) == wanted)
                 and (status == 'all' or i['status'] == status)]
        return {'items': items[:limit], 'total': len(items), 'scope': scope.describe()}

    @tool()
    def get_rfq(id: str) -> dict:
        """Read one draft."""
        require('get_rfq')
        item = central.get(id)
        zscope().require_record(item.get('record') or {}, 'get_rfq')
        return item

    @tool()
    def search_rfqs(query: str) -> dict:
        """Search by id, reference or title."""
        require('search_rfqs')
        needle = (query or '').strip().lower()
        if not needle:
            return {'items': []}
        found = [i for i in zscope().visible_drafts(central.list()) if needle in ' '.join([i['id'], str(i['record'].get('reporting', {}).get('reference') or ''), i['record'].get('title', {}).get('ar', ''), i['record'].get('title', {}).get('en', '')]).lower()]
        return {'items': found[:50], 'total': len(found)}

    @tool()
    def get_audit_logs(limit: int = 50) -> dict:
        """Recent audited operations."""
        client = require('get_audit_logs')
        scope = zscope()
        items = gateway.audit_logs(limit)
        if scope.restricted:
            items = [row for row in items if row.get('client') == client.get('id')]
        return {'items': items}

    @tool()
    def get_published_links() -> dict:
        """Only links a real connector returned; empty until one is configured."""
        require('get_published_links')
        links = [{'id': i['id'], 'platform': d['platformId'], 'url': d.get('url')} for i in zscope().visible_drafts(central.list()) for d in i.get('delivery', []) if d.get('published') and d.get('url')]
        return {'items': links, 'note': 'Empty means nothing was published; it is not an error.'}

    @tool()
    def get_platform_status() -> dict:
        """Connector state per platform; none are wired in this build."""
        require('get_platform_status')
        return {'connected': False, 'reason': 'no connector configured in this build'}

    # ------------------------------ RC.2-C restore tools (additive) ------------------------------
    # The engine holds no state; a fresh instance per call re-reads the live store instead of
    # trusting a cached plan, which is what makes "preview shows what execute does" true.
    def restore_engine():
        return Restore(store)

    def restore_denies_full(scope, mode):
        """A restricted credential may not pull every tenant's records in one batch."""
        if str(mode or 'full').strip().lower() in ('full', 'all') and scope.restricted:
            raise BridgeError(403, 'platform_denied: a full restore needs an all-platform '
                                   'grant, or a platform/date/individual selection')

    def restore_denies_targets(scope, plan, tool):
        denied = sorted(target for target in plan['platforms'] if not scope.allows(target))
        if denied:
            raise BridgeError(403, f'platform_denied: {tool} would write {", ".join(denied)}')

    @tool()
    def restore_preview(path: str, mode: str = 'full', platform: str = '',
                        date_from: str = '', date_to: str = '',
                        rfq_ids: list[str] | None = None,
                        update_existing: bool = False) -> dict:
        """Plan a restore from an archive without writing anything.

        Reports what would be created, updated and skipped per table, every conflict, and the
        suppliers/quotations/attachments each selected request depends on. Nothing is written:
        no journal row, no record, no blob.
        """
        require('restore_preview')
        scope = zscope()
        restore_denies_full(scope, mode)
        if platform:
            scope.require_target(platform, 'restore_preview')
        # RC.2 integration (additive): the owner's archive is the RC.2-A portable one. It is
        # verified and re-shaped for the engine in a throw-away directory; an archive already in
        # the engine's own intake layout is passed through untouched.
        with backup_intake.prepare(path, workdir=store.directory) as prepared:
            plan = restore_engine().preview(prepared.path, mode=mode, platform=platform or None,
                                            date_from=date_from or None,
                                            date_to=date_to or None, rfq_ids=rfq_ids,
                                            update_existing=update_existing)
        plan['archive']['source_sha256'] = prepared.source_sha256
        plan['archive']['converted'] = prepared.converted
        if prepared.converted:
            # What the adapter had to change, and what it could not carry, is part of the plan:
            # a restore that quietly loses a section is the failure mode this names.
            plan['intake'] = prepared.report
        restore_denies_targets(scope, plan, 'restore_preview')
        return plan

    @tool()
    def restore_apply(path: str, confirm: str, mode: str = 'full', platform: str = '',
                      date_from: str = '', date_to: str = '',
                      rfq_ids: list[str] | None = None,
                      update_existing: bool = False) -> dict:
        """Restore the selected rows of one archive in a single all-or-nothing batch.

        `confirm` must be the archive's own SHA-256: an archive is never restored because a
        caller asked politely. Restored records are stored pending review with no targets, no
        approval hash and no delivery, restored email is held, and no credential, secret,
        approval or kill-switch row is ever imported. When the owner gateway is authoritative
        it must also have approved this exact digest.
        """
        client = require('restore_apply')
        engine = restore_engine()
        # The artifact as the owner holds it: its digest is what the approval binds to and what
        # the caller must present as `confirm`, whether or not intake needs a derived view.
        summary = engine.inspect(path)
        scope = zscope()
        restore_denies_full(scope, mode)
        if platform:
            scope.require_target(platform, 'restore_apply')
        if owner_gateway.authoritative:
            approvals.consume(client, 'restore_apply', 'archive',
                              {'sha256': summary['sha256'], 'mode': str(mode or 'full'),
                               'platform': platform or '', 'update_existing':
                               bool(update_existing)},
                              exempt_owner=False)
        with backup_intake.prepare(path, workdir=store.directory) as prepared:
            confirmed = confirm
            if prepared.converted:
                # The engine knows only the intake view, so the owner's confirmation is checked
                # here against the archive they actually downloaded, and the derived digest is
                # what the engine is handed.
                wanted = str(confirm or '').strip().lower()
                if wanted not in (prepared.source_sha256, 'restore:' + prepared.source_sha256):
                    raise BridgeError(422, 'restore_confirmation_mismatch: the confirmation must '
                                           f'name this archive ({prepared.source_sha256})')
                confirmed = prepared.sha256
            result = engine.execute(prepared.path, confirm=confirmed, mode=mode,
                                    platform=platform or None, date_from=date_from or None,
                                    date_to=date_to or None, rfq_ids=rfq_ids,
                                    update_existing=update_existing,
                                    actor=(client or {}).get('id') or 'owner',
                                    allowed_targets=(None if not scope.restricted
                                                     else set(scope.targets)))
        result['archive']['source_sha256'] = prepared.source_sha256
        result['archive']['converted'] = prepared.converted
        if prepared.converted:
            result['intake'] = prepared.report
        return result

    def config():
        return dict(enabled=store.setting('enabled') == 'true', endpoint=endpoint,
                    authorization=owner_gateway.describe(),
                    agent_key_configured=bool(store.setting('agent_hash')), tools=TOOLS,
                    scopes=list(SCOPES), controls=gateway.controls(),
                    private_owner_file=str(private_file))

    def session_account(request):
        """The authenticated account behind this request, or a 401."""
        return authn.session(request.cookies.get(SESSION_COOKIE, ''))

    def owner(request):
        """Owner authority: the bootstrap cookie, or an active owner-role session.

        Both are server-verified. No role string supplied by a client is accepted here.
        """
        if store.owner_valid(request.cookies.get(COOKIE, '')):
            return True
        try:
            return session_account(request)['account']['role'] == 'owner'
        except BridgeError:
            return False

    async def body(request, keys, optional=()):
        if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
            raise BridgeError(422, 'application/json required')
        try:
            data = await request.json()
        except (ValueError, UnicodeError):
            raise BridgeError(422, 'Invalid JSON') from None
        allowed = set(keys) | set(optional)
        if not isinstance(data, dict) or not set(keys) <= set(data) or not set(data) <= allowed:
            raise BridgeError(422, 'Unknown or missing properties')
        return data

    def _email_ids(store):
        with store.tx() as db:
            return [row[0] for row in db.execute('SELECT id FROM emails ORDER BY created_at DESC LIMIT 200')]

    async def oauth_meta(request):
        return JSONResponse(oauth.authorization_server_metadata())

    async def oauth_resource(request):
        return JSONResponse(oauth.protected_resource_metadata())

    async def oauth_register(request):
        payload = await request.json()
        try:
            return JSONResponse(oauth.register(payload), status_code=201)
        except BridgeError as failure:
            return JSONResponse({'error': str(failure)}, status_code=failure.status)

    async def oauth_authorize(request):
        if not owner(request):
            return JSONResponse({'error': 'owner_consent_required',
                                 'detail': 'Open owner-access.html first, then approve the client.'}, status_code=401)
        query = request.query_params
        if query.get('response_type') != 'code':
            raise BridgeError(400, 'response_type must be code')
        if not gateway.controls()['enable_gateway'] or gateway.controls()['kill_switch']:
            raise BridgeError(503, 'Gateway disabled by the owner')
        try:
            location = oauth.authorize(
                query.get('client_id', ''), query.get('redirect_uri', ''), query.get('scope', ''),
                query.get('code_challenge', ''), query.get('state'), audience=f'{issuer}/mcp',
            )
        except BridgeError as failure:
            return JSONResponse({'error': str(failure)}, status_code=failure.status)
        return RedirectResponse(location, status_code=302)

    async def oauth_token(request):
        raw = await request.body()
        if request.headers.get('content-type', '').startswith('application/json'):
            form = json.loads(raw or b'{}')
        else:
            form = {key: values[-1] for key, values in parse_qs(raw.decode()).items()}
        try:
            return JSONResponse(oauth.token(form), headers={'Cache-Control': 'no-store'})
        except BridgeError as failure:
            return JSONResponse({'error': str(failure)}, status_code=failure.status)

    async def oauth_consent(request):
        """Return hop of the independent consent flow (browser, not the API).

        The Worker only sends a transaction it authenticated itself; this consumes that
        transaction exactly once and finishes the standard callback to the client.
        """
        query = request.query_params
        try:
            location = oauth.consent_callback(query.get('tx', ''), query.get('grant'),
                                              query.get('state'), query.get('error'),
                                              query.get('client'))
        except BridgeError as failure:
            return JSONResponse({'error': str(failure)}, status_code=failure.status)
        return RedirectResponse(location, status_code=303)

    async def oauth_revoke(request):
        raw = await request.body()
        if request.headers.get('content-type', '').startswith('application/json'):
            form = json.loads(raw or b'{}')
        else:
            form = {key: values[-1] for key, values in parse_qs(raw.decode()).items()}
        try:
            # OAuth 2.1 revocation: access tokens revoke themselves, refresh tokens revoke
            # their family. In authoritative mode the Worker performs and confirms it.
            return JSONResponse(oauth.revoke(form.get('token', ''),
                                             include_family=form.get('token_type_hint') == 'refresh_token'))
        except BridgeError as failure:
            return JSONResponse({'error': str(failure)}, status_code=failure.status)

    # ============================ RC.2.1 addition (begin) ==============================
    async def supplier_register(request, path):
        """`/api/ai/central/supplier/...` — the RFQ family's twin, over one register.

        Same authority as the RFQ routes beside it: the owner's own session (the transport
        already refused an unauthenticated call, and a POST without the exact Origin and
        `X-RFQ-Review: 1` never reaches this function). Same response shapes, same
        optimistic-concurrency rule, same review/dispatch semantics. The one difference is the
        category, which this side decides: a body cannot store an RFQ here, and a read cannot
        return one. Nothing is reimplemented - each branch is the RFQ branch's own call with the
        category pinned, so the two registers cannot drift apart.
        """
        query = request.query_params
        named = str(query.get('request_type') or '').strip().lower()
        if named and named != 'supplier_request':
            raise BridgeError(422, f'invalid_request_type: {named[:32]!r}; /central/supplier '
                                   f'serves the supplier_request register only')
        if path.endswith('/requests'):
            return JSONResponse(backup_api.filter_drafts(
                central.list(),
                query=query.get('q'), platform=query.get('platform'),
                limit=query.get('limit'), offset=query.get('offset'),
                status=query.get('status'), sector=query.get('sector'),
                from_date=query.get('from'), to_date=query.get('to'),
                collection=query.get('collection'), request_type='supplier_request'))
        if path.endswith('/events'):
            # The dashboard polls the events twin beside the register list; without it the
            # 404 fails the page's paired Promise.all and no server row is ever imported.
            # Only events of records in this register are answered here.
            kinds = {item.get('id'): record_type(item.get('record') or {})
                     for item in central.list() if isinstance(item, dict)}
            return JSONResponse({'items': [event for event in central.events()
                                           if kinds.get(event.get('id')) == 'supplier_request']})
        if '/history/' in path:
            ident = request.path_params['id']
            # The history of a record the supplier path does not own is refused here, not
            # silently answered: a caller addresses one register per route.
            _require_type(central.get(ident), 'supplier_request', 'supplier_history')
            return JSONResponse({'items': central.history(ident)})
        if path.endswith('/draft'):
            data = await body(request, ['record', 'revision'])
            record, revision = data['record'], data['revision']
            if not isinstance(record, dict) or not record:
                raise BridgeError(422, 'invalid_request: record must be an object')
            if type(revision) is not int or revision < 0:
                raise BridgeError(422, 'invalid_revision: revision must be a nonnegative integer')
            if revision != 0:
                # An edit keeps the record it edits: the stored category decides, so an id that
                # names an RFQ is refused rather than converted.
                _require_type(central.get(str(record.get('id') or '')), 'supplier_request',
                              'save the supplier request')
            # Forced, not merged: the category belongs to the route, so a record cannot be
            # created as an RFQ here, nor this one turned into an RFQ by a later edit.
            return JSONResponse(central.save({**record, 'request_type': 'supplier_request'},
                                             revision, 'owner'))
        if path.endswith('/review'):
            data = await body(request, ['items', 'targets', 'decision'])
            items = data['items']
            for spec in items if isinstance(items, list) else []:
                if isinstance(spec, dict) and isinstance(spec.get('id'), str) and spec['id']:
                    _require_type(central.get(spec['id']), 'supplier_request', 'review')
            return JSONResponse({'items': central.review(items, data['targets'],
                                                          data['decision'])})
        if path.endswith('/dispatch'):
            data = await body(request, ['id', 'revision'])
            ident = str(data['id'])
            _require_type(central.get(ident), 'supplier_request', 'dispatch')
            return JSONResponse(central.dispatch(ident, data['revision']))
        raise BridgeError(404, 'Unknown central supplier operation')
    # ============================= RC.2.1 addition (end) ===============================

    async def api(request):
        try:
            path = request.url.path
            if path == '/api/ai/status':
                return JSONResponse(dict(service='rfq-ai-bridge', enabled=store.setting('enabled') == 'true', authenticated=owner(request), endpoint=endpoint, publish_connected=False, central_api_version=19, ui_origin=ui_origin, kill_switch=gateway.controls()['kill_switch'], authorization=owner_gateway.describe()))
            if path == '/api/ai/bootstrap':
                token = store.consume_bootstrap(request.query_params.get('code', ''))
                response = RedirectResponse(ui_origin + '/rfq?view=ai', status_code=303)
                # Secure when the process is configured for TLS (RFQ_COOKIE_SECURE=1); a
                # hardcoded False left the owner session cookie readable over plain http.
                response.set_cookie(COOKIE, token, httponly=True, samesite='strict',
                                    secure=authn.cookie_secure, max_age=43200, path='/api/ai')
                return response
            # RC.2-F: an owner session's approval, filed for the console's service identity.
            # It is checked before the service branch on purpose: the credential that needs an
            # approval must never be able to present itself as the one granting it.
            if path == '/api/ai/owner/approvals':
                if request.method != 'POST':
                    raise BridgeError(405, 'method_not_allowed: an approval is filed with POST')
                return owner_approval(request)
            # RC.2 integration (additive): a request that presents the Owner Gateway's
            # service credential is a server-to-server console call. It is resolved *before*
            # the origin/review block below, because that block protects cookie-authenticated
            # mutations and this request carries no cookie. An unverified key is refused here
            # and never falls through to the owner session: one request never has two
            # authorities.
            service = backup_api.service_client(request)
            if service is not None:
                route = backup_api.match(request.method, path)
                if route is None:
                    raise BridgeError(404, f'not_found: no owner service route for {path}')
                name, params = route
                data = None
                # RC.2-E: a POST may legitimately carry nothing (`.../hold` is the whole
                # request), so an empty body is `{}` and a non-empty one must still be JSON.
                # RC.2-F: a DELETE may carry a body too (`reassign_to` on a sector deletion),
                # so it is read exactly like a POST: empty is `{}`, anything else must be JSON.
                if request.method in ('POST', 'PATCH', 'DELETE'):
                    raw = await request.body()
                    if raw:
                        if (request.headers.get('content-type', '').split(';')[0].strip().lower()
                                != 'application/json'):
                            raise BridgeError(422, 'application/json required')
                        try:
                            data = json.loads(raw)
                        except (ValueError, UnicodeError):
                            raise BridgeError(422, 'Invalid JSON') from None
                    else:
                        data = {}
                current_marker = CURRENT.set(service)
                service_marker = SERVICE.set(service)
                try:
                    try:
                        status_code, payload = service_api.dispatch(name, params, data,
                                                                   request.query_params)
                    except BridgeError as failure:
                        # RC.2-F: a 428 that the dashboard can actually act on. The body names
                        # the tool, the target, the exact params and the digest this bridge
                        # computed, so the console's "approve" files the same operation - not a
                        # paraphrase of it. Every other refusal is re-raised untouched.
                        requirement = approval_requirement(name, params, data, failure)
                        if requirement is None:
                            raise
                        status_code, payload = 428, requirement
                finally:
                    SERVICE.reset(service_marker)
                    CURRENT.reset(current_marker)
                return JSONResponse(payload, status_code=status_code,
                                    headers={'Cache-Control': 'no-store'})
            # RC.2-E: signed single-use links to bytes this bridge already holds. The link is
            # the whole authority (it was minted only after scope, platform and approval were
            # checked) and it is redeemed before the owner-session gate below, because the
            # browser that opens it carries no cookie and the Owner Gateway is not a data path.
            if path.startswith('/api/ai/downloads/'):
                return await download_link(request)
            if path.startswith('/api/ai/backups'):
                # The console's backup routes have exactly one authority. Without it the path
                # is not handled at all - it must not fall through to the generic proposal
                # handler (which would look the id up in the wrong store).
                raise BridgeError(403, 'owner_service_credential_required: /api/ai/backups is '
                                       'called by the Owner Gateway with x-owner-service-key')
            bearer = request.headers.get('authorization', '').startswith('Bearer ')
            transfer = path in ('/api/ai/attachments/tickets', '/api/ai/attachments/upload',
                                '/api/ai/approvals')
            if (request.method in ('POST', 'PATCH') and not path.startswith('/api/ai/oauth/')
                    and not (transfer and bearer)):
                # Exact Origin plus a custom header: a cross-site form cannot send either, so
                # login and session mutations are CSRF-resistant at the transport level.
                # The OAuth protocol endpoints are exempt because their callers are MCP clients,
                # not this UI: they carry no ambient cookie authority, and are protected by
                # PKCE, single-use codes and the owner-consent step instead. The binary transfer
                # routes are exempt for the same reason - they authenticate the bearer credential
                # themselves and re-check record/platform authority before touching a file.
                if request.headers.get('origin') != ui_origin or request.headers.get('x-rfq-review') != '1':
                    raise BridgeError(403, 'Owner Origin and review header required')
            if path == '/api/ai/auth/login':
                data = await body(request, ['email', 'password'])
                address = request.client.host if request.client else ''
                result = authn.login(data['email'], data['password'], address,
                                     request.headers.get('user-agent', ''))
                response = JSONResponse({'account': result['account'], 'csrf': result['csrf'],
                                         'expires_at': result['expires_at']})
                response.set_cookie(SESSION_COOKIE, result['token'], httponly=True,
                                    samesite='strict', secure=authn.cookie_secure,
                                    max_age=int(result['expires_at'] - time.time()), path='/api/ai')
                return response
            if path == '/api/ai/auth/activate':
                data = await body(request, ['code', 'password'])
                return JSONResponse(authn.activate(data['code'], data['password']))
            if path == '/api/ai/auth/session':
                session = session_account(request)
                token = request.cookies.get(SESSION_COOKIE, '')
                return JSONResponse({'account': session['account'], 'csrf': authn.csrf_for(token)})
            if path == '/api/ai/auth/logout':
                await body(request, [])
                token = request.cookies.get(SESSION_COOKIE, '')
                revoked = authn.logout(token)
                response = JSONResponse(revoked)
                response.delete_cookie(SESSION_COOKIE, path='/api/ai')
                return response
            if path == '/api/ai/auth/password':
                data = await body(request, ['current', 'password'])
                session = session_account(request)
                authn.change_password(session['account']['id'], data['current'], data['password'],
                                      keep_token_hash=session_digest(request.cookies.get(SESSION_COOKIE, '')))
                return JSONResponse({'changed': True})
            if path == '/api/ai/approvals':
                if request.method == 'GET':
                    if not owner(request):
                        raise BridgeError(401, 'owner session required')
                    return JSONResponse({'items': approvals.pending()})
                data = await body(request, ['tool', 'target', 'params', 'reason'])
                tool = str(data['tool'])
                if tool not in SENSITIVE_OPERATIONS:
                    raise BridgeError(422, f'not_a_sensitive_operation: {tool}')
                # Sensitive tools do not all have a scope of their own; request the approval
                # under the scope that the operation itself requires.
                # Asking for an approval is its own operation: the sensitive tool's scope is
                # enforced when it actually runs, not when the request is filed.
                client, _is_owner = transfer_client(request, 'request_approval')
                if _is_owner:
                    raise BridgeError(403, 'a client credential must request its own approval')
                # The bridge builds the payload itself: an approval always names the operation as
                # it will actually be executed, never what the caller claims it will be.
                target = str(data['target'])
                builders = {
                    'send_email': lambda: email_payload(target),
                    'send_rfq_email': lambda: email_payload(target),
                    'resume_email_sending': lambda: email_payload(target),
                    'publish_rfq': lambda: publish_payload(_stored_record(target), 'publish'),
                    'unpublish_rfq': lambda: publish_payload(_stored_record(target), 'unpublish'),
                    # RC.2.1: the supplier names normalise to the intent the executor will
                    # recompute, through the same table the console's own route uses - so the
                    # approval filed here and the operation that spends it cannot disagree.
                    'supplier_request_publish': lambda: approval_params()[
                        'supplier_request_publish']({}, target)[1],
                    'supplier_request_unpublish': lambda: approval_params()[
                        'supplier_request_unpublish']({}, target)[1],
                }
                if tool in builders:
                    data['params'] = builders[tool]()
                if tool == 'backup_create':
                    # RC.2-B addition: the approval must cover exactly the job that will be
                    # created, normalised the same way backup_create normalises it. The kind and
                    # the range are part of that binding: an approval for a full copy is not an
                    # approval for an incremental of it.
                    provided = data.get('params') or {}
                    data['params'] = _backup_request(
                        provided.get('platforms'), provided.get('attachments', True),
                        provided.get('kind'), provided.get('date_field'),
                        provided.get('preset'), provided.get('date_from'),
                        provided.get('date_to'), provided.get('parent_id'))
                return JSONResponse(approvals.request(client['id'], tool, str(data['target']),
                                                      data.get('params') or {}, data.get('reason') or ''))
            if path.startswith('/api/ai/approvals/') and path.endswith('/decision'):
                if not owner(request):
                    raise BridgeError(401, 'owner session required')
                data = await body(request, ['decision'])
                decision = str(data['decision']).lower()
                if decision not in ('approve', 'reject'):
                    raise BridgeError(422, 'decision must be approve or reject')
                return JSONResponse(approvals.decide(request.path_params['id'], decision == 'approve',
                                                     owner='owner-ui'))
            # Binary transfer routes authenticate the credential themselves (bearer, or an
            # owner session with the CSRF header), so they are not behind the console gate.
            if not owner(request) and not (request.method == 'DELETE'
                                           and path.startswith('/api/ai/attachments/blob/')):
                raise BridgeError(401, 'Owner session required')
            if path == '/api/ai/accounts':
                if request.method == 'POST':
                    data = await body(request, ['email', 'name', 'role'])
                    return JSONResponse(authn.create_account(data['email'], data['name'], data['role']))
                return JSONResponse({'items': authn.accounts(), 'roles': list(('owner', 'admin', 'member'))})
            if path.startswith('/api/ai/accounts/'):
                ident = request.path_params['id']
                action = path.rsplit('/', 1)[-1]
                await body(request, [])
                if action == 'activate':
                    return JSONResponse(authn.reissue_activation(ident))
                if action in ('disable', 'enable'):
                    return JSONResponse(authn.set_status(ident, 'disabled' if action == 'disable' else 'active'))
                raise BridgeError(404, 'Unknown account action')
            if path.startswith('/api/ai/central/'):
                if path.startswith('/api/ai/central/supplier/'):
                    # RC.2.1: the supplier register's own twin family. It is checked first so
                    # that `.../supplier/requests` is answered by its own branch and never by
                    # the RFQ listing below.
                    return await supplier_register(request, path)
                if path.endswith('/requests'):
                    # RC.2-E: `?q=`, `?platform=` and `?limit=` mean the same thing here as they
                    # do for the service credential - one shared filter, not two behaviours.
                    # RC.2.1: and the family is the RFQ register, so a row of the other category
                    # never appears here unless the caller asks for the shared view by name.
                    return JSONResponse(backup_api.filter_drafts(central.list(),
                        query=request.query_params.get('q'),
                        platform=request.query_params.get('platform'),
                        limit=request.query_params.get('limit'),
                        offset=request.query_params.get('offset'),
                        status=request.query_params.get('status'),
                        sector=request.query_params.get('sector'),
                        from_date=request.query_params.get('from'),
                        to_date=request.query_params.get('to'),
                        collection=request.query_params.get('collection'),
                        request_type=rfq_register(request.query_params.get('request_type'))))
                if path.endswith('/events'):return JSONResponse({'items':central.events()})
                if '/history/' in path:return JSONResponse({'items':central.history(request.path_params['id'])})
                if path.endswith('/draft'):
                    data=await body(request,['record','revision'])
                    if data['revision']==0 and record_type(data['record'] or {})!='rfq':
                        # RC.2.1: the supplier register has its own twin route, so an RFQ
                        # create cannot be used to store one (nor can the reverse).
                        raise BridgeError(422, "record_type_mismatch: /central/draft creates rfq "
                                               "records; use /central/supplier/draft for a "
                                               f"{record_type(data['record'] or {})}")
                    return JSONResponse(central.save(data['record'],data['revision'],'owner'))
                if path.endswith('/review'):
                    data=await body(request,['items','targets','decision']);return JSONResponse({'items':central.review(data['items'],data['targets'],data['decision'])})
                if path.endswith('/dispatch'):
                    data=await body(request,['id','revision']);return JSONResponse(central.dispatch(data['id'],data['revision']))
                raise BridgeError(404,'Unknown central operation')
            if path == '/api/ai/emails':
                if request.method == 'POST':
                    data = await body(request, ['rfq_id', 'subject', 'body', 'recipients'],
                                      optional=('cc', 'bcc'))
                    return JSONResponse(mailer.create('mail-' + __import__('secrets').token_hex(6), data['rfq_id'], data['subject'], data['body'], data['recipients'], data.get('cc') or [], data.get('bcc') or []))
                return JSONResponse({'items': [mailer.get(row) for row in _email_ids(store)]})
            if path.startswith('/api/ai/emails/'):
                ident = request.path_params['id']
                if path.endswith('/send'):
                    await body(request, [])
                    return JSONResponse(mailer.send(ident))
                if request.method == 'POST':
                    action = path.rsplit('/', 1)[-1]
                    mapping = {'submit': 'pending_approval', 'approve': 'approved', 'hold': 'held', 'queue': 'queued', 'cancel': 'cancelled', 'deliver': 'delivered'}
                    if action not in mapping:
                        raise BridgeError(404, 'Unknown email action')
                    await body(request, [])
                    return JSONResponse(mailer.transition(ident, mapping[action]))
                return JSONResponse(mailer.get(ident))
            if path.startswith('/api/ai/connectors/'):
                parts = path.strip('/').split('/')
                platform_id = parts[3]
                if len(parts) == 4:
                    return JSONResponse({'items': [row for row in connectors.history() if row['platform'] == platform_id]})
                op = parts[4]
                if op not in connectors.OPS:
                    raise BridgeError(404, 'Unknown connector operation')
                try:
                    return JSONResponse(connectors.run(platform_id, op, {}))
                except Unavailable as failure:
                    return JSONResponse({'error': 'integration_unavailable', 'code': failure.code,
                                         'platform': platform_id, 'operation': op}, status_code=503)
            if path == '/api/ai/suppliers':
                if request.method == 'POST':
                    data = await body(request, ['id', 'name', 'country', 'sectors', 'categories'],
                                      optional=['platform', 'visibility'])
                    return JSONResponse(directory.add_supplier(
                        data['id'], data['name'], data['country'], data['sectors'], data['categories'],
                        platform=(data.get('platform') or None),
                        visibility=(data.get('visibility') or 'private')))
                return JSONResponse({'items': directory.suppliers(request.query_params.get('q'),
                                                                 allowed_platforms(request))})
            if path.startswith('/api/ai/suppliers/') and path.endswith('/contacts'):
                ident = request.path_params['id']
                record = directory.supplier(ident, allowed_platforms(request))
                if request.method == 'GET':
                    return JSONResponse({'items': directory.contacts(ident, allowed_platforms(request))})
                data = await body(request, ['email', 'name', 'phone'])
                if allowed_platforms(request) is not None and record['visibility'] == 'shared':
                    # A shared public entry must not accumulate private contacts.
                    raise BridgeError(403, 'contacts_are_private')
                return JSONResponse(directory.add_contact(ident, data['email'], data['name'],
                                                          data['phone']))
            if path.startswith('/api/ai/suppliers/') and path.endswith('/visibility'):
                if not owner(request):
                    raise BridgeError(401, 'owner session required')
                data = await body(request, ['visibility'], optional=['platform'])
                return JSONResponse(directory.set_classification(
                    request.path_params['id'], data['visibility'], data.get('platform') or None))
            if path.startswith('/api/ai/suppliers/'):
                return JSONResponse(directory.supplier(request.path_params['id'],
                                                       allowed_platforms(request)))
            if path == '/api/ai/dispatches':
                data = await body(request, ['rfq_id', 'supplier_ids'])
                return JSONResponse(directory.dispatch(data['rfq_id'], data['supplier_ids']))
            if path == '/api/ai/quotations':
                if request.method == 'POST':
                    data = await body(request, ['id', 'rfq_id', 'supplier_id', 'status', 'amount', 'currency', 'attachments'])
                    return JSONResponse(directory.add_quotation(data['id'], data['rfq_id'], data['supplier_id'], data['status'], data['amount'], data['currency'], data['attachments']))
                return JSONResponse({'items': directory.quotations(request.query_params.get('rfq', ''))})
            if path == '/api/ai/counts':
                return JSONResponse(directory.counts(request.query_params.get('rfq', '')))
            if path == '/api/ai/platforms':
                if request.method == 'POST':
                    data = await body(request, ['id', 'name', 'api_base', 'auth_method', 'capabilities', 'site_url'])
                    return JSONResponse(platforms.add(data['id'], data['name'], data['api_base'], data['auth_method'], data['capabilities'], data['site_url']))
                return JSONResponse({'items': platforms.list()})
            if path.startswith('/api/ai/platforms/'):
                ident = request.path_params['id']
                if path.endswith('/enable'):
                    data = await body(request, ['enabled'])
                    return JSONResponse(platforms.set_enabled(ident, data['enabled']))
                if path.endswith('/test'):
                    await body(request, [])
                    return JSONResponse(platforms.test(ident))
                return JSONResponse(platforms.get(ident))
            if path == '/api/ai/recovery':
                if request.query_params.get('redeem'):
                    data = await body(request, ['code'])
                    return JSONResponse(gateway.redeem_recovery(data['code']))
                await body(request, [])
                return JSONResponse(gateway.create_recovery_code())
            if path == '/api/ai/usage':
                return JSONResponse({'items': gateway.usage(), 'kinds': list(KINDS)})
            if path == '/api/ai/clients':
                if request.method == 'POST':
                    data = await body(request, ['name', 'scopes', 'platforms', 'expires_in_hours',
                                                'kind', 'rate_limit'], optional=['platform_mode'])
                    return JSONResponse(gateway.create_client(data['name'], data['scopes'], data['platforms'],
                                                              data['expires_in_hours'], data['kind'],
                                                              data['rate_limit'], data.get('platform_mode')))
                return JSONResponse({'items': gateway.clients(), 'scopes': list(SCOPES),
                                     'kinds': list(KINDS), 'platform_modes': list(PLATFORM_MODES)})
            if path.startswith('/api/ai/clients/'):
                ident = request.path_params['id']
                if path.endswith('/rotate'):
                    await body(request, [])
                    return JSONResponse(gateway.rotate_client(ident))
                if path.endswith('/revoke'):
                    await body(request, [])
                    return JSONResponse(gateway.revoke_client(ident))
                if path.endswith('/enable'):
                    data = await body(request, ['enabled'])
                    return JSONResponse(gateway.set_client_enabled(ident, data['enabled']))
                if path.endswith('/platforms'):
                    data = await body(request, ['platform_mode'], optional=['platforms'])
                    return JSONResponse(gateway.set_client_platform_mode(
                        ident, data['platform_mode'], data.get('platforms', [])))
                raise BridgeError(404, 'Unknown client operation')
            if path == '/api/ai/controls':
                if request.method == 'POST':
                    data = await body(request, ['key', 'value'])
                    return JSONResponse(gateway.set_control(data['key'], data['value']))
                return JSONResponse({'controls': gateway.controls()})
            if path == '/api/ai/audit':
                return JSONResponse({'items': gateway.audit_logs(request.query_params.get('limit', 200))})
            if path == '/api/ai/openapi':
                return JSONResponse({'openapi': '3.1.0', 'info': {'title': 'RFQ Desk owner gateway', 'version': '18.0.0'},
                                     'servers': [{'url': endpoint.replace('/mcp', '')}],
                                     'paths': {route: {'summary': route} for route in ['/api/ai/status', '/api/ai/central/requests', '/api/ai/central/draft', '/api/ai/central/review', '/api/ai/central/dispatch', '/api/ai/clients', '/api/ai/controls', '/api/ai/audit']},
                                     'x-mcp-tools': TOOLS, 'x-scopes': list(SCOPES),
                                     'x-platform-targets': sorted(PLATFORMS),
                                     # Where the owner administers authoritative credentials.
                                     # The Owner Master is entered there, never in this UI.
                                     'x-owner-console-url': owner_gateway.url if owner_gateway.authoritative else '',
                                     'x-platform-modes': list(PLATFORM_MODES)})
            if path == '/api/ai/config':
                if request.method == 'POST':
                    data = await body(request, ['enabled'])
                    if type(data['enabled']) is not bool:
                        raise BridgeError(422, 'enabled must be boolean')
                    store.set_setting('enabled', 'true' if data['enabled'] else 'false')
                return JSONResponse(config())
            if path == '/api/ai/agent-key':
                await body(request, [])
                return JSONResponse(dict(token=store.rotate_key(), endpoint=endpoint))
            if path == '/api/ai/attachments/tickets':
                client, is_owner = transfer_client(request, 'upload_attachment')
                data = await body(request, ['rfq_id', 'language', 'slot', 'name', 'size',
                                            'content_type'])
                record = (central.get(data['rfq_id']).get('record') or {})
                if not record:
                    raise BridgeError(404, 'unknown_rfq')
                if not is_owner:
                    transfer_authorize(client, 'upload_attachment', record)
                return JSONResponse(transfers.issue(client['id'], data['rfq_id'], data['language'],
                                                   data['slot'], data['name'],
                                                   data.get('content_type') or 'application/octet-stream',
                                                   data['size']))
            if path == '/api/ai/attachments/upload':
                client, is_owner = transfer_client(request, 'upload_attachment')
                header = request.headers.get('x-rfq-ticket', '')
                if not header:
                    raise BridgeError(403, 'transfer_ticket_required')
                ticket = transfers.consume(header, client['id'])
                record = (central.get(ticket['rfq_id']).get('record') or {})
                if not record:
                    raise BridgeError(404, 'unknown_rfq')
                if not is_owner:
                    transfer_authorize(client, 'upload_attachment', record)

                async def confirm():
                    again, still_owner = transfer_client(request, 'upload_attachment')
                    current = (central.get(ticket['rfq_id']).get('record') or {})
                    if not current:
                        raise BridgeError(404, 'unknown_rfq')
                    if not still_owner:
                        transfer_authorize(again, 'upload_attachment', current)

                result = await transfers.receive(request, ticket, client['id'],
                                                 request.headers.get('x-rfq-sha256') or None,
                                                 confirm=confirm)
                return JSONResponse(result, status_code=201)
            if path.startswith('/api/ai/attachments/blob/') and request.method == 'DELETE':
                client, is_owner = transfer_client(request, 'delete_attachment')
                params = request.path_params
                record = (central.get(params['rfq']).get('record') or {})
                if not record:
                    raise BridgeError(404, 'unknown_rfq')
                if not is_owner:
                    transfer_authorize(client, 'delete_attachment', record)
                    # Deleting stored bytes is destructive: a client needs a single-use owner
                    # approval bound to this record, while the owner acting in their own
                    # console does not.
                    approvals.consume(client, 'delete_attachment', params['rfq'],
                                      attachment_approval_params(params['rfq'], params['language'],
                                                                 int(params['slot'])))
                removed = attachments_store.get(params['rfq'], params['language'], int(params['slot']))
                attachments_store.delete(params['rfq'], params['language'], int(params['slot']))
                gateway.audit(client['id'], 'attachment_delete', 'attachments.delete', True,
                              f"{params['rfq']}:{params['slot']}:{removed['sha256'][:12]}")
                return JSONResponse({'deleted': True, 'slot': int(params['slot']),
                                     'sha256': removed['sha256']})
            if path.startswith('/api/ai/attachments/blob/'):
                client, is_owner = transfer_client(request, 'download_attachment', csrf=False)
                params = request.path_params
                record = (central.get(params['rfq']).get('record') or {})
                if not record:
                    raise BridgeError(404, 'unknown_rfq')
                if not is_owner:
                    transfer_authorize(client, 'download_attachment', record)
                meta = attachments_store.get(params['rfq'], params['language'], int(params['slot']))
                path_on_disk = attachments_store.blob_path(meta)
                gateway.audit(client['id'], 'attachment_download', 'attachments.read', True,
                              f"{params['rfq']}:{params['slot']}:{meta['size']} bytes")
                return FileResponse(path_on_disk, media_type=meta['type'] or 'application/octet-stream',
                                    headers={'Content-Disposition':
                                             f"attachment; filename*=UTF-8''{quote(meta['name'])}",
                                             'X-RFQ-SHA256': meta['sha256'],
                                             'Cache-Control': 'no-store'})
            # RC.2-E: the console's service paths, reached *without* the service credential.
            # They are not owner-session routes, and falling through to the legacy proposal
            # handler below would answer 500 for a path parameter it does not have; name the
            # authority instead, exactly as the backup routes already do.
            for prefix in ('/api/ai/rfqs/', '/api/ai/export/', '/api/ai/sectors',
                           '/api/ai/attachments/', '/api/ai/downloads/'):
                if path.startswith(prefix):
                    raise BridgeError(403, 'owner_service_credential_required: this path is '
                                           'called by the Owner Gateway with '
                                           'x-owner-service-key')
            if path == '/api/ai/proposals':
                return JSONResponse({'items': store.list()})
            ident = request.path_params['id']
            if path.endswith('/review'):
                data = await body(request, ['revision', 'decision', 'reason'])
                return JSONResponse(store.review(ident, data['revision'], data['decision'], data['reason']))
            if request.method == 'PATCH':
                data = await body(request, ['revision', 'data'])
                return JSONResponse(store.update(ident, data['revision'], data['data'], 'owner'))
            return JSONResponse(store.get(ident))
        except BridgeError as exc:
            headers = {'Cache-Control': 'no-store'}
            payload = {'error': str(exc)}
            if exc.status == 429:
                # Structured throttling: a retry hint in both the body and the header.
                payload.update({'retry_after': exc.retry_after, 'limit': exc.limit,
                                'window': exc.window, 'retryable': True})
                if exc.retry_after:
                    headers['Retry-After'] = str(exc.retry_after)
            return JSONResponse(payload, status_code=exc.status, headers=headers)

    # ======================================================================================
    # RC.2-B addition — GET /backup/download?t=<token>.
    # The bytes are streamed by this process from its own archive directory. The Owner Gateway
    # authorises operations; it is not a proxy for database copies, so nothing here forwards.
    # The token names the client it was issued to, so a leaked link is useless to anyone else,
    # and it is spent on first use.
    # ======================================================================================
    async def download_link(request):
        """GET /api/ai/downloads/{kind}?t=<token> — bytes this bridge serves from its own store.

        The token names the file and the digest it must still match, so a rebuilt workbook or a
        replaced attachment is refused (409) instead of served as if it were the approved one,
        and it is spent on first use (410 on replay). No file is ever proxied through the
        Owner Gateway: the console mints the link, the browser redeems it here.
        """
        kind = request.url.path.rstrip('/').rsplit('/', 1)[-1]
        try:
            claims = download_links.redeem(request.query_params.get('t'), kind)
            if kind == 'attachment':
                rfq_id = str(claims.get('r') or '')
                language = str(claims.get('l') or '')
                slot = int(claims.get('s') or 0)
                meta = attachments_store.get(rfq_id, language, slot)
                if not hmac.compare_digest(str(meta['sha256']), str(claims.get('d') or '')):
                    raise BridgeError(409, 'attachment_changed: the stored bytes are not the '
                                           'ones this link was issued for')
                path_on_disk = attachments_store.blob_path(meta)
                gateway.audit(backup_api.SERVICE_ID, 'attachment_download', 'attachments.read',
                              True, f'{rfq_id}:{slot}: {meta["size"]} bytes, sha256 '
                                    f'{meta["sha256"][:12]}')
                return FileResponse(path_on_disk,
                                    media_type=meta['type'] or 'application/octet-stream',
                                    headers={'X-RFQ-SHA256': meta['sha256'],
                                             'Cache-Control': 'no-store'})
            if kind == 'excel':
                name = str(claims.get('f') or '')
                if not name or Path(name).name != name:
                    raise BridgeError(403, 'invalid_link: this link names no workbook on this '
                                           'bridge')
                path_on_disk = store.directory / 'exports' / name
                if not path_on_disk.is_file():
                    raise BridgeError(410, 'export_expired: the workbook is no longer on this '
                                           'bridge')
                digest = hashlib.sha256(path_on_disk.read_bytes()).hexdigest()
                if not hmac.compare_digest(digest, str(claims.get('d') or '')):
                    raise BridgeError(409, 'export_changed: the workbook was rebuilt after this '
                                           'link was issued; export again')
                gateway.audit(backup_api.SERVICE_ID, 'data_export_download', 'data.export', True,
                              f'{name}: {path_on_disk.stat().st_size} bytes, sha256 {digest[:12]}')
                return FileResponse(path_on_disk, media_type=(
                    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
                    headers={'X-RFQ-SHA256': digest, 'Cache-Control': 'no-store',
                             'Content-Disposition': (
                                 f"attachment; filename*=UTF-8''{quote(name)}")})
            raise BridgeError(404, f'not_found: {kind!r} is not a kind this bridge serves')
        except BridgeError as failure:
            return JSONResponse({'error': str(failure)}, status_code=failure.status,
                                headers={'Cache-Control': 'no-store'})

    async def backup_download(request):
        try:
            token = request.query_params.get('t') or ''
            if request.headers.get('authorization', '').startswith('Bearer '):
                client = bearer_client(request, 'backup_download_link')
            else:
                # RC.2 integration (additive): the owner console opens this link in a browser,
                # which cannot attach a bearer credential. A token issued to the console's
                # service identity is redeemed on its own signature, expiry and single use;
                # any other token is still refused by the client check inside `redeem`, so a
                # link issued to an MCP client keeps the binding it was issued with.
                client = {'id': backup_api.SERVICE_ID, 'scopes': ['backup.download'],
                          'platforms': [], 'platform_mode': 'none'}
            job = backup_jobs.redeem(token, client.get('id') or '')
            path = Path(job['archive'] or '')
            result = job.get('result') or {}
            digest = str(result.get('sha256') or '')
            try:
                handle = open(path, 'rb')
            except OSError:
                raise BridgeError(410, 'archive_expired: the archive is no longer on this server')
            size = int(result.get('bytes') or 0) or path.stat().st_size
            gateway.audit(client['id'], 'backup_download', 'backup.download', True,
                          f"{job['id']}: {size} bytes, sha256 {digest[:12]}")

            async def stream():
                # The download window is held for the whole transfer, so the retention pass
                # cannot unlink the file underneath the reader.
                with backup_jobs.download_window(job['id']):
                    try:
                        while True:
                            block = handle.read(256 * 1024)
                            if not block:
                                break
                            yield block
                    finally:
                        handle.close()

            return StreamingResponse(stream(), media_type='application/zip', headers={
                'Content-Disposition': f"attachment; filename*=UTF-8''{quote(path.name)}",
                'Content-Length': str(size), 'X-RFQ-SHA256': digest, 'Cache-Control': 'no-store'})
        except BridgeError as failure:
            payload = {'error': str(failure)}
            headers = {'Cache-Control': 'no-store'}
            if failure.status == 429:
                payload.update({'retry_after': failure.retry_after, 'retryable': True})
                if failure.retry_after:
                    headers['Retry-After'] = str(failure.retry_after)
            return JSONResponse(payload, status_code=failure.status, headers=headers)

    sdk_app = server.streamable_http_app(stateless_http=True, json_response=True, max_request_body_size=LIMIT, host='127.0.0.1')
    sdk_app.routes.extend([
        Route('/backup/download', backup_download, methods=['GET']),  # RC.2-B signed download
        # RC.2 integration: the JSON surface the owner console calls with the service
        # credential. Same handler as every other /api/ai route; the paths are explicit so
        # Starlette routes them and `backup_api` decides the verb and the arguments.
        Route('/api/ai/backups', api, methods=['GET', 'POST']),
        Route('/api/ai/backups/{id}/restore/preview', api, methods=['POST']),
        Route('/api/ai/backups/{id}/restore', api, methods=['POST']),
        Route('/api/ai/backups/{id}/cancel', api, methods=['POST']),
        Route('/api/ai/backups/{id}/verify', api, methods=['POST']),
        Route('/api/ai/backups/{id}/download', api, methods=['POST']),
        Route('/api/ai/backups/{id}', api, methods=['GET']),
        Route('/api/ai/status', api, methods=['GET']),
        Route('/api/ai/central/requests',api,methods=['GET']),
        # RC.2.1: the supplier register's own paths, beside the RFQ ones. Each family is
        # registered explicitly so neither can be answered by the other's route - before this,
        # `/api/ai/central/supplier/requests` was a Starlette 404 while the dashboard was
        # already calling it, and the register read as empty.
        Route('/api/ai/central/supplier/events', api, methods=['GET']),
        Route('/api/ai/central/supplier/requests', api, methods=['GET']),
        Route('/api/ai/central/supplier/draft', api, methods=['POST']),
        Route('/api/ai/central/supplier/review', api, methods=['POST']),
        Route('/api/ai/central/supplier/dispatch', api, methods=['POST']),
        Route('/api/ai/central/supplier/history/{id}', api, methods=['GET']),
        # RC.2.1: the service-credential family the Owner Gateway console probes and then uses
        # (`GET /api/ai/supplier-requests` is that probe). The verb and the arguments are
        # decided by `backup_api._ROUTES`, like every other service path here.
        Route('/api/ai/supplier-requests', api, methods=['GET', 'POST']),
        Route('/api/ai/supplier-requests/{id}', api, methods=['GET', 'PATCH', 'DELETE']),
        Route('/api/ai/supplier-requests/{id}/{action}', api, methods=['POST']),
        # RC.2-F: the detail route a dashboard opens a row with, and the owner-approval route.
        # Both are listed before the `{id}` delete pattern so a GET can never hit a DELETE route.
        Route('/api/ai/central/requests/{id}', api, methods=['GET']),
        Route('/api/ai/central/{id}/restore', api, methods=['POST']),
        Route('/api/ai/owner/approvals', api, methods=['POST']),
        Route('/api/ai/central/events',api,methods=['GET']),
        Route('/api/ai/central/history/{id}',api,methods=['GET']),
        Route('/api/ai/central/draft',api,methods=['POST']),
        Route('/api/ai/central/review',api,methods=['POST']),
        Route('/api/ai/central/dispatch',api,methods=['POST']),
        Route('/api/ai/bootstrap', api, methods=['GET']),
        Route('/api/ai/auth/login', api, methods=['POST']),
        Route('/api/ai/auth/logout', api, methods=['POST']),
        Route('/api/ai/auth/session', api, methods=['GET']),
        Route('/api/ai/auth/activate', api, methods=['POST']),
        Route('/api/ai/auth/password', api, methods=['POST']),
        Route('/api/ai/accounts', api, methods=['GET', 'POST']),
        Route('/api/ai/accounts/{id}/{action}', api, methods=['POST']),
        Route('/api/ai/config', api, methods=['GET', 'POST']),
        Route('/api/ai/agent-key', api, methods=['POST']),
        Route('/api/ai/attachments/tickets', api, methods=['POST']),
        Route('/api/ai/attachments/upload', api, methods=['POST']),
        Route('/api/ai/attachments/blob/{rfq}/{language}/{slot}', api,
              methods=['GET', 'HEAD', 'DELETE']),
        Route('/api/ai/approvals', api, methods=['GET', 'POST']),
        Route('/api/ai/approvals/{id}/decision', api, methods=['POST']),
        Route('/api/ai/clients', api, methods=['GET', 'POST']),
        Route('/api/ai/clients/{id}/enable', api, methods=['POST']),
        Route('/api/ai/clients/{id}/platforms', api, methods=['POST']),
        Route('/api/ai/platforms', api, methods=['GET', 'POST']),
        Route('/api/ai/platforms/{id}', api, methods=['GET']),
        Route('/api/ai/platforms/{id}/enable', api, methods=['POST']),
        Route('/api/ai/platforms/{id}/test', api, methods=['POST']),
        Route('/api/ai/recovery', api, methods=['POST']),
        Route('/api/ai/emails', api, methods=['GET', 'POST']),
        Route('/api/ai/emails/{id}', api, methods=['GET']),
        Route('/api/ai/emails/{id}/{action}', api, methods=['POST']),
        Route('/api/ai/connectors/{id}', api, methods=['GET']),
        Route('/api/ai/connectors/{id}/{op}', api, methods=['POST']),
        Route('/api/ai/suppliers', api, methods=['GET', 'POST']),
        Route('/api/ai/suppliers/{id}/contacts', api, methods=['GET', 'POST']),
        Route('/api/ai/suppliers/{id}/visibility', api, methods=['POST']),
        Route('/api/ai/suppliers/{id}', api, methods=['GET']),
        Route('/api/ai/dispatches', api, methods=['POST']),
        Route('/api/ai/quotations', api, methods=['GET', 'POST']),
        Route('/api/ai/counts', api, methods=['GET']),
        Route('/api/ai/usage', api, methods=['GET']),
        Route('/.well-known/oauth-authorization-server', oauth_meta),
        Route('/.well-known/oauth-protected-resource', oauth_resource),
        Route('/api/ai/oauth/register', oauth_register, methods=['POST']),
        Route('/api/ai/oauth/authorize', oauth_authorize, methods=['GET']),
        Route('/api/ai/oauth/token', oauth_token, methods=['POST']),
        Route('/api/ai/oauth/revoke', oauth_revoke, methods=['POST']),
        Route('/api/ai/oauth/consent-callback', oauth_consent, methods=['GET']),
        Route('/api/ai/clients/{id}/rotate', api, methods=['POST']),
        Route('/api/ai/clients/{id}/revoke', api, methods=['POST']),
        Route('/api/ai/controls', api, methods=['GET', 'POST']),
        Route('/api/ai/audit', api, methods=['GET']),
        Route('/api/ai/openapi', api, methods=['GET']),
        Route('/api/ai/proposals', api, methods=['GET']),
        Route('/api/ai/proposals/{id}/review', api, methods=['POST']),
        Route('/api/ai/proposals/{id}', api, methods=['GET', 'PATCH']),
        # RC.2-E: the remaining remote-administration paths. The verb and the arguments are
        # decided by `backup_api._ROUTES`; these entries exist only so Starlette routes them
        # here instead of answering 405/404 before the handler sees the request.
        Route('/api/ai/central/{id}/delete', api, methods=['POST']),
        Route('/api/ai/central/{id}', api, methods=['DELETE']),
        Route('/api/ai/rfqs/{id}/publish', api, methods=['POST']),
        Route('/api/ai/rfqs/{id}/unpublish', api, methods=['POST']),
        Route('/api/ai/export/excel', api, methods=['POST']),
        Route('/api/ai/downloads/{kind}', api, methods=['GET']),
        Route('/api/ai/sectors', api, methods=['GET', 'POST']),
        Route('/api/ai/sectors/{id}', api, methods=['PATCH', 'DELETE']),
        Route('/api/ai/attachments/{rfq}/links', api, methods=['POST']),
        Route('/api/ai/attachments/{rfq}', api, methods=['GET']),
    ])

    class Guard:
        async def __call__(self, scope, receive, send):
            if scope['type'] != 'http':
                return await sdk_app(scope, receive, send)
            headers = {}
            for key, value in scope['headers']:
                name = key.decode('latin-1').lower()
                if name in headers and name in ('host', 'origin', 'authorization', 'content-length'):
                    return await JSONResponse({'error': 'Duplicate security header'}, status_code=403)(scope, receive, send)
                headers[name] = value.decode('latin-1')
            error = None
            client = None
            raw_token = None
            if headers.get('host') not in allowed_hosts:
                error = (403, 'Invalid Host')
            elif headers.get('origin') is not None and headers['origin'] != ui_origin:
                error = (403, 'Invalid Origin')
            elif scope['path'].startswith('/mcp') and scope['method'] != 'OPTIONS':
                auth = headers.get('authorization', '')
                if not auth.startswith('Bearer '):
                    error = (401, 'Client credential required')
                else:
                    token = auth[7:]
                    raw_token = token
                    if owner_gateway.authoritative:
                        # Local rows are not authority in this mode. The token is resolved by
                        # the Worker for every protected call; a local lookup failure here is
                        # not a decision, and a local row can never grant access on its own.
                        client = None
                    else:
                        try:
                            try:
                                client = gateway.verify(token)
                            except BridgeError as first:
                                try:
                                    client = oauth.verify(token, audience=issuer)
                                except BridgeError:
                                    raise first
                            gateway.ensure_enabled()
                            gateway.rate_check(client['id'])
                        except BridgeError as failure:
                            if store.agent_valid(token):
                                # The legacy owner-issued agent key is a credential, not an
                                # owner identity: it keeps its scopes but has no platform
                                # grant until the owner migrates it to an explicit client.
                                client = {'id': 'legacy-agent', 'scopes': list(SCOPES),
                                          'platforms': [], 'platform_mode': 'none'}
                            else:
                                error = (failure.status, str(failure))
                                client = None
                    if error is None and store.setting('enabled') != 'true':
                        error = (403, 'Intake disabled')
            if error:
                return await JSONResponse({'error': error[1]}, status_code=error[0])(scope, receive, send)
            chunks = []
            size = 0
            if scope['path'] == '/api/ai/attachments/upload':
                # Dedicated binary route: never buffered, the endpoint streams to disk with its
                # own ticket-bound ceiling. All other routes keep the 256 KiB JSON limit.
                cookie = headers.get('cookie', '')
                has_credential = (headers.get('authorization', '').startswith('Bearer ')
                                  or COOKIE in cookie or SESSION_COOKIE in cookie)
                if scope['method'] != 'POST' or not has_credential:
                    return await JSONResponse({'error': 'Client credential required'},
                                              status_code=401)(scope, receive, send)
                incoming = receive
            elif scope['method'] in ('POST', 'PATCH', 'PUT'):
                try:
                    if int(headers.get('content-length', '0')) > LIMIT:
                        return await JSONResponse({'error': 'Body exceeds 256 KiB'}, status_code=413)(scope, receive, send)
                except ValueError:
                    return await JSONResponse({'error': 'Invalid content length'}, status_code=422)(scope, receive, send)
                while True:
                    message = await receive()
                    if message['type'] == 'http.disconnect':
                        return
                    chunk = message.get('body', b'')
                    size += len(chunk)
                    if size > LIMIT:
                        return await JSONResponse({'error': 'Body exceeds 256 KiB'}, status_code=413)(scope, receive, send)
                    chunks.append(chunk)
                    if not message.get('more_body', False):
                        break
                consumed = False
                async def buffered():
                    nonlocal consumed
                    if not consumed:
                        consumed = True
                        return {'type': 'http.request', 'body': b''.join(chunks), 'more_body': False}
                    return await receive()
                incoming = buffered
            else:
                incoming = receive
            async def protected_send(message):
                if message['type'] == 'http.response.start':
                    message['headers'] = list(message['headers']) + [(b'cache-control', b'no-store'), (b'referrer-policy', b'no-referrer'), (b'x-content-type-options', b'nosniff')]
                await send(message)
            marker = CURRENT.set(client)
            token_marker = RAW_TOKEN.set(raw_token)
            try:
                await sdk_app(scope, incoming, protected_send)
            finally:
                CURRENT.reset(marker)
                RAW_TOKEN.reset(token_marker)

    # The browser transfer path needs its own request headers and the DELETE verb; nothing else
    # is added to the allow-list.
    cors_app = CORSMiddleware(Guard(), allow_origins=[ui_origin], allow_credentials=True,
                             allow_methods=['GET', 'POST', 'PATCH', 'DELETE', 'OPTIONS'],
                             allow_headers=['Content-Type', 'X-RFQ-Review', 'X-RFQ-Ticket',
                                            'X-RFQ-SHA256'],
                             # Without this the browser cannot read the digest it must verify.
                             expose_headers=['X-RFQ-SHA256'])

    class HostGuard:
        # CORS answers preflight itself, so Host checks must also wrap it.
        async def __call__(self, scope, receive, send):
            if scope['type'] == 'http':
                hosts = [v.decode('latin-1') for k, v in scope['headers'] if k.lower() == b'host']
                if len(hosts) != 1 or hosts[0].lower() not in allowed_hosts:
                    return await JSONResponse({'error': 'Invalid Host'}, status_code=403)(scope, receive, send)
                return await cors_app(scope, receive, send)
            if scope['type'] == 'lifespan':
                # RC.2 integration (additive): the backup job runner owns a worker pool and a
                # work directory. Shutdown is the one point where both can be quiesced, so its
                # close() runs after the application answered the shutdown - never before it,
                # and never with a worker still inside an archive.
                async def closing(message):
                    await send(message)
                    if message['type'] == 'lifespan.shutdown.complete':
                        try:
                            backup_jobs.close()
                        except Exception:  # a failed cleanup must not fail a shutdown
                            pass
                return await cors_app(scope, receive, closing)
            await cors_app(scope, receive, send)

    # RC.2-A: hand the backup foundation to the ASGI object returned below (block above).
    HostGuard.backups = backups
    # RC.2 integration (additive): the job runner is reachable from the ASGI object, so a
    # process (or a test) can quiesce it explicitly as well as through shutdown.
    HostGuard.backup_jobs = backup_jobs
    # RC.2-E (additive): the approval store, so a test (or an operator script) can file the
    # single-use approval a publication or a cross-tenant export owes, without a second copy of
    # the binding logic. Reading it grants nothing: `consume` still decides.
    HostGuard.approvals = approvals
    # RC.2-F: the sector resource, so an operator script can read it without a second copy of
    # the seeding rule. Writing still goes through the route and its scope.
    HostGuard.sectors = sectors
    return HostGuard()
