"""RC.1-E: one selected RFQ renders one RFQ's data - proven from the PDF bytes.

Three synthetic RFQs are seeded across two platform tenants (`made-eg` and `tenders-sa`)
with deliberately different statistics, so any bleed between them is unmistakable:

    RFQ         tenant      suppliers  quotations  emails  attachments
    ISO-EG-1    made-eg     3          3           1       1
    ISO-EG-2    made-eg     1          1           2       2
    ISO-SA-3    tenders-sa  2          0           3       0

Every field an export could leak is unique to one RFQ: reference, title, company, sector,
location, deadline, attachment filenames, quotation money, and the ``state: count`` email
summary. ISO-EG-1 and ISO-EG-2 share a tenant on purpose: the strongest case is not "another
tenant leaked" but "my sibling on my own platform leaked".

The assertions are made on the *generated document*: each PDF is reopened with pypdf, its
text extracted, and the required / forbidden tokens checked. An HTTP 200, a byte count or a
matching digest says nothing about whose numbers ended up on the page.

Finding recorded while writing this suite: the PDF layout renders the request table as
name / reference / status / country / deadline / suppliers / quotations / email plus a
per-RFQ analysis block, and it never renders attachment file names. Attachment isolation is
therefore asserted here by *absence* in the PDF, and attachment *presence* is asserted on
the twelve-column Excel master report (`test_06`), which does carry the Attachments column.
The PDF writer itself is not changed by this suite: the gap is reported, not papered over.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
EVIDENCE_DIR = os.environ.get('RC1_PDF_EVIDENCE_DIR')

from tools.pdf import pdf_inspect  # noqa: E402  (path bootstrap must run first)

SCOPES = ['mcp.access', 'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update', 'rfq.approve',
          'rfq.delete', 'rfq.restore', 'rfq.publish', 'rfq.unpublish', 'attachments.read',
          'attachments.write', 'attachments.delete', 'sectors.read', 'suppliers.read',
          'quotations.read', 'mail.read', 'mail.send', 'reports.read', 'reports.export',
          'data.export', 'platforms.read', 'audit.read']

#: The frozen twelve-column master contract, spelled out so a drift cannot hide behind an import.
MASTER_COLUMNS = ['Name', 'Link', 'RFQ-number', 'RFQ last date', 'Country', 'Sector',
                  'Description', 'Received Date', 'Email Status', 'Suppliers Count',
                  'Quotations Count', 'Attachments']

RFQS = [
    {
        'id': 'ISO-EG-1', 'platform': 'made-eg', 'reference': 'REF-ISO-EG-1',
        'title': {'ar': 'توريد أسمنت سائب لخط الدلتا', 'en': 'Bulk cement for the Delta line'},
        'company': {'ar': 'شركة أسمنت الدلتا', 'en': 'Delta Cement Works'},
        'sector': {'ar': 'الأسمنت', 'en': 'Cement'},
        'location': {'ar': 'الإسكندرية', 'en': 'Alexandria'},
        'deadline': '2027-01-31',
        'description': {'ar': 'أسمنت سائب لثلاث صوامع', 'en': 'Bulk cement for three silos.'},
        'attachments': ['iso-eg-1-spec.pdf'],
        'suppliers': ['ISO-SUP-A1', 'ISO-SUP-A2', 'ISO-SUP-A3'],
        'quotations': ['1111.11', '2222.22', '3333.33'],
        'emails': 1,
    },
    {
        'id': 'ISO-EG-2', 'platform': 'made-eg', 'reference': 'REF-ISO-EG-2',
        'title': {'ar': 'توريد كراتين لمصنع القاهرة', 'en': 'Carton packaging for the Cairo plant'},
        'company': {'ar': 'شركة النيل للتعبئة', 'en': 'Nile Packaging'},
        'sector': {'ar': 'التعبئة والتغليف', 'en': 'Packaging'},
        'location': {'ar': 'القاهرة', 'en': 'Cairo'},
        'deadline': '2027-03-31',
        'description': {'ar': 'كراتين مطبوعة بثلاثة مقاسات', 'en': 'Printed cartons in three sizes.'},
        'attachments': ['iso-eg-2-brief.pdf', 'iso-eg-2-terms.pdf'],
        'suppliers': ['ISO-SUP-B1'],
        'quotations': ['4444.44'],
        'emails': 2,
    },
    {
        'id': 'ISO-SA-3', 'platform': 'tenders-sa', 'reference': 'REF-ISO-SA-3',
        'title': {'ar': 'توريد حديد تسليح لبرج الرياض', 'en': 'Steel rebar for the Riyadh tower'},
        'company': {'ar': 'شركة الرياض للحديد', 'en': 'Riyadh Steel'},
        'sector': {'ar': 'الحديد والصلب', 'en': 'Steel'},
        'location': {'ar': 'الرياض', 'en': 'Riyadh'},
        'deadline': '2027-05-31',
        'description': {'ar': 'حديد تسليح عالي المقاومة', 'en': 'High-yield steel rebar.'},
        'attachments': [],
        'suppliers': ['ISO-SUP-C1', 'ISO-SUP-C2'],
        'quotations': [],
        'emails': 3,
    },
]

#: The PDF's `Suppliers` statistic is a platform-directory count, not a per-RFQ count
#: (`server.export_pdf` counts `directory.suppliers(None, allowed_platforms())`). It is
#: asserted at that scope so the test records what the document really claims.
PLATFORM_SUPPLIERS = {'made-eg': 4, 'tenders-sa': 2}


def by_id(ident):
    for item in RFQS:
        if item['id'] == ident:
            return item
    raise KeyError(ident)


def attachment_bytes(name):
    return f'RC.1-E synthetic attachment payload for {name}'.encode('ascii')


def manifest_for(item):
    entries = []
    for slot, name in enumerate(item['attachments']):
        blob = attachment_bytes(name)
        entries.append({'slot': slot, 'name': name, 'size': len(blob),
                        'type': 'application/pdf', 'sha256': hashlib.sha256(blob).hexdigest()})
    return entries


def record_for(item):
    documents = {}
    for language in ('ar', 'en'):
        documents[language] = {
            'fields': {
                'title': item['title'][language], 'company': item['company'][language],
                'phone': '+20 2 0000 0000', 'email': item['id'].lower() + '@example.invalid',
                'expiry': item['deadline'], 'reference': item['reference'],
                'status': 'pending', 'publication': 'none',
                'delivery-location': item['location'][language],
                'delivery-terms': 'DAP',
            },
            'sectors': [item['sector'][language]],
            'html': f"<p>{item['description'][language]}</p>",
            'attachmentManifest': manifest_for(item),
        }
    return {
        'id': item['id'], 'reference': item['reference'],
        'title': dict(item['title']), 'company': dict(item['company']),
        'sector': dict(item['sector']), 'description': dict(item['description']),
        'location': dict(item['location']), 'platform': 'supply', 'status': 'draft',
        'expiry': item['deadline'],
        'reporting': {'platformId': item['platform'], 'reference': item['reference'],
                      'expiresAt': item['deadline']},
        'documents': documents, 'offers': [], 'activity': [],
    }


def expected_tokens(item):
    """Presence tokens (this RFQ) and absence tokens (every other RFQ) for its English PDF.

    The identity column of the request table is the RFQ-number, so the draft id only appears
    inside its reference; the reference equality check below is the real identity assertion.
    """
    present = [item['reference'], item['id'], item['title']['en'], item['company']['en'],
               item['sector']['en'], item['location']['en'], item['deadline'], item['platform'],
               f"draft: {item['emails']}",
               f"Suppliers {len(item['suppliers'])}",
               f"Quotations {len(item['quotations'])}",
               f"Priced quotations {len(item['quotations'])}"]
    if item['quotations']:
        present += [min(item['quotations']), max(item['quotations']),
                    f"Lowest quotation {min(item['quotations'])}",
                    f"Highest quotation {max(item['quotations'])}"]
    absent = []
    for other in RFQS:
        if other['id'] == item['id']:
            continue
        absent += [other['reference'], other['id'], other['title']['en'], other['company']['en'],
                   other['sector']['en'], other['location']['en'], other['deadline'],
                   f"draft: {other['emails']}",
                   f"Suppliers {len(other['suppliers'])}",
                   f"Quotations {len(other['quotations'])}",
                   f"Priced quotations {len(other['quotations'])}"]
        absent += other['attachments'] + other['quotations']
        if other['platform'] != item['platform']:
            absent.append(other['platform'])
    return present, absent


def visible_amounts(item):
    """The only money the PDF renders: the priced extremities, never every quotation."""
    if not item['quotations']:
        return []
    return sorted({min(item['quotations']), max(item['quotations'])})


def ascii_tokens(item):
    """Tokens that stay readable in a reshaped Arabic document: ASCII values only."""
    present = [item['reference'], item['id'], item['deadline'], item['platform']]
    present += list(item['quotations'])
    absent = []
    for other in RFQS:
        if other['id'] == item['id']:
            continue
        absent += [other['reference'], other['id'], other['deadline']]
        absent += other['attachments'] + other['quotations']
        if other['platform'] != item['platform']:
            absent.append(other['platform'])
    return present, absent


class PDFIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import httpx2
        import uvicorn
        from ai_bridge.server import create_app

        cls.evidence = {
            'suite': 'RC.1-E single-RFQ PDF isolation',
            'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'fixtures': [{key: item[key] for key in
                          ('id', 'platform', 'reference', 'deadline', 'attachments')}
                         | {'suppliers': len(item['suppliers']),
                            'quotations': len(item['quotations']),
                            'emails': item['emails'], 'amounts': item['quotations']}
                         for item in RFQS],
            'artifacts': [],
            'excel': {},
        }
        SCRATCH.mkdir(exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        cls.sock = socket.socket()
        cls.sock.bind(('127.0.0.1', 0))
        cls.port = cls.sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{cls.port}'
        cls.origin = 'http://127.0.0.1:8788'
        cls.app = create_app(Path(cls.tmp.name), cls.port, cls.origin)
        cls.server = uvicorn.Server(uvicorn.Config(cls.app, host='127.0.0.1', port=cls.port,
                                                   access_log=False, log_level='critical'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets': [cls.sock]},
                                      daemon=True)
        cls.thread.start()
        for _ in range(120):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('bridge failed to start')
        cls.http = httpx2.Client(base_url=cls.base, follow_redirects=False, timeout=120)
        link = (Path(cls.tmp.name) / 'owner-access.html').read_text(encoding='utf-8')
        code = re.search(r'code=([^"&]+)', link).group(1)
        assert cls.http.get('/api/ai/bootstrap', params={'code': code}).status_code == 303
        cls.headers = {'Origin': cls.origin, 'X-RFQ-Review': '1'}
        assert cls.http.post('/api/ai/config', json={'enabled': True},
                             headers=cls.headers).status_code == 200
        cls.writer = cls.client('iso-writer', [], kind='engineer', mode='all')
        cls.eg = cls.client('iso-eg', ['made-in-egypt'], kind='reporting')
        cls.sa = cls.client('iso-sa', ['tenders-saudi'], kind='reporting')
        cls.seed()

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.sock.close()
        cls.tmp.cleanup()
        if EVIDENCE_DIR:
            folder = Path(EVIDENCE_DIR)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'isolation-evidence.json').write_text(
                json.dumps(cls.evidence, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    # ---------- fixture ----------
    @classmethod
    def client(cls, name, platforms, kind='chatgpt', mode=None):
        payload = {'name': name, 'scopes': SCOPES, 'platforms': platforms,
                   'expires_in_hours': None, 'kind': kind, 'rate_limit': 5000}
        if mode:
            payload['platform_mode'] = mode
        response = cls.http.post('/api/ai/clients', json=payload, headers=cls.headers)
        assert response.status_code == 200, response.text
        return response.json()

    @classmethod
    def mcp(cls, token, tool, args=None):
        import asyncio
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def run():
            async with httpx2.AsyncClient(headers={'Authorization': 'Bearer ' + token},
                                          timeout=120) as http:
                async with streamable_http_client(cls.base + '/mcp', http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        return await session.call_tool(tool, args or {})
        return asyncio.run(run())

    @classmethod
    def seed(cls):
        """Create the three RFQs and give each one different, real stored counts."""
        for item in RFQS:
            created = cls.mcp(cls.writer['token'], 'create_rfq', {'record': record_for(item)})
            assert not created.is_error, cls.text(created)
            for slot, name in enumerate(item['attachments']):
                blob = attachment_bytes(name)
                for language in ('ar', 'en'):
                    cls.upload(item['id'], language, slot, name, blob)
        for item in RFQS:
            for ident in item['suppliers']:
                response = cls.http.post('/api/ai/suppliers', json={
                    'id': ident, 'name': 'Supplier ' + ident, 'country': 'EG',
                    'sectors': [], 'categories': [], 'platform': item['platform']},
                    headers=cls.headers)
                assert response.status_code == 200, response.text
            dispatched = cls.http.post('/api/ai/dispatches', json={
                'rfq_id': item['id'], 'supplier_ids': item['suppliers']}, headers=cls.headers)
            assert dispatched.status_code == 200, dispatched.text
            for index, amount in enumerate(item['quotations'], start=1):
                quoted = cls.http.post('/api/ai/quotations', json={
                    'id': f"{item['id']}-Q{index}", 'rfq_id': item['id'],
                    'supplier_id': item['suppliers'][0], 'status': 'received',
                    'amount': amount, 'currency': 'EGP', 'attachments': []},
                    headers=cls.headers)
                assert quoted.status_code == 200, quoted.text
            for index in range(item['emails']):
                mailed = cls.http.post('/api/ai/emails', json={
                    'rfq_id': item['id'], 'subject': f"{item['reference']} notice {index}",
                    'body': 'Fixture body', 'recipients': [f"buyer{index}@example.invalid"]},
                    headers=cls.headers)
                assert mailed.status_code == 200, mailed.text

    @classmethod
    def upload(cls, rfq_id, language, slot, name, blob):
        ticket = cls.http.post('/api/ai/attachments/tickets', json={
            'rfq_id': rfq_id, 'language': language, 'slot': slot, 'name': name,
            'content_type': 'application/pdf', 'size': len(blob)}, headers=cls.headers)
        assert ticket.status_code == 200, ticket.text
        stored = cls.http.post('/api/ai/attachments/upload', content=blob,
                               headers={**cls.headers, 'X-RFQ-Ticket': ticket.json()['ticket'],
                                        'Content-Type': 'application/octet-stream'})
        assert stored.status_code == 201, stored.text
        assert stored.json()['sha256'] == hashlib.sha256(blob).hexdigest()

    @staticmethod
    def text(result):
        return result.content[0].text if result.content else ''

    @staticmethod
    def payload(result):
        return result.structured_content or json.loads(result.content[0].text)

    def approve(self, token, tool, target, params):
        requested = self.http.post('/api/ai/approvals', json={
            'tool': tool, 'target': target, 'params': params, 'reason': 'rc1-e'},
            headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(requested.status_code, 200, requested.text)
        decided = self.http.post(f"/api/ai/approvals/{requested.json()['id']}/decision",
                                 json={'decision': 'approve'}, headers=self.headers)
        self.assertEqual(decided.status_code, 200, decided.text)

    def export(self, token, rfq_id, language='en'):
        """Export one RFQ and reopen the bytes; returns (payload, blob, text)."""
        result = self.mcp(token, 'export_pdf', {'language': language, 'rfq_id': rfq_id}
                          if rfq_id else {'language': language})
        self.assertFalse(result.is_error, self.text(result))
        info = self.payload(result)
        path = Path(info['path'])
        self.assertTrue(path.is_file(), path)
        blob = path.read_bytes()
        self.assertTrue(blob.startswith(b'%PDF'), 'writer produced no PDF')
        self.assertEqual(info['bytes'], len(blob))
        self.assertEqual(info['sha256'], hashlib.sha256(blob).hexdigest())
        text = pdf_inspect.extract_text(blob)
        self.assertTrue(text.strip(), 'no text could be read back from the document')
        return info, blob, text

    def keep(self, name, info, blob, present, absent, rfq_id):
        """Record the artifact as evidence and (when asked) write it under qa/pdf/."""
        text = pdf_inspect.extract_text(blob)
        record = {'file': name, 'rfq_id': rfq_id, 'language': info['language'],
                  'requests': info['requests'], 'bytes': len(blob), 'sha256': info['sha256'],
                  'pages': pdf_inspect.page_count(blob),
                  'present': list(present), 'absent': list(absent),
                  'references': pdf_inspect.references(text),
                  'amounts': pdf_inspect.amounts(text),
                  'fonts': pdf_inspect.embedded_fonts(blob)}
        self.__class__.evidence['artifacts'].append(record)
        if EVIDENCE_DIR:
            folder = Path(EVIDENCE_DIR)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(blob)
        return record

    @staticmethod
    def stats_row(text):
        """The statistics table's data row: requests, suppliers, quotations, email summary."""
        for line in text.splitlines():
            parts = line.strip().split()
            if (len(parts) >= 5 and parts[3] == 'draft:'
                    and all(part.isdigit() for part in parts[:3])):
                return {'requests': int(parts[0]), 'suppliers': int(parts[1]),
                        'quotations': int(parts[2]),
                        'emails': f'{parts[3]} {parts[4]}'}
        return {}

    # ---------- 1. the core isolation claim ----------
    def test_01_each_single_rfq_pdf_carries_only_its_own_data(self):
        """Three distinct RFQs, three documents: each one contains itself and nobody else."""
        for ident, token in (('ISO-EG-1', self.eg['token']), ('ISO-EG-2', self.eg['token']),
                             ('ISO-SA-3', self.sa['token'])):
            item = by_id(ident)
            with self.subTest(rfq=ident):
                info, blob, text = self.export(token, ident)
                self.assertEqual(info['rfq_id'], ident)
                self.assertEqual(info['requests'], 1, 'an export named one RFQ and counted more')
                self.assertEqual(info['language'], 'en')
                present, absent = expected_tokens(item)
                verdict = pdf_inspect.verdict(text, present, absent)
                self.assertEqual(verdict['missing'], [], f'{ident} is missing its own data')
                self.assertEqual(verdict['leaked'], [],
                                 f'{ident} leaked another RFQ: {verdict["leaked"]}')
                # Nothing but this RFQ's reference and priced extremities may survive extraction.
                self.assertEqual(pdf_inspect.references(text), [item['reference']])
                self.assertEqual(pdf_inspect.amounts(text), visible_amounts(item))
                # The detail block describes this RFQ's own stored counts.
                self.assertIn(f"Suppliers {len(item['suppliers'])}", text)
                self.assertIn(f"Quotations {len(item['quotations'])}", text)
                self.assertIn(f"Priced quotations {len(item['quotations'])}", text)
                # The statistics table: one request, this RFQ's quotations, this RFQ's emails,
                # and the platform directory's supplier total (that column is not per-RFQ).
                stats = self.stats_row(text)
                self.assertEqual(stats.get('requests'), 1, stats)
                self.assertEqual(stats.get('quotations'), len(item['quotations']), stats)
                self.assertEqual(stats.get('emails'), f"draft: {item['emails']}", stats)
                self.assertEqual(stats.get('suppliers'), PLATFORM_SUPPLIERS[item['platform']], stats)
                self.keep(f'{ident.lower()}-en.pdf', info, blob, present, absent, ident)

    def test_02_arabic_single_rfq_pdf_keeps_the_same_isolation(self):
        """The RTL document carries the same single-RFQ content; the face is really embedded."""
        item = by_id('ISO-EG-2')
        info, blob, text = self.export(self.eg['token'], item['id'], language='ar')
        self.assertEqual(info['language'], 'ar')
        present, absent = ascii_tokens(item)
        verdict = pdf_inspect.verdict(text, present, absent)
        self.assertEqual(verdict['missing'], [], f'Arabic export lost its own data: {verdict}')
        self.assertEqual(verdict['leaked'], [], f'Arabic export leaked: {verdict["leaked"]}')
        self.assertEqual(pdf_inspect.references(text), [item['reference']])
        self.assertEqual(pdf_inspect.amounts(text), visible_amounts(item))
        self.assertIn(b'Amiri', blob)                      # bundled face, no system font needed
        self.assertTrue(pdf_inspect.embedded_fonts(blob))  # declared in the page resources
        self.keep(f'{item["id"].lower()}-ar.pdf', info, blob, present, absent, item['id'])

    def test_03_a_wide_export_still_renders_every_authorized_rfq(self):
        """Sanity that the absence assertions above are not vacuous: all three really render."""
        self.approve(self.writer['token'], 'export_sensitive', 'export:pdf',
                     {'format': 'pdf', 'rfq_id': '', 'platforms': 'all'})
        result = self.mcp(self.writer['token'], 'export_pdf', {'language': 'en'})
        self.assertFalse(result.is_error, self.text(result))
        info = self.payload(result)
        blob = Path(info['path']).read_bytes()
        text = pdf_inspect.extract_text(blob)
        self.assertEqual(info['requests'], len(RFQS))
        self.assertEqual(pdf_inspect.references(text), sorted(item['reference'] for item in RFQS))
        # A wide report has no per-RFQ analysis block, so it carries no money at all.
        self.assertEqual(pdf_inspect.amounts(text), [])
        for item in RFQS:
            self.assertIn(item['title']['en'], text)
        stats = self.stats_row(text)
        self.assertEqual(stats.get('requests'), len(RFQS), stats)
        self.assertEqual(stats.get('quotations'),
                         sum(len(item['quotations']) for item in RFQS), stats)
        self.assertEqual(stats.get('emails'), f"draft: {sum(item['emails'] for item in RFQS)}", stats)
        self.assertEqual(stats.get('suppliers'), sum(PLATFORM_SUPPLIERS.values()), stats)
        self.keep('all-rfqs-en.pdf', info, blob,
                  [item['reference'] for item in RFQS], [], None)

    def test_04_a_tenant_scoped_export_leaves_the_other_tenant_out(self):
        """A `made-eg` credential renders both Egyptian RFQs and never the Saudi one."""
        info, blob, text = self.export(self.eg['token'], None)
        self.assertEqual(info['rfq_id'], None)
        self.assertEqual(info['requests'], 2)
        sa = by_id('ISO-SA-3')
        eg = [by_id('ISO-EG-1'), by_id('ISO-EG-2')]
        self.assertEqual(pdf_inspect.references(text), sorted(item['reference'] for item in eg))
        for token in [sa['reference'], sa['title']['en'], sa['location']['en'], sa['platform']]:
            self.assertNotIn(token, text)
        for token in sa['attachments']:
            self.assertNotIn(token, text)
        stats = self.stats_row(text)
        self.assertEqual(stats.get('requests'), 2, stats)
        self.assertEqual(stats.get('quotations'),
                         sum(len(item['quotations']) for item in eg), stats)
        self.assertEqual(stats.get('emails'), f"draft: {sum(item['emails'] for item in eg)}", stats)
        self.keep('made-eg-tenant-en.pdf', info, blob,
                  [item['reference'] for item in eg],
                  [sa['reference'], sa['title']['en'], sa['platform']], None)

    # ---------- 2. an out-of-tenant rfq_id is refused, and writes nothing ----------
    def test_05_a_cross_tenant_rfq_id_is_refused_and_writes_no_document(self):
        folder = Path(self.tmp.name) / 'exports'
        before = {path.name: (path.stat().st_size, path.stat().st_mtime_ns)
                  for path in folder.glob('*.pdf')} if folder.is_dir() else {}
        for token, ident in ((self.eg['token'], 'ISO-SA-3'), (self.sa['token'], 'ISO-EG-1')):
            refused = self.mcp(token, 'export_pdf', {'language': 'en', 'rfq_id': ident})
            self.assertTrue(refused.is_error, f'{ident} was exported across tenants')
            self.assertIn('platform_denied', self.text(refused))
        # A refused call must not write a document or rewrite an existing one.
        after = {path.name: (path.stat().st_size, path.stat().st_mtime_ns)
                 for path in folder.glob('*.pdf')} if folder.is_dir() else {}
        self.assertEqual(after, before, 'a refused export wrote or modified a document')
        # An unknown id is refused too, never an empty document. A restricted credential
        # cannot tell "unknown" from "another tenant" - both must look the same.
        unknown = self.mcp(self.eg['token'], 'export_pdf', {'language': 'en', 'rfq_id': 'ISO-NOPE'})
        self.assertTrue(unknown.is_error)
        self.assertIn('platform_unresolved', self.text(unknown))

    # ---------- 3. the twelve-column Excel contract ----------
    def test_06_master_workbook_keeps_the_twelve_column_contract(self):
        """Exact order, the same frozen header text in ar and en, and no extra column."""
        from openpyxl import load_workbook
        from ai_bridge.spreadsheet import MASTER_COLUMNS as BRIDGE_COLUMNS

        self.assertEqual(list(BRIDGE_COLUMNS), MASTER_COLUMNS,
                         'the bridge constant drifted from the approved contract')
        source = (ROOT / 'src' / 'features' / 'rfq' / 'master-export.ts').read_text(encoding='utf-8')
        block = re.search(r'export const MASTER_COLUMNS = \[(.*?)\] as const', source, re.S)
        self.assertIsNotNone(block, 'master-export.ts no longer declares MASTER_COLUMNS')
        self.assertEqual(re.findall(r"'([^']+)'", block.group(1)), MASTER_COLUMNS,
                         'the browser writer and the bridge disagree on the columns')

        sheets = {}
        for language, title in (('ar', 'تقرير الطلبات'), ('en', 'RFQ master')):
            self.approve(self.writer['token'], 'export_sensitive', 'export:xlsx',
                         {'format': 'xlsx', 'rfq_id': '', 'platforms': 'all'})
            result = self.mcp(self.writer['token'], 'export_excel', {'language': language})
            self.assertFalse(result.is_error, self.text(result))
            info = self.payload(result)
            self.assertEqual(info['columns'], MASTER_COLUMNS)
            self.assertEqual(info['count'], len(RFQS))
            blob = Path(info['path']).read_bytes()
            self.assertEqual(info['sha256'], hashlib.sha256(blob).hexdigest())
            book = load_workbook(io.BytesIO(blob))
            sheet = book[book.sheetnames[0]]
            sheets[language] = sheet
            self.assertEqual(sheet.title, title, 'wrong sheet title for this language')
            self.assertEqual(sheet.sheet_view.rightToLeft, language == 'ar')
            self.assertEqual(sheet.freeze_panes, 'A2')
            self.assertEqual(sheet.max_column, len(MASTER_COLUMNS), 'extra column appeared')
            self.assertEqual(sheet.max_row, len(RFQS) + 1, 'unexpected row count')
            header = [cell.value for cell in sheet[1]]
            self.assertEqual(header, MASTER_COLUMNS, f'{language} header order changed')
            self.assertEqual(len(header), 12)
            self.assertEqual(sheet.auto_filter.ref, 'A1:L4')

            rows = {}
            for row in sheet.iter_rows(min_row=2, values_only=True):
                self.assertEqual(len(row), 12, f'{language} row does not have twelve cells')
                row = dict(zip(MASTER_COLUMNS, row))
                rows[row['RFQ-number']] = row
            self.assertEqual(sorted(rows), sorted(item['reference'] for item in RFQS))
            for item in RFQS:
                row = rows[item['reference']]
                self.assertEqual(row['Name'], item['title'][language])
                self.assertEqual(row['Country'], item['location'][language])
                self.assertEqual(row['Sector'], item['sector'][language])
                self.assertEqual(row["RFQ last date"], item['deadline'])
                self.assertEqual(row['Suppliers Count'], len(item['suppliers']))
                self.assertEqual(row['Quotations Count'], len(item['quotations']))
                self.assertIsInstance(row['Suppliers Count'], int)
                self.assertIsInstance(row['Quotations Count'], int)
                self.assertEqual(row['Email Status'], 'draft')
                self.assertEqual(row['Link'], 'Not provided')
                expected_attachments = ' | '.join(item['attachments']) if item['attachments'] else 'Not provided'
                self.assertEqual(row['Attachments'], expected_attachments)
                # Attachment refs are per-RFQ here: nothing from a sibling can appear.
                for other in RFQS:
                    if other['id'] == item['id']:
                        continue
                    for name in other['attachments']:
                        self.assertNotIn(name, row['Attachments'])
                self.assertIn(item['description'][language].replace('\n', ' '),
                              row['Description'].replace('\n', ' '))

        self.assertEqual([cell.value for cell in sheets['ar'][1]],
                         [cell.value for cell in sheets['en'][1]],
                         'the frozen header text must not change with the language')

        # The Link column's hyperlink branch is unreachable from this fixture: nothing here is
        # published, so every exported row honestly says "Not provided". Assert that branch
        # against the same builder the export calls, so it cannot rot unproven - and assert the
        # inverse at the same time: "Not provided" must never become a clickable cell.
        from ai_bridge.spreadsheet import NOT_PROVIDED, build_master_workbook
        linked = 'https://made-in-egypt.example/rfq/REF-ISO-EG-1'
        probe = [[item['title']['en'], NOT_PROVIDED, item['reference'], item['deadline'],
                  item['location']['en'], item['sector']['en'], item['description']['en'],
                  NOT_PROVIDED, 'draft', len(item['suppliers']), len(item['quotations']),
                  ' | '.join(item['attachments']) or NOT_PROVIDED] for item in RFQS]
        probe[0][1] = linked
        book = load_workbook(io.BytesIO(build_master_workbook(probe, 'en')))
        probe_sheet = book[book.sheetnames[0]]
        self.assertEqual(probe_sheet.max_column, 12)
        self.assertEqual(probe_sheet['B2'].value, linked)
        self.assertEqual(probe_sheet['B2'].hyperlink.target, linked,
                         'a published row must carry a clickable link')
        self.assertIsNone(probe_sheet['B3'].hyperlink,
                          '"Not provided" must never be a clickable cell')
        self.assertEqual(probe_sheet['B3'].value, NOT_PROVIDED)
        self.assertEqual(probe_sheet.auto_filter.ref, 'A1:L4')
        self.assertEqual(probe_sheet.freeze_panes, 'A2')

        self.__class__.evidence['excel'] = {
            'columns': MASTER_COLUMNS,
            'sheet_titles': {'ar': 'تقرير الطلبات', 'en': 'RFQ master'},
            'rows': len(RFQS),
            'right_to_left': {'ar': True, 'en': False},
            'freeze_panes': 'A2',
            'attachments_by_rfq': {item['reference']: (' | '.join(item['attachments'])
                                                      or 'Not provided') for item in RFQS},
        }


if __name__ == '__main__':
    unittest.main()
