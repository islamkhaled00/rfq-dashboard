"""Connector framework: capability routing with explicit integration_unavailable errors.

Two kinds of code live here:

* :class:`Connectors` - the registry and the one sanctioned outbound call (:meth:`fetch`).
* :class:`PublicationExecutor` / :class:`PublicationTransport` - the path that turns an owner
  approval into exactly one connector call carrying exactly the approved payload.

The executor recomputes the publication intent from the **stored** record (never from the
caller's copy), spends the single-use approval bound to that intent's digest, and only then
talks to the platform. A caller can therefore neither redirect a publication to another
platform nor publish a newer revision than the one that was approved.

Delivery semantics (see ``engineer/mock_connector/DELIVERY-GUARANTEES.md``): the executor stops
at-most-one *attempt* per approval. It does not claim exactly-once external delivery - a
connector that accepts a call and then fails to answer leaves the outcome unknown, and that
unknown is reported, never retried automatically.
"""
from __future__ import annotations

import hashlib
import json
from urllib.parse import quote, urljoin

from . import netguard
from .attachments import Attachments
from .authz import record_target
from .store import BridgeError, now

#: Publication tools are named by the approval they consume; the tool decides the operation.
#: A supplier request is published through the same executor and the same approval binding - only
#: the tool name differs, so its scope and its approval are the ones the RFQ path already has.
PUBLICATION_TOOLS = {'publish_rfq': 'publish', 'unpublish_rfq': 'unpublish',
                     'supplier_request_publish': 'publish',
                     'supplier_request_unpublish': 'unpublish'}

#: The registry capability a platform must declare for each (category, operation). An RFQ uses
#: the operation's own name; a supplier request needs ``supplier_requests``, so a platform that
#: only declares ``publish`` is refused by name rather than quietly handed RFQ treatment.
CAPABILITY_BY_TYPE = {'rfq': {'publish': 'publish', 'unpublish': 'unpublish'},
                      'supplier_request': {'publish': 'supplier_requests',
                                           'unpublish': 'supplier_requests'}}

#: The path segment each category is published under, so the connector receives the category it
#: actually serves. There is no default into ``rfqs`` for a supplier request.
COLLECTIONS = {'rfq': 'rfqs', 'supplier_request': 'supplier-requests'}


def publication_capability(request_type, operation):
    """The capability this record category needs for this operation."""
    by_operation = CAPABILITY_BY_TYPE.get(request_type or 'rfq', CAPABILITY_BY_TYPE['rfq'])
    return by_operation.get(operation, operation)


#: The publication answer's *own* vocabulary. A connector that answers with one of these has not
#: finished publishing: the record entry keeps that status verbatim and stays pending, so
#: ``get_published_links`` can never show a link the platform did not claim. The contract's own
#: asynchronous form is ``202 {"status": "pending"}`` (``engineer/contracts/core-contracts.md``).
PENDING_PUBLICATION_STATUSES = frozenset({'pending', 'queued', 'processing', 'in_progress',
                                          'requested', 'scheduled'})

#: Fields a delivery entry may carry, and the order they are written in. ``delivery[]`` is the
#: per-platform publication provenance a stored draft keeps (``ai_bridge/central.py``,
#: ``ai_bridge/restore.py``); the first six are the ones the archive round-trips.
DELIVERY_ENTRY_FIELDS = ('platformId', 'status', 'published', 'revision',
                         'externalId', 'url', 'publishedAt', 'error')


def _answer_text(value, limit):
    return value[:limit] if isinstance(value, str) and value.strip() else None


def delivery_entry(platform_id, operation, revision, response_status=None, response=None,
                   error=None):
    """One per-platform provenance entry, built only from what the connector answered.

    Written to the stored record after a publication attempt, so the record itself says where it
    went and what the platform called it - the acceptance no longer has to seed it.

    Nothing is invented:

    * ``externalId`` appears only when the platform returned an id, ``url`` only when it returned
      a url, and ``publishedAt`` only for a publication the answer says is live. A connector that
      answers ``202 {"status": "pending"}`` leaves the entry ``pending`` and unpublished, which is
      the contract's asynchronous case, not a completed one.
    * ``status`` is the platform's own word, copied verbatim, whenever it reported one. When it
      reported none, the only honest value is what this bridge observed: ``accepted`` for a 2xx,
      ``refused`` for a non-2xx, ``failed`` when the exchange itself broke.
    * ``error`` carries the failure text (the connector's error/detail on a refusal, the transport
      failure otherwise) so a failed attempt is legible without the connector log.
    """
    body = response if isinstance(response, dict) else {}
    http_status = int(response_status or 0)
    reported = _answer_text(body.get('status'), 64)
    transport_failed = error is not None and not http_status
    if transport_failed:
        status = reported or 'failed'
    elif reported:
        status = reported
    elif 200 <= http_status < 300:
        status = 'accepted'
    else:
        status = 'refused'
    entry = {'platformId': str(platform_id), 'status': status, 'revision': int(revision or 0)}
    flag = body.get('published')
    if operation == 'unpublish':
        published = False
    elif isinstance(flag, bool):
        published = flag
    else:
        published = (200 <= http_status < 300 and status not in PENDING_PUBLICATION_STATUSES
                     and status not in ('refused', 'failed'))
    entry['published'] = bool(published)
    external = (_answer_text(body.get('externalId'), 256)
                or _answer_text(body.get('external_id'), 256)
                or _answer_text(body.get('id'), 256))
    if external:
        entry['externalId'] = external
    if published and operation == 'publish':
        url = _answer_text(body.get('url'), 2048)
        if url:
            entry['url'] = url
        entry['publishedAt'] = (_answer_text(body.get('published_at'), 64)
                               or _answer_text(body.get('publishedAt'), 64) or now())
    failure = error
    if failure is None and not 200 <= http_status < 300:
        detail = _answer_text(body.get('detail'), 440)
        named = _answer_text(body.get('error'), 120)
        failure = f'{named}: {detail}' if named and detail else (named or detail)
    if failure:
        entry['error'] = str(failure)[:500]
    return entry


#: What this build guarantees about a publication, stated once and asserted by the tests.
DELIVERY_SEMANTICS = {
    'external_delivery': 'at_most_one_attempt_per_approval',
    'exactly_once_external_delivery': False,
    'automatic_retry_after_unknown_outcome': False,
    'approval_consumed_before_transport': True,
    'documented_in': 'engineer/mock_connector/DELIVERY-GUARANTEES.md',
}


class Unavailable(BridgeError):
    def __init__(self, capability, platform=None):
        super().__init__(503, f'integration_unavailable: {capability} on {platform or "any platform"}')
        self.code = 'integration_unavailable'


def publication_payload(record, operation, platform=None, attachments=()):
    """The exact publication intent: target platform, record revision and attachment set.

    Identical in shape to the bridge's own builder, so an approval filed through the API matches
    the intent this module recomputes at execution time. `platform` is taken from the stored
    record unless an explicit value is supplied, and only the executor's own code supplies one.
    """
    canonical = json.dumps(record, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return {
        'rfq_id': (record or {}).get('id') or '',
        'request_type': (record or {}).get('request_type') or 'rfq',
        'operation': operation,
        'platform': platform or record_target(record) or '',
        'revision_sha256': hashlib.sha256(canonical.encode('utf-8')).hexdigest(),
        'attachments': [{'language': item['language'], 'slot': item['slot'],
                         'name': item['name'], 'sha256': item['sha256']}
                        for item in attachments],
    }


class PublicationTransport:
    """POSTs one approved publication intent to the platform's connector.

    The body is the approved payload plus the approval id, so the connector receives the intent
    that was approved rather than a summary of it. `credential` is injected: a real deployment
    resolves the platform's verified token there, and the mock connector in the test suite gets
    a synthetic value.
    """

    def __init__(self, connectors, credential=None, allow_development=False, allowed_ports=None):
        self.connectors = connectors
        self.credential = credential
        self.allow_development = allow_development
        self.allowed_ports = allowed_ports

    def request_body(self, platform_id, operation, rfq_id, payload, approval_id):
        return {'operation': operation, 'platform': platform_id, 'rfq_id': rfq_id,
                'request_type': payload.get('request_type') or 'rfq',
                'revision_sha256': payload['revision_sha256'],
                'attachments': payload['attachments'],
                'approval_id': approval_id}

    def __call__(self, platform_id, operation, rfq_id, payload, approval_id=None):
        headers = {'content-type': 'application/json', 'accept': 'application/json'}
        if self.credential is not None:
            headers['authorization'] = 'Bearer ' + str(self.credential(platform_id))
        body = json.dumps(self.request_body(platform_id, operation, rfq_id, payload, approval_id),
                          sort_keys=True, separators=(',', ':')).encode('utf-8')
        collection = COLLECTIONS.get(payload.get('request_type') or 'rfq', 'rfqs')
        path = f'/v1/{collection}/{quote(str(rfq_id), safe="")}/{operation}'
        return self.connectors.fetch(platform_id, path, method='POST', headers=headers, body=body,
                                     allow_development=self.allow_development,
                                     allowed_ports=self.allowed_ports)


class PublicationExecutor:
    """Executes exactly the approved publication, at most once per approval.

    Order is deliberate: intent from stored data, approval consumed, then transport. A mismatch
    between the approval and the stored record refuses before any socket is opened, which is why
    "the approval no longer matches" and "no transport call happened" are the same observation.

    If the connector call fails after the approval was spent, the approval is gone and the
    outcome is reported as unknown. There is no automatic retry: a second attempt would need a
    second owner approval, because this process cannot tell a lost response from a lost record.
    """

    def __init__(self, connectors, approvals, records, attachments=None, dispatch=None):
        self.connectors = connectors
        self.approvals = approvals
        self.records = records
        self.attachments = attachments or Attachments(connectors.store)
        self.dispatch = dispatch or PublicationTransport(connectors)
        self.calls = []

    def intent(self, rfq_id, operation):
        """Recompute the intent from stored data only; the caller supplies nothing but the id.

        The record's own revision digest is recomputed here, and every attachment the record
        claims is re-verified against its stored bytes, so a publication can never carry a
        payload the stored data does not currently describe.
        """
        if operation not in ('publish', 'unpublish'):
            raise BridgeError(422, f'unknown_publication_operation: {operation}')
        record = self.records(rfq_id) or {}
        if not record:
            raise BridgeError(404, 'rfq_not_found')
        files = self.attachments.list(rfq_id)
        for item in files:
            self.attachments.verify(rfq_id, item['language'], item['slot'])
        return record, publication_payload(record, operation, attachments=files)

    def execute(self, client, tool, rfq_id):
        """Spend the approval bound to this exact publication and dispatch it once.

        Order matters, and each step refuses before the next is reached:

        1. the intent is recomputed from the stored record (revision + attachment bytes),
        2. a granted approval must exist for *that* intent - nothing is spent on a refusal,
        3. the platform must have a connector that can carry the operation - nothing is spent
           on a missing integration either,
        4. the approval is consumed, so a second attempt (or a second thread) has nothing left,
        5. exactly one transport call is made.
        """
        operation = PUBLICATION_TOOLS.get(tool)
        if operation is None:
            raise BridgeError(422, f'not_a_publication_tool: {tool}')
        record, payload = self.intent(rfq_id, operation)
        platform_id = payload['platform']
        if not platform_id:
            raise BridgeError(422, 'platform_unresolved: the stored record names no platform')
        category = payload['request_type']
        if category not in CAPABILITY_BY_TYPE:
            # A stored category this build does not publish is a refusal, never a guess: falling
            # back to the RFQ contract for an unknown value is exactly the silent reclassification
            # this path exists to prevent.
            raise BridgeError(422, f'unknown_request_type: {str(category)[:32]!r} cannot be '
                                   f'published by this build')
        capability = publication_capability(category, operation)
        if capability != operation:
            # A supplier request is never published into the RFQ category: if the registry entry
            # does not declare the category's capability, the refusal names the platform. It
            # happens before the approval is peeked at or spent, because a missing integration
            # is not a decision the owner made.
            self.connectors.require_capability(platform_id, capability, category)
        # Peek first: a refusal must not spend the owner's approval, and a missing approval is
        # reported before a missing connector so the caller learns the actionable reason.
        granted = self.approvals.assert_granted(client, tool, str(rfq_id), payload)
        self.connectors.available(platform_id, capability)
        # Single-use, digest-bound: anything different about the stored record or the named
        # platform means there is no approval for *this* operation. Refusal happens here,
        # before the transport is touched.
        approval_id = self.approvals.consume(client, tool, str(rfq_id), payload)
        approval_id = approval_id or granted
        call = {'tool': tool, 'operation': operation, 'rfq_id': rfq_id,
                'platform': platform_id, 'intent': payload, 'approval_id': approval_id,
                'outcome': 'dispatched'}
        self.calls.append(call)
        try:
            response = self.dispatch(platform_id, operation, rfq_id, payload, approval_id)
        except BridgeError as failure:
            # The attempt was made; the approval is spent. Say so instead of retrying.
            call['outcome'] = 'unknown'
            call['error'] = str(failure)
            raise
        call['response_status'] = response.get('status')
        call['response'] = self.response_body(response)
        call['outcome'] = 'accepted' if 200 <= int(response.get('status') or 0) < 300 else 'refused'
        return {'rfq_id': rfq_id, 'operation': operation, 'platform': platform_id,
                'approval_id': approval_id, 'intent': payload,
                'revision_sha256': payload['revision_sha256'],
                'attachments': len(payload['attachments']),
                'outcome': call['outcome'],
                'response_status': response.get('status'),
                'response': call['response'],
                'delivery': dict(DELIVERY_SEMANTICS)}

    @staticmethod
    def response_body(response):
        """The connector's answer as JSON-safe data (the transport returns raw bytes)."""
        body = response.get('body')
        if isinstance(body, (bytes, bytearray)):
            try:
                return json.loads(bytes(body) or b'{}')
            except ValueError:
                return {'bytes': len(body)}
        return body



class Connectors:
    """Routes operations to registered platforms; no connector implementation ships in-repo."""

    OPS = {
        'list': 'list', 'read': 'read', 'create': 'create', 'update': 'update',
        'approve': 'approve', 'publish': 'publish', 'unpublish': 'unpublish',
        'soft_delete': 'soft_delete', 'restore': 'restore', 'sectors': 'sectors',
        'attachments': 'attachments', 'suppliers': 'suppliers', 'customers': 'customers',
        'quotations': 'quotations', 'email': 'email', 'sync': 'sync', 'export': 'export',
        'supplier_requests': 'supplier_requests',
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

    def require_capability(self, platform_id, capability, request_type='rfq'):
        """Refuse, naming the platform, when its registry entry lacks this record category.

        This is the difference between "no connector installed" (503, the platform is simply not
        wired for the operation) and "this platform does not take this kind of record" (422, and
        the caller can see exactly which capability to declare). Nothing falls back to the RFQ
        category: an unregistered platform is still a 503, as it always was.
        """
        try:
            platform = self.platforms.get(platform_id)
        except BridgeError:
            raise Unavailable(capability, platform_id) from None
        if capability not in (platform.get('capabilities') or []):
            raise BridgeError(
                422,
                f'publish_capability_missing: platform {platform_id!r} does not declare the '
                f'{capability!r} capability, which a {request_type} publication requires; a '
                f'supplier request is never published as an RFQ')
        return platform

    def available(self, platform_id, operation):
        """Refuse unless a connector for this platform can carry this operation.

        Called *before* a publication approval is spent: an unregistered, disabled or
        incapable platform is a missing integration, not a failed authorization, so it maps to
        ``integration_unavailable`` (503) and leaves the owner's single-use approval untouched
        for the moment the connector actually exists.
        """
        try:
            platform = self.platforms.get(platform_id)
        except BridgeError:
            raise Unavailable(operation, platform_id) from None
        if not platform['enabled'] or operation not in platform['capabilities']:
            raise Unavailable(operation, platform_id)
        return platform

    def run(self, platform_id, op, payload=None):
        try:
            return self.resolve(platform_id, op)
        finally:
            with self.store.tx() as db:
                db.execute('INSERT INTO connector_ops VALUES (?,?,?,?,?)',
                           (__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
                            platform_id, op, 0, 'no connector installed'))

    def fetch(self, platform_id, path='/', method='GET', headers=None, body=None,
              timeout=netguard.DEFAULT_TIMEOUT, max_bytes=netguard.DEFAULT_MAX_BYTES,
              allow_development=False, allowed_ports=None):
        """The only sanctioned outbound call: policy-checked, pinned and audited.

        A connector implementation must use this instead of its own HTTP client, so the
        destination policy (scheme, port, resolved address, redirects, size, timeout) is
        enforced in one place and cannot be skipped by a new connector.

        `allow_development` opens *only* loopback, and only for a locally registered fixture
        platform (the mock connector in the binding tests). Production code calls this without
        the flag, so the policy stays https-only; `netguard` refuses loopback in production
        regardless of what is passed here.
        """
        platform = self.platforms.get(platform_id)
        if not platform['enabled']:
            raise Unavailable('read', platform_id)
        target = urljoin(platform['api_base'].rstrip('/') + '/', str(path).lstrip('/'))
        try:
            result = netguard.fetch(target, method=method, headers=headers, body=body,
                                    timeout=timeout, max_bytes=max_bytes,
                                    allow_development=allow_development,
                                    allowed_ports=allowed_ports)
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
