-- Fresh installations: apply this file, then `wrangler d1 migrations apply <database> --local`
-- (or without --local for the owner's own database). The versioned migrations add the
-- RC.1 columns and are also what upgrades an existing deployment.
-- D1 schema for the owner-controlled gateway (control plane only, no commercial data)
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS clients (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
  scopes TEXT NOT NULL, platforms TEXT NOT NULL,
  created_at TEXT NOT NULL, expires_at REAL, revoked INTEGER NOT NULL DEFAULT 0,
  enabled INTEGER NOT NULL DEFAULT 1, last_used TEXT, request_count INTEGER NOT NULL DEFAULT 0,
  error_count INTEGER NOT NULL DEFAULT 0,
  platform_mode TEXT
);
-- One row per authorization request id: the Worker refuses a replayed request_id, which is
-- what makes a captured decision unusable a second time.
CREATE TABLE IF NOT EXISTS authorizations (
  request_id TEXT PRIMARY KEY,
  client_id TEXT NOT NULL,
  operation TEXT NOT NULL,
  audience TEXT NOT NULL,
  at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS authorizations_at ON authorizations (at);
-- Token-level and family-level revocation (OAuth 3.x / RFC 7009). Rows are bounded by the
-- token's own expiry and are deleted once expired.
CREATE TABLE IF NOT EXISTS revoked_tokens (
  jti TEXT PRIMARY KEY, client_id TEXT NOT NULL, fam TEXT, expires_at REAL NOT NULL, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS revoked_tokens_expiry ON revoked_tokens (expires_at);
CREATE TABLE IF NOT EXISTS revoked_families (
  fam TEXT PRIMARY KEY, expires_at REAL NOT NULL, at TEXT NOT NULL
);
-- One row per completed authorization transaction; issuance is bound to it and it can be
-- spent once.
CREATE TABLE IF NOT EXISTS oauth_grants (
  id TEXT PRIMARY KEY, client_id TEXT NOT NULL, scopes TEXT NOT NULL, audience TEXT NOT NULL,
  expires_at REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0, minted INTEGER NOT NULL DEFAULT 0,
  last_mint REAL NOT NULL DEFAULT 0,
  -- Bound to the exact transaction the owner approved on this origin.
  redirect_uri TEXT, challenge TEXT, tx TEXT UNIQUE
);
-- Exact redirect destinations registered for an OAuth client, verified by the Worker itself
-- before it shows a consent screen.
CREATE TABLE IF NOT EXISTS oauth_redirects (
  client_id TEXT NOT NULL, uri TEXT NOT NULL, PRIMARY KEY (client_id, uri)
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, client TEXT, action TEXT NOT NULL,
  scope TEXT, ok INTEGER NOT NULL, detail TEXT
);
-- Short-lived sessions for the independent owner console. Only a hash and a derived CSRF
-- token are stored; the cookie itself is HttpOnly and expires after 15 minutes.
CREATE TABLE IF NOT EXISTS admin_sessions (
  token_hash TEXT PRIMARY KEY, csrf_hash TEXT NOT NULL, ip TEXT,
  created_at REAL NOT NULL, expires_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS owner_login (
  key TEXT PRIMARY KEY, failed INTEGER NOT NULL DEFAULT 0,
  first_at REAL NOT NULL, locked_until REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS recovery (
  hash TEXT PRIMARY KEY, expires_at REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO settings (key, value) VALUES
  ('kill_switch','0'),('enable_gateway','1'),('enable_mcp','1'),
  ('enable_chatgpt','1'),('enable_hermes','1'),('enable_platforms','1');

CREATE TABLE IF NOT EXISTS rate_limits (k TEXT NOT NULL, bucket INTEGER NOT NULL, count INTEGER NOT NULL, PRIMARY KEY (k, bucket));
CREATE INDEX IF NOT EXISTS rate_limits_bucket ON rate_limits (bucket);

CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, client_id TEXT NOT NULL, tool TEXT NOT NULL, target TEXT NOT NULL,
  params_hash TEXT NOT NULL, platform TEXT, reason TEXT,
  created REAL NOT NULL, expires REAL NOT NULL,
  decision TEXT, decided_at REAL, consumed INTEGER NOT NULL DEFAULT 0, consumed_at REAL);
CREATE INDEX IF NOT EXISTS approvals_pending ON approvals (decision, consumed);
