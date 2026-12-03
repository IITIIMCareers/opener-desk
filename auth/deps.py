"""Authorization guards. Every protected route depends on one of these; nothing trusts the client for role.

- session_any: any signed-in user (used by MFA set-up, logout, /me)
- require_role(...): signed in, role allowed, and MFA completed where it is required (always for admins)
Unsafe methods also pass the CSRF check here, so a new route cannot forget it.
"""
import hmac
from urllib.parse import urlparse

from fastapi import Request

import settings
from auth import sessions
from core import pg
from core.errors import ApiError

SAFE = {"GET", "HEAD", "OPTIONS"}


def _allowed_origins() -> set[str]:
    p = urlparse(settings.BASE_URL)
    return {f"{p.scheme}://{p.netloc}", *settings.EXTRA_ORIGINS}


def _csrf(request: Request, ctx: dict) -> None:
    if request.method in SAFE:
        return
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in _allowed_origins():
        raise ApiError("csrf_failed", "Request blocked (origin).", 403)
    sent = request.headers.get("x-csrf-token", "")
    if not hmac.compare_digest(sent, ctx["session"]["csrf"]):
        raise ApiError("csrf_failed", "Request blocked (missing or wrong CSRF token).", 403)


def _ctx(request: Request) -> dict:
    with pg.conn() as c:
        ctx = sessions.load(c, request.cookies.get(sessions.COOKIE))
    if not ctx:
        raise ApiError("not_signed_in", "Please sign in.", 401)
    _csrf(request, ctx)
    return ctx


def session_any(request: Request) -> dict:
    return _ctx(request)


def require_role(*roles: str):
    def dep(request: Request) -> dict:
        ctx = _ctx(request)
        u = ctx["user"]
        if u["role"] not in roles:
            raise ApiError("forbidden", "You do not have access to this.", 403)
        if u["role"] == "admin" and not u["mfa_enabled_at"]:
            raise ApiError("mfa_enrollment_required", "Admins must set up two-step verification first.", 403)
        if u["mfa_enabled_at"] and not ctx["session"]["mfa_ok"]:
            raise ApiError("mfa_required", "Enter your two-step verification code.", 403)
        return ctx
    return dep
