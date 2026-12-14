"""RC.1-B.2: the migration COMPATIBILITY surface, proven on a real local workerd.

RC.1-B.1 proved that one database, migrated in place, keeps its records and that a rotated
credential works. This file proves the transitions around it, which is what an owner actually
performs:

  * an old schema upgraded to the RC.1 schema, with row-level (not count-level) preservation;
  * a fresh install and an upgraded install converging on the same schema, table by table;
  * the OLD Worker binary against a MIGRATED database (the extra column must be tolerated);
  * the NEW Worker binary against an UNMIGRATED database (it must fail closed, never permissive);
  * a schema/bookkeeping disagreement, detected and repaired idempotently with no data loss;
  * two concurrent migration attempts leaving one coherent final state.

Every database here is a private temporary persistence directory driven by the repository's own
Wrangler, so this suite cannot see, or be changed by, another suite. The frozen B.1 helpers
(``sql``, ``start_worker``/``stop_worker``, ``ensure_migrated``, ``force_legacy_schema``,
``wait_for_acceptance``) are reused rather than re-implemented; the only new helper is the
parameterised source directory needed to run the historical Worker binary.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

# Imported as a module, not as a class: unittest's loader collects every TestCase subclass that
# is an attribute of a test module, so `from ... import D1MigrationTests` would silently re-run
# the frozen B.1 tests from inside this file.
import ai_bridge.test_d1_migration as _b1

ENV = _b1.ENV
GATEWAY_DIR = _b1.GATEWAY_DIR
LEGACY_COMMIT = _b1.LEGACY_COMMIT
ROOT = _b1.ROOT
WRANGLER = _b1.WRANGLER
d1_name = _b1.d1_name
free_port = _b1.free_port
http_json = _b1.http_json
mint = _b1.mint

# The two versioned migrations of RC.1, in order. 0001 carries the only DDL; 0002 is a
# deliberate no-op marker that exists so the "no automatic backfill" decision is recorded.
REPO_MIGRATIONS = ['0001_token_jti.sql', '0002_token_jti_backfill.sql']
# The bookkeeping repair is data, not a versioned migration: it must live outside
# owner-gateway/migrations, or Wrangler would apply it as migration 0003.
REPAIR_SQL = ROOT / 'docs' / 'migration' / 'repair_bookkeeping.sql'


def legacy_schema_text():
    """The schema the owner deployed before RC.1, taken from the repository history."""
    return subprocess.run(['git', 'show', f'{LEGACY_COMMIT}:owner-gateway/schema.sql'],
                          cwd=ROOT, capture_output=True, text=True, check=True).stdout


class B1Harness:
    """The frozen B.1 helpers, rebound so that ``cls`` is this suite's class.

    Reusing the executable helpers (rather than copying them) keeps one definition of "one writer
    at a time", of the SQLITE_BUSY retry, and of what a preserved record means. Subclassing
    ``D1MigrationTests`` was not an option: it would inherit that class's fifteen test methods.
    """

    wrangler = classmethod(_b1.D1MigrationTests.wrangler.__func__)
    sql = classmethod(_b1.D1MigrationTests.sql.__func__)
    sql_retry = classmethod(_b1.D1MigrationTests.sql_retry.__func__)
    apply_migrations = classmethod(_b1.D1MigrationTests.apply_migrations.__func__)
    table_exists = classmethod(_b1.D1MigrationTests.table_exists.__func__)
    ensure_migrated = classmethod(_b1.D1MigrationTests.ensure_migrated.__func__)
    force_legacy_schema = classmethod(_b1.D1MigrationTests.force_legacy_schema.__func__)
    stop_worker = classmethod(_b1.D1MigrationTests.stop_worker.__func__)

    start_worker = _b1.D1MigrationTests.start_worker
    reset_credential_state = _b1.D1MigrationTests.reset_credential_state
    verify = _b1.D1MigrationTests.verify
    authorize = _b1.D1MigrationTests.authorize
    wait_for_acceptance = _b1.D1MigrationTests.wait_for_acceptance
    rotation_state = _b1.D1MigrationTests.rotation_state


class CompatBase(B1Harness, unittest.TestCase):
    """One isolated database per class, and the inspection helpers this suite needs."""

    @classmethod
    def setUpClass(cls):
        if not WRANGLER.exists():
            raise unittest.SkipTest('wrangler is not installed in owner-gateway/node_modules')
        cls.db = d1_name()
        cls.owner_token = 'own_' + os.urandom(18).hex()
        cls.signing_key = os.urandom(24).hex()
        cls.verify_secret = os.urandom(24).hex()
        cls.persist = tempfile.mkdtemp(prefix='compat-persist-')
        cls._worker_active = False

    @classmethod
    def tearDownClass(cls):
        cls._worker_active = False
        shutil.rmtree(getattr(cls, 'persist', ''), ignore_errors=True)

    @classmethod
    def stop_worker(cls, process):
        """Kill the Worker's *process tree*, then reuse the frozen readiness contract.

        ``wrangler dev`` is two node processes with a workerd child. Terminating only the parent
        leaves an orphan holding the SQLite file, and every later CLI statement then waits on it
        indefinitely - a hang, not a failure, which is worse than a red test. The kill is by PID
        tree, so nothing outside the Worker this test started is touched.
        """
        if os.name == 'nt':
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(process.pid)],
                           capture_output=True, text=True)
        return _b1.D1MigrationTests.stop_worker.__func__(cls, process)

    # ---------- database access ----------
    @classmethod
    def install_legacy_schema(cls, persist=None):
        """Apply the pre-RC.1 schema only: no migrations, so no token_jti column."""
        persist = persist or cls.persist
        path = Path(tempfile.mkdtemp(prefix='compat-legacy-')) / 'legacy.sql'
        path.write_text(legacy_schema_text(), encoding='utf-8')
        result = cls.wrangler('d1', 'execute', cls.db, '--local', '--persist-to', persist,
                              '--file', str(path), check=False)
        if result.returncode != 0:
            raise AssertionError('legacy schema install failed: '
                                 + (result.stdout + result.stderr)[-400:])

    @classmethod
    def sql_at(cls, persist, statement):
        """``sql`` against a named persistence directory (the fresh-install database)."""
        if getattr(cls, '_worker_active', False):
            raise AssertionError('CLI database access while the test Worker is running: '
                                 + statement)
        result = cls.wrangler('d1', 'execute', cls.db, '--local', '--persist-to', persist,
                              '--command', statement, '--json', check=False)
        if result.returncode != 0:
            raise AssertionError('d1 statement failed: ' + statement
                                 + '\n' + (result.stdout + result.stderr)[-400:])
        try:
            return json.loads(result.stdout[result.stdout.index('['):])[0]['results']
        except (ValueError, KeyError, IndexError):
            raise AssertionError('d1 statement returned no JSON: ' + statement
                                 + '\n' + result.stdout[-300:]) from None

    @classmethod
    def run_file(cls, path, persist=None):
        """Execute a .sql file (schema, or the bookkeeping repair) against one database."""
        persist = persist or cls.persist
        if getattr(cls, '_worker_active', False):
            raise AssertionError('CLI database access while the test Worker is running: '
                                 + str(path))
        result = cls.wrangler('d1', 'execute', cls.db, '--local', '--persist-to', persist,
                              '--file', str(path), check=False)
        if result.returncode != 0:
            raise AssertionError(f'd1 file failed: {path}\n'
                                 + (result.stdout + result.stderr)[-600:])
        return result

    @classmethod
    def apply_migrations_at(cls, persist):
        """``apply_migrations`` for a named persistence directory; same busy-only retry."""
        last = None
        for _ in range(15):
            result = cls.wrangler('d1', 'migrations', 'apply', cls.db, '--local',
                                  '--persist-to', persist, check=False)
            if result.returncode == 0:
                return result
            text = (result.stdout + result.stderr).lower()
            if 'busy' not in text and 'locked' not in text:
                raise AssertionError('migrations apply failed: '
                                     + (result.stdout + result.stderr)[-600:])
            last = result
            time.sleep(0.5)
        raise AssertionError('migrations apply stayed locked: '
                             + (last.stdout + last.stderr)[-600:])

    # ---------- inspection ----------
    @classmethod
    def sql_script(cls, statements, persist=None):
        """Run many statements in ONE Wrangler process; one result set per statement.

        A process per assertion is minutes on a loaded machine and this suite needs dozens of
        small reads. Batching weakens nothing: every statement must still succeed, and a
        statement/result count mismatch is a hard error, never a silently shifted index.
        """
        persist = persist or cls.persist
        if getattr(cls, '_worker_active', False):
            raise AssertionError('CLI database access while the test Worker is running')
        directory = Path(tempfile.mkdtemp(prefix='compat-sql-'))
        script = directory / 'statements.sql'
        script.write_text(
            '\n'.join(statement.rstrip().rstrip(';') + ';' for statement in statements),
            encoding='utf-8')
        try:
            result = cls.wrangler('d1', 'execute', cls.db, '--local', '--persist-to', persist,
                                  '--file', str(script), '--json', check=False)
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        if result.returncode != 0:
            raise AssertionError('d1 script failed: ' + ' | '.join(statements)[:300]
                                 + '\n' + (result.stdout + result.stderr)[-400:])
        try:
            data = json.loads(result.stdout[result.stdout.index('['):])
        except ValueError:
            raise AssertionError('d1 script returned no JSON: '
                                 + result.stdout[-300:]) from None
        if len(data) != len(statements):
            raise AssertionError(f'd1 script returned {len(data)} results for '
                                 f'{len(statements)} statements')
        return [entry.get('results') or [] for entry in data]

    @classmethod
    def tables(cls, persist=None):
        return [row['name'] for row in cls.sql_at(
            persist or cls.persist,
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "AND name NOT IN ('_cf_KV') ORDER BY name")]

    @staticmethod
    def _column_rows(rows):
        return [(row['cid'], row['name'], row['type'], row['notnull'], row['dflt_value'],
                 row['pk']) for row in rows]

    @classmethod
    def columns(cls, table, persist=None):
        return cls._column_rows(
            cls.sql_at(persist or cls.persist, f'PRAGMA table_info("{table}")'))

    @classmethod
    def schema_signature(cls, persist=None):
        """Every table's columns and every named index: what "the same schema" must mean."""
        persist = persist or cls.persist
        objects = cls.sql_at(persist,
                             "SELECT type, name, tbl_name FROM sqlite_master "
                             "WHERE name NOT LIKE 'sqlite_%' AND name NOT IN ('_cf_KV') "
                             "AND (type <> 'index' OR sql IS NOT NULL) ORDER BY type, name")
        tables = [row['name'] for row in objects if row['type'] == 'table']
        column_sets = cls.sql_script([f'PRAGMA table_info("{name}")' for name in tables],
                                     persist)
        signature = {name: cls._column_rows(rows)
                     for name, rows in zip(tables, column_sets)}
        signature['__indexes__'] = [(row['name'], row['tbl_name']) for row in objects
                                    if row['type'] == 'index']
        return signature

    @classmethod
    def dump(cls, table, persist=None):
        """Every row of a table, in insertion order, as stored values."""
        return cls.sql_at(persist or cls.persist, f'SELECT * FROM "{table}" ORDER BY rowid')

    @classmethod
    def dump_all(cls, persist=None):
        """All business tables. ``d1_migrations`` is compared separately (its timestamps move)."""
        tables = [name for name in cls.tables(persist) if name != 'd1_migrations']
        rows = cls.sql_script([f'SELECT * FROM "{name}" ORDER BY rowid' for name in tables],
                              persist)
        return dict(zip(tables, rows))

    @classmethod
    def bookkeeping(cls, persist=None):
        if 'd1_migrations' not in cls.tables(persist):
            return []
        return cls.sql_at(persist or cls.persist,
                          'SELECT id, name FROM d1_migrations ORDER BY id')

    @classmethod
    def migration_state(cls, persist=None):
        """The disagreement test: does the recorded bookkeeping match the real schema?

        0001 is the only migration with DDL, so it is the one that can disagree with the schema.
        0002 is a marker and can only be missing from the bookkeeping.
        """
        recorded = [row['name'] for row in cls.bookkeeping(persist)]
        columns = {row['name'] for row in
                   cls.sql_at(persist or cls.persist, 'PRAGMA table_info(clients)')}
        has_column = 'token_jti' in columns
        recorded_0001 = '0001_token_jti.sql' in recorded
        if not recorded and not has_column:
            status = 'unmigrated'
        elif has_column and recorded_0001:
            status = 'consistent' if recorded == REPO_MIGRATIONS else 'bookkeeping_incomplete'
        elif has_column and not recorded_0001:
            status = 'schema_ahead_of_bookkeeping'
        else:
            status = 'bookkeeping_ahead_of_schema'
        return {'status': status, 'applied': recorded, 'has_token_jti': has_column}

    @staticmethod
    def without(rows, column):
        return [{key: value for key, value in row.items() if key != column} for row in rows]


    # ---------- fixtures ----------
    @classmethod
    def seed_legacy_rows(cls):
        """The owner's state before RC.1: every Worker-managed table, with distinctive values.

        One Wrangler process for the whole fixture: a process per INSERT is minutes of wall clock
        on a loaded machine and proves nothing extra. Each statement still has to succeed, and
        ``sql_script`` fails hard if any of them does not.
        """
        statements = []
        clients = [
            # id, name, kind, scopes, platforms, revoked, enabled, platform_mode
            ('cli_live', 'live', 'chatgpt', '["mcp.access","rfq.read"]', '["made-eg"]',
             0, 1, 'selected'),
            ('cli_all', 'allmode', 'engineer', '["mcp.access"]', '["made-eg","n8n"]',
             0, 1, 'all'),
            ('cli_revoked', 'revoked', 'chatgpt', '["mcp.access"]', '[]', 1, 1, 'none'),
            ('cli_disabled', 'disabled', 'hermes', '["mcp.access"]', '[]', 0, 0, 'selected'),
        ]
        for row in clients:
            statements.append(
                "INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,"
                "revoked,enabled,last_used,request_count,error_count,platform_mode) VALUES "
                f"('{row[0]}','{row[1]}','{row[2]}','{row[3]}','{row[4]}',"
                f"'2026-02-01T00:00:00Z',NULL,{row[5]},{row[6]},NULL,11,2,'{row[7]}')")
        statements += [
            "INSERT INTO approvals (id,client_id,tool,target,params_hash,platform,reason,"
            "created,expires,decision,decided_at,consumed,consumed_at) VALUES "
            "('ap_open','cli_live','delete_rfq','APR-OPEN','hash-open','made-eg','legacy',"
            "1700000000,1900000000,NULL,NULL,0,NULL)",
            "INSERT INTO approvals (id,client_id,tool,target,params_hash,platform,reason,"
            "created,expires,decision,decided_at,consumed,consumed_at) VALUES "
            "('ap_used','cli_live','delete_rfq','APR-USED','hash-used','made-eg','legacy',"
            "1700000100,1900000100,'approved',1700000200,1,1700000300)",
            "INSERT INTO authorizations (request_id,client_id,operation,audience,at) VALUES "
            "('req_legacy_alpha','cli_live','list_rfqs','aud-legacy','2026-02-01T00:00:01Z')",
            "INSERT INTO audit (at,client,action,scope,ok,detail) VALUES "
            "('2026-02-01T00:00:01Z','cli_live','verify','rfq.read',1,'legacy-audit-1')",
            "INSERT INTO audit (at,client,action,scope,ok,detail) VALUES "
            "('2026-02-01T00:00:02Z','cli_all','authorize','mcp.access',0,'legacy-audit-2')",
            "INSERT INTO admin_sessions (token_hash,csrf_hash,ip,created_at,expires_at,"
            "revoked) VALUES ('sess_alpha_hash','csrf_alpha','203.0.113.7',1700000000,"
            "1900000000,0)",
            "INSERT INTO admin_sessions (token_hash,csrf_hash,ip,created_at,expires_at,"
            "revoked) VALUES ('sess_beta_hash','csrf_beta','198.51.100.9',1700000100,"
            "1900000100,1)",
            "INSERT INTO oauth_grants (id,client_id,scopes,audience,expires_at,used,minted,"
            "last_mint,redirect_uri,challenge,tx) VALUES "
            "('gr_alpha','cli_live','[\"mcp.access\"]','aud-1',1900000000,0,0,0,"
            "'https://example.invalid/cb','challenge-alpha','tx-alpha')",
            "INSERT INTO oauth_grants (id,client_id,scopes,audience,expires_at,used,minted,"
            "last_mint,redirect_uri,challenge,tx) VALUES "
            "('gr_used','cli_all','[\"mcp.access\"]','aud-2',1900000200,1,2,1700000400,"
            "NULL,'challenge-beta','tx-beta')",
            "INSERT INTO oauth_redirects (client_id,uri) VALUES "
            "('cli_live','https://example.invalid/cb')",
            "INSERT INTO owner_login (key,failed,first_at,locked_until) VALUES "
            "('203.0.113.7',2,1700000000,0)",
            "INSERT INTO recovery (hash,expires_at,used) VALUES ('rec_hash_alpha',1900000000,0)",
            "INSERT INTO rate_limits (k,bucket,count) VALUES ('cli_live',42,9)",
            "INSERT OR REPLACE INTO settings (key,value) VALUES ('audit_retention_days','30')",
        ]
        cls.sql_script(statements)

    # ---------- the historical Worker binary ----------
    def legacy_source_dir(self):
        """A throw-away Wrangler project holding the pre-RC.1 Worker and its console."""
        workspace = Path(tempfile.mkdtemp(prefix='compat-legacy-src-'))
        self.addCleanup(shutil.rmtree, workspace, True)
        for name in ('worker.js', 'owner-console.js'):
            source = subprocess.run(['git', 'show', f'{LEGACY_COMMIT}:owner-gateway/{name}'],
                                    cwd=ROOT, capture_output=True, text=True, check=True).stdout
            (workspace / name).write_text(source, encoding='utf-8')
        config = (GATEWAY_DIR / 'wrangler.toml').read_text(encoding='utf-8')
        (workspace / 'wrangler.toml').write_text(config, encoding='utf-8')
        return workspace

    def start_worker_in(self, workspace):
        """``start_worker`` with the source directory parameterised (same lifecycle discipline)."""
        port = free_port()
        args = ['node', str(WRANGLER), 'dev', '--port', str(port), '--ip', '127.0.0.1',
                '--var', f'OWNER_TOKEN:{self.owner_token}',
                '--var', f'SIGNING_KEY:{self.signing_key}',
                '--var', f'VERIFY_SECRET:{self.verify_secret}',
                '--var', 'BRIDGE_ORIGIN:http://127.0.0.1:8799',
                '--persist-to', self.persist]
        log = tempfile.TemporaryFile()
        self.__class__._worker_active = True
        process = subprocess.Popen(args, cwd=str(workspace), env=ENV,
                                   stdout=log, stderr=subprocess.STDOUT)
        base = f'http://127.0.0.1:{port}'
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                status, data = http_json(base + '/health', timeout=2)
                if status == 200 and data.get('ok'):
                    login, _ = http_json(base + '/v1/owner/login', 'POST',
                                         {'token': self.owner_token}, timeout=5)
                    if login == 200:
                        return process, base
            except Exception:
                pass
            time.sleep(.25)
        process.kill()
        self.__class__._worker_active = False
        raise RuntimeError('the historical Worker binary did not start')


class MigrationCompatTests(CompatBase):
    """Requirements 1, 2, 5, 6 and 7: old schema, fresh install, repair, preservation.

    Methods run in name order against ONE database that only moves forward, exactly like a
    deployment: test_01 starts from the historical schema, and every later test starts from a
    migrated, repaired database. State written by one test is never "cleaned up" back to the
    unmigrated schema, because doing so would delete the very column under test.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.install_legacy_schema()
        cls.seed_legacy_rows()

    def test_00_the_repair_sql_is_not_a_versioned_migration(self):
        """Operator safety: a repair file inside migrations/ would be applied as migration 0003."""
        shipped = sorted(path.name for path in (GATEWAY_DIR / 'migrations').glob('*.sql'))
        self.assertEqual(shipped, REPO_MIGRATIONS,
                         'owner-gateway/migrations gained a file; the bookkeeping repair must '
                         'stay a documented, hand-run file')
        self.assertTrue(REPAIR_SQL.exists(), 'docs/migration/repair_bookkeeping.sql is missing')
        self.assertNotIn(GATEWAY_DIR / 'migrations', REPAIR_SQL.parents)

    def test_01_the_historical_schema_upgrades_without_losing_a_row(self):
        """Requirement 1: pre-RC.1 schema and data, upgraded in place."""
        state = self.migration_state()
        self.assertEqual(state['status'], 'unmigrated', state)
        self.assertFalse(state['has_token_jti'], 'the fixture database is already migrated')

        before = self.dump_all()
        # Non-vacuous fixture: the comparison below would pass on an empty database.
        self.assertEqual(len(before['clients']), 4)
        self.assertEqual(len(before['approvals']), 2)
        self.assertEqual(len(before['admin_sessions']), 2)
        self.assertEqual(len(before['oauth_grants']), 2)
        self.assertEqual(len(before['audit']), 2)

        self.apply_migrations()

        self.assertEqual([row['name'] for row in self.bookkeeping()], REPO_MIGRATIONS)
        self.assertEqual(self.migration_state()['status'], 'consistent')

        after = self.dump_all()
        self.assertEqual(sorted(after), sorted(before), 'the migration added or dropped a table')
        # clients gains exactly one column, and only that column changed.
        self.assertEqual(self.without(after['clients'], 'token_jti'), before['clients'],
                         'existing client rows changed during the migration')
        self.assertTrue(all(row['token_jti'] is None for row in after['clients']),
                        'a jti must never be invented for a legacy row')
        for table in before:
            if table == 'clients':
                continue
            self.assertEqual(after[table], before[table],
                             f'{table} rows changed during the migration')

        # the new column is the last one, i.e. the ALTER appended rather than rebuilt the table
        self.assertEqual(self.columns('clients')[-1][1], 'token_jti')
        self.assertEqual(self.columns('clients')[-1][2], 'TEXT')

    def test_02_fresh_install_and_upgrade_converge_on_the_same_schema(self):
        """Requirement 2: schema.sql + all migrations must equal an upgraded database."""
        self.ensure_migrated()
        fresh_persist = tempfile.mkdtemp(prefix='compat-fresh-persist-')
        fresh_src = Path(tempfile.mkdtemp(prefix='compat-fresh-src-'))
        self.addCleanup(shutil.rmtree, fresh_persist, True)
        self.addCleanup(shutil.rmtree, fresh_src, True)
        for name in ('schema.sql', 'wrangler.toml', 'worker.js', 'owner-console.js',
                     'operation-policy.js', 'test-normalisation.mjs'):
            shutil.copy(GATEWAY_DIR / name, fresh_src / name)
        shutil.copytree(GATEWAY_DIR / 'migrations', fresh_src / 'migrations')
        config = (fresh_src / 'wrangler.toml').read_text(encoding='utf-8')
        config = re.sub(r'database_name\s*=\s*"[^"]+"', f'database_name = "{self.db}"', config)
        (fresh_src / 'wrangler.toml').write_text(config, encoding='utf-8')

        def run(*args):
            result = subprocess.run(['node', str(WRANGLER), *args], cwd=fresh_src, env=ENV,
                                    capture_output=True, text=True)
            if result.returncode != 0:
                raise AssertionError('fresh install step failed: ' + ' '.join(args) + '\n'
                                     + (result.stdout + result.stderr)[-600:])
            return result

        run('d1', 'execute', self.db, '--local', '--persist-to', fresh_persist,
            '--file', 'schema.sql')
        run('d1', 'migrations', 'apply', self.db, '--local', '--persist-to', fresh_persist)

        self.assertEqual([row['name'] for row in self.bookkeeping(fresh_persist)],
                         REPO_MIGRATIONS, 'the fresh install did not record both migrations')
        self.assertEqual(self.migration_state(fresh_persist)['status'], 'consistent')

        upgraded = self.schema_signature()
        fresh = self.schema_signature(fresh_persist)
        self.assertEqual(sorted(fresh), sorted(upgraded),
                         'the fresh install and the upgrade produced different tables/indexes')
        # Compared table by table, column by column, including type, NOT NULL, default and pk.
        differences = {table: (upgraded[table], fresh[table])
                       for table in upgraded if upgraded[table] != fresh[table]}
        self.assertEqual(differences, {}, 'the two schema paths disagree')
        self.assertIn('token_jti', [column[1] for column in fresh['clients']])
        # a database upgraded from the historical schema must also be able to answer the
        # Worker's probe, not merely carry the column
        self.assertEqual(self.sql_at(fresh_persist, 'SELECT token_jti FROM clients LIMIT 1'), [])

    def test_03_owner_state_survives_with_ids_and_values(self):
        """Requirement 7: sessions, grants, approvals and audit rows asserted, not counted."""
        self.ensure_migrated()
        state = self.dump_all()
        self.assertEqual(
            [(row['id'], row['at'], row['client'], row['action'], row['scope'], row['ok'],
              row['detail']) for row in state['audit']],
            [(1, '2026-02-01T00:00:01Z', 'cli_live', 'verify', 'rfq.read', 1,
              'legacy-audit-1'),
             (2, '2026-02-01T00:00:02Z', 'cli_all', 'authorize', 'mcp.access', 0,
              'legacy-audit-2')])
        self.assertEqual(
            [(row['token_hash'], row['csrf_hash'], row['ip'], row['created_at'],
              row['expires_at'], row['revoked']) for row in state['admin_sessions']],
            [('sess_alpha_hash', 'csrf_alpha', '203.0.113.7', 1700000000.0, 1900000000.0, 0),
             ('sess_beta_hash', 'csrf_beta', '198.51.100.9', 1700000100.0, 1900000100.0, 1)])
        self.assertEqual(
            [(row['id'], row['client_id'], row['scopes'], row['audience'], row['expires_at'],
              row['used'], row['minted'], row['last_mint'], row['redirect_uri'],
              row['challenge'], row['tx']) for row in state['oauth_grants']],
            [('gr_alpha', 'cli_live', '["mcp.access"]', 'aud-1', 1900000000.0, 0, 0, 0.0,
              'https://example.invalid/cb', 'challenge-alpha', 'tx-alpha'),
             ('gr_used', 'cli_all', '["mcp.access"]', 'aud-2', 1900000200.0, 1, 2,
              1700000400.0, None, 'challenge-beta', 'tx-beta')])
        self.assertEqual(
            [(row['id'], row['client_id'], row['tool'], row['target'], row['params_hash'],
              row['decision'], row['decided_at'], row['consumed'], row['consumed_at'])
             for row in state['approvals']],
            [('ap_open', 'cli_live', 'delete_rfq', 'APR-OPEN', 'hash-open', None, None, 0,
              None),
             ('ap_used', 'cli_live', 'delete_rfq', 'APR-USED', 'hash-used', 'approved',
              1700000200.0, 1, 1700000300.0)])
        self.assertEqual([(row['client_id'], row['uri']) for row in state['oauth_redirects']],
                         [('cli_live', 'https://example.invalid/cb')])
        self.assertEqual([(row['key'], row['failed'], row['first_at'], row['locked_until'])
                          for row in state['owner_login']],
                         [('203.0.113.7', 2, 1700000000.0, 0)])
        self.assertEqual({row['key']: row['value'] for row in state['settings']}
                         .get('audit_retention_days'), '30')
        # the credential column exists on every preserved row (its value is asserted where the
        # historical fixture owns it: test_01)
        self.assertTrue(all('token_jti' in row for row in state['clients']))

    def test_04_schema_ahead_of_bookkeeping_is_detected_and_repaired(self):
        """Requirement 5: the column landed, the d1_migrations row did not."""
        self.addCleanup(self.ensure_migrated)
        self.ensure_migrated()
        before = self.dump_all()

        self.sql("DELETE FROM d1_migrations WHERE name='0001_token_jti.sql'")
        state = self.migration_state()
        self.assertEqual(state['status'], 'schema_ahead_of_bookkeeping', state)
        self.assertEqual(state['applied'], ['0002_token_jti_backfill.sql'])

        # The disagreement is real: a plain `migrations apply` cannot heal it, it collides.
        collision = self.wrangler('d1', 'migrations', 'apply', self.db, '--local', check=False)
        self.assertNotEqual(collision.returncode, 0,
                            're-applying a migration whose DDL already landed must fail')
        self.assertIn('duplicate column', (collision.stdout + collision.stderr).lower())

        # The documented repair records what really happened, without repeating the ALTER.
        self.run_file(REPAIR_SQL)
        repaired = self.bookkeeping()
        self.assertEqual([(row['id'], row['name']) for row in repaired],
                         [(1, REPO_MIGRATIONS[0]), (2, REPO_MIGRATIONS[1])])
        self.assertEqual(self.migration_state()['status'], 'consistent')

        # Idempotent: the second run changes nothing at all.
        self.run_file(REPAIR_SQL)
        self.assertEqual(self.bookkeeping(), repaired)

        applied = self.apply_migrations()
        self.assertIn('no migrations', applied.stdout.lower(),
                      'a repaired database must report nothing left to apply')
        self.assertEqual(self.bookkeeping(), repaired)
        self.assertEqual(self.dump_all(), before, 'the repair changed stored records')

    def test_05_partial_failure_between_alter_and_bookkeeping_loses_nothing(self):
        """Requirement 6: the destructive repair is the one that must never happen."""
        self.addCleanup(self.ensure_migrated)
        self.ensure_migrated()
        _, stored = self.sql_script([
            "UPDATE clients SET token_jti='j_kept_generation' WHERE id='cli_live'",
            "SELECT token_jti FROM clients WHERE id='cli_live'",
        ])
        self.assertEqual(stored[0]['token_jti'], 'j_kept_generation',
                         'fixture write did not land')

        before = self.dump_all()
        # A crash after the ALTER and before the bookkeeping insert leaves exactly this.
        self.sql("DELETE FROM d1_migrations WHERE name='0001_token_jti.sql'")
        self.assertEqual(self.migration_state()['status'], 'schema_ahead_of_bookkeeping')

        self.run_file(REPAIR_SQL)
        after = self.dump_all()
        self.assertEqual(after['clients'], before['clients'],
                         'the repair dropped and re-added the column, losing stored generations')
        self.assertEqual(after['clients'][0]['token_jti'], 'j_kept_generation')
        for table in before:
            if table != 'clients':
                self.assertEqual(after[table], before[table],
                                 f'{table} rows changed while repairing the bookkeeping')
        self.assertEqual(self.migration_state()['status'], 'consistent')

        # The opposite ordering: the bookkeeping claims a migration whose DDL is absent. It is
        # repaired by really running the migration, and every row still survives.
        self.sql('ALTER TABLE clients DROP COLUMN token_jti')
        self.assertEqual(self.migration_state()['status'], 'bookkeeping_ahead_of_schema')
        self.ensure_migrated()
        self.assertEqual(self.migration_state()['status'], 'consistent')
        repaired_clients = self.dump('clients')
        self.assertEqual([row['id'] for row in repaired_clients],
                         [row['id'] for row in before['clients']])
        self.assertEqual([row['request_count'] for row in repaired_clients],
                         [row['request_count'] for row in before['clients']])
        # Values that lived only in the dropped column cannot come back; nothing else is lost.
        self.assertTrue(all(row['token_jti'] is None for row in repaired_clients))
        final = self.dump_all()
        for table in ('approvals', 'admin_sessions', 'oauth_grants', 'audit', 'settings'):
            self.assertEqual(final[table], before[table], f'{table} rows changed')


    def test_06_the_repaired_database_is_usable_by_the_new_worker(self):
        """The end of the repair story: a real credential works against the repaired schema."""
        self.ensure_migrated()
        process, base = self.start_worker()
        try:
            owner = {'Authorization': 'Bearer ' + self.owner_token}
            rotation = http_json(base + '/v1/clients/cli_live/rotate', 'POST', {},
                                 headers=owner)
            self.assertEqual(rotation[0], 200, self.rotation_state(rotation[1]))
            status, body = self.verify(base, rotation[1]['token'])
            self.assertEqual(status, 200, self.rotation_state(body))
            # rotation reissues a credential; it must not widen what the client may do
            self.assertEqual(body['client']['platforms'], ['made-eg'])
            self.assertEqual(body['client']['scopes'], ['mcp.access', 'rfq.read'])
        finally:
            self.stop_worker(process)
        # one writer at a time: the stored generation is read only after the Worker is stopped
        stored = self.sql("SELECT token_jti FROM clients WHERE id='cli_live'")
        self.assertIsNotNone(stored[0]['token_jti'], 'rotation did not store a generation')
        self.assertEqual(self.migration_state()['status'], 'consistent')


class OldWorkerOnMigratedSchemaTests(CompatBase):
    """Requirement 3: the historical Worker binary must tolerate the RC.1 column."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A migrated database, built the way the owner builds it: schema.sql, then migrations.
        result = cls.wrangler('d1', 'execute', cls.db, '--local', '--file',
                              str(GATEWAY_DIR / 'schema.sql'), check=False)
        if result.returncode != 0:
            raise AssertionError('schema install failed: '
                                 + (result.stdout + result.stderr)[-400:])
        cls.apply_migrations()
        cls.sql_script([
            "INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,"
            "revoked,enabled,last_used,request_count,error_count,platform_mode,token_jti) "
            "VALUES ('cli_migrated','migrated','chatgpt','[\"mcp.access\",\"rfq.read\"]',"
            "'[\"made-eg\"]','2026-02-01T00:00:00Z',NULL,0,1,NULL,5,0,'selected',"
            "'j_current_generation')",
            "INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,"
            "revoked,enabled,last_used,request_count,error_count,platform_mode,token_jti) "
            "VALUES ('cli_null_jti','nulljti','chatgpt','[\"mcp.access\"]','[\"made-eg\"]',"
            "'2026-02-01T00:00:00Z',NULL,0,1,NULL,0,0,'selected',NULL)",
        ])

    def test_01_the_old_binary_authenticates_against_the_migrated_schema(self):
        self.assertEqual(self.migration_state()['status'], 'consistent')
        process, base = self.start_worker_in(self.legacy_source_dir())
        try:
            # An old-format credential for a client whose row has a stored generation.
            token = mint(self.signing_key, 'cli_migrated', jti='j_old_binary_generation')
            status, body = self.verify(base, token)
            self.assertEqual(status, 200, self.rotation_state(body))
            self.assertEqual(body['client']['id'], 'cli_migrated')
            self.assertEqual(body['client']['platforms'], ['made-eg'])
            self.assertEqual(body['client']['scopes'], ['mcp.access', 'rfq.read'])

            status, body = self.authorize(base, token)
            self.assertEqual(status, 200, self.rotation_state(body))
            self.assertTrue(body.get('ok'), body)

            # A row whose token_jti is NULL is equally usable: the old binary never selects it.
            status, body = self.verify(base, mint(self.signing_key, 'cli_null_jti'))
            self.assertEqual(status, 200, self.rotation_state(body))

            # Documented gap of the frozen binary: it predates the generation check, so a token
            # whose jti differs from the stored one is accepted by it and refused by RC.1. This
            # is why the runbook deploys the new binary immediately after migrating.
            stale = mint(self.signing_key, 'cli_migrated', jti='j_never_stored')
            status, body = self.verify(base, stale)
            self.assertEqual(status, 200,
                             'the historical binary now enforces rotation state; update the '
                             f'runbook: {self.rotation_state(body)}')
        finally:
            self.stop_worker(process)

        # The migration's own state is untouched by the old binary: column present, value kept,
        # bookkeeping intact.
        columns = [row['name'] for row in self.sql('PRAGMA table_info(clients)')]
        self.assertIn('token_jti', columns)
        self.assertEqual(
            self.sql("SELECT token_jti FROM clients WHERE id='cli_migrated'")[0]['token_jti'],
            'j_current_generation')
        self.assertEqual([row['name'] for row in self.bookkeeping()], REPO_MIGRATIONS)
        self.assertEqual(len(self.sql('SELECT id FROM clients')), 2)


class NewWorkerOnLegacySchemaTests(CompatBase):
    """Requirement 4: the RC.1 Worker against an unmigrated database fails closed."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.install_legacy_schema()
        cls.sql("INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,"
                "revoked,enabled,last_used,request_count,error_count,platform_mode) VALUES "
                "('cli_live','live','chatgpt','[\"mcp.access\",\"rfq.read\"]','[\"made-eg\"]',"
                "'2026-02-01T00:00:00Z',NULL,0,1,NULL,3,0,'selected')")

    def test_01_the_new_binary_refuses_an_unmigrated_database(self):
        self.assertEqual(self.migration_state()['status'], 'unmigrated')
        process, base = self.start_worker()
        try:
            # The service is up: this is a closed door with a name, not a crash.
            status, body = http_json(base + '/health')
            self.assertEqual(status, 200, body)
            self.assertTrue(body.get('ok'), body)

            # A completely valid credential for a live client is still refused, single shot.
            status, body = self.verify(base, mint(self.signing_key, 'cli_live'))
            self.assertEqual(status, 503, self.rotation_state(body))
            self.assertEqual(body.get('error'), 'schema_migration_required', body)
            self.assertFalse(body.get('ok'), body)

            status, body = self.authorize(base, mint(self.signing_key, 'cli_live'))
            self.assertEqual(status, 503, self.rotation_state(body))
            self.assertEqual(body.get('error'), 'schema_migration_required', body)
            self.assertFalse(body.get('ok'), body)
            self.assertNotIn('client', body)
        finally:
            self.stop_worker(process)

        # Nothing was granted or recorded while the database was unusable.
        self.assertEqual(self.sql('SELECT request_id FROM authorizations'), [])
        probe = self.wrangler('d1', 'execute', self.db, '--local', '--command',
                              'SELECT token_jti FROM clients LIMIT 1', check=False)
        self.assertNotEqual(probe.returncode, 0, 'the database was migrated after all')
        self.assertIn('no such column', (probe.stdout + probe.stderr).lower())
        self.assertEqual(self.migration_state()['status'], 'unmigrated')


class ConcurrentMigrationTests(CompatBase):
    """Requirement 8: two migration attempts, one coherent final state."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.install_legacy_schema()
        cls.sql_script([
            "INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,"
            "revoked,enabled,last_used,request_count,error_count,platform_mode) VALUES "
            "('cli_live','live','chatgpt','[\"mcp.access\"]','[\"made-eg\"]',"
            "'2026-02-01T00:00:00Z',NULL,0,1,NULL,9,1,'selected')",
            "INSERT INTO approvals (id,client_id,tool,target,params_hash,platform,reason,"
            "created,expires,decision,decided_at,consumed,consumed_at) VALUES "
            "('ap_open','cli_live','delete_rfq','APR','hash','made-eg','qa',1700000000,"
            "1900000000,NULL,NULL,0,NULL)",
            "INSERT INTO admin_sessions (token_hash,csrf_hash,ip,created_at,expires_at,"
            "revoked) VALUES ('sess_hash','csrf','203.0.113.7',1700000000,1900000000,0)",
        ])

    def test_01_two_concurrent_attempts_converge_without_corrupting_bookkeeping(self):
        """The CLI only: a Worker holding the file would make this a lock test, not a race."""
        self.assertFalse(getattr(self.__class__, '_worker_active', False))
        before = self.dump_all()

        args = ['node', str(WRANGLER), 'd1', 'migrations', 'apply', self.db, '--local',
                '--persist-to', self.persist]
        processes = [subprocess.Popen(args, cwd=GATEWAY_DIR, env=ENV, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True)
                     for _ in range(2)]
        results = []
        for process in processes:
            output, _ = process.communicate(timeout=240)
            results.append((process.returncode, output))

        winners = [output for code, output in results if code == 0]
        losers = [(code, output) for code, output in results if code != 0]
        self.assertTrue(winners, 'neither migration attempt succeeded: '
                        + ' | '.join(output[-300:] for _, output in results))
        # A loser may only lose in a way that leaves the database coherent: SQLite locking, the
        # duplicate-column collision of a DDL the other attempt already ran, or Wrangler aborting
        # opaquely ("internal error; reference = ...") before it writes anything. Those messages
        # are not the evidence - the state assertions below are, which is why they are exact.
        for code, output in losers:
            text = output.lower()
            self.assertTrue(any(marker in text for marker in
                                ('locked', 'busy', 'duplicate column', 'internal error')),
                            f'concurrent migration failed unexpectedly (exit {code}): '
                            + output[-400:])

        # Exactly one coherent bookkeeping state: no duplicated, missing or invented rows.
        bookkeeping = self.bookkeeping()
        self.assertEqual([(row['id'], row['name']) for row in bookkeeping],
                         [(1, REPO_MIGRATIONS[0]), (2, REPO_MIGRATIONS[1])],
                         f'the concurrent attempts corrupted the bookkeeping: {bookkeeping}')
        after = self.dump_all()
        self.assertEqual(self.without(after['clients'], 'token_jti'), before['clients'],
                         'a concurrent migration changed stored client records')
        for table in before:
            if table != 'clients':
                self.assertEqual(after[table], before[table],
                                 f'a concurrent migration changed {table}')

        # The repair file is a no-op on a consistent database, so running it here proves both
        # that it cannot corrupt a healthy one and that it converges the rare interleaving.
        self.run_file(REPAIR_SQL)
        self.assertEqual([(row['id'], row['name']) for row in self.bookkeeping()],
                         [(1, REPO_MIGRATIONS[0]), (2, REPO_MIGRATIONS[1])])
        final = self.apply_migrations()
        self.assertIn('no migrations', final.stdout.lower(), final.stdout[-400:])
        self.assertEqual(self.migration_state()['status'], 'consistent')
        settled = self.dump_all()
        self.assertEqual(self.without(settled['clients'], 'token_jti'), before['clients'])
        columns = self.columns('clients')
        self.assertEqual(columns[-1][1], 'token_jti')
        self.assertEqual(self.sql("SELECT token_jti FROM clients LIMIT 1")[0]['token_jti'], None)


if __name__ == '__main__':
    unittest.main()
