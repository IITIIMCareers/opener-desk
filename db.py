"""SQLite storage. One file. Swap for Postgres before real scale (see README)."""
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import secrets_box
import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS creators (
  id TEXT PRIMARY KEY, created_at TEXT, updated_at TEXT,
  handle TEXT UNIQUE, claimed_handle TEXT, category TEXT, contact TEXT, ref TEXT,
  source TEXT, verified INTEGER, key_hash TEXT, followers INTEGER, score INTEGER,
  consent_at TEXT, result_json TEXT);
CREATE TABLE IF NOT EXISTS campaigns (
  id TEXT PRIMARY KEY, created_at TEXT, brand TEXT, title TEXT, brief TEXT, category TEXT,
  deliverable TEXT, budget INTEGER, min_followers INTEGER, min_score INTEGER, active INTEGER);
CREATE TABLE IF NOT EXISTS pending (
  state TEXT PRIMARY KEY, created REAL, handle TEXT, category TEXT, contact TEXT, ref TEXT);

-- Instagram connection. Every row below belongs to one creator and is deleted with them (ON DELETE CASCADE),
-- and every query filters on creator_id, so one creator can never read another's data.
CREATE TABLE IF NOT EXISTS ig_accounts (
  creator_id TEXT PRIMARY KEY REFERENCES creators(id) ON DELETE CASCADE,
  ig_user_id TEXT NOT NULL, username TEXT, account_type TEXT,
  followers_count INTEGER, follows_count INTEGER, media_count INTEGER,
  token_enc TEXT,                    -- Fernet-encrypted long-lived token; never returned by any API
  token_expires_at TEXT, token_refreshed_at TEXT,
  status TEXT NOT NULL DEFAULT 'active',   -- active | reauth_required
  last_error TEXT, connected_at TEXT, last_synced_at TEXT,
  unavailable_json TEXT);            -- metrics Instagram refused for this account, shown to the creator, never faked
CREATE UNIQUE INDEX IF NOT EXISTS ig_accounts_user ON ig_accounts(ig_user_id);
CREATE TABLE IF NOT EXISTS ig_media (
  creator_id TEXT NOT NULL REFERENCES creators(id) ON DELETE CASCADE, media_id TEXT NOT NULL,
  media_type TEXT, product_type TEXT, posted_at TEXT, permalink TEXT, thumb TEXT,
  like_count INTEGER, comments_count INTEGER, synced_at TEXT,
  PRIMARY KEY (creator_id, media_id));
CREATE TABLE IF NOT EXISTS ig_media_insights (      -- latest value per media and metric; absent row = not provided
  creator_id TEXT NOT NULL REFERENCES creators(id) ON DELETE CASCADE, media_id TEXT NOT NULL,
  metric TEXT NOT NULL, value REAL, fetched_at TEXT,
  PRIMARY KEY (creator_id, media_id, metric));
CREATE TABLE IF NOT EXISTS ig_account_insights (    -- one row per UTC day and metric; absent row = not provided
  creator_id TEXT NOT NULL REFERENCES creators(id) ON DELETE CASCADE, day TEXT NOT NULL,
  metric TEXT NOT NULL, value REAL, fetched_at TEXT,
  PRIMARY KEY (creator_id, day, metric));
CREATE TABLE IF NOT EXISTS ig_demographics (
  creator_id TEXT NOT NULL REFERENCES creators(id) ON DELETE CASCADE, breakdown TEXT NOT NULL,
  data_json TEXT, fetched_at TEXT, PRIMARY KEY (creator_id, breakdown));
CREATE TABLE IF NOT EXISTS ig_snapshots (           -- history: at most one per day per scope/ref
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  creator_id TEXT NOT NULL REFERENCES creators(id) ON DELETE CASCADE,
  scope TEXT NOT NULL,                              -- 'account' | 'media'
  ref TEXT NOT NULL DEFAULT '', captured_at TEXT NOT NULL, data_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ig_snap_idx ON ig_snapshots(creator_id, scope, ref, captured_at);
"""


@contextmanager
def conn():
    Path(settings.DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(settings.DATABASE_PATH)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA foreign_keys = ON")
        c.executescript(SCHEMA)
        yield c
        c.commit()
    finally:
        c.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def create_pending(handle, category, contact, ref) -> str:
    state = secrets.token_urlsafe(24)
    with conn() as c:
        c.execute("DELETE FROM pending WHERE created < ?", (time.time() - 1800,))
        c.execute("INSERT INTO pending VALUES (?,?,?,?,?,?)", (state, time.time(), handle, category, contact, ref))
    return state


def pop_pending(state: str):
    with conn() as c:
        row = c.execute("SELECT * FROM pending WHERE state=? AND created > ?", (state, time.time() - 1800)).fetchone()
        c.execute("DELETE FROM pending WHERE state=?", (state,))
    return row


def find_by_handle(handle: str):
    with conn() as c:
        return c.execute("SELECT * FROM creators WHERE handle=?", (handle,)).fetchone()


def save_creator(*, handle, claimed_handle, category, contact, ref, source, verified, result) -> tuple[str, str]:
    """Insert or update by handle. Returns (id, private_key). The key is shown once and only its hash is kept."""
    key = secrets.token_urlsafe(16)
    existing = find_by_handle(handle)
    cid = existing["id"] if existing else secrets.token_urlsafe(6)
    vals = (_now(), claimed_handle, category, contact, ref, source, int(verified), _hash(key),
            result["followers"], result["score"], _now(), json.dumps(result))
    with conn() as c:
        if existing:
            c.execute("""UPDATE creators SET updated_at=?, claimed_handle=?, category=?, contact=?, ref=?, source=?,
                         verified=?, key_hash=?, followers=?, score=?, consent_at=?, result_json=? WHERE id=?""",
                      vals + (cid,))
        else:
            c.execute("""INSERT INTO creators (id, created_at, updated_at, handle, claimed_handle, category, contact,
                         ref, source, verified, key_hash, followers, score, consent_at, result_json)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (cid, _now(), vals[0], handle) + vals[1:])
    return cid, key


def get_creator(cid: str, key: str):
    with conn() as c:
        row = c.execute("SELECT * FROM creators WHERE id=?", (cid,)).fetchone()
    if row and hmac.compare_digest(row["key_hash"], _hash(key or "")):
        return row
    return None


def delete_creator(cid: str) -> None:
    delete_ig_data(cid)
    with conn() as c:
        c.execute("DELETE FROM creators WHERE id=?", (cid,))


def update_creator_result(cid: str, result: dict) -> None:
    """Re-score an existing creator without touching their private link key."""
    with conn() as c:
        c.execute("UPDATE creators SET updated_at=?, followers=?, score=?, result_json=? WHERE id=?",
                  (_now(), result["followers"], result["score"], json.dumps(result), cid))


def set_creator_source(cid: str, source: str, verified: bool) -> None:
    with conn() as c:
        c.execute("UPDATE creators SET updated_at=?, source=?, verified=? WHERE id=?", (_now(), source, int(verified), cid))


def list_creators():
    with conn() as c:
        return c.execute("SELECT * FROM creators ORDER BY score DESC, followers DESC").fetchall()


def add_campaign(*, brand, title, brief, category, deliverable, budget, min_followers, min_score) -> str:
    cid = secrets.token_urlsafe(6)
    with conn() as c:
        c.execute("INSERT INTO campaigns VALUES (?,?,?,?,?,?,?,?,?,?,1)",
                  (cid, _now(), brand, title, brief, category, deliverable, budget, min_followers, min_score))
    return cid


def list_campaigns(active_only: bool = False):
    with conn() as c:
        q = "SELECT * FROM campaigns" + (" WHERE active=1" if active_only else "") + " ORDER BY created_at DESC"
        return c.execute(q).fetchall()


def set_campaign_active(cid: str, active: bool) -> None:
    with conn() as c:
        c.execute("UPDATE campaigns SET active=? WHERE id=?", (int(active), cid))


def delete_campaign(cid: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM campaigns WHERE id=?", (cid,))


# ---------------------------------------------------------------- Instagram connection

_IG_TABLES = ("ig_snapshots", "ig_demographics", "ig_account_insights", "ig_media_insights", "ig_media", "ig_accounts")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def upsert_ig_account(creator_id, *, ig_user_id, username, account_type, followers, follows, media_count,
                      token, expires_at: datetime) -> None:
    """Stores the account and its long-lived token (encrypted). A reconnect also clears any 'reauth' state."""
    sealed = secrets_box.seal(token)
    with conn() as c:
        c.execute("""INSERT INTO ig_accounts (creator_id, ig_user_id, username, account_type, followers_count,
                       follows_count, media_count, token_enc, token_expires_at, token_refreshed_at, status,
                       last_error, connected_at)
                     VALUES (?,?,?,?,?,?,?,?,?,?, 'active', NULL, ?)
                     ON CONFLICT(creator_id) DO UPDATE SET ig_user_id=excluded.ig_user_id, username=excluded.username,
                       account_type=excluded.account_type, followers_count=excluded.followers_count,
                       follows_count=excluded.follows_count, media_count=excluded.media_count,
                       token_enc=excluded.token_enc, token_expires_at=excluded.token_expires_at,
                       token_refreshed_at=excluded.token_refreshed_at, status='active', last_error=NULL""",
                  (creator_id, ig_user_id, username, account_type, followers, follows, media_count, sealed,
                   _iso(expires_at), _now(), _now()))


def get_ig_account(creator_id: str):
    """The account row WITHOUT the token column. Use get_ig_token() when the token itself is needed server-side."""
    with conn() as c:
        return c.execute("""SELECT creator_id, ig_user_id, username, account_type, followers_count, follows_count,
                              media_count, token_expires_at, token_refreshed_at, status, last_error, connected_at,
                              last_synced_at, unavailable_json FROM ig_accounts WHERE creator_id=?""",
                         (creator_id,)).fetchone()


def get_ig_token(creator_id: str) -> str | None:
    with conn() as c:
        row = c.execute("SELECT token_enc FROM ig_accounts WHERE creator_id=?", (creator_id,)).fetchone()
    return secrets_box.unseal(row["token_enc"]) if row and row["token_enc"] else None


def replace_ig_token(creator_id: str, token: str, expires_at: datetime) -> None:
    with conn() as c:
        c.execute("UPDATE ig_accounts SET token_enc=?, token_expires_at=?, token_refreshed_at=?, status='active', last_error=NULL "
                  "WHERE creator_id=?", (secrets_box.seal(token), _iso(expires_at), _now(), creator_id))


def set_ig_status(creator_id: str, status: str, error: str | None = None) -> None:
    with conn() as c:
        c.execute("UPDATE ig_accounts SET status=?, last_error=? WHERE creator_id=?", (status, (error or "")[:300] or None, creator_id))


def ig_tokens_expiring(within_days: int):
    cutoff = _iso(datetime.now(timezone.utc) + timedelta(days=within_days))
    with conn() as c:
        return c.execute("SELECT creator_id, token_expires_at, token_refreshed_at FROM ig_accounts "
                         "WHERE status='active' AND token_expires_at <= ?", (cutoff,)).fetchall()


def save_ig_sync(creator_id: str, *, profile: dict, media: list[dict], account_days: dict[str, dict[str, float]],
                 demographics: dict[str, list], unavailable: dict) -> None:
    """One transaction: replace nothing, upsert everything. Missing metrics simply have no row (never a fake zero)."""
    now = _now()
    today = now[:10]
    with conn() as c:
        c.execute("""UPDATE ig_accounts SET username=?, account_type=?, followers_count=?, follows_count=?, media_count=?,
                       last_synced_at=?, status='active', last_error=NULL, unavailable_json=? WHERE creator_id=?""",
                  ((profile.get("username") or "").lower() or None, profile.get("account_type"), profile.get("followers_count"),
                   profile.get("follows_count"), profile.get("media_count"), now, json.dumps(unavailable), creator_id))
        for m in media:
            c.execute("""INSERT INTO ig_media (creator_id, media_id, media_type, product_type, posted_at, permalink, thumb,
                           like_count, comments_count, synced_at) VALUES (?,?,?,?,?,?,?,?,?,?)
                         ON CONFLICT(creator_id, media_id) DO UPDATE SET media_type=excluded.media_type,
                           product_type=excluded.product_type, permalink=excluded.permalink, thumb=excluded.thumb,
                           like_count=excluded.like_count, comments_count=excluded.comments_count, synced_at=excluded.synced_at""",
                      (creator_id, m["media_id"], m.get("media_type"), m.get("product_type"), m.get("posted_at"),
                       m.get("permalink"), m.get("thumb"), m.get("like_count"), m.get("comments_count"), now))
            for metric, value in (m.get("insights") or {}).items():
                c.execute("""INSERT INTO ig_media_insights (creator_id, media_id, metric, value, fetched_at) VALUES (?,?,?,?,?)
                             ON CONFLICT(creator_id, media_id, metric) DO UPDATE SET value=excluded.value, fetched_at=excluded.fetched_at""",
                          (creator_id, m["media_id"], metric, value, now))
            if m.get("insights"):
                _snapshot(c, creator_id, "media", m["media_id"], today, now, m["insights"])
        for day, metrics in account_days.items():
            for metric, value in metrics.items():
                c.execute("""INSERT INTO ig_account_insights (creator_id, day, metric, value, fetched_at) VALUES (?,?,?,?,?)
                             ON CONFLICT(creator_id, day, metric) DO UPDATE SET value=excluded.value, fetched_at=excluded.fetched_at""",
                          (creator_id, day, metric, value, now))
        for breakdown, rows in demographics.items():
            c.execute("""INSERT INTO ig_demographics (creator_id, breakdown, data_json, fetched_at) VALUES (?,?,?,?)
                         ON CONFLICT(creator_id, breakdown) DO UPDATE SET data_json=excluded.data_json, fetched_at=excluded.fetched_at""",
                      (creator_id, breakdown, json.dumps(rows), now))
        _snapshot(c, creator_id, "account", "", today, now,
                  {k: profile.get(k) for k in ("followers_count", "follows_count", "media_count")})


def _snapshot(c, creator_id, scope, ref, today, now, data) -> None:
    c.execute("DELETE FROM ig_snapshots WHERE creator_id=? AND scope=? AND ref=? AND substr(captured_at,1,10)=?",
              (creator_id, scope, ref, today))  # one per day: repeated refreshes overwrite, history stays bounded
    c.execute("INSERT INTO ig_snapshots (creator_id, scope, ref, captured_at, data_json) VALUES (?,?,?,?,?)",
              (creator_id, scope, ref, now, json.dumps(data)))


def delete_ig_data(creator_id: str) -> None:
    """Disconnect: removes the token and everything synced from Instagram for this creator."""
    with conn() as c:
        for t in _IG_TABLES:
            c.execute(f"DELETE FROM {t} WHERE creator_id=?", (creator_id,))


def ig_account_days(creator_id: str, start: str, end: str) -> dict[str, dict[str, float]]:
    with conn() as c:
        rows = c.execute("SELECT day, metric, value FROM ig_account_insights WHERE creator_id=? AND day BETWEEN ? AND ?",
                         (creator_id, start, end)).fetchall()
    out: dict[str, dict[str, float]] = {}
    for r in rows:
        out.setdefault(r["day"], {})[r["metric"]] = r["value"]
    return out


def ig_media_between(creator_id: str, start: str, end: str):
    """Media posted between two dates (inclusive) with their latest insights."""
    with conn() as c:
        media = c.execute("SELECT * FROM ig_media WHERE creator_id=? AND substr(posted_at,1,10) BETWEEN ? AND ? "
                          "ORDER BY posted_at DESC", (creator_id, start, end)).fetchall()
        ins = c.execute("SELECT media_id, metric, value FROM ig_media_insights WHERE creator_id=?", (creator_id,)).fetchall()
    by: dict[str, dict[str, float]] = {}
    for r in ins:
        by.setdefault(r["media_id"], {})[r["metric"]] = r["value"]
    return [(m, by.get(m["media_id"], {})) for m in media]


def ig_demographics_for(creator_id: str) -> dict[str, list]:
    with conn() as c:
        rows = c.execute("SELECT breakdown, data_json FROM ig_demographics WHERE creator_id=?", (creator_id,)).fetchall()
    return {r["breakdown"]: json.loads(r["data_json"]) for r in rows}


def ig_account_history(creator_id: str, limit: int = 120):
    with conn() as c:
        rows = c.execute("SELECT captured_at, data_json FROM ig_snapshots WHERE creator_id=? AND scope='account' "
                         "ORDER BY captured_at DESC LIMIT ?", (creator_id, limit)).fetchall()
    return [{"at": r["captured_at"], **json.loads(r["data_json"])} for r in reversed(rows)]


def ig_account_day_range(creator_id: str):
    with conn() as c:
        r = c.execute("SELECT MIN(day) lo, MAX(day) hi FROM ig_account_insights WHERE creator_id=?", (creator_id,)).fetchone()
    return r["lo"], r["hi"]


def clear_ig_demographics(creator_id: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM ig_demographics WHERE creator_id=?", (creator_id,))


def get_creator_card(cid: str):
    """The owner's own card WITHOUT the private key check, for a signed-in account that has claimed it.
    Never returns the key hash."""
    with conn() as c:
        row = c.execute("SELECT id, handle, category, source, verified, score, followers, result_json FROM creators WHERE id=?",
                        (cid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["result"] = json.loads(d.pop("result_json"))
    d["verified"] = bool(d["verified"])
    return d
