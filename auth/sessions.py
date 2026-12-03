"""Server-side sessions. The browser holds only a random id in an HttpOnly cookie; we store its SHA-256."""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request, Response

import settings

COOKIE = "__Host-sid" if settings.COOKIE_SECURE else "sid"
# role -> (absolute lifetime, idle timeout)
LIFETIMES = {"admin": (timedelta(hours=8), timedelta(minutes=30))}
DEFAULT_LIFETIME = (timedelta(days=30), timedelta(days=7))


def _h(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def lifetimes(role: str):
    return LIFETIMES.get(role, DEFAULT_LIFETIME)


def create(c, user: dict, request: Request, mfa_ok: bool) -> tuple[str, str, timedelta]:
    raw, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    life, _ = lifetimes(user["role"])
    c.execute(
        "INSERT INTO sessions (user_id, token_hash, csrf_token, mfa_ok, expires_at, ip, user_agent) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (user["id"], _h(raw), csrf, mfa_ok, datetime.now(timezone.utc) + life,
         request.client.host if request.client else None, request.headers.get("user-agent", "")[:300]))
    return raw, csrf, life


def set_cookie(response: Response, raw: str, life: timedelta) -> None:
    response.set_cookie(COOKIE, raw, max_age=int(life.total_seconds()), httponly=True,
                        secure=settings.COOKIE_SECURE, samesite="lax", path="/")


def clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", secure=settings.COOKIE_SECURE, httponly=True, samesite="lax")


def load(c, raw: str | None):
    """Returns {'session': {...}, 'user': {...}} for a live session, else None."""
    if not raw:
        return None
    r = c.execute(
        "SELECT s.id AS sid, s.csrf_token, s.mfa_ok, s.last_seen_at, s.expires_at, u.* "
        "FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = %s AND s.revoked_at IS NULL", (_h(raw),)).fetchone()
    if not r:
        return None
    now = datetime.now(timezone.utc)
    _, idle = lifetimes(r["role"])
    if r["expires_at"] <= now or now - r["last_seen_at"] > idle or r["status"] != "active":
        return None
    if now - r["last_seen_at"] > timedelta(minutes=1):
        c.execute("UPDATE sessions SET last_seen_at = now() WHERE id = %s", (r["sid"],))
    user = {k: r[k] for k in ("id", "email", "role", "status", "mfa_enabled_at", "mfa_secret_enc")}
    return {"session": {"id": r["sid"], "csrf": r["csrf_token"], "mfa_ok": r["mfa_ok"]}, "user": user}


def revoke(c, session_id) -> None:
    c.execute("UPDATE sessions SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL", (session_id,))


def revoke_all(c, user_id, except_id=None) -> None:
    c.execute("UPDATE sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL "
              "AND (%s::uuid IS NULL OR id <> %s::uuid)", (user_id, except_id, except_id))
