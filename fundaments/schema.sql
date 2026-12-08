-- Operator-applied DDL; do not run automatically on untrusted startup.
CREATE TABLE IF NOT EXISTS hub_users (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  active BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE TABLE IF NOT EXISTS hub_sessions (
  token_hash BYTEA PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES hub_users(id) ON DELETE CASCADE,
  expires_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS hub_roles (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS hub_permissions (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS hub_user_roles (
  user_id BIGINT NOT NULL REFERENCES hub_users(id) ON DELETE CASCADE,
  role_id BIGINT NOT NULL REFERENCES hub_roles(id) ON DELETE CASCADE,
  PRIMARY KEY(user_id, role_id)
);
CREATE TABLE IF NOT EXISTS hub_role_permissions (
  role_id BIGINT NOT NULL REFERENCES hub_roles(id) ON DELETE CASCADE,
  permission_id BIGINT NOT NULL REFERENCES hub_permissions(id) ON DELETE CASCADE,
  PRIMARY KEY(role_id, permission_id)
);
CREATE INDEX IF NOT EXISTS hub_sessions_expires_at_idx ON hub_sessions(expires_at);
