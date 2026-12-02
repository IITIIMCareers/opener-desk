"""SQLite storage. One file, two tables. Swap for Postgres before real scale (see README)."""
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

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
"""


@contextmanager
def conn():
    Path(settings.DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(settings.DATABASE_PATH)
    c.row_factory = sqlite3.Row
    try:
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
    with conn() as c:
        c.execute("DELETE FROM creators WHERE id=?", (cid,))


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
