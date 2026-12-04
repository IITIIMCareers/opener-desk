-- Sign in with Google: link column, short-lived login state, and claimed V Score cards.
ALTER TABLE users ADD COLUMN google_sub text UNIQUE;

CREATE TABLE oauth_states (          -- one row per login attempt, deleted when used; expires in 10 minutes
  state_hash text PRIMARY KEY,
  browser_hash text NOT NULL,        -- binds the attempt to the browser that started it
  verifier text NOT NULL,            -- PKCE code verifier
  nonce text NOT NULL,
  role text NOT NULL CHECK (role IN ('creator','brand')),
  legacy_card_id text,               -- V Score card to attach to the new account (proven by its private key at start)
  expires_at timestamptz NOT NULL
);

CREATE TABLE claimed_cards (         -- which V Score card belongs to which account (one card, one account)
  user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  legacy_creator_id text NOT NULL UNIQUE,
  claimed_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE oauth_states ENABLE ROW LEVEL SECURITY;
ALTER TABLE claimed_cards ENABLE ROW LEVEL SECURITY;
