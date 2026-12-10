"""RFQ Desk connector contract (v19) — the single contract every platform implements.

A connector is an HTTPS service the engineer hosts. This package only defines shapes and a
clearly-labelled mock; it never talks to a real platform.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

VERSION = '19.0.0'
ERRORS = {
    'unauthorized': 401,
    'forbidden': 403,
    'not_found': 404,
    'conflict': 409,
    'invalid': 422,
    'rate_limited': 429,
    'not_connected': 503,
}
CAPABILITIES = (
    'list', 'read', 'create', 'update', 'approve', 'publish', 'unpublish',
    'soft_delete', 'restore', 'sectors', 'attachments', 'suppliers', 'customers',
    'quotations', 'email', 'sync', 'export',
)


@dataclass
class Page:
    items: list[dict[str, Any]] = field(default_factory=list)
    next_cursor: str | None = None
    total: int | None = None


@dataclass
class PublishResult:
    platform_id: str
    rfq_id: str
    published: bool
    url: str | None = None
    remote_id: str | None = None
    error: str | None = None


def require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise ContractError(code, message)


class ContractError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.status = ERRORS.get(code, 400)


def validate_rfq(payload: dict[str, Any]) -> dict[str, Any]:
    require(isinstance(payload.get('id'), str) and payload['id'], 'invalid', 'id required')
    title = payload.get('title') or {}
    require(isinstance(title, dict) and (title.get('ar') or title.get('en')), 'invalid', 'title required')
    return payload


def validate_publish(payload: dict[str, Any]) -> dict[str, Any]:
    require(payload.get('idempotency_key'), 'invalid', 'idempotency_key required')
    require(payload.get('revision') is not None, 'invalid', 'revision required (version conflict handling)')
    return payload
