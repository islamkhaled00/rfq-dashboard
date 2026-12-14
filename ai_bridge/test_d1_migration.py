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
        # Independent persistence: this suite's database cannot be seen or changed by another
        # suite, and vice versa.
        cls.persist = tempfile.mkdtemp(prefix='d1-migration-persist-')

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
        shutil.rmtree(getattr(cls, 'persist', ''), ignore_errors=True)

    # ---------- helpers ----------
    @classmethod
    def wrangler(cls, *args, check=True):
        args = list(args)
        if '--local' in args and '--persist-to' not in args:
            args += ['--persist-to', cls.persist]
        result = subprocess.run(['node', str(WRANGLER), *args], cwd=GATEWAY_DIR, env=ENV,
                                capture_output=True, text=True)
        if check and result.returncode != 0:
            tail = (result.stderr or result.stdout or '').strip().splitlines()[-6:]
            raise AssertionError('wrangler ' + ' '.join(args[:3]) + ' failed: ' + ' | '.join(tail))
        return result

    @classmethod
    def sql(cls, statement, json_out=True):
        """Run one statement; a failure raises with the CLI output.

        The previous version returned [] on failure, which turned a fixture write that never
        happened (database locked by the running Worker) into a confusing assertion later on.
        """
        if getattr(cls, '_worker_active', False):
            raise AssertionError('CLI database access while the test Worker is running: '
                                 + statement)
        args = ['d1', 'execute', cls.db, '--local', '--command', statement]
        if json_out:
            args.append('--json')
        result = cls.wrangler(*args, check=False)
        # A Worker that is still shutting down can hold the SQLite file for a moment. This is an
        # infrastructure condition, not a security decision: retry the statement itself, briefly.
        for _ in range(10):
            if result.returncode == 0:
                break
            text = (result.stdout + result.stderr).lower()
            if 'busy' not in text and 'locked' not in text:
                break
            time.sleep(0.2)
            result = cls.wrangler(*args, check=False)
        if result.returncode != 0:
            if not json_out:          # callers that assert on failure ask for the raw result
                return result
            raise AssertionError('d1 statement failed: ' + statement
                                 + '\n' + (result.stdout + result.stderr)[-400:])
        if not json_out:
            return result
        try:
            return json.loads(result.stdout[result.stdout.index('['):])[0]['results']
        except (ValueError, KeyError, IndexError):
            raise AssertionError('d1 statement returned no JSON: ' + statement
                                 + '\n' + result.stdout[-300:]) from None

    @classmethod
    def sql_retry(cls, statement, attempts=12):
        """A fixture write while workerd holds the database may hit SQLITE_BUSY.

        Bounded retry on that specific error only; the caller then verifies the stored value, so
        a write that never lands still fails the test. Security decisions are never retried.
        """
        last = None
        for _ in range(attempts):
            try:
                return cls.sql(statement)
            except AssertionError as failure:
                text = str(failure).lower()
                if 'busy' not in text and 'locked' not in text:
                    raise
                last = failure
                time.sleep(0.2)
        raise AssertionError('database stayed locked: ' + str(last)[:200])

    @classmethod
    def apply_migrations(cls, check=True):
        """Apply migrations, surviving a Worker that is still releasing the SQLite file.

        `migrations apply` is a long statement sequence, so it is the most likely command to hit
        SQLITE_BUSY right after a Worker shuts down. Retried only for busy/locked; any other
        failure is raised with the full CLI output.
        """
        last = None
        for _ in range(15):
            result = cls.wrangler('d1', 'migrations', 'apply', cls.db, '--local', check=False)
            if result.returncode == 0 or not check:
                return result
            text = (result.stdout + result.stderr).lower()
            if 'busy' not in text and 'locked' not in text and 'cannot start a transaction' not in text:
                raise AssertionError('migrations apply failed: '
                                     + (result.stdout + result.stderr)[-600:])
            last = result
            time.sleep(0.5)
        raise AssertionError('migrations apply stayed locked: '
                             + (last.stdout + last.stderr)[-600:])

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
        cls.sql("INSERT INTO approvals (id,client_id,tool,target,params_hash,platform,reason,created,"
                "expires,decision,decided_at,consumed,consumed_at) VALUES "
                "('ap_pending','cli_enabled','delete_rfq','APR-1','h1','made-eg','qa',"
                "1000,9999999999,NULL,NULL,0,NULL)")
        cls.sql("INSERT INTO approvals (id,client_id,tool,target,params_hash,platform,reason,created,"
                "expires,decision,decided_at,consumed,consumed_at) VALUES "
                "('ap_done','cli_enabled','delete_rfq','APR-2','h2','made-eg','qa',"
                "1000,9999999999,'approved',1200,1,1300)")
        cls.sql("INSERT INTO authorizations (request_id,client_id,operation,audience,at) VALUES "
                "('req_migrate_1','cli_enabled','list_rfqs','aud', '2026-01-01T00:00:00Z')")
        cls.sql("INSERT INTO audit (at,client,action,scope,ok,detail) VALUES "
                "('2026-01-01T00:00:01Z','cli_enabled','verify','rfq.read',1,'ok')")
        cls.sql("INSERT INTO admin_sessions (token_hash,csrf_hash,ip,created_at,expires_at,revoked) "
                "VALUES ('hash1','csrf1','127.0.0.1',1000,9999999999,0)")
        cls.sql("INSERT OR REPLACE INTO settings (key,value) VALUES ('kill_switch','0')")
        cls.sql("INSERT OR REPLACE INTO settings (key,value) VALUES ('enable_mcp','1')")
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
                '--var', 'BRIDGE_ORIGIN:http://127.0.0.1:8799',
                '--persist-to', self.persist]
        log = tempfile.TemporaryFile()
        self.__class__._worker_active = True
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

    @classmethod
    def stop_worker(cls, process):
        """Stop the Worker, wait for exit, and confirm the database is readable again."""
        process.terminate()
        try:
            process.wait(15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(10)
        # Bounded readiness: the file must answer a trivial query before any CLI write.
        for _ in range(20):
            probe = cls.wrangler('d1', 'execute', cls.db, '--local', '--persist-to', cls.persist,
                                 '--command', 'SELECT 1', check=False)
            if probe.returncode == 0:
                break
            time.sleep(0.25)
        cls._worker_active = False

    # ---------- 1. baseline ----------
    def test_01_the_legacy_schema_lacks_the_rc1_column(self):
        # Registered first: even a half-applied mutation below must be repaired.
        self.addCleanup(self.ensure_migrated)
        self.force_legacy_schema()
        result = self.sql('SELECT token_jti FROM clients LIMIT 1', json_out=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('no such column', (result.stdout + result.stderr).lower())

    def test_02_worker_fails_closed_on_an_unmigrated_database(self):
        # Registered first: even a half-applied mutation below must be repaired.
        self.addCleanup(self.ensure_migrated)
        self.force_legacy_schema()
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
        self.ensure_migrated()
        self.reset_credential_state()
        self.write_sentinels()
        before = self.snapshot()
        self.assert_preserved(before, 'before migration')
        self.assert_in_sentinels(before, 'before migration')

        self.apply_migrations()
        applied = [row['name'] for row in self.sql('SELECT name FROM d1_migrations ORDER BY id')]
        self.assertEqual(applied, ['0001_token_jti.sql', '0002_token_jti_backfill.sql'])

        after = self.snapshot()
        self.assert_preserved(after, 'after migration')
        self.assert_in_sentinels(after, 'after migration')
        keys = ('clients', 'approvals', 'settings')
        self.assertEqual({k: before[k] for k in keys}, {k: after[k] for k in keys},
                         'the migration changed stored records')

        columns = {row['name'] for row in self.sql('PRAGMA table_info(clients)')}
        self.assertIn('token_jti', columns)
        legacy = self.sql("SELECT token_jti FROM clients WHERE id='cli_enabled'")
        self.assertIsNone(legacy[0]['token_jti'], 'a jti must never be invented for a legacy row')

    # ---------- negative controls: the assertions must detect tampering ----------
    def test_03a_negative_control_missing_approval(self):
        self.ensure_migrated()
        self.write_sentinels()
        state = self.snapshot()
        state['approvals'].pop('ap_done')
        with self.assertRaises(AssertionError) as caught:
            self.assert_preserved(state)
        self.assertIn('approval', str(caught.exception))

    def test_03b_negative_control_altered_approval_state(self):
        self.ensure_migrated()
        self.write_sentinels()
        state = self.snapshot()
        state['approvals']['ap_done']['consumed'] = 0
        with self.assertRaises(AssertionError) as caught:
            self.assert_preserved(state)
        self.assertIn('consumed', str(caught.exception))

    def test_03c_negative_control_missing_audit(self):
        self.ensure_migrated()
        self.write_sentinels()
        state = self.snapshot()
        state['audit'] = [row for row in state['audit']
                          if row['at'] != '2026-01-01T00:00:02Z']
        with self.assertRaises(AssertionError) as caught:
            self.assert_in_sentinels(state)
        self.assertIn('audit record', str(caught.exception))

    def test_03d_negative_control_missing_authorization_and_session(self):
        self.ensure_migrated()
        self.write_sentinels()
        state = self.snapshot()
        state['authorizations'] = []
        with self.assertRaises(AssertionError) as caught:
            self.assert_in_sentinels(state)
        self.assertIn('authorization record', str(caught.exception))
        state = self.snapshot()
        state['sessions'] = []
        with self.assertRaises(AssertionError) as caught:
            self.assert_in_sentinels(state)
        self.assertIn('administrator session', str(caught.exception))

    def test_03e_negative_control_altered_settings_and_grant(self):
        self.ensure_migrated()
        self.write_sentinels()
        state = self.snapshot()
        state['settings']['kill_switch'] = '1'
        with self.assertRaises(AssertionError) as caught:
            self.assert_preserved(state)
        self.assertIn('kill switch', str(caught.exception))
        state = self.snapshot()
        state['clients']['cli_enabled']['platforms'] = '[]'
        with self.assertRaises(AssertionError) as caught:
            self.assert_preserved(state)
        self.assertIn('platform grant', str(caught.exception))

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
        self.ensure_migrated()
        self.reset_credential_state()
        process, base = self.start_worker()
        try:
            # a credential issued before RC.1 has no stored generation: refused
            legacy = mint(self.signing_key, 'cli_enabled')
            status, body = self.verify(base, legacy)
            self.assertEqual(status, 401, self.rotation_state(body))
            self.assertEqual(body['error'], 'superseded_token', self.rotation_state(body))

            # the owner reissues through the console: a fresh generation is stored and works
            owner = {'Authorization': 'Bearer ' + self.owner_token}
            reissued = http_json(base + '/v1/clients/cli_enabled/rotate', 'POST', {}, headers=owner)
            self.assertEqual(reissued[0], 200, self.rotation_state(reissued[1]))
            fresh = reissued[1]['token']
            status, body = self.verify(base, fresh)
            self.assertEqual(status, 200, self.rotation_state(body))
            self.assertEqual(body['client']['platforms'], ['made-eg'])

            # the credential from before the reissue stays dead
            status, body = self.verify(base, legacy)
            self.assertEqual(status, 401, self.rotation_state(body))
            self.assertEqual(body['error'], 'superseded_token')

            for client_id, expected in (('cli_revoked', 'revoked_or_disabled'),
                                        ('cli_disabled', 'revoked_or_disabled')):
                status, body = self.verify(base, mint(self.signing_key, client_id))
                self.assertEqual(status, 401, self.rotation_state(body))
                self.assertEqual(body['error'], expected, self.rotation_state(body))
        finally:
            self.stop_worker(process)

    def test_07_credential_policy_matrix(self):
        """Every credential class, through /v1/verify and /v1/authorize."""
        self.ensure_migrated()
        self.reset_credential_state()
        process, base = self.start_worker()
        try:
            def check(label, token, expected_status, expected_error):
                for via in ('verify', 'authorize'):
                    if via == 'verify':
                        status, body = self.verify(base, token)
                    else:
                        status, body = self.authorize(base, token)
                    self.assertEqual(status, expected_status, f'{label}/{via}: {self.rotation_state(body)}')
                    if expected_error:
                        self.assertEqual(body['error'], expected_error,
                                         f'{label}/{via}: {self.rotation_state(body)}')

            # historical shapes: no family, no jti - the signature layer refuses them
            client_id, exp = 'cli_enabled', int(time.time()) + 600
            for label, payload in (('no-family', f'{client_id}.{exp}.j_jti1'),
                                   ('no-jti', f'{client_id}.{exp}..api')):
                sig = b64url(hmaclib.new(self.signing_key.encode(), payload.encode(),
                                         hashlib.sha256).digest())
                check(label, f'{payload}.{sig}', 401, 'invalid_token')

            # API family against a null stored jti, and a mismatched generation
            check('null-stored-jti', mint(self.signing_key, 'cli_enabled'), 401, 'superseded_token')
            check('mismatched-jti', mint(self.signing_key, 'cli_enabled', jti='j_other'),
                  401, 'superseded_token')

            # an unknown family never becomes a way around the API rule
            check('unknown-family', mint(self.signing_key, 'cli_enabled', fam='internal'),
                  401, 'unknown_credential_family')

            # the owner reissues through the console; the new credential works and keeps grants
            owner = {'Authorization': 'Bearer ' + self.owner_token}
            rotation = http_json(base + '/v1/clients/cli_enabled/rotate', 'POST', {}, headers=owner)
            self.assertEqual(rotation[0], 200, self.rotation_state(rotation[1]))
            fresh = rotation[1]['token']
            status, body = self.verify(base, fresh)
            self.assertEqual(status, 200, self.rotation_state(body))
            self.assertEqual(body['client']['platforms'], ['made-eg'])
            self.assertEqual(body['client']['scopes'], ['mcp.access', 'rfq.read'])

            # legacy revoked and disabled clients stay refused
            check('revoked', mint(self.signing_key, 'cli_revoked'), 401, 'revoked_or_disabled')
            check('disabled', mint(self.signing_key, 'cli_disabled'), 401, 'revoked_or_disabled')

            # a token that merely claims a non-API family is refused, not trusted
            check('claimed-family', mint(self.signing_key, 'cli_enabled', fam='oauth'),
                  401, 'unknown_credential_family')
        finally:
            self.stop_worker(process)

    def test_08_oauth_family_matrix_on_both_endpoints(self):
        """A family claim is only believed when it is a live grant for that very client.

        Grants and revocations are written *before* the Worker starts: one writer at a time.
        """
        self.ensure_migrated()
        self.reset_credential_state()
        future = int(time.time() * 1000) + 3600_000
        past = int(time.time() * 1000) - 1000
        for grant_id, client_id, expiry in (('gr_live', 'cli_enabled', future),
                                            ('gr_expired', 'cli_enabled', past),
                                            ('gr_other', 'cli_all', future)):
            self.sql("INSERT INTO oauth_grants (id,client_id,scopes,audience,expires_at,used,"
                     "minted,last_mint,tx) VALUES "
                     f"('{grant_id}','{client_id}','[\"mcp.access\"]','a',{expiry},0,0,0,NULL)")
        revoked_token = mint(self.signing_key, 'cli_enabled', fam='gr_live')
        self.sql("INSERT INTO revoked_tokens (jti,client_id,fam,expires_at,at) VALUES "
                 f"('{revoked_token.split('.')[2]}','cli_enabled','gr_live',{future},'now')")
        revoked_family_token = mint(self.signing_key, 'cli_enabled', fam='gr_revoked_family')
        self.sql("INSERT INTO oauth_grants (id,client_id,scopes,audience,expires_at,used,"
                 "minted,last_mint,tx) VALUES "
                 f"('gr_revoked_family','cli_enabled','[\"mcp.access\"]','a',{future},0,0,0,NULL)")
        self.sql("INSERT INTO revoked_families (fam,expires_at,at) VALUES "
                 f"('gr_revoked_family',{future},'now')")

        process, base = self.start_worker()
        try:
            def expect(label, token, status_wanted, error_wanted):
                for via in ('verify', 'authorize'):
                    if via == 'verify':
                        status, body = self.verify(base, token)
                    else:
                        status, body = self.authorize(base, token)
                    self.assertEqual(status, status_wanted,
                                     f'{label}/{via}: {self.rotation_state(body)}')
                    if error_wanted:
                        self.assertEqual(body.get('error'), error_wanted,
                                         f'{label}/{via}: {self.rotation_state(body)}')

            expect('invented', mint(self.signing_key, 'cli_enabled', fam='made-up'),
                   401, 'unknown_credential_family')
            expect('expired-grant', mint(self.signing_key, 'cli_enabled', fam='gr_expired'),
                   401, 'grant_expired')
            expect('other-client-grant', mint(self.signing_key, 'cli_enabled', fam='gr_other'),
                   401, 'unknown_credential_family')

            live = mint(self.signing_key, 'cli_enabled', fam='gr_live')
            status, body = self.verify(base, live)
            self.assertEqual(status, 200, self.rotation_state(body))
            self.assertEqual(body['client']['platforms'], ['made-eg'])

            expect('revoked-token', revoked_token, 401, 'token_revoked')
            expect('revoked-family', revoked_family_token, 401, 'token_family_revoked')
        finally:
            self.stop_worker(process)

    def test_09_api_rotation_supersedes_and_authorize_agrees(self):
        """Rotation state is written *before* the Worker starts: one writer at a time."""
        self.ensure_migrated()
        self.reset_credential_state()
        jti = 'j_rotation_check'
        self.sql(f"UPDATE clients SET token_jti='{jti}' WHERE id='cli_enabled'")
        stored = self.sql("SELECT token_jti FROM clients WHERE id='cli_enabled'")[0]['token_jti']
        self.assertEqual(stored, jti, 'fixture write did not land')

        process, base = self.start_worker()
        try:
            current = mint(self.signing_key, 'cli_enabled', jti=jti)
            previous = mint(self.signing_key, 'cli_enabled', jti='j_previous_generation')

            # a fresh credential is accepted, single shot
            status, body = self.verify(base, current)
            self.assertEqual(status, 200, self.rotation_state(body))
            self.assertEqual(body['client']['platforms'], ['made-eg'])
            # a fresh authorization request must be authorised, not replay-rejected
            status, body = self.authorize(base, current)
            self.assertEqual(status, 200, self.rotation_state(body))

            for via in ('verify', 'authorize'):
                if via == 'verify':
                    status, body = self.verify(base, previous)
                else:
                    status, body = self.authorize(base, previous)
                self.assertEqual(status, 401, f'{via}: {self.rotation_state(body)}')
                self.assertEqual(body['error'], 'superseded_token',
                                 f'{via}: {self.rotation_state(body)}')
        finally:
            self.stop_worker(process)

    # ---------- preservation evidence (non-vacuous) ----------
    def assert_in_sentinels(self, state, prefix=''):
        """Rows written immediately before the migration must still be there afterwards."""
        self.assertIn('req_preserve', state['authorizations'], prefix + 'authorization record')
        self.assertIn('preserve-session', state['sessions'], prefix + 'administrator session')
        self.assertTrue(any(row['at'] == '2026-01-01T00:00:02Z' and row['client'] == 'cli_enabled'
                            for row in state['audit']), prefix + 'audit record')

    def write_sentinels(self):
        """One row in each Worker-managed table, written just before the migration runs."""
        self.sql("INSERT OR REPLACE INTO authorizations (request_id,client_id,operation,audience,at) "
                 "VALUES ('req_preserve','cli_enabled','list_rfqs','aud','2026-01-01T00:00:02Z')")
        self.sql("INSERT OR REPLACE INTO admin_sessions (token_hash,csrf_hash,ip,created_at,"
                 "expires_at,revoked) VALUES ('preserve-session','c','127.0.0.1',1,9999999999,0)")
        self.sql("INSERT OR REPLACE INTO audit (at,client,action,scope,ok,detail) VALUES "
                 "('2026-01-01T00:00:02Z','cli_enabled','preserve-check','rfq.read',1,'ok')")

    def snapshot(self):
        """The records the migration must preserve, with their identifiers and states."""
        clients = {row['id']: {'revoked': row['revoked'], 'enabled': row['enabled'],
                               'platforms': row['platforms'], 'platform_mode': row['platform_mode'],
                               'scopes': row['scopes']}
                   for row in self.sql('SELECT id,revoked,enabled,platforms,platform_mode,scopes '
                                       'FROM clients')}
        approvals = {row['id']: {'tool': row['tool'], 'target': row['target'],
                                 'decision': row['decision'], 'consumed': row['consumed']}
                     for row in self.sql('SELECT id,tool,target,decision,consumed FROM approvals')}
        audit = self.sql('SELECT at,client,action,scope,ok FROM audit')
        authorizations = [row['request_id'] for row in
                          self.sql('SELECT request_id FROM authorizations')]
        sessions = [row['token_hash'] for row in self.sql('SELECT token_hash FROM admin_sessions')]
        settings = {row['key']: row['value'] for row in self.sql('SELECT key,value FROM settings')}
        return {'clients': clients, 'approvals': approvals, 'audit': audit,
                'authorizations': authorizations, 'sessions': sessions, 'settings': settings}

    def assert_preserved(self, state, when=''):
        """Explicit expectations: counts alone would pass on an empty database."""
        prefix = f'{when}: ' if when else ''
        self.assertEqual(len(state['clients']), 5, prefix + 'client records')
        self.assertEqual(sorted(state['clients']),
                         ['cli_all', 'cli_disabled', 'cli_enabled', 'cli_none', 'cli_revoked'],
                         prefix + 'client identifiers')
        self.assertEqual(state['clients']['cli_revoked']['revoked'], 1, prefix + 'revoked client')
        self.assertEqual(state['clients']['cli_disabled']['enabled'], 0, prefix + 'disabled client')
        self.assertEqual(json.loads(state['clients']['cli_enabled']['platforms']), ['made-eg'],
                         prefix + 'platform grant')
        self.assertEqual(state['clients']['cli_none']['platform_mode'], 'none', prefix + 'none mode')
        self.assertEqual(state['clients']['cli_all']['platform_mode'], 'all', prefix + 'all mode')

        self.assertEqual(len(state['approvals']), 2, prefix + 'approval records')
        self.assertIn('ap_pending', state['approvals'], prefix + 'pending approval present')
        self.assertIn('ap_done', state['approvals'], prefix + 'consumed approval present')
        self.assertIsNone(state['approvals']['ap_pending']['decision'], prefix + 'pending decision')
        self.assertEqual(state['approvals']['ap_pending']['consumed'], 0, prefix + 'pending unconsumed')
        self.assertEqual(state['approvals']['ap_done']['decision'], 'approved', prefix + 'approved decision')
        self.assertEqual(state['approvals']['ap_done']['consumed'], 1, prefix + 'approval consumed')

        self.assert_in_sentinels(state, prefix)
        self.assertEqual(state['settings'].get('kill_switch'), '0', prefix + 'kill switch')
        self.assertEqual(state['settings'].get('enable_mcp'), '1', prefix + 'enable_mcp')

    @classmethod
    def ensure_migrated(cls):
        """Schema requirement is explicit, and partial state is repaired, not trusted."""
        applied = []
        if cls.table_exists('d1_migrations'):
            applied = [row['name'] for row in cls.sql('SELECT name FROM d1_migrations')]
        has_column = any(row['name'] == 'token_jti'
                         for row in cls.sql('PRAGMA table_info(clients)'))
        if has_column and '0001_token_jti.sql' in applied:
            return
        if '0001_token_jti.sql' in applied and not has_column:
            cls.sql('DELETE FROM d1_migrations')
        cls.apply_migrations()
        if not any(row['name'] == 'token_jti' for row in cls.sql('PRAGMA table_info(clients)')):
            raise AssertionError('ensure_migrated: clients.token_jti is still missing')

    @classmethod
    def force_legacy_schema(cls):
        """Return the database to the pre-RC.1 shape, whatever ran before this test."""
        probe = cls.sql('PRAGMA table_info(clients)')
        if any(row['name'] == 'token_jti' for row in probe):
            result = cls.wrangler('d1', 'execute', cls.db, '--local', '--command',
                                  'ALTER TABLE clients DROP COLUMN token_jti', check=False)
            if result.returncode != 0:
                raise AssertionError('could not return the database to the legacy schema: '
                                     + (result.stdout + result.stderr)[-300:])
        if cls.table_exists('d1_migrations'):
            cls.sql('DELETE FROM d1_migrations')

    def reset_credential_state(self):
        """Post-migration baseline for the credential tables (called before any Worker starts)."""
        self.sql('UPDATE clients SET token_jti=NULL')
        self.sql('DELETE FROM oauth_grants')
        self.sql('DELETE FROM revoked_tokens')
        self.sql('DELETE FROM revoked_families')

    def wait_for_acceptance(self, base, token, timeout=3.0):
        """Bounded wait for a fixture write to be visible; positive checks only."""
        deadline = time.time() + timeout
        last = (0, {})
        while time.time() < deadline:
            last = self.verify(base, token)
            if last[0] == 200:
                return last
            time.sleep(0.2)
        return last

    @classmethod
    def sql_retry(cls, statement, attempts=12):
        """Write a fixture row, retrying only on a confirmed transient lock."""
        last = None
        for _ in range(attempts):
            try:
                return cls.sql(statement)
            except AssertionError as failure:
                text = str(failure).lower()
                if 'busy' not in text and 'locked' not in text:
                    raise
                last = failure
                time.sleep(0.2)
        raise AssertionError('database stayed locked: ' + str(last)[:200])

    def verify(self, base, token):
        return http_json(base + '/v1/verify', 'POST', {'token': token})

    def authorize(self, base, token, operation='list_rfqs', scope='rfq.read',
                  platform='made-eg', record=''):
        return http_json(base + '/v1/authorize', 'POST', {
            'request_id': os.urandom(16).hex(), 'nonce': os.urandom(16).hex(),
            'issued_at': int(time.time()), 'token': token, 'operation': operation,
            'scope': scope, 'platform': platform, 'record': record,
            'audience': 'http://127.0.0.1:8799/mcp'},
            headers={'x-service-key': self.verify_secret})

    def rotation_state(self, body):
        """Everything that decides this result, so an intermittent failure names its cause.

        Diagnostics degrade to a note instead of raising: a problem reading the fixture must not
        hide the assertion it was meant to explain.
        """
        if getattr(self.__class__, '_worker_active', False):
            # the lifecycle contract forbids CLI access while the Worker holds the database
            return {'worker': body, 'cli': 'skipped while the Worker is running'}
        try:
            rows = self.sql("SELECT id,enabled,revoked,token_jti FROM clients WHERE id='cli_enabled'")
        except AssertionError as failure:
            return {'worker': body, 'cli': 'unavailable', 'cli_error': str(failure)[:200]}
        row = rows[0] if rows else {}
        try:
            revocations = {
                'tokens': self.sql('SELECT COUNT(*) AS n FROM revoked_tokens')[0]['n'],
                'families': self.sql('SELECT COUNT(*) AS n FROM revoked_families')[0]['n'],
                'grants': self.sql('SELECT COUNT(*) AS n FROM oauth_grants')[0]['n'],
            }
            stamps = self.sql('SELECT key,value FROM settings')
        except AssertionError as failure:
            return {'worker': body, 'cli': 'locked', 'cli_error': str(failure)[:200]}
        return {'worker': body, 'row_jti_len': len(row.get('token_jti') or ''),
                'row_jti_is_null': row.get('token_jti') is None,
                'enabled': row.get('enabled'), 'revoked': row.get('revoked'),
                'revocations': revocations,
                'settings': {r['key']: r['value'] for r in stamps}}

    def test_10_partial_migration_failure_is_repaired(self):
        """A crash between the ALTER and the bookkeeping must not be trusted, nor left broken."""
        self.ensure_migrated()
        self.reset_credential_state()
        # Worst ordering: the column is gone but the migration row survives.
        self.sql('ALTER TABLE clients DROP COLUMN token_jti')
        applied = [row['name'] for row in self.sql('SELECT name FROM d1_migrations')]
        self.assertIn('0001_token_jti.sql', applied)
        self.assertNotIn('token_jti',
                         {row['name'] for row in self.sql('PRAGMA table_info(clients)')})

        self.ensure_migrated()
        self.assertIn('token_jti',
                      {row['name'] for row in self.sql('PRAGMA table_info(clients)')})
        applied = [row['name'] for row in self.sql('SELECT name FROM d1_migrations')]
        self.assertEqual(applied, ['0001_token_jti.sql', '0002_token_jti_backfill.sql'])
        # and the repaired schema is usable: the owner reissues through the Worker itself
        process, base = self.start_worker()
        try:
            owner = {'Authorization': 'Bearer ' + self.owner_token}
            rotation = http_json(base + '/v1/clients/cli_enabled/rotate', 'POST', {}, headers=owner)
            self.assertEqual(rotation[0], 200, self.rotation_state(rotation[1]))
            status, body = self.verify(base, rotation[1]['token'])
            self.assertEqual(status, 200, self.rotation_state(body))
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
