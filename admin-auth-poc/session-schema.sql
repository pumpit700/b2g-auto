-- Cloudflare D1, Workers Free. Bind as ADMIN_SESSIONS.
-- Never store Google credentials, emails, passwords or raw session identifiers.
CREATE TABLE IF NOT EXISTS g2b_admin_sessions (
  token_hash TEXT PRIMARY KEY,
  sub TEXT NOT NULL,
  origin TEXT NOT NULL,
  expires_at INTEGER NOT NULL,
  persistent INTEGER NOT NULL CHECK (persistent IN (0,1))
);
CREATE INDEX IF NOT EXISTS g2b_admin_sessions_expiry ON g2b_admin_sessions(expires_at);
