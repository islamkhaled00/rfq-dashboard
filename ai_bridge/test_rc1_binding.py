"""RC.1-C regression tests: an approval is bound to the exact payload that reaches transport.

Two levels, both executable here and neither using the network, a real mailbox, a real platform
or a Cloudflare service:

* **Email** - the bridge's :class:`~ai_bridge.mailer.Mailer` is given a recording provider
  (:class:`~ai_bridge.mailer.RecordingProvider`) through its injectable provider argument. Every
  send is captured as the MIME document plus the envelope it would hand to SMTP, in the same
  canonical shape the owner approval covers. The tools ``send_email``, ``send_rfq_email`` and
  ``resume_email_sending`` are driven for real through MCP; mutating one material field at a
  time must refuse the send *and* leave the capture untouched. A separate case pushes the same
  message through the real :class:`~ai_bridge.mailer.SMTPProvider` into a loopback SMTP sink and
  proves the bytes on the wire are the bytes that were approved.
* **Publication** - :class:`~ai_bridge.connectors.PublicationExecutor` is driven against two
  in-process instances of the existing mock connector (``engineer/mock_connector/server.py``),
  one per publication target. The mock logs the exact request body it received, so the
  assertion "the approved payload reached transport" is made on the receiving side, and the
  assertion "no transport call happened" is an empty log on the other instance.

Approvals are filed through the running bridge (local, non-authoritative mode) and consumed by
the execution path, so the digest under test is the one the bridge itself computed.

Every negative assertion is single-shot: one call, one expected refusal. Nothing is retried
until it passes.

Delivery semantics: this suite proves *the approved payload is what reached transport* and *at
most one attempt per approval*. Exactly-once external delivery is NOT claimed - see
``engineer/mock_connector/DELIVERY-GUARANTEES.md``.
"""
import importlib.util
import json
import os
import re
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
MOCK_CONNECTOR = ROOT / 'engineer' / 'mock_connector' / 'server.py'
DELIVERY_DOC = ROOT / 'engineer' / 'mock_connector' / 'DELIVERY-GUARANTEES.md'
MOCK_TOKEN = 'dev-token-not-a-secret'

SCOPES = ['mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update', 'rfq.approve',
          'rfq.delete', 'rfq.restore', 'rfq.publish', 'rfq.unpublish', 'attachments.read',
          'attachments.write', 'attachments.delete', 'sectors.read', 'suppliers.read',
          'quotations.read', 'mail.read', 'mail.send', 'reports.read', 'reports.export',
          'data.export', 'platforms.read', 'audit.read']


def record(ident, target='made-eg', title='طلب', description='وصف'):
    return {
        'id': ident, 'title': {'ar': title, 'en': 'Request'},
        'company': {'ar': 'شركة', 'en': 'Company'}, 'sector': {'ar': 'قطاع', 'en': 'Sector'},
        'description': {'ar': description, 'en': 'Description'},
        'location': {'ar': 'مصر', 'en': 'Egypt'}, 'platform': 'supply', 'status': 'draft',
        'expiry': '2027-12-31', 'reference': 'REF-' + ident,
        'reporting': {'platformId': target, 'reference': 'P-' + ident},
        'offers': [], 'activity': [],
    }


def load_module(name, path):
    """Load a standalone script as its own module object (each gets its own global STATE)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BridgeCase(unittest.TestCase):
    """A live bridge in local development mode with a recording email provider.

    Subclasses that need fixtures which must exist *before* the bridge starts (a mock connector
    and its port, say) override :meth:`prepare`; subclasses that must write to the store the
    bridge reads override :meth:`ready`.
    """

    @classmethod
    def prepare(cls):
        """Steps that must run before ``create_app`` (fixture servers, environment switches)."""
        return None

    @classmethod
    def ready(cls):
        """Steps that run once the store exists (platform registration, seed rows)."""
        return None

    @classmethod
    def setUpClass(cls):
        import uvicorn
        import httpx2
        import ai_bridge.server as bridge_server
        from ai_bridge.mailer import RecordingProvider
        from ai_bridge.store import Store

        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.provider = RecordingProvider()
        cls.prepare()

        # The provider is injected, not edited into the server: the engine already takes a
        # provider, and this is the same seam a deployment uses for SMTP.
        class _RecordingMailer(bridge_server.Mailer):
            def __init__(self, store, provider=None, attachments=None):
                super().__init__(store, provider=provider or cls.provider, attachments=attachments)

        cls._real_mailer = bridge_server.Mailer
        bridge_server.Mailer = _RecordingMailer
        try:
            sock = socket.socket()
            sock.bind(('127.0.0.1', 0))
            cls.port = sock.getsockname()[1]
            cls.base = f'http://127.0.0.1:{cls.port}'
            cls.origin = 'http://127.0.0.1:8788'
            cls.app = bridge_server.create_app(Path(cls.tmp.name), cls.port, cls.origin)
        finally:
            bridge_server.Mailer = cls._real_mailer

        cls.server = uvicorn.Server(uvicorn.Config(cls.app, host='127.0.0.1', port=cls.port,
                                                  access_log=False, log_level='critical'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets': [sock]}, daemon=True)
        cls.thread.start()
        for _ in range(120):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('bridge failed to start')
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False, timeout=90)
        link = (Path(cls.tmp.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True},
                             headers=cls.headers).status_code == 200
        # The actor is an unrestricted engineer credential (as in the other acceptance suites);
        # platform restriction is exercised separately, not used to mask a tool failure.
        cls.client = cls.http.post('/api/ai/clients', json={
            'name': 'rc1', 'scopes': SCOPES, 'platforms': [], 'platform_mode': 'all',
            'expires_in_hours': None, 'kind': 'engineer',
            'rate_limit': 5000}, headers=cls.headers).json()
        cls.actor = {'id': cls.client['id'], 'kind': 'engineer', 'platform_mode': 'all',
                     'scopes': list(SCOPES)}
        cls.store = Store(Path(cls.tmp.name))
        cls.ready()

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        # The backup runner is app-owned: close it before the data directory goes away, so the
        # store's SQLite handle is gone before Windows is asked to delete the file.
        cls.app.backup_jobs.close()
        cls.tmp.cleanup()

    # --- HTTP / approval plumbing -------------------------------------------
    def bearer(self, token=None):
        return {'Authorization': 'Bearer ' + (token or self.client['token'])}

    def request_approval(self, tool, target, params=None, token=None):
        response = self.http.post('/api/ai/approvals', json={
            'tool': tool, 'target': target, 'params': params or {}, 'reason': 'rc1'},
            headers=self.bearer(token))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def approve(self, tool, target, params=None):
        """File and grant an approval; returns the payload the bridge computed for it."""
        requested = self.request_approval(tool, target, params)
        decided = self.http.post(f"/api/ai/approvals/{requested['id']}/decision",
                                 json={'decision': 'approve'}, headers=self.headers)
        self.assertEqual(decided.status_code, 200, decided.text)
        return requested.get('params') or {}

    def payload_of(self, tool, ident):
        """Ask the bridge what it computed for this operation (the approval it wants)."""
        response = self.http.post('/api/ai/approvals', json={
            'tool': tool, 'target': ident, 'params': {'id': ident}, 'reason': 'rc1'},
            headers=self.bearer())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json().get('params') or {}

    # --- records and mail ---------------------------------------------------
    def make_rfq(self, ident, target='made-eg', title='طلب'):
        result = self.mcp('create_rfq', {'record': record(ident, target, title)})
        self.assertFalse(result.is_error, self.text(result))
        return ident

    def edit_rfq(self, ident, revision, patch):
        result = self.mcp('update_rfq', {'id': ident, 'revision': revision, 'patch': patch})
        self.assertFalse(result.is_error, self.text(result))

    def make_email(self, rfq_id='RC1-1', subject='Quote request', body='hello',
                   to=None, cc=None, bcc=None):
        created = self.http.post('/api/ai/emails', json={
            'rfq_id': rfq_id, 'subject': subject, 'body': body,
            'recipients': to or ['a@example.invalid'], 'cc': cc or [], 'bcc': bcc or []},
            headers=self.headers)
        self.assertEqual(created.status_code, 200, created.text)
        ident = created.json()['id']
        for action in ('submit', 'approve'):
            step = self.http.post(f'/api/ai/emails/{ident}/{action}', json={},
                                  headers=self.headers)
            self.assertEqual(step.status_code, 200, f'{action}: {step.text[:200]}')
        return ident

    def email_state(self, ident):
        response = self.http.get(f'/api/ai/emails/{ident}', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['state']

    def edit_email(self, ident, **fields):
        """Write behind the API's back, the way a compromised or careless writer would."""
        db = sqlite3.connect(Path(self.tmp.name) / 'rfq.sqlite3')
        for column, value in fields.items():
            stored = json.dumps(value) if isinstance(value, list) else value
            db.execute(f'UPDATE emails SET {column}=? WHERE id=?', (stored, ident))
        db.commit()
        db.close()

    def change_rfq_record(self, rfq_id, mutate):
        """Rewrite the *stored* RFQ content behind the API's back.

        No revision bump, no status change, no updated_at - only the content field the caller
        mutates. That isolates the content digest from every bookkeeping field the approval must
        be indifferent to.
        """
        db = sqlite3.connect(Path(self.tmp.name) / 'rfq.sqlite3')
        row = db.execute('SELECT payload FROM central_drafts WHERE id=?', (rfq_id,)).fetchone()
        self.assertIsNotNone(row, f'{rfq_id} is not a stored draft')
        item = json.loads(row[0])
        mutate(item['record'])
        db.execute('UPDATE central_drafts SET payload=? WHERE id=?',
                   (json.dumps(item, ensure_ascii=False), rfq_id))
        db.commit()
        db.close()

    def store_record(self, rfq_id):
        from ai_bridge.central import Central
        return Central(self.store).get(rfq_id).get('record') or {}

    def store_recipients(self, rfq_id):
        from ai_bridge.directory import Directory
        return Directory(self.store).recipients(rfq_id)

    def store_mail(self, ident):
        from ai_bridge.mailer import Mailer
        return Mailer(self.store).get(ident)

    def store_files(self, rfq_id):
        from ai_bridge.attachments import Attachments
        return Attachments(self.store).list(rfq_id)

    def assert_transport_equals_approval(self, capture, approved):
        """The transport capture is field-for-field the payload the owner approved."""
        self.assertEqual(capture['transport'], approved)
        self.assertEqual(sorted(capture['envelope']),
                         sorted(approved['recipients'] + approved['cc'] + approved['bcc']))

    def dispatched_to(self, rfq_id, supplier_ids):
        """Record a supplier dispatch for an RFQ (the RFQ's own recipient set)."""
        response = self.http.post('/api/ai/dispatches', json={
            'rfq_id': rfq_id, 'supplier_ids': list(supplier_ids)}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def attach(self, rfq_id, slot=0, language='ar', name='spec.pdf',
               blob=b'approved attachment bytes'):
        from ai_bridge.attachments import Attachments
        return Attachments(self.store).save(rfq_id, language, slot, name, blob,
                                            'application/pdf')

    def detach(self, rfq_id, slot=0, language='ar'):
        from ai_bridge.attachments import Attachments
        Attachments(self.store).delete(rfq_id, language, slot)

    # --- MCP ----------------------------------------------------------------
    def mcp(self, tool, args, expect=None):
        """Call one MCP tool and, when it fails unexpectedly, show what actually came back."""
        import asyncio
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with httpx2.AsyncClient(headers=self.bearer(), timeout=120) as http:
                async with streamable_http_client(self.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, args)
        result = asyncio.run(run())
        if expect == 'ok' and result.is_error:
            self.fail(f'{tool} failed: isError=True content={result.content!r}')
        return result

    def text(self, result):
        return result.content[0].text if result.content else ''


class Rc1BindingTests(BridgeCase):
    """The pre-existing local-mode proof: an approval names the payload, not just the target."""

    def test_01_email_approval_covers_the_payload(self):
        self.make_rfq('RC1-1')
        ident = self.make_email()
        payload = self.mcp('send_email', {'id': ident})
        self.assertTrue(payload.is_error)
        self.assertIn('approval_required', self.text(payload))
        # The bridge computed the payload: recipients, subject, body digest, the RFQ content
        # revision and the attachment set.
        detail = self.request_approval('send_email', ident, {'probe': 1})
        shown = detail['params']
        for field in ('email_id', 'rfq_id', 'recipients', 'subject', 'body_sha256',
                      'rfq_content_sha256', 'attachments'):
            self.assertIn(field, shown)
        self.assertNotIn('probe', shown)

    def test_02_changing_the_body_invalidates_the_approval(self):
        ident = self.make_email(body='original body')
        self.approve('send_email', ident)
        self.edit_email(ident, body='tampered body')
        before = len(self.provider.calls)
        refused = self.mcp('send_email', {'id': ident})
        self.assertTrue(refused.is_error)
        self.assertIn('approval_required', self.text(refused))
        self.assertEqual(len(self.provider.calls), before, 'a refused send reached the provider')

    def test_03_changing_the_recipients_invalidates_the_approval(self):
        ident = self.make_email()
        self.approve('send_email', ident)
        self.edit_email(ident, recipients=['attacker@example.invalid'])
        refused = self.mcp('send_email', {'id': ident})
        self.assertTrue(refused.is_error)
        self.assertIn('approval_required', self.text(refused))

    # ---------- publication approvals are bound to platform + revision ----------
    def test_04_publish_approval_is_bound_to_the_stored_platform(self):
        self.make_rfq('RC1-2', 'made-eg')
        self.make_rfq('RC1-4', 'tenders-sa')
        payload = self.payload_of('publish_rfq', 'RC1-2')
        self.assertEqual(payload['platform'], 'made-eg')
        self.approve('publish_rfq', 'RC1-2', payload)

        # a) an approval for one RFQ cannot publish another
        other = self.mcp('publish_rfq', {'record': record('RC1-4', 'tenders-sa')})
        self.assertTrue(other.is_error)
        self.assertIn('approval_required', self.text(other))

        # b) the caller cannot redirect execution to another platform: the stored record is the
        #    authority, so a caller that claims tenders-sa still runs the approved made-eg payload
        substituted = self.mcp('publish_rfq', {'record': record('RC1-2', 'tenders-sa')})
        self.assertTrue(substituted.is_error)
        self.assertIn('integration_unavailable', self.text(substituted))

        # c) changing the *stored* tenant invalidates the approval
        self.edit_rfq('RC1-2', 1, {'reporting': {'platformId': 'tenders-sa',
                                                 'reference': 'P-RC1-2'}})
        after = self.mcp('publish_rfq', {'record': record('RC1-2', 'tenders-sa')})
        self.assertTrue(after.is_error)
        self.assertIn('approval_required', self.text(after))

    def test_05_editing_the_record_invalidates_the_publish_approval(self):
        self.make_rfq('RC1-3')
        payload = self.payload_of('publish_rfq', 'RC1-3')
        self.approve('publish_rfq', 'RC1-3', payload)
        self.edit_rfq('RC1-3', 1, {'title': {'ar': 'عنوان معدل', 'en': 'Edited title'}})
        refused = self.mcp('publish_rfq', {'record': record('RC1-3')})
        self.assertTrue(refused.is_error)
        self.assertIn('approval_required', self.text(refused))


class EmailTransportTests(BridgeCase):
    """The approved email payload is exactly what the transport receives."""

    def test_01_send_email_transport_carries_the_approved_payload(self):
        self.make_rfq('MT-1')
        self.attach('MT-1', 0, 'ar', 'spec-ar.pdf', b'ar bytes')
        self.attach('MT-1', 1, 'en', 'spec-en.pdf', b'en bytes')
        ident = self.make_email('MT-1', 'Quote request', 'hello from the bridge',
                                to=['buyer@example.invalid'], cc=['cc@example.invalid'],
                                bcc=['audit@example.invalid'])
        approved = self.approve('send_email', ident)

        # The two payload builders must agree, or the approval would cover something else.
        from ai_bridge.mailer import approval_payload
        mail = self.store_mail(ident)
        self.assertEqual(approval_payload(mail, self.store_files('MT-1'),
                                          rfq=self.store_record('MT-1'),
                                          recipients=self.store_recipients('MT-1')), approved)
        self.assertIn('rfq_content_sha256', approved)

        before = len(self.provider.calls)
        sent = self.mcp('send_email', {'id': ident}, expect='ok')
        result = json.loads(self.text(sent))
        self.assertEqual(result['state'], 'sent', self.text(sent))
        self.assertEqual(len(self.provider.calls), before + 1)
        capture = self.provider.calls[-1]
        self.assert_transport_equals_approval(capture, approved)
        self.assertEqual(capture['transport']['attachments'], approved['attachments'])
        # The MIME document really carries the approved attachment bytes and names.
        self.assertIn(b'spec-ar.pdf', capture['mime_raw'])
        self.assertEqual(capture['mime_bytes'], len(capture['mime_raw']))

    def test_02_send_rfq_email_transport_carries_the_approved_payload(self):
        self.make_rfq('MT-2')
        ident = self.make_email('MT-2', 'RFQ dispatch', 'rfq body')
        approved = self.approve('send_rfq_email', ident)
        before = len(self.provider.calls)
        sent = self.mcp('send_rfq_email', {'id': ident}, expect='ok')
        self.assertEqual(json.loads(self.text(sent))['state'], 'sent', self.text(sent))
        self.assertEqual(len(self.provider.calls), before + 1)
        self.assert_transport_equals_approval(self.provider.calls[-1], approved)

    def test_03_resume_email_sending_transport_carries_the_approved_payload(self):
        self.make_rfq('MT-3')
        ident = self.make_email('MT-3', 'Resumed dispatch', 'resume body')
        first = self.approve('send_email', ident)
        self.assertTrue(first)
        self.provider.fail(True)
        failed = self.mcp('send_email', {'id': ident}, expect='ok')
        self.assertEqual(json.loads(self.text(failed))['state'], 'failed', self.text(failed))

        # A failed attempt spent its approval; resuming needs a new one, bound to the row now.
        resumed = self.approve('resume_email_sending', ident)
        self.provider.fail(False)
        before = len(self.provider.calls)
        sent = self.mcp('resume_email_sending', {'id': ident}, expect='ok')
        self.assertEqual(json.loads(self.text(sent))['state'], 'sent', self.text(sent))
        self.assertEqual(len(self.provider.calls), before + 1)
        self.assert_transport_equals_approval(self.provider.calls[-1], resumed)

    # ---------- one material field at a time: refusal and no transport ----------
    def assert_mutation_refused(self, label, mutate, prepare=None):
        from ai_bridge.approvals import params_digest
        rfq = 'MUT-' + label
        self.make_rfq(rfq)
        if prepare:
            prepare(rfq)
        ident = self.make_email(rfq, 'Mutation ' + label, 'approved body')
        approved = self.approve('send_email', ident)
        self.assertTrue(approved['recipients'])
        approved_digest = params_digest('send_email', ident, approved)
        before_calls = len(self.provider.calls)
        mutate(rfq, ident)
        refused = self.mcp('send_email', {'id': ident})           # single shot, no retry
        self.assertTrue(refused.is_error, f'{label}: send succeeded after mutation')
        message = self.text(refused)
        self.assertIn('approval_required', message, label)
        # The refusal names the digest the bridge now computes: it must differ from the one the
        # owner approved, which is what "the approval no longer matches" means concretely.
        wanted = re.search(r'params ([0-9a-f]{12})', message)
        self.assertIsNotNone(wanted, f'{label}: refusal carried no digest: {message}')
        self.assertNotEqual(wanted.group(1), approved_digest[:12],
                            f'{label}: the digest did not change, so the refusal is not binding')
        self.assertEqual(len(self.provider.calls), before_calls,
                         f'{label}: a mutated payload reached the transport')
        self.assertEqual(self.email_state(ident), 'approved',
                         f'{label}: the refusal left the email in an unexpected state')

    def test_04_to_change_is_refused_and_never_transported(self):
        self.assert_mutation_refused(
            'to', lambda rfq, ident: self.edit_email(ident, recipients=['attacker@example.invalid']))

    def test_05_cc_change_is_refused_and_never_transported(self):
        self.assert_mutation_refused(
            'cc', lambda rfq, ident: self.edit_email(ident, cc=['attacker-cc@example.invalid']))

    def test_06_bcc_change_is_refused_and_never_transported(self):
        self.assert_mutation_refused(
            'bcc', lambda rfq, ident: self.edit_email(ident, bcc=['attacker-bcc@example.invalid']))

    def test_07_subject_change_is_refused_and_never_transported(self):
        self.assert_mutation_refused('subject',
                                     lambda rfq, ident: self.edit_email(ident, subject='Rewritten'))

    def test_08_body_change_is_refused_and_never_transported(self):
        self.assert_mutation_refused('body',
                                     lambda rfq, ident: self.edit_email(ident, body='Rewritten'))

    def test_09_rfq_repoint_is_refused_and_never_transported(self):
        self.make_rfq('MUT-other')
        self.assert_mutation_refused('rfq',
                                     lambda rfq, ident: self.edit_email(ident, rfq_id='MUT-other'))

    def test_10_attachment_added_after_approval_is_refused(self):
        self.assert_mutation_refused(
            'attach-add', lambda rfq, ident: self.attach(rfq, 2, 'en', 'late.pdf', b'late bytes'))

    def test_11_attachment_removed_after_approval_is_refused(self):
        self.assert_mutation_refused(
            'attach-del', lambda rfq, ident: self.detach(rfq, 0, 'ar'),
            prepare=lambda rfq: self.attach(rfq, 0, 'ar', 'spec.pdf', b'approved bytes'))

    def test_12_attachment_replaced_after_approval_is_refused(self):
        self.assert_mutation_refused(
            'attach-swap',
            lambda rfq, ident: self.attach(rfq, 0, 'ar', 'swapped.pdf', b'swapped bytes'),
            prepare=lambda rfq: self.attach(rfq, 0, 'ar', 'spec.pdf', b'approved bytes'))

    def test_13_a_late_attachment_is_carried_by_a_fresh_approval(self):
        """The guard is binding, not a blanket refusal: re-approving sends the new set."""
        self.make_rfq('MUT-fresh')
        ident = self.make_email('MUT-fresh', 'Fresh', 'fresh body')
        self.approve('send_email', ident)
        self.attach('MUT-fresh', 0, 'ar', 'added.pdf', b'added bytes')
        again = self.approve('send_email', ident)
        self.assertEqual([item['name'] for item in again['attachments']], ['added.pdf'])
        before = len(self.provider.calls)
        sent = self.mcp('send_email', {'id': ident}, expect='ok')
        self.assertEqual(json.loads(self.text(sent))['state'], 'sent', self.text(sent))
        self.assertEqual(len(self.provider.calls), before + 1)
        self.assert_transport_equals_approval(self.provider.calls[-1], again)

    # ---------- the real SMTP transport, over loopback ----------
    def test_14_smtp_provider_puts_the_approved_fields_on_the_wire(self):
        from ai_bridge.attachments import Attachments
        from ai_bridge.mailer import SMTPProvider, transport_view
        self.make_rfq('MT-WIRE')
        self.attach('MT-WIRE', 0, 'ar', 'wire.pdf', b'wire bytes')
        ident = self.make_email('MT-WIRE', 'Wire subject', 'wire body',
                                to=['buyer@example.invalid'], cc=['cc@example.invalid'],
                                bcc=['secret@example.invalid'])
        approved = self.approve('send_email', ident)
        mail = self.store_mail(ident)
        files = []
        for item in Attachments(self.store).list('MT-WIRE'):
            record, blob = Attachments(self.store).read('MT-WIRE', item['language'], item['slot'])
            files.append((record, blob))
        message = {
            'from': 'noreply@rfq-desk.local', 'to': approved['recipients'],
            'cc': approved['cc'], 'bcc': approved['bcc'], 'subject': approved['subject'],
            'body': mail['body'], 'email_id': approved['email_id'],
            'rfq_id': approved['rfq_id'],
            'rfq_sha256': approved['rfq_content_sha256'],
            'attachments': [{'language': item['language'], 'slot': item['slot'],
                             'name': item['name'], 'sha256': item['sha256'],
                             'content_type': item['type'], 'content': blob}
                            for item, blob in files],
        }
        self.assertEqual(transport_view(message), approved)

        sink = SMTPSink()
        try:
            result = SMTPProvider('127.0.0.1', sink.port, starttls=False).send(message)
        finally:
            sink.close()
        self.assertTrue(result['accepted'], result)
        self.assertEqual(len(sink.messages), 1)
        wire = sink.messages[0]
        self.assertEqual(sorted(wire['envelope']),
                         sorted(approved['recipients'] + approved['cc'] + approved['bcc']))
        self.assertIn(b'Subject: Wire subject', wire['raw'])
        self.assertIn(b'wire body', wire['raw'])
        self.assertIn(b'wire.pdf', wire['raw'])
        # The blind copy is on the envelope and never in the headers.
        self.assertNotIn(b'secret@example.invalid', wire['raw'])


class SMTPSink:
    """A minimal SMTP server on loopback that records the envelope and the raw message.

    It exists so one case can prove the *real* SMTP transport (not only the recorder) puts the
    approved fields on a wire. Nothing is relayed and nothing leaves 127.0.0.1.
    """

    def __init__(self):
        self.messages = []
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.running = True
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass

    def _serve(self):
        while self.running:
            try:
                connection, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(connection,), daemon=True).start()

    def _session(self, connection):
        with connection:
            handle = connection.makefile('rwb', buffering=0)
            if handle is None:
                return
            handle.write(b'220 sink.invalid ESMTP\r\n')
            envelope, message = [], b''
            while True:
                line = handle.readline()
                if not line:
                    return
                verb = line.strip().split(b' ')[0].upper()
                if verb in (b'EHLO', b'HELO'):
                    handle.write(b'250 ok\r\n')
                elif verb == b'MAIL':
                    handle.write(b'250 ok\r\n')
                elif verb == b'RCPT':
                    envelope.append(line.decode('utf-8', 'replace').split(':', 1)[1]
                                    .strip().strip('<>'))
                    handle.write(b'250 ok\r\n')
                elif verb == b'DATA':
                    handle.write(b'354 end with a line containing only a period\r\n')
                    chunks = []
                    while True:
                        chunk = handle.readline()
                        if not chunk or chunk in (b'.\r\n', b'.\n'):
                            break
                        chunks.append(chunk[1:] if chunk.startswith(b'..') else chunk)
                    message = b''.join(chunks)
                    handle.write(b'250 accepted\r\n')
                elif verb == b'RSET':
                    envelope, message = [], b''
                    handle.write(b'250 ok\r\n')
                elif verb == b'QUIT':
                    handle.write(b'221 bye\r\n')
                    self.messages.append({'envelope': envelope, 'raw': message})
                    return
                else:
                    handle.write(b'250 ok\r\n')


class PublicationTransportTests(BridgeCase):
    """The approved publication intent is exactly what the mock connector receives."""

    @classmethod
    def setUpClass(cls):
        from ai_bridge.approvals import Approvals
        from ai_bridge.central import Central
        from ai_bridge.connectors import (Connectors, PublicationExecutor,
                                          PublicationTransport, DELIVERY_SEMANTICS)
        from ai_bridge.platforms import Platforms
        from http.server import ThreadingHTTPServer

        super().setUpClass()
        cls.DELIVERY_SEMANTICS = DELIVERY_SEMANTICS
        cls.mocks, cls.servers = {}, {}
        for target in ('made-eg', 'tenders-sa'):
            module = load_module('mock_connector_' + target.replace('-', '_'), MOCK_CONNECTOR)
            module.seed()
            httpd = ThreadingHTTPServer(('127.0.0.1', 0), module.Handler)
            cls.mocks[target] = module
            cls.servers[target] = (httpd, threading.Thread(target=httpd.serve_forever, daemon=True))
            cls.servers[target][1].start()

        cls.central = Central(cls.store)
        cls.platforms = Platforms(cls.store)
        with cls.store.tx() as db:
            for target, (httpd, _) in cls.servers.items():
                db.execute('INSERT OR REPLACE INTO platforms VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                           (target, target, None,
                            f'http://127.0.0.1:{httpd.server_address[1]}', 'api_key',
                            json.dumps(['publish', 'unpublish', 'read', 'create', 'approve']),
                            1, 'never_tested', None, None, '2026-01-01T00:00:00Z'))
        cls.connectors = Connectors(cls.platforms, cls.store)
        cls.approvals = Approvals(cls.store)
        ports = {httpd.server_address[1] for httpd, _ in cls.servers.values()}
        cls.executor = PublicationExecutor(
            cls.connectors, cls.approvals,
            records=lambda ident: cls.central.get(ident).get('record') or {},
            dispatch=PublicationTransport(cls.connectors, credential=lambda _pid: MOCK_TOKEN,
                                          allow_development=True, allowed_ports=ports))

    @classmethod
    def tearDownClass(cls):
        for httpd, thread in cls.servers.values():
            httpd.shutdown()
            httpd.server_close()
            thread.join(5)
        super().tearDownClass()

    # --- mock connector plumbing -------------------------------------------
    def mock(self, target, path, method='GET', body=None):
        import urllib.request
        data = None if body is None else json.dumps(body).encode('utf-8')
        request = urllib.request.Request(
            f'http://127.0.0.1:{self.servers[target][0].server_address[1]}{path}',
            data=data, method=method)
        request.add_header('content-type', 'application/json')
        request.add_header('authorization', 'Bearer ' + MOCK_TOKEN)
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b'{}')

    def mock_registers(self, target, ident):
        """Seed the mock with an approved record, which is what a publish call expects."""
        self.mock(target, '/v1/rfqs', 'POST', {'record': record(ident, target)})
        self.mock(target, f'/v1/rfqs/{ident}/approve', 'POST', {'revision': 1})

    def publications(self, target, rfq_id=None):
        items = self.mock(target, '/v1/publications')[1]['items']
        return [item for item in items if rfq_id is None or item['rfq_id'] == rfq_id]

    # --- positive path ------------------------------------------------------
    def test_01_approved_publish_reaches_its_connector_with_the_approved_payload(self):
        self.make_rfq('PT-1', 'made-eg')
        self.mock_registers('made-eg', 'PT-1')
        approved = self.approve('publish_rfq', 'PT-1')
        self.assertEqual(approved['platform'], 'made-eg')

        result = self.executor.execute(self.actor, 'publish_rfq', 'PT-1')

        self.assertEqual(result['intent'], approved)
        self.assertEqual(result['platform'], 'made-eg')
        self.assertEqual(result['response_status'], 202)
        received = self.publications('made-eg', 'PT-1')
        self.assertEqual(len(received), 1, received)
        body = dict(received[0]['request'])
        self.assertEqual(body.pop('approval_id'), result['approval_id'])
        self.assertEqual(body, approved, 'the connector did not receive the approved payload')
        self.assertEqual(received[0]['status'], 202)
        self.assertEqual(self.publications('tenders-sa', 'PT-1'), [])
        # The tool is wired to the same executor now; this approval is already spent, so the
        # call refuses and opens no second connection.
        tool = self.mcp('publish_rfq', {'record': record('PT-1', 'made-eg')})
        self.assertIn('approval_required', self.text(tool))
        self.assertEqual(len(self.publications('made-eg', 'PT-1')), 1)

    def test_02_unpublish_uses_its_own_approval_and_reaches_the_connector(self):
        self.make_rfq('PT-2', 'made-eg')
        self.mock_registers('made-eg', 'PT-2')
        self.approve('publish_rfq', 'PT-2')
        self.executor.execute(self.actor, 'publish_rfq', 'PT-2')

        approved = self.approve('unpublish_rfq', 'PT-2')
        self.assertEqual(approved['operation'], 'unpublish')
        result = self.executor.execute(self.actor, 'unpublish_rfq', 'PT-2')
        self.assertEqual(result['response_status'], 200)
        entries = [item for item in self.publications('made-eg') if item['rfq_id'] == 'PT-2']
        self.assertEqual([item['operation'] for item in entries], ['publish', 'unpublish'])
        body = dict(entries[-1]['request'])
        body.pop('approval_id')
        self.assertEqual(body, approved)

    # --- negative paths: one shot each --------------------------------------
    def test_03_platform_substitution_is_refused_before_transport(self):
        self.make_rfq('PT-3', 'made-eg')
        self.mock_registers('made-eg', 'PT-3')
        self.mock_registers('tenders-sa', 'PT-3')
        approved = self.approve('publish_rfq', 'PT-3')

        # The approval names made-eg; a payload that claims tenders-sa is a different operation.
        forged = dict(approved, platform='tenders-sa')
        from ai_bridge.store import BridgeError
        with self.assertRaises(BridgeError) as refusal:
            self.approvals.consume(self.actor, 'publish_rfq', 'PT-3', forged)
        self.assertEqual(refusal.exception.status, 428, str(refusal.exception))
        self.assertEqual(self.publications('made-eg', 'PT-3'), [])
        self.assertEqual(self.publications('tenders-sa', 'PT-3'), [])
        # The executor exposes no platform override at all.
        import inspect
        self.assertNotIn('platform', inspect.signature(self.executor.execute).parameters)

    def test_04_a_changed_stored_platform_is_refused_before_transport(self):
        self.make_rfq('PT-4', 'made-eg')
        self.mock_registers('made-eg', 'PT-4')
        self.mock_registers('tenders-sa', 'PT-4')
        self.approve('publish_rfq', 'PT-4')
        self.edit_rfq('PT-4', 1, {'reporting': {'platformId': 'tenders-sa',
                                               'reference': 'P-PT-4'}})
        from ai_bridge.store import BridgeError
        with self.assertRaises(BridgeError) as refusal:
            self.executor.execute(self.actor, 'publish_rfq', 'PT-4')
        self.assertEqual(refusal.exception.status, 428, str(refusal.exception))
        self.assertIn('approval_required', str(refusal.exception))
        self.assertEqual(self.publications('made-eg', 'PT-4'), [])
        self.assertEqual(self.publications('tenders-sa', 'PT-4'), [])

    def test_05_a_changed_record_revision_is_refused_before_transport(self):
        self.make_rfq('PT-5A', 'made-eg')
        self.mock_registers('made-eg', 'PT-5A')
        approved = self.approve('publish_rfq', 'PT-5A')
        # Editing the record after approval rewrites the revision digest the approval covers.
        self.edit_rfq('PT-5A', 1, {'title': {'ar': 'عنوان معدل', 'en': 'Edited after approval'}})
        from ai_bridge.store import BridgeError
        with self.assertRaises(BridgeError) as refusal:
            self.executor.execute(self.actor, 'publish_rfq', 'PT-5A')
        self.assertEqual(refusal.exception.status, 428, str(refusal.exception))
        self.assertEqual(self.publications('made-eg', 'PT-5A'), [])
        # The intent the executor would send differs from the one that was approved.
        record, intent = self.executor.intent('PT-5A', 'publish')
        self.assertNotEqual(intent['revision_sha256'], approved['revision_sha256'])

    def test_06_publish_approval_cannot_be_spent_on_an_unpublish(self):
        self.make_rfq('PT-5', 'made-eg')
        self.mock_registers('made-eg', 'PT-5')
        self.approve('publish_rfq', 'PT-5')
        from ai_bridge.store import BridgeError
        with self.assertRaises(BridgeError) as refusal:
            self.executor.execute(self.actor, 'unpublish_rfq', 'PT-5')
        self.assertEqual(refusal.exception.status, 428, str(refusal.exception))
        self.assertEqual(self.publications('made-eg', 'PT-5'), [])
        # And the publish approval is still unspent, so the intended operation still works.
        self.executor.execute(self.actor, 'publish_rfq', 'PT-5')
        self.assertEqual(len(self.publications('made-eg', 'PT-5')), 1)

    def test_07_approval_replay_is_refused_after_one_execution(self):
        self.make_rfq('PT-6', 'made-eg')
        self.mock_registers('made-eg', 'PT-6')
        self.approve('publish_rfq', 'PT-6')
        self.executor.execute(self.actor, 'publish_rfq', 'PT-6')
        from ai_bridge.store import BridgeError
        with self.assertRaises(BridgeError) as refusal:
            self.executor.execute(self.actor, 'publish_rfq', 'PT-6')
        self.assertEqual(refusal.exception.status, 428, str(refusal.exception))
        self.assertEqual(len(self.publications('made-eg', 'PT-6')), 1,
                         'a replayed approval produced a second publication')

    def test_08_two_threads_one_approval_exactly_one_execution(self):
        self.make_rfq('PT-7', 'made-eg')
        self.mock_registers('made-eg', 'PT-7')
        self.approve('publish_rfq', 'PT-7')
        from ai_bridge.store import BridgeError
        barrier = threading.Barrier(2, timeout=20)
        outcome = []

        def attempt():
            barrier.wait()
            try:
                self.executor.execute(self.actor, 'publish_rfq', 'PT-7')
                outcome.append('ok')
            except BridgeError as failure:
                outcome.append(failure.status)

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(len(outcome), 2, outcome)
        self.assertEqual([item for item in outcome if item == 'ok'], ['ok'], outcome)
        self.assertEqual([item for item in outcome if item == 428], [428], outcome)
        self.assertEqual(len(self.publications('made-eg', 'PT-7')), 1)

    def test_09_the_mock_connector_cannot_be_registered_as_a_platform(self):
        from ai_bridge.platforms import validate_base_url
        from ai_bridge.store import BridgeError
        port = self.servers['made-eg'][0].server_address[1]
        with self.assertRaises(BridgeError):
            validate_base_url(f'http://127.0.0.1:{port}')
        with self.assertRaises(BridgeError):
            validate_base_url('https://mock.invalid')

    # --- what is claimed ----------------------------------------------------
    def test_10_exactly_once_external_delivery_is_not_claimed(self):
        semantics = self.DELIVERY_SEMANTICS
        self.assertFalse(semantics['exactly_once_external_delivery'])
        self.assertFalse(semantics['automatic_retry_after_unknown_outcome'])
        self.assertEqual(semantics['external_delivery'], 'at_most_one_attempt_per_approval')
        self.assertTrue(semantics['approval_consumed_before_transport'])
        self.assertTrue(DELIVERY_DOC.is_file(), f'missing {DELIVERY_DOC}')
        text = DELIVERY_DOC.read_text(encoding='utf-8')
        self.assertIn('Exactly-once external delivery is NOT claimed', text)
        self.assertIn('at most one transport attempt per approval', text.lower())


class RfqContentDigestTests(unittest.TestCase):
    """The RFQ content digest covers what a recipient would read, and nothing else.

    Pure functions only: this is the definition the approval binding rests on, asserted field by
    field so a field that silently stops being covered is a failing test rather than a surprise.
    """

    def baseline(self):
        return {
            'id': 'CD-1',
            'title': {'ar': 'عنوان', 'en': 'Title'},
            'company': {'ar': 'شركة', 'en': 'Company'},
            'sector': {'ar': 'قطاع', 'en': 'Sector'},
            'description': {'ar': 'وصف', 'en': 'Description'},
            'location': {'ar': 'مصر', 'en': 'Egypt'},
            'platform': 'supply', 'status': 'pending', 'expiry': '2027-12-31',
            'reference': 'REF-CD-1', 'collection': 'active',
            'reporting': {'platformId': 'made-eg', 'reference': 'P-CD-1'},
            'offers': [{'id': 'o1', 'company': {'ar': 'أ', 'en': 'A'},
                        'note': {'ar': 'ب', 'en': 'B'}}],
            'activity': [],
        }

    @staticmethod
    def files(name='spec.pdf', sha='a' * 64):
        return [{'language': 'ar', 'slot': 0, 'name': name, 'sha256': sha}]

    def digest(self, rfq=None, files=None, recipients=None):
        from ai_bridge.mailer import rfq_content_digest
        return rfq_content_digest(self.baseline() if rfq is None else rfq,
                                  self.files() if files is None else files,
                                  ['sup-1', 'sup-2'] if recipients is None else recipients)

    def test_01_the_same_content_has_one_digest_whatever_the_key_order(self):
        baseline = self.baseline()
        reordered = dict(reversed(list(baseline.items())))
        self.assertEqual(self.digest(), self.digest(reordered))
        self.assertEqual(len(self.digest()), 64)

    def test_02_each_content_field_changes_the_digest_on_its_own(self):
        original = self.digest()
        mutations = {
            'title': lambda r: r.update(title={'ar': 'عنوان آخر', 'en': 'Title'}),
            'description': lambda r: r.update(description={'ar': 'وصف آخر', 'en': 'Description'}),
            'sector': lambda r: r.update(sector={'ar': 'قطاع آخر', 'en': 'Sector'}),
            'deadline': lambda r: r.update(expiry='2028-01-31'),
            'platform-taxonomy': lambda r: r.update(platform='build'),
            'tenant': lambda r: r.update(reporting={'platformId': 'tenders-sa'}),
        }
        for label, mutate in mutations.items():
            with self.subTest(field=label):
                changed = self.baseline()
                mutate(changed)
                self.assertNotEqual(self.digest(changed), original, label)

    def test_03_the_supplier_and_recipient_set_changes_the_digest(self):
        original = self.digest()
        self.assertNotEqual(self.digest(recipients=['sup-1']), original)
        self.assertNotEqual(self.digest(recipients=['sup-1', 'sup-2', 'sup-3']), original)
        # Order is not content: the same set is the same digest.
        self.assertEqual(self.digest(recipients=['sup-2', 'sup-1']), original)

    def test_04_each_attachment_name_and_digest_changes_the_content_digest(self):
        original = self.digest()
        self.assertNotEqual(self.digest(files=self.files(name='other.pdf')), original)
        self.assertNotEqual(self.digest(files=self.files(sha='b' * 64)), original)
        self.assertNotEqual(self.digest(files=self.files() + [
            {'language': 'en', 'slot': 1, 'name': 'x.pdf', 'sha256': 'c' * 64}]), original)

    def test_05_bookkeeping_does_not_change_the_digest(self):
        original = self.digest()
        changed = self.baseline()
        changed.update(status='approved', collection='archived', updated_at='2030-01-01',
                       revision=7, content_hash='f' * 64, approved_hash='e' * 64,
                       targets=['made-eg'], delivery=[{'platformId': 'made-eg',
                                                      'status': 'published',
                                                      'published': True}],
                       activity=[{'ar': 'أ', 'en': 'A'}])
        changed['reporting'] = {'platformId': 'made-eg', 'reference': 'P-CD-9',
                                'publishedAt': '2030-01-01T00:00:00Z'}
        self.assertEqual(self.digest(changed), original)


class EmailContentBindingTests(BridgeCase):
    """DECISION 5: the email approval is bound to the RFQ content revision.

    One material field at a time. Each case approves a real send through the bridge, changes the
    *stored* request behind the API's back (no revision bump, no bookkeeping), and makes exactly
    one send attempt: it must refuse, and the recording provider must stay empty. The last case
    is the control: bookkeeping-only changes must leave the approval valid and the send must
    carry the approved payload.
    """

    def assert_content_change_refused(self, label, mutate):
        from ai_bridge.mailer import rfq_content_digest
        rfq = 'CR-' + label
        self.make_rfq(rfq)
        ident = self.make_email(rfq, 'Content ' + label, 'approved body')
        approved = self.approve('send_email', ident)
        self.assertTrue(approved['rfq_content_sha256'], label)
        before = len(self.provider.calls)
        mutate(rfq)
        refused = self.mcp('send_email', {'id': ident})            # single shot, no retry
        self.assertTrue(refused.is_error, f'{label}: the send succeeded after the content changed')
        self.assertIn('approval_required', self.text(refused), label)
        self.assertEqual(len(self.provider.calls), before,
                         f'{label}: a changed request reached the email transport')
        self.assertEqual(self.email_state(ident), 'approved',
                         f'{label}: the refusal changed the email state')
        # The digest the bridge now computes is a different one: the approval cannot match.
        record = self.store_record(rfq)
        self.assertNotEqual(
            rfq_content_digest(record, self.store_files(rfq), self.store_recipients(rfq)),
            approved['rfq_content_sha256'], f'{label}: the content digest did not change')
        return approved

    def test_01_a_title_change_after_approval_is_refused_and_never_transported(self):
        self.assert_content_change_refused(
            'title', lambda rfq: self.change_rfq_record(
                rfq, lambda record: record['title'].update(en='Rewritten title')))

    def test_02_a_description_change_after_approval_is_refused_and_never_transported(self):
        self.assert_content_change_refused(
            'description', lambda rfq: self.change_rfq_record(
                rfq, lambda record: record['description'].update(ar='وصف معدل')))

    def test_03_a_sector_change_after_approval_is_refused_and_never_transported(self):
        self.assert_content_change_refused(
            'sector', lambda rfq: self.change_rfq_record(
                rfq, lambda record: record['sector'].update(en='Other sector')))

    def test_04_a_deadline_change_after_approval_is_refused_and_never_transported(self):
        self.assert_content_change_refused(
            'deadline', lambda rfq: self.change_rfq_record(
                rfq, lambda record: record.update(expiry='2029-01-31')))

    def test_05_a_platform_change_after_approval_is_refused_and_never_transported(self):
        self.assert_content_change_refused(
            'platform', lambda rfq: self.change_rfq_record(
                rfq, lambda record: record.update(platform='build')))

    def test_06_a_tenant_change_after_approval_is_refused_and_never_transported(self):
        self.assert_content_change_refused(
            'tenant', lambda rfq: self.change_rfq_record(
                rfq, lambda record: record['reporting'].update(platformId='tenders-sa')))

    def test_07_a_new_supplier_dispatch_after_approval_is_refused_and_never_transported(self):
        def mutate(rfq):
            self.dispatched_to(rfq, ['sup-1', 'sup-2'])

        self.assert_content_change_refused('recipients', mutate)

    def test_08_a_replaced_attachment_after_approval_is_refused_and_never_transported(self):
        def mutate(rfq):
            self.attach(rfq, 0, 'ar', 'swapped.pdf', b'swapped bytes')

        self.assert_content_change_refused('attachment', mutate)

    def test_09_bookkeeping_only_changes_keep_the_approval_valid(self):
        self.make_rfq('CR-book')
        ident = self.make_email('CR-book', 'Bookkeeping', 'bookkeeping body')
        approved = self.approve('send_email', ident)

        # 1. Re-save the request with identical content: revision, status and updated_at all move.
        self.edit_rfq('CR-book', 1, {})
        # 2. Bump the email row's own bookkeeping, exactly as a state change would.
        self.edit_email(ident, updated_at='2030-01-01T00:00:00Z')

        before = len(self.provider.calls)
        sent = self.mcp('send_email', {'id': ident}, expect='ok')
        self.assertEqual(json.loads(self.text(sent))['state'], 'sent', self.text(sent))
        self.assertEqual(len(self.provider.calls), before + 1,
                         'bookkeeping invalidated an approval that was still true')
        self.assert_transport_equals_approval(self.provider.calls[-1], approved)

    def test_10_a_content_change_is_carried_by_a_fresh_approval(self):
        """The guard binds to the content, it is not a blanket refusal."""
        rfq = 'CR-fresh'
        self.make_rfq(rfq)
        ident = self.make_email(rfq, 'Fresh', 'fresh body')
        first = self.approve('send_email', ident)
        self.change_rfq_record(rfq, lambda record: record['title'].update(en='Corrected title'))
        again = self.approve('send_email', ident)
        self.assertNotEqual(again['rfq_content_sha256'], first['rfq_content_sha256'])
        before = len(self.provider.calls)
        sent = self.mcp('send_email', {'id': ident}, expect='ok')
        self.assertEqual(json.loads(self.text(sent))['state'], 'sent', self.text(sent))
        self.assertEqual(len(self.provider.calls), before + 1)
        self.assert_transport_equals_approval(self.provider.calls[-1], again)


class McpPublicationTests(BridgeCase):
    """DECISION 1: the MCP publish/unpublish tools execute through the approved executor.

    The bridge is started with the fixture connector switch (`RFQ_PUBLICATION_DEV_PORTS`), which
    ``netguard`` refuses in production, and two in-process instances of the existing mock
    connector are registered as platforms. Every call below is the MCP tool itself - not the
    executor - so what is proved is the path a client actually reaches.
    """

    TARGETS = ('made-eg', 'tenders-sa')

    @classmethod
    def prepare(cls):
        from http.server import ThreadingHTTPServer
        cls.mocks, cls.servers = {}, {}
        for target in cls.TARGETS:
            module = load_module('mcp_mock_' + target.replace('-', '_'), MOCK_CONNECTOR)
            module.seed()
            httpd = ThreadingHTTPServer(('127.0.0.1', 0), module.Handler)
            cls.mocks[target] = module
            cls.servers[target] = (httpd, threading.Thread(target=httpd.serve_forever,
                                                           daemon=True))
            cls.servers[target][1].start()
        cls.env = {key: os.environ.get(key) for key in
                   ('RFQ_PUBLICATION_DEV_PORTS', 'RFQ_PUBLICATION_DEV_TOKEN')}
        os.environ['RFQ_PUBLICATION_DEV_PORTS'] = ','.join(
            str(httpd.server_address[1]) for httpd, _ in cls.servers.values())
        os.environ['RFQ_PUBLICATION_DEV_TOKEN'] = MOCK_TOKEN

    @classmethod
    def ready(cls):
        with cls.store.tx() as db:
            for target, (httpd, _) in cls.servers.items():
                db.execute('INSERT OR REPLACE INTO platforms VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                           (target, target, None,
                            f'http://127.0.0.1:{httpd.server_address[1]}', 'api_key',
                            json.dumps(['publish', 'unpublish', 'read', 'create', 'approve']),
                            1, 'never_tested', None, None, '2026-01-01T00:00:00Z'))

    @classmethod
    def tearDownClass(cls):
        for httpd, thread in cls.servers.values():
            httpd.shutdown()
            httpd.server_close()
            thread.join(5)
        for key, value in cls.env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDownClass()

    # --- mock connector plumbing -------------------------------------------
    def mock(self, target, path, method='GET', body=None):
        import urllib.request
        data = None if body is None else json.dumps(body).encode('utf-8')
        request = urllib.request.Request(
            f'http://127.0.0.1:{self.servers[target][0].server_address[1]}{path}',
            data=data, method=method)
        request.add_header('content-type', 'application/json')
        request.add_header('authorization', 'Bearer ' + MOCK_TOKEN)
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b'{}')

    def mock_registers(self, target, ident):
        self.mock(target, '/v1/rfqs', 'POST', {'record': record(ident, target)})
        self.mock(target, f'/v1/rfqs/{ident}/approve', 'POST', {'revision': 1})

    def publications(self, target, rfq_id=None):
        items = self.mock(target, '/v1/publications')[1]['items']
        return [item for item in items if rfq_id is None or item['rfq_id'] == rfq_id]

    def body_of(self, result):
        return json.loads(self.text(result))

    # --- the positive path --------------------------------------------------
    def test_01_the_publish_tool_sends_the_approved_payload_to_the_named_connector(self):
        self.make_rfq('MC-1', 'made-eg')
        self.attach('MC-1', 0, 'ar', 'spec-ar.pdf', b'published ar bytes')
        self.mock_registers('made-eg', 'MC-1')
        approved = self.approve('publish_rfq', 'MC-1')
        self.assertEqual(approved['platform'], 'made-eg')
        self.assertEqual([item['name'] for item in approved['attachments']], ['spec-ar.pdf'])

        result = self.mcp('publish_rfq', {'record': record('MC-1', 'made-eg')}, expect='ok')
        body = self.body_of(result)
        self.assertEqual(body['platform'], 'made-eg')
        self.assertEqual(body['intent'], approved, 'the tool executed a different intent')
        self.assertEqual(body['revision_sha256'], approved['revision_sha256'])
        self.assertEqual(body['attachments'], 1)
        self.assertEqual(body['outcome'], 'accepted', body)
        self.assertEqual(body['response_status'], 202)
        self.assertTrue(body['approval_id'])

        received = self.publications('made-eg', 'MC-1')
        self.assertEqual(len(received), 1, received)          # exactly one connector call
        sent = dict(received[0]['request'])
        self.assertEqual(sent.pop('approval_id'), body['approval_id'])
        self.assertEqual(sent, approved, 'the connector did not receive the approved payload')
        self.assertEqual(self.publications('tenders-sa', 'MC-1'), [])

    def test_02_the_caller_cannot_redirect_the_publication_platform(self):
        self.make_rfq('MC-2', 'made-eg')
        self.mock_registers('made-eg', 'MC-2')
        self.mock_registers('tenders-sa', 'MC-2')
        approved = self.approve('publish_rfq', 'MC-2')

        # The caller claims another tenant; the stored record is the authority.
        result = self.mcp('publish_rfq', {'record': record('MC-2', 'tenders-sa')}, expect='ok')
        body = self.body_of(result)
        self.assertEqual(body['platform'], 'made-eg')
        self.assertEqual(body['intent'], approved)
        published = self.publications('made-eg', 'MC-2')
        self.assertEqual(len(published), 1, published)
        self.assertEqual(published[0]['request']['platform'], 'made-eg')
        self.assertEqual(self.publications('tenders-sa', 'MC-2'), [])

    def test_03_unpublish_uses_its_own_approval_and_reaches_the_connector(self):
        self.make_rfq('MC-3', 'made-eg')
        self.mock_registers('made-eg', 'MC-3')
        self.approve('publish_rfq', 'MC-3')
        first = self.body_of(self.mcp('publish_rfq', {'record': record('MC-3', 'made-eg')},
                                      expect='ok'))
        self.assertEqual(first['outcome'], 'accepted', first)

        approved = self.approve('unpublish_rfq', 'MC-3')
        self.assertEqual(approved['operation'], 'unpublish')
        result = self.mcp('unpublish_rfq', {'id': 'MC-3'}, expect='ok')
        body = self.body_of(result)
        self.assertEqual(body['intent'], approved)
        self.assertEqual(body['outcome'], 'accepted', body)
        self.assertEqual(body['response_status'], 200)
        entries = self.publications('made-eg', 'MC-3')
        self.assertEqual([item['operation'] for item in entries], ['publish', 'unpublish'],
                         'a repeated operation would mean a duplicated connector call')

    # --- denials: one shot each, and an empty capture log --------------------
    def assert_refused_without_transport(self, result, message, rfq_id=None):
        self.assertTrue(result.is_error, self.text(result))
        self.assertIn(message, self.text(result))
        for target in self.TARGETS:
            self.assertEqual(self.publications(target, rfq_id), [],
                             f'{target} received a publication for a refused call')

    def test_04_without_an_approval_nothing_is_sent(self):
        self.make_rfq('MC-4', 'made-eg')
        self.mock_registers('made-eg', 'MC-4')
        refused = self.mcp('publish_rfq', {'record': record('MC-4', 'made-eg')})
        self.assert_refused_without_transport(refused, 'approval_required', 'MC-4')

    def test_05_an_approval_for_another_request_cannot_publish_this_one(self):
        self.make_rfq('MC-5A', 'made-eg')
        self.make_rfq('MC-5B', 'made-eg')
        self.mock_registers('made-eg', 'MC-5B')
        self.approve('publish_rfq', 'MC-5A')
        refused = self.mcp('publish_rfq', {'record': record('MC-5B', 'made-eg')})
        self.assert_refused_without_transport(refused, 'approval_required', 'MC-5B')

    def test_06_editing_the_stored_revision_after_approval_refuses_before_transport(self):
        self.make_rfq('MC-6', 'made-eg')
        self.mock_registers('made-eg', 'MC-6')
        approved = self.approve('publish_rfq', 'MC-6')
        self.edit_rfq('MC-6', 1, {'title': {'ar': 'عنوان معدل', 'en': 'Edited after approval'}})
        refused = self.mcp('publish_rfq', {'record': record('MC-6', 'made-eg')})
        self.assert_refused_without_transport(refused, 'approval_required', 'MC-6')
        # What the executor would send no longer carries the approved revision digest.
        from ai_bridge.connectors import publication_payload
        payload = publication_payload(self.store_record('MC-6'), 'publish',
                                      attachments=self.store_files('MC-6'))
        self.assertNotEqual(payload['revision_sha256'], approved['revision_sha256'])

    def test_07_a_changed_stored_platform_after_approval_refuses_before_transport(self):
        self.make_rfq('MC-7', 'made-eg')
        self.mock_registers('made-eg', 'MC-7')
        self.mock_registers('tenders-sa', 'MC-7')
        self.approve('publish_rfq', 'MC-7')
        self.edit_rfq('MC-7', 1, {'reporting': {'platformId': 'tenders-sa'}})
        refused = self.mcp('publish_rfq', {'record': record('MC-7', 'made-eg')})
        self.assert_refused_without_transport(refused, 'approval_required', 'MC-7')

    def test_08_an_attachment_added_after_approval_refuses_before_transport(self):
        self.make_rfq('MC-8', 'made-eg')
        self.mock_registers('made-eg', 'MC-8')
        self.approve('publish_rfq', 'MC-8')
        self.attach('MC-8', 1, 'en', 'late.pdf', b'late bytes')
        refused = self.mcp('publish_rfq', {'record': record('MC-8', 'made-eg')})
        self.assert_refused_without_transport(refused, 'approval_required', 'MC-8')

    def test_09_corrupted_attachment_bytes_refuse_before_transport(self):
        from ai_bridge.attachments import Attachments
        self.make_rfq('MC-9', 'made-eg')
        self.mock_registers('made-eg', 'MC-9')
        meta = self.attach('MC-9', 0, 'ar', 'corrupt.pdf', b'attachment bytes MC-9 unique')
        self.approve('publish_rfq', 'MC-9')
        blob = Attachments(self.store).path_for(meta['sha256'])
        blob.write_bytes(b'#' * meta['size'])          # same length, different bytes
        refused = self.mcp('publish_rfq', {'record': record('MC-9', 'made-eg')})
        self.assert_refused_without_transport(refused, 'attachment_corrupt', 'MC-9')

    def test_10_replaying_a_spent_approval_refuses_and_sends_nothing(self):
        self.make_rfq('MC-10', 'made-eg')
        self.mock_registers('made-eg', 'MC-10')
        self.approve('publish_rfq', 'MC-10')
        first = self.mcp('publish_rfq', {'record': record('MC-10', 'made-eg')}, expect='ok')
        self.assertEqual(self.body_of(first)['outcome'], 'accepted')
        replay = self.mcp('publish_rfq', {'record': record('MC-10', 'made-eg')})
        self.assertTrue(replay.is_error, self.text(replay))
        self.assertIn('approval_required', self.text(replay))
        self.assertEqual(len(self.publications('made-eg', 'MC-10')), 1)

    def test_11_two_concurrent_calls_spend_one_approval_and_send_once(self):
        self.make_rfq('MC-11', 'made-eg')
        self.mock_registers('made-eg', 'MC-11')
        self.approve('publish_rfq', 'MC-11')
        barrier = threading.Barrier(2, timeout=30)
        outcome = []

        def attempt():
            barrier.wait()
            result = self.mcp('publish_rfq', {'record': record('MC-11', 'made-eg')})
            outcome.append(('refused' if result.is_error else 'sent', self.text(result)))

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(len(outcome), 2, outcome)
        self.assertEqual([item[0] for item in outcome].count('sent'), 1, outcome)
        self.assertEqual([item[0] for item in outcome].count('refused'), 1, outcome)
        self.assertEqual(len(self.publications('made-eg', 'MC-11')), 1)

    def test_12_another_credentials_approval_cannot_authorise_this_call(self):
        other = self.http.post('/api/ai/clients', json={
            'name': 'rc1-other', 'scopes': SCOPES, 'platforms': [], 'platform_mode': 'all',
            'expires_in_hours': None, 'kind': 'engineer', 'rate_limit': 5000},
            headers=self.headers).json()
        self.make_rfq('MC-12', 'made-eg')
        self.mock_registers('made-eg', 'MC-12')
        requested = self.http.post('/api/ai/approvals', json={
            'tool': 'publish_rfq', 'target': 'MC-12', 'params': {}, 'reason': 'rc1'},
            headers=self.bearer(other['token'])).json()
        self.assertEqual(self.http.post(f"/api/ai/approvals/{requested['id']}/decision",
                                        json={'decision': 'approve'},
                                        headers=self.headers).status_code, 200)
        refused = self.mcp('publish_rfq', {'record': record('MC-12', 'made-eg')})
        self.assert_refused_without_transport(refused, 'approval_required', 'MC-12')

    def test_13_a_missing_connector_is_integration_unavailable_and_spends_nothing(self):
        """A genuine missing integration still maps to 503 - and is not the unconditional answer."""
        self.make_rfq('MC-13', 'made-ae')       # a real tenant with no registered platform row
        approved = self.approve('publish_rfq', 'MC-13')
        self.assertEqual(approved['platform'], 'made-ae')
        first = self.mcp('publish_rfq', {'record': record('MC-13', 'made-ae')})
        self.assertTrue(first.is_error, self.text(first))
        self.assertIn('integration_unavailable', self.text(first))
        # The approval was not spent on a call that could not complete.
        second = self.mcp('publish_rfq', {'record': record('MC-13', 'made-ae')})
        self.assertIn('integration_unavailable', self.text(second))

    def test_14_the_fixture_switch_cannot_open_loopback_under_rfq_env_production(self):
        self.make_rfq('MC-14', 'made-eg')
        self.mock_registers('made-eg', 'MC-14')
        self.approve('publish_rfq', 'MC-14')
        os.environ['RFQ_ENV'] = 'production'
        try:
            refused = self.mcp('publish_rfq', {'record': record('MC-14', 'made-eg')})
        finally:
            os.environ.pop('RFQ_ENV', None)
        self.assertTrue(refused.is_error, self.text(refused))
        self.assertIn('outbound_refused', self.text(refused))
        self.assertEqual(self.publications('made-eg', 'MC-14'), [])

    def test_15_the_fixture_switch_is_inert_under_app_env_production(self):
        self.make_rfq('MC-15', 'made-eg')
        self.mock_registers('made-eg', 'MC-15')
        self.approve('publish_rfq', 'MC-15')
        os.environ['APP_ENV'] = 'production'
        try:
            refused = self.mcp('publish_rfq', {'record': record('MC-15', 'made-eg')})
        finally:
            os.environ.pop('APP_ENV', None)
        self.assertTrue(refused.is_error, self.text(refused))
        self.assertIn('outbound_refused', self.text(refused))
        self.assertEqual(self.publications('made-eg', 'MC-15'), [])


if __name__ == '__main__':
    unittest.main()