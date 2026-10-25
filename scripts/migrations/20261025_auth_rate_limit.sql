-- 一次性迁移，务必先备份、清理游客；本文件不自动执行。
-- 老库 passphrase_hash -> password_hash，保留 admin 的原有 PBKDF2 哈希。
-- 已迁移的库不要重复执行 RENAME COLUMN。
ALTER TABLE users RENAME COLUMN passphrase_hash TO password_hash;
CREATE TABLE IF NOT EXISTS login_rate_limits (
  ip TEXT PRIMARY KEY,
  attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0 AND attempts <= 8),
  window_start INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_industry_lines_line_id ON industry_lines(line_id);
