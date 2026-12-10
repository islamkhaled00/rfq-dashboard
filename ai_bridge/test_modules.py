import tempfile, unittest
from pathlib import Path

from .connectors import Connectors, Unavailable
from .directory import Directory
from .mailer import Mailer, TestProvider
from .platforms import Platforms
from .store import BridgeError, Store

SCRATCH = Path(__file__).resolve().parents[2] / 'modules-qa-scratch'


class ModuleTests(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.store = Store(self.tmp.name)
        self.platforms = Platforms(self.store)
        self.platforms.add('made-eg', 'صنع في مصر', 'https://api.made-in-egypt.com', 'oauth2', ['list', 'read', 'publish'])

    def tearDown(self):
        self.tmp.cleanup()

    def test_connector_returns_explicit_unavailable_never_success(self):
        connectors = Connectors(self.platforms, self.store)
        with self.assertRaises(Unavailable) as caught:
            connectors.run('made-eg', 'list')
        self.assertEqual(caught.exception.status, 503)
        self.assertIn('integration_unavailable', str(caught.exception))
        with self.assertRaises(Unavailable):
            connectors.run('made-eg', 'smtp_unknown')
        history = connectors.history()
        self.assertEqual(history[0]['platform'], 'made-eg')
        self.assertFalse(history[0]['ok'])

    def test_email_state_machine_and_duplicate_prevention(self):
        mailer = Mailer(self.store, TestProvider('sent'))
        mail = mailer.create('m1', 'RFQ-1', 'موضوع', 'نص', ['a@x.com', 'b@x.com'])
        self.assertEqual(mail['state'], 'draft')
        with self.assertRaises(BridgeError):
            mailer.send('m1')
        mailer.transition('m1', 'pending_approval')
        mailer.transition('m1', 'approved')
        mailer.transition('m1', 'queued')
        sent = mailer.send('m1')
        self.assertEqual(sent['state'], 'sent')
        self.assertEqual(sent['provider'], 'test')
        self.assertTrue(sent['provider_id'].startswith('test-'))
        delivered = mailer.transition('m1', 'delivered')
        self.assertEqual(delivered['state'], 'delivered')
        with self.assertRaises(BridgeError) as dup:
            mailer.create('m1', 'RFQ-1', 'موضوع', 'نص', ['a@x.com', 'b@x.com'])
        self.assertEqual(dup.exception.status, 409)

    def test_provider_failure_is_reported_not_faked(self):
        mailer = Mailer(self.store, TestProvider('fail'))
        mailer.create('m2', 'RFQ-2', 's', 'b', ['a@x.com'])
        for state in ('pending_approval', 'approved', 'queued'):
            mailer.transition('m2', state)
        failed = mailer.send('m2')
        self.assertEqual(failed['state'], 'failed')
        self.assertTrue(failed['error'])

    def test_suppliers_counts_and_no_fabrication(self):
        directory = Directory(self.store)
        directory.add_supplier('sup-1', 'شركة النور', 'EG', ['construction'], ['steel'])
        directory.add_contact('sup-1', 'Sales@Nour.com')
        with self.assertRaises(BridgeError):
            directory.add_contact('sup-1', 'sales@nour.com')
        empty = directory.counts('RFQ-9')
        self.assertEqual(empty, {'rfq_id': 'RFQ-9', 'suppliers_count': 0, 'quotations_count': 0})
        directory.dispatch('RFQ-9', ['sup-1', 'sup-1'])
        self.assertEqual(directory.counts('RFQ-9')['suppliers_count'], 1)
        directory.add_quotation('Q-1', 'RFQ-9', 'sup-1', 'received', '12000', 'EGP', ['offer.pdf'])
        self.assertEqual(directory.counts('RFQ-9')['quotations_count'], 1)
        self.assertEqual(directory.quotations('RFQ-9')[0]['status'], 'received')
