"""Fail-closed aggregate receipt contract; no service required."""
import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('collector', Path(__file__).with_name('verify-prototype.py'))
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


class ReceiptContract(unittest.TestCase):
    def test_backend(self):
        sources = {'ai_bridge/a.py': 'abc', 'ai_bridge/b.py': 'def'}
        good = {'passed': True, 'returncode': 0, 'source_sha256': sources,
                'cli_smoke': {'passed': True, 'owned_process_stopped': True, 'bootstrap_code_logged': False}}
        check = lambda d, s=sources: collector.report_ok('ai-backend-checks.json', d, s)
        self.assertTrue(check(good))
        for field in good:
            bad = copy.deepcopy(good); del bad[field]
            with self.subTest(missing=field): self.assertFalse(check(bad))
        for field, value in [('passed', False), ('passed', 1), ('returncode', 1), ('returncode', False), ('ok', False), ('ok', None)]:
            bad = copy.deepcopy(good); bad[field] = value
            with self.subTest(field=field, value=value): self.assertFalse(check(bad))
        for field in good['cli_smoke']:
            for value in ['missing', not good['cli_smoke'][field], None, 0, 1]:
                bad = copy.deepcopy(good)
                if value == 'missing': del bad['cli_smoke'][field]
                else: bad['cli_smoke'][field] = value
                with self.subTest(smoke=field, value=value): self.assertFalse(check(bad))
        for mapping in [{}, {'ai_bridge/a.py': 'abc'}, {**sources, 'extra.py': 'x'}, {**sources, 'ai_bridge/a.py': 'changed'}]:
            bad = copy.deepcopy(good); bad['source_sha256'] = mapping
            self.assertFalse(check(bad))
        self.assertFalse(check(good, {}))
        self.assertFalse(check(good, None))

    def test_normal(self):
        for name in ['ai-ui-checks.json', 'embedded-checks.json']:
            self.assertTrue(collector.report_ok(name, {'ok': True}))
            for data in [{}, {'passed': True}, {'ok': False, 'passed': True}, {'ok': 1}, None]:
                self.assertFalse(collector.report_ok(name, data))
        self.assertFalse(collector.report_ok('advanced-editor-checks.json', {'ok': True}))
        self.assertFalse(collector.report_ok('advanced-editor-checks.json', {'ok': True, 'fixture': True}))
        self.assertTrue(collector.report_ok('advanced-editor-checks.json', {'ok': True, 'fixture': False}))


if __name__ == '__main__':
    unittest.main(verbosity=2)
