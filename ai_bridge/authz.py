"""Centralised, deny-by-default platform authorization (Beta.2, P0-1).

The beta.1 report recorded one finding: a client's `platforms` list was *stored and
returned* but never enforced, so any scope-holding credential could read and write
records belonging to every platform. Scope was the only enforced boundary.

This module is the single place where that is decided. Three rules:

1. **The stored record decides the tenant.** Authorization resolves the platform of the
   *stored* row (`record.reporting.platformId`). A platform id supplied by the caller in a
   request body is treated as a claim to be validated, never as an authorization.
2. **Intersection, deny by default.** A credential may touch a record only when its
   explicit grant contains the record's canonical target. No grant entry, no access.
3. **One namespace.** Beta.1 had three different things called "platform":

   * *publication target* - ``made-eg``, ``tenders-sa`` ... (``central.PLATFORMS``).
     This is the tenant key and the only thing an authorization grant is expressed in.
   * *connector registry id* - an operator-registered endpoint slug. It is mapped to a
     publication target by :func:`canonical_target` when it names one; otherwise it is a
     connector-only id and can never be used as a grant.
   * *record taxonomy* - ``record.platform`` in ``{supply, build, industry}``. It is a
     classification field, NOT a tenant boundary, and is never used for authorization.

Access modes (approved Beta.2 architecture, replacing the beta.1.1 guesswork):

* ``none`` - no platform-scoped data at all. This is what a row with an empty grant means,
  for **every** kind. Kind is never authority: an engineer, a reporting credential, a
  ChatGPT client and the legacy owner-issued agent key are all judged by their grant.
* ``selected`` - only the listed publication targets.
* ``all`` - an explicit owner grant, stored deliberately and audited. It is still subject
  to the credential's scopes: `all` platforms plus `rfq.read` is read-only everywhere.

Only the verified owner session (the bootstrap-issued HttpOnly cookie, checked by
`store.owner_valid`) carries inherent owner authority. It does not travel through this
module at all: the owner REST surface never calls `require()`.
"""
from __future__ import annotations

import os

from .central import PLATFORMS
from .store import BridgeError

#: The three approved access modes. `all` is always an explicit, audited owner grant.
MODES = ('none', 'selected', 'all')

# --------------------------------------------------------------------------------------
# Runtime enforcement switch (RC.1 Decision 3)
# --------------------------------------------------------------------------------------
# ``RFQ_REQUIRE_WORKER`` is not a test flag: it is the operator's way of saying "this process
# may only act on an Owner Gateway decision". It is *additive* with ``OWNER_GATEWAY_REQUIRED``
# and production, so the three can never disagree: whatever sets one of them makes the
# gateway authoritative, and an authoritative gateway that cannot answer refuses the call
# instead of falling back to the local SQLite view.
ENFORCEMENT_ENVIRONMENTS = ('RFQ_REQUIRE_WORKER', 'OWNER_GATEWAY_REQUIRED')
TRUTHY = ('1', 'true', 'yes', 'on')
PRODUCTION_ENVIRONMENTS = ('production', 'prod')


def worker_switch(env=None) -> bool:
    """True when ``RFQ_REQUIRE_WORKER`` - the operator's runtime switch - is on.

    Kept separate from :func:`worker_required` so a startup refusal can say whether the switch
    caused it or the deployment environment did.
    """
    env = os.environ if env is None else env
    return str(env.get('RFQ_REQUIRE_WORKER') or '').strip().lower() in TRUTHY


def worker_required(env=None) -> bool:
    """True when this process must obtain an Owner Gateway decision for every protected call.

    Production always implies it, exactly as :class:`~ai_bridge.owngateway.OwnerGateway`
    already enforces; naming it here keeps one answer for the whole process.
    """
    env = os.environ if env is None else env
    if worker_switch(env):
        return True
    if any(str(env.get(key) or '').strip().lower() in TRUTHY
           for key in ENFORCEMENT_ENVIRONMENTS if key != 'RFQ_REQUIRE_WORKER'):
        return True
    return str(env.get('APP_ENV', '')).strip().lower() in PRODUCTION_ENVIRONMENTS


def enforcement_environment(env=None) -> dict:
    """The environment the gateway client is built from, with the switch applied.

    ``OwnerGateway`` reads ``OWNER_GATEWAY_REQUIRED`` from its environment. Normalising the
    switch here means ``RFQ_REQUIRE_WORKER=1`` reaches the same code path - and the same clear
    startup refusal when the URL or the service secret is missing - without a second, weaker
    interpretation of "required" anywhere else.
    """
    merged = dict(os.environ if env is None else env)
    if worker_required(merged):
        merged['OWNER_GATEWAY_REQUIRED'] = '1'
    return merged

_COUNTRY = {
    'egypt': 'eg', 'eg': 'eg', 'مصر': 'eg',
    'saudi': 'sa', 'saudi-arabia': 'sa', 'ksa': 'sa', 'sa': 'sa',
    'uae': 'ae', 'emirates': 'ae', 'united-arab-emirates': 'ae', 'ae': 'ae',
    'qatar': 'qa', 'qa': 'qa',
    'bahrain': 'bh', 'bh': 'bh',
    'kuwait': 'kw', 'kw': 'kw',
    'oman': 'om', 'om': 'om',
}
_PREFIX = {'made': 'made', 'made-in': 'made', 'tenders': 'tenders', 'tender': 'tenders'}


def canonical_target(value) -> str | None:
    """Map one identifier to a publication target, or ``None`` when it names none.

    Accepts the canonical ids (``made-eg``), the registry slugs operators actually type
    (``made-in-egypt``, ``tenders-saudi``) and mixed separators/case. Everything else is
    ``None`` - an unresolvable claim, which callers must treat as a denial, not as a
    wildcard.
    """
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace('_', '-').replace(' ', '-')
    text = '-'.join(part for part in text.split('-') if part)
    if text in PLATFORMS:
        return text
    for prefix, kind in (('made-in-', 'made'), ('made-', 'made'),
                         ('tenders-', 'tenders'), ('tender-', 'tenders')):
        if not text.startswith(prefix):
            continue
        country = _COUNTRY.get(text[len(prefix):])
        if country is None:
            return None
        candidate = f'{kind}-{country}'
        return candidate if candidate in PLATFORMS else None
    return None


def record_target(record) -> str | None:
    """The tenant of a *stored* record, taken only from its own metadata."""
    if not isinstance(record, dict):
        return None
    reporting = record.get('reporting')
    if isinstance(reporting, dict):
        target = canonical_target(reporting.get('platformId'))
        if target:
            return target
    return None


def assert_grants(values) -> list[str]:
    """Validate a grant list at credential-creation time; unknown ids are refused."""
    if not isinstance(values, list):
        raise BridgeError(422, 'Invalid platform restriction')
    resolved: list[str] = []
    for value in values:
        target = canonical_target(value)
        if target is None:
            raise BridgeError(
                422,
                f'Unknown platform "{value}" - grants use publication targets such as '
                + ', '.join(PLATFORMS[:4]),
            )
        if target not in resolved:
            resolved.append(target)
    return sorted(resolved)


class PlatformScope:
    """The effective platform authority of one credential for one call."""

    def __init__(self, client_id, kind, restricted, targets, note, audit=None, mode='none'):
        self.client_id = client_id
        self.kind = kind
        self.restricted = restricted
        self.targets = frozenset(targets)
        self.note = note
        self.mode = mode
        self._audit = audit
        self._verifier = None

    def bind_verifier(self, verifier):
        """Attach the authoritative check run immediately before a targeted operation."""
        self._verifier = verifier
        return self

    def _revalidate(self, tool, target=None, record=None):
        # In authoritative mode this is a fresh Worker decision for this exact target, run
        # immediately before the operation - including for an `all` grant, so a revocation
        # is never missed just because the client was unrestricted a moment ago.
        if self._verifier is not None:
            self._verifier(tool, target, record)

    # ---------- construction ----------
    @classmethod
    def for_client(cls, client, audit=None):
        client = client or {}
        kind = client.get('kind')
        declared = client.get('platforms') or []
        if not isinstance(declared, list):
            declared = []
        mode = client.get('platform_mode')
        if mode not in MODES:
            # A row read from an older store has no stored mode; an empty grant is `none`.
            mode = 'selected' if declared else 'none'
        if mode == 'all':
            return cls(client.get('id'), kind, False, (), 'explicit_all_grant', audit, 'all')
        if mode == 'none':
            return cls(client.get('id'), kind, True, (), 'no_platform_access', audit, 'none')
        # An unresolvable stored entry is dropped, so a hand-edited row can only lose
        # authority - it can never widen one.
        targets = {t for t in (canonical_target(v) for v in declared) if t}
        return cls(client.get('id'), kind, True, targets, 'selected', audit, 'selected')

    # ---------- decisions ----------
    def allows(self, target) -> bool:
        if not self.restricted:
            return True
        return bool(target) and target in self.targets

    def _deny(self, code, message, tool):
        if self._audit is not None:
            try:
                self._audit(self.client_id, tool or code, 'platform', False, f'{code}: {message}')
            except Exception:  # auditing must never mask the refusal itself
                pass
        raise BridgeError(403, f'{code}: {message}')

    def require_target(self, target, tool, code='platform_denied'):
        """Refuse unless ``target`` (already canonical or resolvable) is granted."""
        resolved = canonical_target(target)
        self._revalidate(tool, resolved)
        if self.allows(resolved):
            return resolved
        self._deny(code,
                   f'{tool} acts on platform "{resolved or target or "unresolved"}", '
                   f'which this credential is not granted', tool)

    def require_record(self, record, tool, code='platform_denied'):
        """Refuse unless the stored record's own tenant is granted."""
        target = record_target(record)
        self._revalidate(tool, target, (record or {}).get('id'))
        if not self.restricted:
            return record
        if target is None:
            self._deny('platform_unresolved',
                       f'{tool} targets a record with no publication platform, so its tenant '
                       f'cannot be validated for a restricted credential', tool)
        if target not in self.targets:
            self._deny(code, f'{tool} targets a record on platform "{target}"', tool)
        return record

    def require_new_record(self, record, tool):
        """A restricted credential may only create records inside its own grant."""
        target = record_target(record)
        self._revalidate(tool, target, (record or {}).get('id'))
        if not self.restricted:
            return record
        if target is None:
            self._deny('platform_required',
                       f'{tool} needs record.reporting.platformId set to one of '
                       f'{", ".join(sorted(self.targets)) or "(none)"}', tool)
        if target not in self.targets:
            self._deny('platform_denied', f'{tool} would create a record on platform "{target}"', tool)
        return record

    def require_same_tenant(self, before, after, tool):
        """An edit may not move a record between tenants."""
        if not self.restricted:
            return after
        if record_target(before) != record_target(after):
            self._deny('platform_change_denied',
                       f'{tool} would move a record between platforms', tool)
        return after

    def require_rfq(self, rfq_id, tool):
        """Refuse unless the RFQ named by ``rfq_id`` belongs to a granted platform.

        Resolution is lazy and only happens for restricted credentials, so an
        unscoped (tenant-wide) credential keeps the beta.1.1 behaviour of these tools
        for ids that are not central drafts (quotations can reference an RFQ id that
        has no draft row).
        """
        self._revalidate(tool)
        if not self.restricted:
            return None
        record = {}
        if rfq_id and self._records is not None:
            try:
                record = (self._records(rfq_id) or {}).get('record') or {}
            except BridgeError:
                record = {}
        self.require_record(record, tool)
        return record

    def require_tenant_wide(self, tool):
        """Legacy proposal rows carry no publication platform, so a restricted credential
        cannot be shown any of them: there is no tenant to compare against."""
        self._revalidate(tool)
        if self.restricted:
            self._deny('platform_unresolved',
                       f'{tool} exposes records that carry no publication platform',
                       tool)
        return True

    def require_targets(self, targets, tool):
        """Every named approval target must be granted."""
        for target in targets or []:
            self.require_target(target, tool)
        return targets

    # ---------- filtering ----------
    def allows_record(self, record) -> bool:
        return self.allows(record_target(record))

    def visible_drafts(self, items):
        """Drafts (central items) whose own platform this credential may see."""
        if not self.restricted:
            return list(items)
        return [item for item in items if self.allows_record(item.get('record') or {})]

    def visible_rows(self, rows, key='platform'):
        if not self.restricted:
            return list(rows)
        return [row for row in rows if self.allows(canonical_target(row.get(key)) if row.get(key) else None)]

    def visible_emails(self, mails):
        """Emails are scoped through the RFQ they belong to."""
        return [mail for mail in mails if self.allows(record_target(self._record_of(mail)))]

    _records = None

    def bind_records(self, resolver):
        """Give the scope a record resolver so email scoping can follow rfq_id."""
        self._records = resolver
        return self

    def _record_of(self, mail):
        if self._records is None or not isinstance(mail, dict):
            return {}
        rfq_id = mail.get('rfq_id')
        if not rfq_id:
            return {}
        try:
            return self._records(rfq_id).get('record') or {}
        except BridgeError:
            return {}

    # ---------- reporting ----------
    def describe(self):
        return {'client': self.client_id, 'kind': self.kind, 'restricted': self.restricted,
                'mode': self.mode, 'targets': sorted(self.targets), 'semantics': self.note}
