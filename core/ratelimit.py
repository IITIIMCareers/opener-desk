"""Rate limiting shared across instances, stored in Postgres.

Uses its own autocommit connection on purpose: the count must persist even when the request that
triggered it later fails and rolls back its own transaction (e.g. a wrong password).
"""
import time

import psycopg
from psycopg.rows import dict_row

from core import pg
from core.errors import ApiError


def hit(key: str, limit: int, window_s: int) -> None:
    """Counts one attempt for `key` in a fixed window; raises 429 once over `limit`."""
    if not pg.configured():
        raise ApiError("accounts_unavailable", "Accounts are not enabled on this server.", 503)
    bucket = int(time.time() // window_s)
    with psycopg.connect(pg.url(), autocommit=True, row_factory=dict_row, prepare_threshold=None) as c:
        row = c.execute(
            "INSERT INTO rate_limits (key, bucket, n) VALUES (%s, %s, 1) "
            "ON CONFLICT (key, bucket) DO UPDATE SET n = rate_limits.n + 1 RETURNING n", (key, bucket)).fetchone()
        if row["n"] == 1:  # opportunistic cleanup of old windows
            c.execute("DELETE FROM rate_limits WHERE bucket < %s", (bucket - 2,))
    if row["n"] > limit:
        raise ApiError("rate_limited", "Too many attempts. Try again in a while.", 429)
