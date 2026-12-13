"""RC.1-B: exercised D1 migration from the deployed (cfd3354) schema to the RC.1 schema.

Every test runs against a real local workerd D1 database driven by the repository's own Wrangler;
nothing here touches the owner's Cloudflare account, and the only credentials are generated here.
"""
import base64
import hashlib
import hmac as hmaclib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_DIR = ROOT / 'owner-gateway'
WRANGLER = GATEWAY_DIR / 'node_modules' / 'wrangler' / 'bin' / 'wrangler.js'
LEGACY_COMMIT = 'cfd3354'
ENV = {**os.environ, 'CI': '1', 'WRANGLER_SEND_METRICS': 'false'}


def d1_name():
    config = (GATEWAY_DIR / 'wrangler.toml').read_text(encoding='utf-8')
    return re.search(r'^\s*database_name\s*=\s*"([^"]+)"', config, re.MULTILINE).group(1)


def free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')


def mint(secret, client_id, ttl=3600, jti=None, fam='api'):
    exp = int(time.time()) + ttl
    jti = jti or ('j_' + b64url(os.urandom(9)))
    payload = f'{client_id}.{exp}.{jti}.{fam}'
    sig = b64url(hmaclib.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return f'{payload}.{sig}'


def http_json(url, method='GET', payload=None, headers=None, timeout=10):
    import httpx2
    with httpx2.Client(timeout=timeout, follow_redirects=False) as client:
        response = client.request(method, url, json=payload, headers=headers or {})
        try:
            return response.status_code, response.json()
        except Exception:
            return response.status_code, {'raw': response.text[:200]}


class D1MigrationTests(unittest.TestCase):
    """One database, exercised the way a deployment is: legacy schema, data, then migrations."""

    @classmethod
    def setUpClass(cls):
        if not WRANGLER.exists():
            raise unittest.SkipTest('wrangler is not installed in owner-gateway/node_modules')
        cls.db = d1_name()
        cls.owner_token = 'own_' + os.urandom(18).hex()
        cls.signing_key = os.urandom(24).hex()
        cls.verify_secret = os.urandom(24).hex()
        cls.state = GATEWAY_DIR / '.wrangler' / 'state'
        shutil.rmtree(cls.state, ignore_errors=True)

        # The exact schema the owner deployed, taken from the repository history.
        cls.legacy_sql = subprocess.run(
            ['git', 'show', f'{LEGACY_COMMIT}:owner-gateway/schema.sql'], cwd=ROOT,
            capture_output=True, text=True, check=True).stdout
        cls.legacy_file = Path(tempfile.mkdtemp(prefix='legacy-')) / 'legacy.sql'
        cls.legacy_file.write_text(cls.legacy_sql, encoding='utf-8')

        cls.wrangler('d1', 'execute', cls.db, '--local', '--file', str(cls.legacy_file))
        cls.seed()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.state, ignore_errors=True)

    # ---------- helpers ----------
    @classmethod
    def wrangler(cls, *args, check=True):
        result = subprocess.run(['node', str(WRANGLER), *args], cwd=GATEWAY_DIR, env=ENV,
                                capture_output=True, text=True)
        if check and result.returncode != 0:
            raise AssertionError((result.stdout[-600:] + result.stderr[-600:]).strip())
        return result

    @classmethod
    def sql(cls, statement, json_out=True):
        args = ['d1', 'execute', cls.db, '--local', '--command', statement]
        if json_out:
            args.append('--json')
        result = cls.wrangler(*args, check=False)
        if json_out and result.returncode == 0:
            try:
                return json.loads(result.stdout[result.stdout.index('['):])[0]['results']
            except (ValueError, KeyError, IndexError):
                return []
        return result

    @classmethod
    def apply_migrations(cls, check=True):
        return cls.wrangler('d1', 'migrations', 'apply', cls.db, '--local', check=check)

    @classmethod
    def seed(cls):
        rows = [
            # id, name, kind, scopes, platforms, revoked, enabled, platform_mode
            ('cli_enabled', 'enabled', 'chatgpt', '["mcp.access","rfq.read"]', '["made-eg"]', 0, 1, 'selected'),
            ('cli_disabled', 'disabled', 'chatgpt', '["mcp.access","rfq.read"]', '["made-eg"]', 0, 0, 'selected'),
            ('cli_revoked', 'revoked', 'chatgpt', '["mcp.access","rfq.read"]', '["made-eg"]', 1, 1, 'selected'),
            ('cli_none', 'nomode', 'hermes', '["mcp.access"]', '[]', 0, 1, 'none'),
            ('cli_all', 'allmode', 'engineer', '["mcp.access","rfq.read"]', '[]', 0, 1, 'all'),
        ]
        for row in rows:
            cls.sql("INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,revoked,"
                    "enabled,last_used,request_count,error_count,platform_mode) VALUES "
                    f"('{row[0]}','{row[1]}','{row[2]}','{row[3]}','{row[4]}','2026-01-01T00:00:00Z',"
                    f"NULL,{row[5]},{row[6]},NULL,7,1,'{row[7]}')")
        cls.sql("INSERT INTO approvals (id,client_id,operation,target,params_hash,reason,created,expires,"
                "decision,consumed) VALUES ('ap_pending','cli_enabled','delete_rfq','APR-1','h1','qa',"
                "1000,9999999999,NULL,0)")
        cls.sql("INSERT INTO approvals (id,client_id,operation,target,params_hash,reason,created,expires,"
                "decision,consumed) VALUES ('ap_done','cli_enabled','delete_rfq','APR-2','h2','qa',"
                "1000,9999999999,'approved',1)")
        cls.sql("INSERT INTO authorizations (request_id,client_id,operation,audience,at) VALUES "
                "('req_migrate_1','cli_enabled','list_rfqs','aud', '2026-01-01T00:00:00Z')")
        cls.sql("INSERT INTO audit (client,action,target,ok,detail,at) VALUES "
                "('cli_enabled','verify','rfq.read',1,'ok','2026-01-01T00:00:01Z')")
        cls.sql("INSERT INTO admin_sessions (token_hash,csrf_hash,ip,created_at,expires_at,revoked) "
                "VALUES ('hash1','csrf1','127.0.0.1',1000,9999999999,0)")
        cls.sql("INSERT INTO settings (key,value) VALUES ('kill_switch','0')")
        cls.sql("INSERT INTO settings (key,value) VALUES ('enable_mcp','1')")
        cls.sql("INSERT INTO oauth_clients (client_id,name,redirect_uris,scopes,created_at) VALUES "
                "('oauth_1','o','[]','[]','2026-01-01T00:00:00Z')") if cls.table_exists('oauth_clients') else None

    @classmethod
    def table_exists(cls, name):
        rows = cls.sql(f"SELECT name FROM sqlite_master WHERE type='table' AND name='{name}'")
        return bool(rows)

    @classmethod
    def inventory(cls):
        """Row counts plus the security-critical state we must not lose."""
        tables = [row['name'] for row in cls.sql(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "AND name NOT IN ('d1_migrations','_cf_KV') ORDER BY name")]
        counts = {name: (cls.sql(f'SELECT COUNT(*) AS n FROM "{name}"') or [{'n': 0}])[0]['n']
                  for name in tables}
        clients = {row['id']: {'revoked': row['revoked'], 'enabled': row['enabled'],
                               'platforms': row['platforms'], 'platform_mode': row['platform_mode'],
                               'scopes': row['scopes']}
                   for row in cls.sql("SELECT id,revoked,enabled,platforms,platform_mode,scopes "
                                      "FROM clients")}
        controls = {row['key']: row['value'] for row in cls.sql("SELECT key,value FROM settings")}
        return {'tables': tables, 'counts': counts, 'clients': clients, 'controls': controls}

    def start_worker(self, state_dir=None):
        port = free_port()
        env = dict(ENV)
        args = ['node', str(WRANGLER), 'dev', '--port', str(port), '--ip', '127.0.0.1',
                '--var', f'OWNER_TOKEN:{self.owner_token}',
                '--var', f'SIGNING_KEY:{self.signing_key}',
                '--var', f'VERIFY_SECRET:{self.verify_secret}',
                '--var', 'BRIDGE_ORIGIN:http://127.0.0.1:8799']
        log = tempfile.TemporaryFile()
        process = subprocess.Popen(args, cwd=GATEWAY_DIR, env=env, stdout=log, stderr=subprocess.STDOUT)
        base = f'http://127.0.0.1:{port}'
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                status, data = http_json(base + '/health', timeout=2)
                if status == 200 and data.get('ok'):
                    # A leftover worker from an earlier run could be holding this port; only the
                    # instance we just started knows this run's synthetic owner token.
                    login, _ = http_json(base + '/v1/owner/login', 'POST',
                                         {'token': self.owner_token}, timeout=5)
                    if login == 200:
                        return process, base
            except Exception:
                pass
            time.sleep(.25)
        process.kill()
        raise RuntimeError('worker did not start (or the port belonged to another instance)')

    @staticmethod
    def stop_worker(process):
        process.terminate()
        try:
            process.wait(15)
        except subprocess.TimeoutExpired:
            process.kill()

    # ---------- 1. baseline ----------
    def test_01_the_legacy_schema_lacks_the_rc1_column(self):
        result = self.sql('SELECT token_jti FROM clients LIMIT 1', json_out=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('no such column', (result.stdout + result.stderr).lower())

    def test_02_worker_fails_closed_on_an_unmigrated_database(self):
        process, base = self.start_worker()
        try:
            status, body = http_json(base + '/v1/verify', 'POST',
                                     {'token': mint(self.signing_key, 'cli_enabled')})
            self.assertEqual(status, 503, body)
            self.assertEqual(body['error'], 'schema_migration_required', body)
        finally:
            self.stop_worker(process)

    # ---------- 2. the migration ----------
    def test_03_migration_preserves_every_record_and_state(self):
        before = self.inventory()
        self.assertIn('clients', before['tables'])
        self.apply_migrations()
        applied = [row['name'] for row in self.sql('SELECT name FROM d1_migrations ORDER BY id')]
        self.assertEqual(applied, ['0001_token_jti.sql', '0002_token_jti_backfill.sql'])
        after = self.inventory()

        self.assertEqual(before['clients'], after['clients'], 'client state changed')
        self.assertEqual(before['controls'], after['controls'], 'security controls changed')
        # Only the schema bookkeeping table is new; every existing table keeps its rows.
        for name, count in before['counts'].items():
            self.assertEqual(after['counts'].get(name), count, f'{name} changed')
        self.assertEqual(after['counts']['clients'], 5)
        self.assertEqual(after['clients']['cli_revoked']['revoked'], 1)
        self.assertEqual(after['clients']['cli_disabled']['enabled'], 0)
        self.assertEqual(json.loads(after['clients']['cli_enabled']['platforms']), ['made-eg'])

        columns = {row['name'] for row in self.sql('PRAGMA table_info(clients)')}
        self.assertIn('token_jti', columns)
        legacy = self.sql("SELECT token_jti FROM clients WHERE id='cli_enabled'")
        self.assertIsNone(legacy[0]['token_jti'], 'a jti must never be invented for a legacy row')

    def test_04_repeating_the_migration_is_safe(self):
        before = self.inventory()
        self.apply_migrations()
        self.apply_migrations()
        after = self.inventory()
        self.assertEqual(before['counts'], after['counts'])
        applied = self.sql('SELECT name FROM d1_migrations ORDER BY id')
        self.assertEqual([row['name'] for row in applied],
                         ['0001_token_jti.sql', '0002_token_jti_backfill.sql'])

    # ---------- 3. credential policy after migration ----------
    def test_05_legacy_credentials_are_rejected_and_reissued_ones_work(self):
        process, base = self.start_worker()
        try:
            self.apply_migrations()
            legacy = mint(self.signing_key, 'cli_enabled')
            status, body = http_json(base + '/v1/verify', 'POST', {'token': legacy, 'scope': 'rfq.read'})
            row_jti = (self.sql("SELECT token_jti FROM clients WHERE id='cli_enabled'") or [{}])[0]
            self.assertEqual(status, 401, f'stored row: {row_jti} body: {body}')
            self.assertEqual(body['error'], 'superseded_token', body)

            # Owner-authorised reissue: the console stores a fresh jti on the row and mints a
            # token carrying it. Rotation through the console itself is covered by the gateway
            # suite; here we prove the migrated database accepts exactly that credential.
            reissued = 'j_reissued_after_migration'
            self.sql(f"UPDATE clients SET token_jti='{reissued}' WHERE id='cli_enabled'")
            fresh = mint(self.signing_key, 'cli_enabled', jti=reissued)
            status, body = http_json(base + '/v1/verify', 'POST', {'token': fresh, 'scope': 'rfq.read'})
            self.assertEqual(status, 200, body)
            # a different, unsigned-for-this-row jti is still refused
            wrong = mint(self.signing_key, 'cli_enabled', jti='j_some_other_generation')
            status, body = http_json(base + '/v1/verify', 'POST', {'token': wrong})
            self.assertEqual(status, 401, body)
            self.assertEqual(body['error'], 'superseded_token')

            # the superseded credential is dead the moment the replacement exists
            status, body = http_json(base + '/v1/verify', 'POST', {'token': legacy, 'scope': 'rfq.read'})
            self.assertEqual(status, 401, body)
            self.assertEqual(body['error'], 'superseded_token')

            # revoked and disabled clients stay refused after the migration
            for client_id, expected in (('cli_revoked', 'revoked_or_disabled'),
                                        ('cli_disabled', 'revoked_or_disabled')):
                status, body = http_json(base + '/v1/verify', 'POST',
                                         {'token': mint(self.signing_key, client_id)})
                self.assertEqual(status, 401, body)
                self.assertEqual(body['error'], expected, body)

            # an OAuth-family token is not judged by the API generation rule
            oauth_like = mint(self.signing_key, 'cli_enabled', fam='oauth')
            status, body = http_json(base + '/v1/verify', 'POST', {'token': oauth_like})
            self.assertEqual(status, 401, body)
            self.assertNotEqual(body['error'], 'superseded_token', body)
        finally:
            self.stop_worker(process)

    def verify(self, base, token):
        return http_json(base + '/v1/verify', 'POST', {'token': token})

    def test_07_credential_policy_matrix(self):
        """Every credential class, through /v1/verify and /v1/authorize."""
        process, base = self.start_worker()
        try:
            cases = []

            def check(label, token, expected_status, expected_error):
                status, body = self.verify(base, token)
                cases.append((label, status, body.get('error')))
                self.assertEqual(status, expected_status, f'{label}: {body}')
                if expected_error:
                    self.assertEqual(body['error'], expected_error, f'{label}: {body}')

            # 1/2. historical shapes: no family, no jti - the signature layer refuses them
            client_id, exp = 'cli_enabled', int(time.time()) + 600
            for label, payload in (('no-family', f'{client_id}.{exp}.j_jti1'),
                                   ('no-jti', f'{client_id}.{exp}..api')):
                sig = b64url(hmaclib.new(self.signing_key.encode(), payload.encode(),
                                         hashlib.sha256).digest())
                check(label, f'{payload}.{sig}', 401, 'invalid_token')

            # 3/4. API family against a null / mismatched stored jti
            check('null-stored-jti', mint(self.signing_key, 'cli_enabled'), 401, 'superseded_token')
            check('mismatched-jti', mint(self.signing_key, 'cli_enabled', jti='j_other'),
                  401, 'superseded_token')

            # 5. unknown family never becomes a way around the API rule
            check('unknown-family', mint(self.signing_key, 'cli_enabled', fam='internal'),
                  401, 'unknown_credential_family')

            # 6/14. a reissued credential works and keeps its grants
            reissued = 'j_rc1b_reissued'
            self.sql(f"UPDATE clients SET token_jti='{reissued}' WHERE id='cli_enabled'")
            status, body = self.verify(base, mint(self.signing_key, 'cli_enabled', jti=reissued))
            self.assertEqual(status, 200, body)
            self.assertEqual(body['client']['platforms'], ['made-eg'])
            self.assertEqual(body['client']['scopes'], ['mcp.access', 'rfq.read'])

            # 7. the superseded credential dies with the reissue
            check('superseded', mint(self.signing_key, 'cli_enabled', jti='j_before_reissue'),
                  401, 'superseded_token')

            # 8/9. legacy revoked and disabled clients stay refused
            check('revoked', mint(self.signing_key, 'cli_revoked'), 401, 'revoked_or_disabled')
            check('disabled', mint(self.signing_key, 'cli_disabled'), 401, 'revoked_or_disabled')

            # 10/11. OAuth family is not judged by the API generation rule, but must be a real
            # family; an unknown one is refused above.
            status, body = self.verify(base, mint(self.signing_key, 'cli_enabled', fam='oauth'))
            self.assertNotEqual(body.get('error'), 'superseded_token', body)

            # 13. the same policy through /v1/authorize (service credential, not owner)
            status, body = http_json(base + '/v1/authorize', 'POST', {
                'request_id': 'a' * 32, 'nonce': 'b' * 32, 'issued_at': int(time.time()),
                'token': mint(self.signing_key, 'cli_enabled', jti='j_before_reissue'),
                'operation': 'list_rfqs', 'scope': 'rfq.read', 'platform': 'made-eg',
                'record': '', 'audience': 'http://127.0.0.1:8799/mcp'},
                headers={'x-service-key': self.verify_secret})
            self.assertEqual(status, 401, body)
            self.assertEqual(body['error'], 'superseded_token', body)
        finally:
            self.stop_worker(process)

    # ---------- 4. fresh install path ----------
    def test_06_fresh_install_and_upgrade_converge(self):
        workspace = Path(tempfile.mkdtemp(prefix='fresh-'))
        try:
            for name in ('schema.sql', 'wrangler.toml', 'worker.js', 'owner-console.js',
                         'operation-policy.js', 'test-normalisation.mjs'):
                shutil.copy(GATEWAY_DIR / name, workspace / name)
            shutil.copytree(GATEWAY_DIR / 'migrations', workspace / 'migrations')
            config = (workspace / 'wrangler.toml').read_text(encoding='utf-8')
            config = re.sub(r'database_name\s*=\s*"[^"]+"', f'database_name = "{self.db}"', config)
            (workspace / 'wrangler.toml').write_text(config, encoding='utf-8')

            def run(*args, check=True):
                result = subprocess.run(['node', str(WRANGLER), *args], cwd=workspace, env=ENV,
                                        capture_output=True, text=True)
                if check and result.returncode != 0:
                    raise AssertionError((result.stdout[-400:] + result.stderr[-400:]).strip())
                return result

            run('d1', 'execute', self.db, '--local', '--file', 'schema.sql')
            run('d1', 'migrations', 'apply', self.db, '--local')
            probe = run('d1', 'execute', self.db, '--local', '--json',
                        '--command', 'PRAGMA table_info(clients)')
            self.assertIn('token_jti', probe.stdout)
            migrated = run('d1', 'execute', self.db, '--local', '--json',
                           '--command', 'SELECT name FROM d1_migrations ORDER BY id')
            self.assertIn('0001_token_jti.sql', migrated.stdout)
        finally:
            shutil.rmtree(workspace, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
