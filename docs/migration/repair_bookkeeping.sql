-- RC.1 bookkeeping repair (idempotent).
--
-- Run this only when the schema and d1_migrations disagree, i.e. a migration's DDL landed but
-- its bookkeeping row did not (a crash between ALTER TABLE and the insert), or the bookkeeping
-- claims a migration whose DDL is absent. Every statement is guarded by the fact it repairs, so
-- running the file twice is a no-op the second time.
--
--   wrangler d1 execute <DATABASE_NAME> --remote --file docs/migration/repair_bookkeeping.sql
--
-- Afterwards re-run `wrangler d1 migrations apply <DATABASE_NAME> --remote`; it must report that
-- there is nothing to apply.
CREATE TABLE IF NOT EXISTS d1_migrations (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT UNIQUE,
  applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL
);

-- 1. Bookkeeping claims 0001 but the column is absent: the row is a lie, drop it so that the
--    migration re-runs its ALTER TABLE. 0002 depends on 0001, so it goes too.
DELETE FROM d1_migrations
 WHERE name = '0001_token_jti.sql'
   AND NOT EXISTS (SELECT 1 FROM pragma_table_info('clients') WHERE name = 'token_jti');
DELETE FROM d1_migrations
 WHERE name = '0002_token_jti_backfill.sql'
   AND NOT EXISTS (SELECT 1 FROM d1_migrations WHERE name = '0001_token_jti.sql');

-- 2. The column exists but 0001 is unrecorded: record it without repeating the ALTER TABLE.
INSERT OR IGNORE INTO d1_migrations (id, name)
SELECT 1, '0001_token_jti.sql'
 WHERE EXISTS (SELECT 1 FROM pragma_table_info('clients') WHERE name = 'token_jti')
   AND NOT EXISTS (SELECT 1 FROM d1_migrations WHERE name = '0001_token_jti.sql');

-- 3. 0002 is a deliberate no-op; record it once 0001 is recorded.
INSERT OR IGNORE INTO d1_migrations (id, name)
SELECT 2, '0002_token_jti_backfill.sql'
 WHERE EXISTS (SELECT 1 FROM d1_migrations WHERE name = '0001_token_jti.sql')
   AND NOT EXISTS (SELECT 1 FROM d1_migrations WHERE name = '0002_token_jti_backfill.sql');
