"""Email engine: provider interface, state machine, duplicate-send prevention, audit."""
from __future__ import annotations

import hashlib
import json
import smtplib
import time
from email.message import EmailMessage

from .store import BridgeError

STATES = ('draft', 'pending_approval', 'approved', 'queued', 'sending', 'sent',
          'delivered', 'failed', 'held', 'cancelled')
ALLOWED = {
    'draft': {'pending_approval', 'cancelled'},
    'pending_approval': {'approved', 'held', 'cancelled'},
    'approved': {'queued', 'held', 'cancelled'},
    'queued': {'sending', 'held', 'cancelled'},
    'sending': {'sent', 'failed'},
    'failed': {'queued', 'cancelled'},
    'held': {'queued', 'cancelled'},
    'sent': {'delivered'},
}


class TestProvider:
    name = 'test'

    def __init__(self, outcome='sent'):
        self.outcome = outcome

    def send(self, message):
        if self.outcome == 'fail':
            return {'accepted': False, 'state': 'failed', 'error': 'test provider failure'}
        return {'accepted': True, 'state': 'sent', 'provider_id': 'test-' + hashlib.sha256(str(time.time()).encode()).hexdigest()[:12]}


class SMTPProvider:
    name = 'smtp'

    def __init__(self, host, port=587, username=None, password=None, starttls=True):
        self.host, self.port, self.username, self.password, self.starttls = host, port, username, password, starttls

    def send(self, message):
        email = EmailMessage()
        email['From'] = message['from']
        email['To'] = ', '.join(message['to'])
        email['Subject'] = message['subject']
        email.set_content(message['body'])
        try:
            with smtplib.SMTP(self.host, self.port, timeout=20) as server:
                if self.starttls:
                    server.starttls()
                if self.username:
                    server.login(self.username, self.password)
                refused = server.send_message(email)
        except Exception as error:  # provider failure must be reported, never invented
            return {'accepted': False, 'state': 'failed', 'error': type(error).__name__}
        return {'accepted': not refused, 'state': 'sent' if not refused else 'failed',
                'refused': list(refused) if refused else []}


class Mailer:
    def __init__(self, store, provider=None):
        self.store = store
        self.provider = provider or TestProvider()
        with store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS emails (id TEXT PRIMARY KEY, rfq_id TEXT, state TEXT, subject TEXT, body TEXT, recipients TEXT, dedupe TEXT UNIQUE, created_at TEXT, updated_at TEXT, provider TEXT, provider_id TEXT, error TEXT, events TEXT, cc TEXT, bcc TEXT)')

    def create(self, ident, rfq_id, subject, body, recipients, cc=None, bcc=None):
        if not recipients:
            raise BridgeError(422, 'At least one recipient is required')
        dedupe = hashlib.sha256((ident + rfq_id + subject + ','.join(sorted(recipients)) +
                                 '|' + ','.join(sorted(cc or [])) + '|' +
                                 ','.join(sorted(bcc or []))).encode()).hexdigest()
        stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        with self.store.tx() as db:
            if db.execute('SELECT 1 FROM emails WHERE dedupe=?', (dedupe,)).fetchone():
                raise BridgeError(409, 'duplicate_email')
            db.execute('INSERT INTO emails (id,rfq_id,state,subject,body,recipients,dedupe,'
                       'created_at,updated_at,provider,provider_id,error,events,cc,bcc) '
                       'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (ident, rfq_id, 'draft', subject, body, json.dumps(recipients), dedupe,
                        stamp, stamp, None, None, None,
                        json.dumps([{'at': stamp, 'event': 'created'}]),
                        json.dumps(cc or []), json.dumps(bcc or [])))
        return self.get(ident)

    def get(self, ident):
        with self.store.tx() as db:
            row = db.execute('SELECT * FROM emails WHERE id=?', (ident,)).fetchone()
        if not row:
            raise BridgeError(404, 'Email not found')
        cc = json.loads(row[13]) if len(row) > 13 and row[13] else []
        bcc = json.loads(row[14]) if len(row) > 14 and row[14] else []
        return dict(id=row[0], rfq_id=row[1], state=row[2], subject=row[3], body=row[4],
                    recipients=json.loads(row[5]), created_at=row[7], updated_at=row[8],
                    provider=row[9], provider_id=row[10], error=row[11],
                    events=json.loads(row[12]), cc=cc, bcc=bcc)

    def transition(self, ident, target, actor='owner'):
        email = self.get(ident)
        if target not in ALLOWED.get(email['state'], set()):
            raise BridgeError(409, f"invalid_transition: {email['state']} -> {target}")
        stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        events = email['events'] + [{'at': stamp, 'event': target, 'actor': actor}]
        with self.store.tx() as db:
            db.execute('UPDATE emails SET state=?, updated_at=?, events=? WHERE id=?',
                       (target, stamp, json.dumps(events), ident))
        return self.get(ident)

    def send(self, ident):
        email = self.get(ident)
        if email['state'] != 'queued':
            raise BridgeError(409, 'Email must be queued before sending')
        self.transition(ident, 'sending', 'engine')
        result = self.provider.send({'to': email['recipients'], 'subject': email['subject'],
                                     'body': email['body'], 'from': 'noreply@rfq-desk.local'})
        stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        delivered = bool(result.get('accepted'))
        state = 'sent' if delivered else 'failed'
        events = email['events'] + [{'at': stamp, 'event': 'sending', 'actor': 'engine'},
                                    {'at': stamp, 'event': state, 'provider': self.provider.name,
                                     'provider_id': result.get('provider_id'), 'error': result.get('error')}]
        with self.store.tx() as db:
            db.execute('UPDATE emails SET state=?, updated_at=?, provider=?, provider_id=?, error=?, events=? WHERE id=?',
                       (state, stamp, self.provider.name, result.get('provider_id'), result.get('error'), json.dumps(events), ident))
        return self.get(ident)
