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
