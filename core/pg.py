"""Postgres access for the marketplace modules. The URL is read at call time from DATABASE_URL.

Without DATABASE_URL the account features fail closed (503) instead of silently using another store.
One short-lived connection per request keeps this simple; add a pool if connection overhead ever shows up.
"""
import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from core.errors import ApiError


def url() -> str:
    u = os.environ.get("DATABASE_URL", "").strip()
    if u.startswith("postgres://"):  # Render hands out the short scheme
        u = "postgresql://" + u[len("postgres://"):]
    return u


def configured() -> bool:
    return bool(url())


@contextmanager
def conn():
    if not configured():
        raise ApiError("accounts_unavailable", "Accounts are not enabled on this server.", 503)
    with psycopg.connect(url(), row_factory=dict_row, prepare_threshold=None) as c:  # commits on success, rolls back on error; no prepared statements, safe behind poolers
        yield c
