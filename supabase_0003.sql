-- Run once in Supabase > SQL Editor (choose 'Run with RLS' if asked). Adds the email log table.
BEGIN;
-- Records the outcome of every email attempt (no recipient, no link, no secret) so admins can see why mail failed.
CREATE TABLE mail_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz NOT NULL DEFAULT now(),
  purpose text NOT NULL,
  ok boolean NOT NULL,
  reason text NOT NULL
);
CREATE INDEX mail_events_created_idx ON mail_events(created_at DESC);
ALTER TABLE mail_events ENABLE ROW LEVEL SECURITY;

INSERT INTO schema_migrations (name, checksum) VALUES ('0003_mail_events.sql','e81b96d126b0b6406b21b6dcb773a53b9467d46e39956b448dd9fd87d90bbef0') ON CONFLICT DO NOTHING;
COMMIT;
