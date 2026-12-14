"""Email engine: provider interface, state machine, duplicate-send prevention, audit.

One rule shapes this module: a provider is handed the message built from the stored row and the
stored attachments, in the same canonical shape the owner approval covers
(:func:`approval_payload`). A provider therefore receives exactly what was approved - recipients,
cc, bcc, subject, body and every attachment digest - and nothing else. A field that is not part
of the message cannot be smuggled in, and an approved field that is missing from the message
(an attachment whose bytes vanished, say) refuses the send instead of quietly dropping it.
"""
from __future__ import annotations

import hashlib
import json
import smtplib
import time
from email.message import EmailMessage

from .attachments import Attachments
from .store import BridgeError

FROM_ADDRESS = 'noreply@rfq-desk.local'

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


def sha256_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _bilingual(value):
    """One bilingual field, canonicalised: both languages, always present, never reordered."""
    value = value if isinstance(value, dict) else {}
    return {'ar': str(value.get('ar') or ''), 'en': str(value.get('en') or '')}


def rfq_content_digest(rfq=None, attachments=(), recipients=()):
    """Canonical digest of the RFQ content an email approval is bound to.

    The digest covers content only: the request's identity, its bilingual title, description and
    sector, its deadline, both platform fields (the tenant the record belongs to and the
    ``platform`` taxonomy), the dispatched supplier/recipient set, and every attachment's name
    and digest.

    Bookkeeping is deliberately outside it - ``updated_at`` stamps, revisions, review/status
    counters, delivery rows and the email row's own send fields. A state change therefore cannot
    silently re-open an approval, and an unrelated counter bump cannot invalidate one that is
    still true. What *does* invalidate it is any change to what the recipient would read.
    """
    from .authz import record_target
    rfq = rfq if isinstance(rfq, dict) else {}
    content = {
        'id': str(rfq.get('id') or ''),
        'title': _bilingual(rfq.get('title')),
        'description': _bilingual(rfq.get('description')),
        'sector': _bilingual(rfq.get('sector')),
        'deadline': str(rfq.get('deadline') or rfq.get('expiry') or ''),
        'platform': str(rfq.get('platform') or ''),
        'tenant': record_target(rfq) or '',
        'recipients': sorted(str(item) for item in (recipients or ())),
        'attachments': sorted(
            ({'language': str(item.get('language') or ''), 'slot': int(item.get('slot') or 0),
              'name': str(item.get('name') or ''), 'sha256': str(item.get('sha256') or '')}
             for item in (attachments or ())),
            key=lambda entry: (entry['language'], entry['slot'], entry['name'], entry['sha256'])),
    }
    canonical = json.dumps(content, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def approval_payload(email, attachments=(), rfq=None, recipients=()):
    """Canonical form of one send, derived from the stored row, its RFQ and its stored files.

    This mirrors the bridge's own payload builder, so the digest an owner approves is computed
    over exactly these fields, and the transport view (:func:`transport_view`) can be compared
    to it field by field. ``rfq_content_sha256`` binds the approval to the content revision of
    the request the email is about; the email row's own bookkeeping (``updated_at``, state,
    provider fields) is not part of the payload.
    """
    body = email.get('body') or ''
    return {
        'email_id': email['id'], 'rfq_id': email['rfq_id'],
        'recipients': sorted(email.get('recipients') or []),
        'cc': sorted(email.get('cc') or []), 'bcc': sorted(email.get('bcc') or []),
        'subject': email.get('subject') or '',
        'body_sha256': sha256_text(body), 'body_bytes': len(body.encode('utf-8')),
        'rfq_content_sha256': rfq_content_digest(rfq, attachments, recipients),
        'attachments': [{'language': item['language'], 'slot': item['slot'],
                         'name': item['name'], 'sha256': item['sha256']}
                        for item in attachments],
    }



def render_message(message):
    """Build the MIME document for one transport message (shared by every provider)."""
    email = EmailMessage()
    email['From'] = message.get('from') or FROM_ADDRESS
    email['To'] = ', '.join(message['to'])
    if message.get('cc'):
        email['Cc'] = ', '.join(message['cc'])
    if message.get('bcc'):
        email['Bcc'] = ', '.join(message['bcc'])
    email['Subject'] = message['subject']
    email.set_content(message.get('body') or '')
    for attachment in message.get('attachments') or []:
        content_type = attachment.get('content_type') or 'application/octet-stream'
        maintype, _, subtype = content_type.partition('/')
        email.add_attachment(attachment['content'], maintype=maintype or 'application',
                             subtype=subtype or 'octet-stream', filename=attachment['name'])
    return email


def envelope(message):
    """Every address this send has to reach: to, cc and bcc."""
    return list(message['to']) + list(message.get('cc') or []) + list(message.get('bcc') or [])


def transport_view(message):
    """What a transport actually carries, expressed in the approval payload's shape.

    Attachment digests are recomputed from the bytes the provider received, and the body digest
    from the body it received, so the comparison is against the payload on the wire - never
    against the row the engine read.

    The RFQ content digest cannot be recomputed here: a provider holds a message, not the
    request record. The engine stamps the digest it computed at send time onto the message, and
    the comparison with the approved payload is what proves the send used the approved revision.
    """
    files = message.get('attachments') or []
    payload = approval_payload(
        {'id': message.get('email_id'), 'rfq_id': message.get('rfq_id'),
         'recipients': message['to'], 'cc': message.get('cc'), 'bcc': message.get('bcc'),
         'subject': message['subject'], 'body': message.get('body') or ''},
        [{'language': item.get('language'), 'slot': item.get('slot'), 'name': item['name'],
          'sha256': hashlib.sha256(item['content']).hexdigest()} for item in files])
    payload['rfq_content_sha256'] = message.get('rfq_sha256') or ''
    return payload


def content_source(store):
    """(stored record, dispatched recipient set) for one RFQ - the content an approval covers.

    Read through the store that owns the row so the send path and the approval path see the same
    data. A missing record is not an error here: the digest then covers an empty content block,
    and a request that is restored later no longer matches the approval that was granted.
    """
    def source(rfq_id):
        from .central import Central
        from .directory import Directory
        try:
            record = Central(store).get(rfq_id).get('record') or {}
        except BridgeError:
            record = {}
        return record, Directory(store).recipients(rfq_id)
    return source



class TestProvider:
    name = 'test'

    def __init__(self, outcome='sent'):
        self.outcome = outcome

    def send(self, message):
        if self.outcome == 'fail':
            return {'accepted': False, 'state': 'failed', 'error': 'test provider failure'}
        return {'accepted': True, 'state': 'sent', 'provider_id': 'test-' + hashlib.sha256(str(time.time()).encode()).hexdigest()[:12]}


class RecordingProvider:
    """Mock SMTP transport: records the exact message it was asked to put on the wire.

    It renders the real MIME document with the same function :class:`SMTPProvider` uses, keeps
    the rendered bytes and the canonical transport view, and opens no socket - nothing leaves
    the process. Injected through ``Mailer(store, provider=...)`` it is the capture point for
    "the approved payload is what reached transport" tests.
    """

    name = 'recording'

    def __init__(self, failing=False):
        self.failing = bool(failing)
        self.calls = []

    def fail(self, failing=True):
        self.failing = bool(failing)
        return self

    def send(self, message):
        rendered = render_message(message)
        raw = rendered.as_bytes()
        self.calls.append({
            'transport': transport_view(message),
            'envelope': envelope(message),
            'mime_bytes': len(raw),
            'mime_sha256': hashlib.sha256(raw).hexdigest(),
            'mime_raw': raw,
            'sent_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        })
        if self.failing:
            return {'accepted': False, 'state': 'failed', 'error': 'recording provider failure'}
        return {'accepted': True, 'state': 'sent',
                'provider_id': 'rec-' + str(len(self.calls))}


class SMTPProvider:
    name = 'smtp'

    def __init__(self, host, port=587, username=None, password=None, starttls=True):
        self.host, self.port, self.username, self.password, self.starttls = host, port, username, password, starttls

    def send(self, message):
        email = render_message(message)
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
    def __init__(self, store, provider=None, attachments=None, content=None):
        self.store = store
        self.provider = provider or TestProvider()
        # The attachment set is the one the approval covers; sending must use the same source.
        self.attachments = attachments or Attachments(store)
        # The RFQ content the approval is bound to, read from the store at send time.
        self.content = content or content_source(store)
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

    def attachment_set(self, rfq_id):
        """The verified bytes of every attachment the approval covers.

        `Attachments.read` recomputes the digest of the bytes it returns, so a replaced or
        truncated blob raises here rather than being attached as something else.
        """
        files = []
        for item in self.attachments.list(rfq_id):
            record, blob = self.attachments.read(rfq_id, item['language'], item['slot'])
            files.append({**record, 'content': blob})
        return files

    def transport_message(self, email, files, rfq=None, recipients=()):
        """The message a provider receives: exactly the approved fields, nothing more."""
        intent = approval_payload(email, files, rfq=rfq, recipients=recipients)
        return {
            'from': FROM_ADDRESS,
            'to': list(intent['recipients']), 'cc': list(intent['cc']),
            'bcc': list(intent['bcc']), 'subject': intent['subject'],
            'body': email.get('body') or '',
            'email_id': intent['email_id'], 'rfq_id': intent['rfq_id'],
            'rfq_sha256': intent['rfq_content_sha256'],
            'attachments': [{'language': item['language'], 'slot': item['slot'],
                             'name': item['name'], 'sha256': item['sha256'],
                             'content_type': item.get('type') or 'application/octet-stream',
                             'content': item['content']} for item in files],
        }

    def approval_view(self, email, rfq=None, recipients=()):
        """The exact payload an owner approval must cover for this stored row.

        One builder, exposed on the engine, so the bridge that files the approval and the send
        that spends it cannot drift apart.
        """
        return approval_payload(email, self.attachments.list(email['rfq_id']), rfq=rfq,
                                recipients=recipients)

    def send(self, ident):
        email = self.get(ident)
        if email['state'] != 'queued':
            raise BridgeError(409, 'Email must be queued before sending')
        # Build the whole message before the row leaves 'queued': a missing or corrupted
        # attachment must refuse the send, never produce a partial external email.
        files = self.attachment_set(email['rfq_id'])
        rfq, recipients = self.content(email['rfq_id'])
        message = self.transport_message(email, files, rfq=rfq, recipients=recipients)
        self.transition(ident, 'sending', 'engine')
        result = self.provider.send(message)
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
