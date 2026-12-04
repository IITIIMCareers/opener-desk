"""Sign in with Google (OpenID Connect, authorization-code flow with PKCE).

Why it is built this way:
- Google has already verified the email, so there is no confirmation email and no password for the person to manage.
- state + nonce + PKCE, and the attempt is bound to the browser by an HttpOnly cookie; each attempt works once, 10 minutes.
- The ID token comes straight from Google's token endpoint over TLS in a back-channel request, so (per OpenID Connect
  Core 3.1.3.7) its signature need not be re-checked; we still verify issuer, audience, expiry, nonce and email_verified.
- Admins can NEVER sign in this way (password + two-step only). Accounts with two-step on still have to pass it.
- A password account created with someone else's email can't be hijacked: when Google proves the real owner, any
  unconfirmed password is destroyed first.
"""
import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

import settings
from auth import sessions
from core import pg, ratelimit
from core.errors import ApiError

router = APIRouter(tags=["google"])
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
BROWSER_COOKIE = "__Host-gb" if settings.COOKIE_SECURE else "gb"


def configured() -> bool:
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def _h(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


class StartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["creator", "brand"] = "creator"
    card_id: Optional[str] = Field(default=None, max_length=64)
    card_key: Optional[str] = Field(default=None, max_length=200)


@router.post("/api/v1/auth/google/start")
def start(body: StartIn, request: Request):
    if not configured():
        raise ApiError("google_unavailable", "Google sign-in is not set up yet.", 503)
    ratelimit.hit(f"gstart:ip:{request.client.host if request.client else '?'}", 40, 3600)
    legacy = None
    if body.card_id:
        import db
        if not db.get_creator(body.card_id, body.card_key or ""):  # only the holder of the private link can claim a card
            raise ApiError("bad_card", "That estimate link is not valid. Open the link you were given and try again.", 400)
        legacy = body.card_id
    state, verifier, nonce, browser = (secrets.token_urlsafe(24), secrets.token_urlsafe(48),
                                       secrets.token_urlsafe(16), secrets.token_urlsafe(24))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    with pg.conn() as c:
        c.execute("DELETE FROM oauth_states WHERE expires_at < now()")
        c.execute("INSERT INTO oauth_states (state_hash, browser_hash, verifier, nonce, role, legacy_card_id, expires_at) "
                  "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  (_h(state), _h(browser), verifier, nonce, body.role, legacy, datetime.now(timezone.utc) + timedelta(minutes=10)))
    url = AUTH_URL + "?" + urlencode({
        "client_id": settings.GOOGLE_CLIENT_ID, "redirect_uri": settings.GOOGLE_REDIRECT_URI, "response_type": "code",
        "scope": "openid email", "state": state, "nonce": nonce, "code_challenge": challenge,
        "code_challenge_method": "S256", "prompt": "select_account"})
    from fastapi.responses import JSONResponse
    resp = JSONResponse({"url": url})
    resp.set_cookie(BROWSER_COOKIE, browser, max_age=600, httponly=True, secure=settings.COOKIE_SECURE, samesite="lax", path="/")
    return resp


def _bail(code: str) -> RedirectResponse:
    r = RedirectResponse(f"/app/login?error={code}", status_code=303)
    r.delete_cookie(BROWSER_COOKIE, path="/")
    return r


def _claims(id_token: str) -> dict:
    try:
        payload = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


@router.get("/auth/google/callback")
def callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if not configured():
        return _bail("google_failed")
    if error or not code or not state:
        return _bail("google_cancelled")
    browser = request.cookies.get(BROWSER_COOKIE, "")
    with pg.conn() as c:  # single use: the row is gone after this, replays fail
        row = c.execute("DELETE FROM oauth_states WHERE state_hash=%s RETURNING *", (_h(state),)).fetchone()
    if (not row or row["expires_at"] < datetime.now(timezone.utc) or not browser
            or not hmac.compare_digest(_h(browser), row["browser_hash"])):
        return _bail("google_failed")
    try:
        r = httpx.post(TOKEN_URL, timeout=15, data={
            "code": code, "client_id": settings.GOOGLE_CLIENT_ID, "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "redirect_uri": settings.GOOGLE_REDIRECT_URI, "grant_type": "authorization_code", "code_verifier": row["verifier"]})
        cl = _claims(r.json().get("id_token", "")) if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        cl = {}
    aud = cl.get("aud")
    if (not cl or cl.get("iss") not in ISSUERS or settings.GOOGLE_CLIENT_ID not in (aud if isinstance(aud, list) else [aud])
            or float(cl.get("exp", 0)) < time.time() or not hmac.compare_digest(str(cl.get("nonce", "")), row["nonce"])
            or not cl.get("sub") or not cl.get("email")):
        return _bail("google_failed")
    if cl.get("email_verified") is not True:
        return _bail("email_unverified")
    sub, email = str(cl["sub"]), str(cl["email"]).strip().lower()

    with pg.conn() as c:
        u = c.execute("SELECT * FROM users WHERE google_sub=%s", (sub,)).fetchone()
        if not u:
            u = c.execute("SELECT * FROM users WHERE email=%s FOR UPDATE", (email,)).fetchone()
            if u and u["role"] != "admin":
                if u["status"] == "pending_email":  # anti pre-hijack: whoever set that password never proved the email
                    c.execute("UPDATE users SET password_hash=%s WHERE id=%s", ("!" + secrets.token_urlsafe(16), u["id"]))
                    sessions.revoke_all(c, u["id"])
                if u["status"] in ("pending_email", "active"):
                    c.execute("UPDATE users SET google_sub=%s, status='active', email_verified_at=coalesce(email_verified_at, now()), "
                              "updated_at=now() WHERE id=%s", (sub, u["id"]))
                    u = c.execute("SELECT * FROM users WHERE id=%s", (u["id"],)).fetchone()
            elif not u:
                u = c.execute(
                    "INSERT INTO users (email, password_hash, role, status, email_verified_at, google_sub, consent_version, consent_at) "
                    "VALUES (%s,%s,%s,'active',now(),%s,%s,now()) RETURNING *",
                    (email, "!" + secrets.token_urlsafe(16), row["role"], sub, settings.CONSENT_VERSION)).fetchone()
                c.execute("INSERT INTO consents (user_id, kind, version, ip) VALUES (%s,'terms_and_privacy',%s,%s)",
                          (u["id"], settings.CONSENT_VERSION, request.client.host if request.client else None))
        if u["role"] == "admin":
            return _bail("use_password")  # admins never sign in with Google
        if u["status"] != "active":
            return _bail("account_disabled")
        if row["legacy_card_id"] and u["role"] == "creator":
            c.execute("INSERT INTO claimed_cards (user_id, legacy_creator_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                      (u["id"], row["legacy_card_id"]))
        has_mfa = bool(u["mfa_enabled_at"])
        c.execute("UPDATE users SET last_login_at=now(), failed_logins=0 WHERE id=%s", (u["id"],))
        raw, _csrf, life = sessions.create(c, u, request, mfa_ok=not has_mfa)
    resp = RedirectResponse("/app/mfa" if has_mfa else f"/app/{u['role']}", status_code=303)
    resp.delete_cookie(BROWSER_COOKIE, path="/")
    sessions.set_cookie(resp, raw, life)
    return resp
