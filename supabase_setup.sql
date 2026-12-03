-- One-time setup for Supabase's SQL Editor. Paste the whole file and press Run.
-- Equivalent to `python -m core.migrate` for the migrations listed below, and records them so that command later does nothing.
-- Generated from migrations/*.sql: do not edit.
BEGIN;
CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now());

-- ===== 0001_foundation.sql =====
-- Phase 1 foundation: accounts, sessions, auth tokens, consents, audit log, shared rate limits.
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS pgcrypto;  -- gen_random_uuid()

CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email citext NOT NULL UNIQUE,
  password_hash text NOT NULL,
  role text NOT NULL CHECK (role IN ('creator','brand','admin')),
  status text NOT NULL DEFAULT 'pending_email' CHECK (status IN ('pending_email','active','suspended','deleted')),
  email_verified_at timestamptz,
  mfa_secret_enc text,                 -- sealed TOTP secret; required for admins
  mfa_enabled_at timestamptz,
  failed_logins int NOT NULL DEFAULT 0,
  last_login_at timestamptz,
  consent_version text,
  consent_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (email = lower(email::text)::citext)
);

CREATE TABLE sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  token_hash text NOT NULL UNIQUE,     -- sha256 of the cookie value; the raw value is never stored
  csrf_token text NOT NULL,
  mfa_ok boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  ip text,
  user_agent text
);
CREATE INDEX sessions_user_idx ON sessions(user_id);

CREATE TABLE auth_tokens (              -- email verification and password reset, single use
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  purpose text NOT NULL CHECK (purpose IN ('verify_email','reset_password')),
  token_hash text NOT NULL UNIQUE,
  expires_at timestamptz NOT NULL,
  used_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE consents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind text NOT NULL,                  -- terms, privacy, ...
  version text NOT NULL,
  accepted_at timestamptz NOT NULL DEFAULT now(),
  ip text
);

CREATE TABLE admin_activity_logs (      -- append-only (enforced by trigger below)
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  admin_user_id uuid REFERENCES users(id),
  action text NOT NULL,
  target_type text,
  target_id text,
  reason text,
  before jsonb,
  after jsonb,
  ip text,
  user_agent text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX admin_log_created_idx ON admin_activity_logs(created_at DESC);

CREATE FUNCTION forbid_log_change() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'admin_activity_logs is append-only'; END; $$ LANGUAGE plpgsql;
CREATE TRIGGER admin_log_no_update BEFORE UPDATE OR DELETE ON admin_activity_logs
  FOR EACH ROW EXECUTE FUNCTION forbid_log_change();
CREATE TRIGGER admin_log_no_truncate BEFORE TRUNCATE ON admin_activity_logs
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_log_change();

CREATE TABLE rate_limits (
  key text NOT NULL,
  bucket bigint NOT NULL,
  n int NOT NULL DEFAULT 0,
  PRIMARY KEY (key, bucket)
);

-- ===== 0002_row_level_security.sql =====
-- Hosts such as Supabase expose tables in the public schema through an automatic REST API. Switching on row level
-- security with no policies makes that API return nothing. The app connects as the table owner (which bypasses RLS),
-- so it is unaffected. Every later migration that adds a table must do the same (a test enforces this).
DO $$
DECLARE t text;
BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;

INSERT INTO schema_migrations (name, checksum) VALUES
  ('0001_foundation.sql','5e8e7c2c302aec58b19c70cdccde1dc720c94010adb11667139a4d5d0fa43de9'),
  ('0002_row_level_security.sql','690d13e0e6f19ce109ac0ceb9d44d484156092b4d0aff3c4440f5d50ce1be18d')
ON CONFLICT DO NOTHING;
ALTER TABLE public.schema_migrations ENABLE ROW LEVEL SECURITY;
COMMIT;
