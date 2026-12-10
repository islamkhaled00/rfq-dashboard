import tempfile, unittest
from pathlib import Path

from .platforms import Platforms, validate_base_url
from .store import BridgeError, Store


class PlatformTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[2] / 'platform-qa-scratch'
        scratch.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.p = Platforms(Store(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_ssrf_rules(self):
        self.assertEqual(validate_base_url('https://api.made-in-egypt.com'), 'https://api.made-in-egypt.com')
        self.assertEqual(validate_base_url('https://api.example.com:8443/v1'), 'https://api.example.com:8443')
        for hostile in (
            'http://api.example.com',
            'https://localhost/api',
            'https://127.0.0.1/api',
            'https://10.1.2.3/api',
            'https://192.168.1.20/api',
            'https://169.254.169.254/latest',
            'https://user:pass@api.example.com',
            'https://api.example.com:22',
            'https://printer.local',
            'ftp://api.example.com',
        ):
            with self.subTest(url=hostile), self.assertRaises(BridgeError):
                validate_base_url(hostile)

    def test_registry_lifecycle_and_no_fake_connection(self):
        created = self.p.add('made-eg', 'صنع في مصر', 'https://api.made-in-egypt.com', 'oauth2', ['list', 'read', 'publish'])
        self.assertEqual(created['status'], 'never_tested')
        self.assertTrue(created['enabled'])
        self.assertIn('publish', created['capabilities'])
        with self.assertRaises(BridgeError):
            self.p.add('bad id!', 'x', 'https://api.example.com')
        with self.assertRaises(BridgeError):
            self.p.add('x1', 'x', 'https://api.example.com', 'oauth2', ['shell'])
        tested = self.p.test('made-eg')
        self.assertFalse(tested['tested'])
        self.assertIn('nothing was called', tested['detail'])
        self.p.set_enabled('made-eg', False)
        with self.assertRaises(BridgeError):
            self.p.test('made-eg')
        self.p.record_sync('made-eg', False, 'timeout')
        failed = self.p.get('made-eg')
        self.assertEqual(failed['status'], 'error')
        self.assertEqual(failed['last_error'], 'timeout')
        self.p.record_sync('made-eg', True)
        self.assertEqual(self.p.get('made-eg')['status'], 'connected')
        self.assertEqual(len(self.p.list()), 1)


if __name__ == '__main__':
    unittest.main()
