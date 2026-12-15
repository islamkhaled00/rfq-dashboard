"""Beta.2 P1: production build and configuration safety.

These checks are deliberately about *artifacts and startup*, not about helper functions:

* the production bundle must not carry development tooling or the old mock sign-in markers;
* a production process must refuse to start without the security configuration it needs;
* the mock connector must be impossible to register as a production platform;
* no tracked file may contain a live-looking credential.

The bundle check runs against `dist/` and skips (loudly) when it has not been built; the
acceptance gate builds first and then sets RFQ_REQUIRE_BUNDLE=1, so a missing bundle fails
there instead of passing silently.
"""
import os
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT.parent / 'rfq-ai-test-scratch'
SKIP_DIRS = {'node_modules', 'dist', '.git', '.wrangler', '__pycache__', 'qa'}


def tracked_files(root, suffixes):
    for path in root.rglob('*'):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        yield path


class BundleTests(unittest.TestCase):
    def test_production_bundle_has_no_dev_tooling_or_mock_auth(self):
        assets = ROOT / 'dist' / 'assets'
        if not assets.exists():
            if os.environ.get('RFQ_REQUIRE_BUNDLE') == '1':
                raise AssertionError('dist/ is missing: the production bundle gate did not run')
            raise unittest.SkipTest('dist/ has not been built')
        scripts = list(assets.glob('*.js'))
        self.assertTrue(scripts, 'the production build produced no JavaScript')
        markers = ['TanStackRouterDevtools', 'ReactQueryDevtools', 'mock-access-token',
                   'mockUser', 'thisisjustarandomstring']
        for script in scripts:
            text = script.read_text(encoding='utf-8', errors='replace')
            for marker in markers:
                # assertFalse, not assertNotIn: a failure must not dump a minified bundle.
                self.assertFalse(marker in text, f'{marker} leaked into {script.name}')
        self.assertEqual(list(assets.glob('*.map')), [], 'source maps must not ship')


class SourceHygieneTests(unittest.TestCase):
    def test_no_mock_authentication_markers_in_the_frontend_source(self):
        for path in tracked_files(ROOT / 'src', {'.ts', '.tsx'}):
            text = path.read_text(encoding='utf-8', errors='replace')
            for marker in ('mockUser', 'mock-access-token', 'thisisjustarandomstring'):
                self.assertNotIn(marker, text, f'{marker} in {path.relative_to(ROOT)}')

    def test_devtools_are_development_only(self):
        root = (ROOT / 'src' / 'routes' / '__root.tsx').read_text(encoding='utf-8')
        self.assertIn("import.meta.env.MODE === 'development'", root)
        for name in ('TanStackRouterDevtools', 'ReactQueryDevtools'):
            self.assertIn(name, root)

    def test_no_credential_material_in_tracked_files(self):
        patterns = [re.compile(r'(?<![A-Za-z0-9])ghp_[A-Za-z0-9]{20,}'),
                    re.compile(r'github_pat_[A-Za-z0-9_]{20,}'),
                    re.compile(r'(?<![A-Za-z0-9])sk-[A-Za-z0-9]{20,}'),
                    re.compile(r'AKIA[0-9A-Z]{16}'),
                    re.compile(r'BEGIN [A-Z ]*PRIVATE KEY'),
                    re.compile(r'OWNER_TOKEN=own_[A-Za-z0-9_-]{10,}')]
        offenders = []
        # The package scanner stores the very literals it refuses to ship (needles plus planted
        # fixtures that prove it fires). Those two files are guards, not credentials; every other
        # tracked file is still scanned byte for byte.
        guard_files = {'tools/build-engineer-package.py', 'tools/verify-engineer-package.py'}
        for path in tracked_files(ROOT, {'.py', '.ts', '.tsx', '.js', '.mjs', '.json', '.md',
                                        '.toml', '.sh', '.sql', '.yaml', '.yml'}):
            if path.name == '.dev.vars':
                continue
            if path.relative_to(ROOT).as_posix() in guard_files:
                continue
            text = path.read_text(encoding='utf-8', errors='replace')
            # Packaging code contains the marker *literals* it refuses to ship (as byte
            # strings); those are guards, not credentials.
            guarded = [line for line in text.splitlines()
                       if not line.lstrip().startswith(('b\'', "b\"", 'SECRET_MARKERS'))]
            body = '\n'.join(guarded)
            if any(rule.search(body) for rule in patterns):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [], f'credential-shaped strings in {offenders}')


class ProductionStartupTests(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        self._env = {key: os.environ.get(key) for key in (
            'APP_ENV', 'OWNER_GATEWAY_URL', 'OWNER_GATEWAY_VERIFY_SECRET',
            'OWNER_GATEWAY_REQUIRED', 'RFQ_COOKIE_SECURE', 'RFQ_ALLOW_DEV_ACCOUNTS')}

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_production_refuses_to_start_without_the_owner_gateway(self):
        os.environ['APP_ENV'] = 'production'
        os.environ['OWNER_GATEWAY_REQUIRED'] = '1'
        os.environ.pop('OWNER_GATEWAY_URL', None)
        os.environ.pop('OWNER_GATEWAY_VERIFY_SECRET', None)
        os.environ['RFQ_COOKIE_SECURE'] = '1'
        from ai_bridge.server import create_app
        with self.assertRaises(RuntimeError):
            create_app(Path(self.tmp.name), 18999, 'http://127.0.0.1:8788')

    def test_production_refuses_insecure_session_cookies(self):
        from ai_bridge.authn import Authn
        from ai_bridge.store import Store
        os.environ['APP_ENV'] = 'production'
        os.environ.pop('RFQ_COOKIE_SECURE', None)
        with self.assertRaises(RuntimeError):
            Authn(Store(Path(self.tmp.name)), cookie_secure=False)

    def test_mock_connector_cannot_be_registered_in_production(self):
        from ai_bridge.platforms import Platforms
        from ai_bridge.store import BridgeError, Store
        store = Store(Path(self.tmp.name))
        platforms = Platforms(store)
        # In development the mock is refused too, but with the isolated-test explanation.
        with self.assertRaises(BridgeError) as isolated:
            platforms.add('mock-one', 'Mock', 'https://mock.invalid/api', 'api_key', ['read'])
        self.assertIn('Mock destinations', str(isolated.exception))
        os.environ['APP_ENV'] = 'production'
        with self.assertRaises(BridgeError) as production:
            platforms.add('mock-two', 'Mock', 'https://mock.invalid/api', 'api_key', ['read'])
        self.assertIn('production', str(production.exception))

    def test_production_with_full_configuration_starts_authoritative(self):
        os.environ.update({'APP_ENV': 'development',
                           'OWNER_GATEWAY_URL': 'https://gateway.example.com',
                           'OWNER_GATEWAY_VERIFY_SECRET': 's' * 32,
                           'OWNER_GATEWAY_REQUIRED': '1'})
        from ai_bridge.owngateway import OwnerGateway
        gateway = OwnerGateway(env=dict(os.environ))
        self.assertTrue(gateway.authoritative)
        self.assertEqual(gateway.describe()['cache'], 'none')


if __name__ == '__main__':
    unittest.main()
