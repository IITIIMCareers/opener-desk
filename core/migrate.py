"""Minimal forward-only migration runner: applies migrations/NNNN_name.sql files in order, once each.

Usage: python -m core.migrate          (uses MIGRATION_DATABASE_URL if set, else DATABASE_URL)
Each file runs in its own transaction; a lock stops two instances migrating at the same time.
"""
import hashlib
import os
import sys
from pathlib import Path

import psycopg

from core import pg

DIR = Path(__file__).resolve().parents[1] / "migrations"


def run(url: str | None = None) -> list[str]:
    # Migrations hold a session-level lock, so on a pooled host use the direct/session connection string here.
    url = url or os.environ.get("MIGRATION_DATABASE_URL", "").strip() or pg.url()
    if not url:
        raise SystemExit("DATABASE_URL is not set")
    applied: list[str] = []
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("SELECT pg_advisory_lock(727001)")
        try:
            c.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, checksum text NOT NULL, "
                      "applied_at timestamptz NOT NULL DEFAULT now())")
            done = {r[0]: r[1] for r in c.execute("SELECT name, checksum FROM schema_migrations")}
            for f in sorted(DIR.glob("[0-9][0-9][0-9][0-9]_*.sql")):
                sql = f.read_text()
                sig = hashlib.sha256(sql.encode()).hexdigest()
                if f.name in done:
                    if done[f.name] != sig:
                        raise SystemExit(f"{f.name} was edited after it was applied. Add a new migration instead.")
                    continue
                with c.transaction():
                    c.execute(sql)
                    c.execute("INSERT INTO schema_migrations (name, checksum) VALUES (%s, %s)", (f.name, sig))
                applied.append(f.name)
        finally:
            c.execute("SELECT pg_advisory_unlock(727001)")
    return applied


if __name__ == "__main__":
    done = run()
    print("applied:", ", ".join(done) if done else "nothing (up to date)")
    sys.exit(0)
