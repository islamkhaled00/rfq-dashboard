"""Gateway unit tests: scopes, expiry, rotation, revocation, controls, rate limit, audit, idempotency."""
import json, tempfile, time, unittest
from pathlib import Path

from .gateway import Gateway, SCOPES, RATE_LIMIT, RATE_WINDOW
from .store import Store, BridgeError


class GatewayTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[2] / 'gateway-qa-scratch'
        scratch.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.g = Gateway(Store(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_scope_enforcement_and_unknown_scope(self):
        client = self.g.create_client('reader', ['mcp.access', 'rfq.read'])
        verified = self.g.verify(client['token'], 'rfq.read')
        self.assertEqual(verified['id'], client['id'])
        with self.assertRaises(BridgeError) as missing:
            self.g.verify(client['token'], 'rfq.publish')
        self.assertEqual(missing.exception.status, 403)
        with self.assertRaises(BridgeError):
            self.g.create_client('bad', ['mcp.access', 'rfq.launch'])
        with self.assertRaises(BridgeError):
            self.g.create_client('bad', ['rfq.read'])

    def test_revoke_rotate_and_expiry(self):
        client = self.g.create_client('chatgpt', ['mcp.access', 'rfq.read'], expires_in_hours=1)
        rotated = self.g.rotate_client(client['id'])
        with self.assertRaises(BridgeError):
            self.g.verify(client['token'])
        self.assertEqual(self.g.verify(rotated['token'])['id'], client['id'])
        self.g.revoke_client(client['id'])
        with self.assertRaises(BridgeError):
            self.g.verify(rotated['token'])
        short = self.g.create_client('short', ['mcp.access'], expires_in_hours=1)
        with self.g.store.tx() as db:
            db.execute('UPDATE clients SET expires_at=? WHERE id=?', (time.time() - 5, short['id']))
        with self.assertRaises(BridgeError):
            self.g.verify(short['token'])
        self.assertEqual(len(self.g.clients()), 2)
        with self.assertRaises(BridgeError):
            self.g.verify('not-a-token')

    def test_kill_switch_and_individual_controls(self):
        state = self.g.controls()
        self.assertFalse(state['kill_switch'])
        self.assertTrue(state['enable_crm'])
        self.g.ensure_enabled('enable_crm')
        self.g.set_control('enable_publish', False)
        with self.assertRaises(BridgeError):
            self.g.ensure_enabled('enable_publish')
        self.g.set_control('kill_switch', True)
        with self.assertRaises(BridgeError) as stopped:
            self.g.ensure_enabled()
        self.assertEqual(stopped.exception.status, 503)
        with self.assertRaises(BridgeError):
            self.g.set_control('unknown_switch', True)

    def test_rate_limit_blocks_after_window_capacity(self):
        # The window edge is a fixed multiple of RATE_WINDOW, so the timestamp is pinned:
        # reading the wall clock here is what made this assertion flap across a boundary.
        client = self.g.create_client('burst', ['mcp.access'])
        fixed = 1_800_000_000.0
        for _ in range(RATE_LIMIT):
            self.g.rate_check(client['id'], at=fixed)
        with self.assertRaises(BridgeError) as limited:
            self.g.rate_check(client['id'], at=fixed)
        self.assertEqual(limited.exception.status, 429)
        self.g.rate_check('another-client', at=fixed)
        # a new window starts counting from zero again
        self.g.rate_check(client['id'], at=fixed + RATE_WINDOW)

    def test_audit_and_idempotency(self):
        client = self.g.create_client('writer', ['mcp.access', 'rfq.create'])
        self.g.audit(client['id'], 'create_rfq', 'rfq.create', True, 'ok')
        self.g.audit(client['id'], 'create_rfq', 'rfq.create', False, 'missing scope')
        logs = self.g.audit_logs(10)
        self.assertEqual(len(logs), 2)
        self.assertTrue(logs[0]['ok'] is False)
        self.assertIsNone(self.g.remember('k1', 'fp'))
        self.g.store_result('k1', 'fp', {'id': 'A'})
        self.assertEqual(self.g.remember('k1', 'fp'), {'id': 'A'})
        with self.assertRaises(BridgeError):
            self.g.remember('k1', 'other')

    def test_scopes_cover_the_spec_surface(self):
        # Importing the app registers the RC.2 backup/restore scopes on gateway.SCOPES; read the
        # module attribute after that import so this test does not depend on discovery order.
        from . import server as _server  # noqa: F401
        from . import gateway as _gateway
        required = {'dashboard.read', 'rfq.read', 'rfq.create', 'rfq.update', 'rfq.approve', 'rfq.publish', 'rfq.unpublish', 'rfq.delete', 'rfq.restore', 'attachments.read', 'attachments.write', 'attachments.delete', 'sectors.read', 'sectors.write', 'suppliers.read', 'customers.read', 'quotations.read', 'mail.read', 'mail.send', 'mail.hold', 'mail.approve', 'reports.read', 'reports.export', 'data.export', 'backup.download', 'backup.read', 'backup.create', 'backup.verify', 'restore.preview', 'restore.execute', 'platforms.read', 'platforms.sync', 'mcp.access', 'audit.read'}
        self.assertEqual(required, set(_gateway.SCOPES))


if __name__ == '__main__':
    unittest.main()


class V19Tests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[2] / 'gateway-qa-scratch'
        scratch.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.g = Gateway(Store(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_kinds_gating_and_enable_disable(self):
        chatgpt = self.g.create_client('chatgpt', ['mcp.access', 'rfq.read'], kind='chatgpt')
        self.assertEqual(chatgpt['kind'], 'chatgpt')
        self.g.set_control('enable_chatgpt', False)
        with self.assertRaises(BridgeError):
            self.g.verify(chatgpt['token'])
        self.g.set_control('enable_chatgpt', True)
        self.g.verify(chatgpt['token'])
        self.g.set_client_enabled(chatgpt['id'], False)
        with self.assertRaises(BridgeError):
            self.g.verify(chatgpt['token'])
        self.g.set_client_enabled(chatgpt['id'], True)
        self.g.verify(chatgpt['token'])
        with self.assertRaises(BridgeError):
            self.g.create_client('x', ['mcp.access'], kind='robot')

    def test_per_client_rate_limit_and_usage(self):
        slow = self.g.create_client('slow', ['mcp.access'], rate_limit=2)
        for _ in range(2):
            self.g.rate_check(slow['id'])
        with self.assertRaises(BridgeError):
            self.g.rate_check(slow['id'])
        self.g.audit(slow['id'], 'get_dashboard', 'dashboard.read', True, 'ok')
        self.g.audit(slow['id'], 'rfq_update_draft', 'rfq.update', False, 'missing scope')
        usage = {row['client']: row for row in self.g.usage()}[slow['id']]
        self.assertEqual(usage['requests'], 2)
        self.assertEqual(usage['failed'], 1)

    def test_recovery_code_restores_service(self):
        self.g.set_control('kill_switch', True)
        with self.assertRaises(BridgeError):
            self.g.ensure_enabled()
        code = self.g.create_recovery_code()['code']
        with self.assertRaises(BridgeError):
            self.g.redeem_recovery('wrong')
        self.assertTrue(self.g.redeem_recovery(code)['recovered'])
        self.assertFalse(self.g.controls()['kill_switch'])
        with self.assertRaises(BridgeError):
            self.g.redeem_recovery(code)
