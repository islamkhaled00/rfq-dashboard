"""Transactional local integration store. No browser-data or publishing integration."""
from __future__ import annotations
import hashlib
import html
import json
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError, field_validator

LIMIT = 256 * 1024


class BridgeError(Exception):
    def __init__(self, status: int, message: str, retry_after: int | None = None,
                 limit: int | None = None, window: int | None = None):
        super().__init__(message)
        self.status = status
        # Structured throttling: callers get a machine-readable retry hint, never a bare 429.
        self.retry_after = retry_after
        self.limit = limit
        self.window = window


class Bilingual(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    ar: StrictStr = Field(max_length=300)
    en: StrictStr = Field(max_length=300)


class Description(Bilingual):
    ar: StrictStr = Field(max_length=20000)
    en: StrictStr = Field(max_length=20000)


class Submission(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    external_id: StrictStr = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9_.:-]+$')
    source_label: StrictStr = Field(min_length=1, max_length=80)
    title: Bilingual
    company: Bilingual
    sector: Bilingual
    location: Bilingual
    description: Description
    expiry: StrictStr
    platform: Literal['supply', 'build', 'industry']
    phone: StrictStr = Field(default='', max_length=300)
    email: StrictStr = Field(default='', max_length=300)

    @field_validator('title', 'description')
    @classmethod
    def nonempty(cls, value):
        if not (value.ar.strip() or value.en.strip()):
            raise ValueError('At least one language is required')
        return value

    @field_validator('expiry')
    @classmethod
    def calendar(cls, value):
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError('ISO calendar date required')
        date.fromisoformat(value)
        return value


def normalized(data):
    try:
        return Submission.model_validate(data).model_dump()
    except (ValidationError, ValueError):
        raise BridgeError(422, 'Invalid Submission') from None


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def render(data):
    result = ''.join('<section lang="' + lang + '" dir="' + ('rtl' if lang == 'ar' else 'ltr') + '"><p>' + html.escape(data['description'][lang]).replace('\n', '<br>') + '</p></section>' for lang in ('ar', 'en'))
    if len(result) > 60000:
        raise BridgeError(422, 'Rendered HTML exceeds limit')
    return result


class Store:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        root = Path(__file__).resolve().parents[1]
        if self.directory == root or root in self.directory.parents:
            raise ValueError('Private data directory must be outside the project/public tree')
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / 'rfq.sqlite3'
        with self.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS proposals (id TEXT PRIMARY KEY, external_id TEXT UNIQUE NOT NULL, original_payload TEXT NOT NULL, proposal TEXT NOT NULL)')
            db.execute("INSERT OR IGNORE INTO settings VALUES ('enabled','false')")

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def setting(self, key, default=''):
        with self.tx() as db:
            row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            return row[0] if row else default

    def set_setting(self, key, value):
        with self.tx() as db:
            self._set(db, key, value)

    @staticmethod
    def _set(db, key, value):
        db.execute('INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))

    def rotate_key(self):
        token = secrets.token_urlsafe(32)
        self.set_setting('agent_hash', digest(token))
        return token

    def agent_valid(self, token):
        saved = self.setting('agent_hash')
        return bool(saved and token and secrets.compare_digest(saved, digest(token)))

    def owner_valid(self, token):
        saved = self.setting('owner_hash')
        return bool(saved and token and float(self.setting('owner_until', '0')) > time.time() and secrets.compare_digest(saved, digest(token)))

    def bootstrap(self, endpoint, ui_origin):
        code = secrets.token_urlsafe(32)
        with self.tx() as db:
            self._set(db, 'bootstrap_hash', digest(code))
            self._set(db, 'bootstrap_until', str(time.time() + 900))
        file = self.directory / 'owner-access.html'
        file.write_text('<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer"><title>RFQ owner access</title><p>Private single-use link; expires after 15 minutes.</p><a href="' + html.escape(endpoint.replace('/mcp', '/api/ai/bootstrap') + '?code=' + code, quote=True) + '">Open owner review</a>', encoding='utf-8')
        file.chmod(0o600)
        return file

    def consume_bootstrap(self, code):
        with self.tx() as db:
            values = dict(db.execute('SELECT key,value FROM settings'))
            if not code or not values.get('bootstrap_hash') or not secrets.compare_digest(values['bootstrap_hash'], digest(code)) or float(values.get('bootstrap_until', '0')) < time.time():
                raise BridgeError(401, 'Invalid or expired bootstrap')
            token = secrets.token_urlsafe(32)
            self._set(db, 'bootstrap_hash', '')
            self._set(db, 'owner_hash', digest(token))
            self._set(db, 'owner_until', str(time.time() + 12 * 3600))
        (self.directory / 'owner-access.html').write_text('<!doctype html><title>Consumed</title><p>Owner link consumed. Restart service to generate another.</p>', encoding='utf-8')
        return token

    def submit(self, data):
        data = normalized(data)
        payload = encode(data)
        rendered = render(data)
        with self.tx() as db:
            row = db.execute('SELECT original_payload,proposal FROM proposals WHERE external_id=?', (data['external_id'],)).fetchone()
            if row:
                if row[0] != payload:
                    raise BridgeError(409, 'external_id already used with different payload')
                return json.loads(row[1])
            at = now()
            proposal = dict(id=str(uuid.uuid4()), revision=1, status='pending_review', data=data, html=rendered, created_at=at, updated_at=at, reviewed_at=None, review_note='', activity=[dict(action='submitted', at=at, actor='agent')])
            db.execute('INSERT INTO proposals VALUES (?,?,?,?)', (proposal['id'], data['external_id'], payload, encode(proposal)))
            return proposal

    def list(self):
        with self.tx() as db:
            return [json.loads(row[0]) for row in db.execute('SELECT proposal FROM proposals ORDER BY rowid DESC')]

    @staticmethod
    def _get(db, ident):
        row = db.execute('SELECT proposal FROM proposals WHERE id=?', (ident,)).fetchone()
        if not row:
            raise BridgeError(404, 'Proposal not found')
        return json.loads(row[0])

    def get(self, ident):
        with self.tx() as db:
            return self._get(db, ident)

    def update(self, ident, revision, data, actor):
        data = normalized(data)
        rendered = render(data)
        with self.tx() as db:
            proposal = self._get(db, ident)
            self._revision(proposal, revision)
            if actor == 'agent' and proposal['status'] != 'pending_review':
                raise BridgeError(409, 'Agent edits require pending_review')
            if data['external_id'] != proposal['data']['external_id']:
                raise BridgeError(409, 'external_id is immutable')
            proposal.update(data=data, html=rendered, status='pending_review', reviewed_at=None, review_note='')
            return self._save(db, proposal, 'edited', actor)

    @staticmethod
    def _revision(proposal, revision):
        if type(revision) is not int or revision < 1:
            raise BridgeError(422, 'Revision must be a positive integer')
        if revision != proposal['revision']:
            raise BridgeError(409, 'Revision conflict')

    def review(self, ident, revision, decision, reason):
        if decision not in ('approve', 'reject') or type(reason) is not str or len(reason) > 2000 or (decision == 'reject' and not reason.strip()):
            raise BridgeError(422, 'Invalid review decision or reason')
        with self.tx() as db:
            proposal = self._get(db, ident)
            self._revision(proposal, revision)
            if proposal['status'] != 'pending_review':
                raise BridgeError(409, 'Review requires pending_review')
            proposal.update(status='approved' if decision == 'approve' else 'rejected', reviewed_at=now(), review_note=reason)
            return self._save(db, proposal, decision, 'owner')

    @staticmethod
    def _save(db, proposal, action, actor):
        proposal['revision'] += 1
        proposal['updated_at'] = now()
        proposal['activity'].append(dict(action=action, at=proposal['updated_at'], actor=actor))
        db.execute('UPDATE proposals SET proposal=? WHERE id=?', (encode(proposal), proposal['id']))
        return proposal
