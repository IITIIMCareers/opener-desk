"""Account routes: sign-up, email verification, login/logout, password reset, two-step verification."""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

import secrets_box
import settings
from auth import audit, mailer, passwords, sessions, totp
from auth.deps import session_any
from core import pg, ratelimit
from core.errors import ApiError

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignupIn(Strict):
    email: str
    password: str = Field(max_length=128)
    role: Literal["creator", "brand"]  # admins are never created through the API
    accept_terms: bool


class LoginIn(Strict):
    email: str
    password: str = Field(max_length=128)


class TokenIn(Strict):
    token: str = Field(min_length=20, max_length=200)


class ForgotIn(Strict):
    email: str


class ResetIn(Strict):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(max_length=128)


class CodeIn(Strict):
    code: str = Field(max_length=12)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _h(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def _fail(c, code: str, msg: str, status: int):
    c.commit()  # keep audit rows / counters written before the refusal
    raise ApiError(code, msg, status)


def _new_token(c, user_id, purpose: str, ttl: timedelta) -> str:
    raw = secrets.token_urlsafe(32)
    c.execute("UPDATE auth_tokens SET used_at = now() WHERE user_id=%s AND purpose=%s AND used_at IS NULL", (user_id, purpose))
    c.execute("INSERT INTO auth_tokens (user_id, purpose, token_hash, expires_at) VALUES (%s,%s,%s,%s)",
              (user_id, purpose, _h(raw), datetime.now(timezone.utc) + ttl))
    return raw


def _consume(c, raw: str, purpose: str):
    row = c.execute(
        "UPDATE auth_tokens SET used_at = now() WHERE token_hash=%s AND purpose=%s AND used_at IS NULL "
        "AND expires_at > now() RETURNING user_id", (_h(raw), purpose)).fetchone()
    if not row:
        raise ApiError("bad_token", "This link is invalid or has expired.", 400)
    return row["user_id"]


def _public(u: dict, ctx_session: dict | None = None) -> dict:
    out = {"id": str(u["id"]), "email": u["email"], "role": u["role"], "mfa_enabled": bool(u["mfa_enabled_at"])}
    if ctx_session is not None:
        out["mfa_ok"] = ctx_session["mfa_ok"]
    return out


@router.post("/signup", status_code=202)
def signup(body: SignupIn, request: Request):
    if not settings.PASSWORD_SIGNUP:
        raise ApiError("signup_disabled", "Please sign up with Google.", 403)
    mailer.require_available()
    ratelimit.hit(f"signup:ip:{_ip(request)}", 10, 3600)
    email = passwords.clean_email(body.email)
    if not body.accept_terms:
        raise ApiError("terms_required", "Please accept the terms and privacy policy to continue.", 422)
    passwords.check_policy(body.password, email)
    pw_hash = passwords.hash_password(body.password)  # hashed before the lookup so timing does not reveal existing emails
    with pg.conn() as c:
        if c.execute("SELECT 1 FROM users WHERE email=%s", (email,)).fetchone():
            return {"status": "check_your_email"}  # same answer either way: no account enumeration
        u = c.execute(
            "INSERT INTO users (email, password_hash, role, consent_version, consent_at) VALUES (%s,%s,%s,%s,now()) RETURNING id",
            (email, pw_hash, body.role, settings.CONSENT_VERSION)).fetchone()
        c.execute("INSERT INTO consents (user_id, kind, version, ip) VALUES (%s,'terms_and_privacy',%s,%s)",
                  (u["id"], settings.CONSENT_VERSION, _ip(request)))
        raw = _new_token(c, u["id"], "verify_email", timedelta(hours=24))
    mailer.send(email, f"Confirm your email for {settings.APP_NAME}",
                f"Confirm your email: {settings.BASE_URL}/app/verify-email?token={raw}\n\nIf you did not sign up, ignore this message.",
                purpose="verify_email")
    return {"status": "check_your_email"}


@router.post("/verify-email")
def verify_email(body: TokenIn, request: Request):
    ratelimit.hit(f"verify:ip:{_ip(request)}", 30, 3600)
    with pg.conn() as c:
        uid = _consume(c, body.token, "verify_email")
        c.execute("UPDATE users SET status='active', email_verified_at=now(), updated_at=now() "
                  "WHERE id=%s AND status='pending_email'", (uid,))
    return {"status": "verified"}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    email = passwords.clean_email(body.email)
    ratelimit.hit(f"login:ip:{_ip(request)}", 40, 900)
    ratelimit.hit(f"login:email:{email}", 10, 900)
    with pg.conn() as c:
        u = c.execute("SELECT * FROM users WHERE email=%s", (email,)).fetchone()
        ok = passwords.verify(u["password_hash"] if u else None, body.password)
        if not ok:
            if u:
                c.execute("UPDATE users SET failed_logins = failed_logins + 1 WHERE id=%s", (u["id"],))
                if u["role"] == "admin":
                    audit.log(c, u["id"], "admin.login_failed", request)
            _fail(c, "invalid_credentials", "Email or password is incorrect.", 401)
        if u["status"] == "pending_email":
            _fail(c, "email_not_verified", "Confirm your email first. Check your inbox for the link.", 403)
        if u["status"] != "active":
            _fail(c, "account_disabled", "This account is not active.", 403)
        if passwords.needs_rehash(u["password_hash"]):
            c.execute("UPDATE users SET password_hash=%s WHERE id=%s", (passwords.hash_password(body.password), u["id"]))
        c.execute("UPDATE users SET failed_logins=0, last_login_at=now() WHERE id=%s", (u["id"],))
        has_mfa = bool(u["mfa_enabled_at"])
        raw, csrf, life = sessions.create(c, u, request, mfa_ok=not has_mfa and u["role"] != "admin")  # new session every login
        if u["role"] == "admin":
            audit.log(c, u["id"], "admin.login", request)
    sessions.set_cookie(response, raw, life)
    return {"user": _public(u), "csrf_token": csrf, "mfa_required": has_mfa,
            "mfa_enrollment_required": u["role"] == "admin" and not has_mfa}


@router.get("/me")
def me(ctx=Depends(session_any)):
    return {"user": _public(ctx["user"], ctx["session"]), "csrf_token": ctx["session"]["csrf"]}


@router.post("/logout")
def logout(response: Response, ctx=Depends(session_any)):
    with pg.conn() as c:
        sessions.revoke(c, ctx["session"]["id"])
    sessions.clear_cookie(response)
    return {"status": "signed_out"}


@router.post("/logout-all")
def logout_all(response: Response, ctx=Depends(session_any)):
    with pg.conn() as c:
        sessions.revoke_all(c, ctx["user"]["id"])
    sessions.clear_cookie(response)
    return {"status": "signed_out_everywhere"}


@router.post("/forgot", status_code=202)
def forgot(body: ForgotIn, request: Request):
    mailer.require_available()
    ratelimit.hit(f"forgot:ip:{_ip(request)}", 10, 3600)
    email = passwords.clean_email(body.email)
    ratelimit.hit(f"forgot:email:{email}", 3, 3600)
    raw = None
    with pg.conn() as c:
        u = c.execute("SELECT id FROM users WHERE email=%s AND status='active'", (email,)).fetchone()
        if u:
            raw = _new_token(c, u["id"], "reset_password", timedelta(hours=1))
    if raw:
        mailer.send(email, f"Reset your {settings.APP_NAME} password",
                    f"Choose a new password: {settings.BASE_URL}/app/reset?token={raw}\n\nThis link works once for 1 hour. "
                    "If you did not ask for it, ignore this message.", purpose="reset_password")
    return {"status": "check_your_email"}


@router.post("/reset")
def reset(body: ResetIn, request: Request):
    ratelimit.hit(f"reset:ip:{_ip(request)}", 20, 3600)
    with pg.conn() as c:
        uid = _consume(c, body.token, "reset_password")
        email = c.execute("SELECT email FROM users WHERE id=%s", (uid,)).fetchone()["email"]
        passwords.check_policy(body.password, email)
        c.execute("UPDATE users SET password_hash=%s, failed_logins=0, updated_at=now() WHERE id=%s",
                  (passwords.hash_password(body.password), uid))
        sessions.revoke_all(c, uid)  # a reset signs the account out everywhere
    return {"status": "password_changed"}


@router.post("/mfa/enroll")
def mfa_enroll(ctx=Depends(session_any)):
    u = ctx["user"]
    if not secrets_box.ready():
        raise ApiError("mfa_unavailable", "Two-step verification needs TOKEN_ENCRYPTION_KEY to be set.", 503)
    if u["mfa_enabled_at"]:
        raise ApiError("mfa_already_enabled", "Two-step verification is already on.", 409)
    if u["role"] == "admin":  # admins are enrolled by the command line tool, so a stolen password cannot claim the slot
        raise ApiError("forbidden", "Admin two-step verification is set up with the command line tool.", 403)
    secret = totp.new_secret()
    with pg.conn() as c:
        c.execute("UPDATE users SET mfa_secret_enc=%s WHERE id=%s", (secrets_box.seal(secret), u["id"]))
    return {"secret": secret, "otpauth_uri": totp.uri(secret, u["email"], settings.APP_NAME)}


@router.post("/mfa/verify")
def mfa_verify(body: CodeIn, request: Request, ctx=Depends(session_any)):
    u = ctx["user"]
    ratelimit.hit(f"mfa:{u['id']}", 10, 600)
    if not u["mfa_secret_enc"]:
        raise ApiError("mfa_not_started", "Start two-step verification set-up first.", 409)
    secret = secrets_box.unseal(u["mfa_secret_enc"])
    if not secret or not totp.verify(secret, body.code):
        raise ApiError("bad_code", "That code is not right. Check the time on your phone and try again.", 401)
    with pg.conn() as c:
        if not u["mfa_enabled_at"]:  # completing enrolment
            c.execute("UPDATE users SET mfa_enabled_at=now() WHERE id=%s", (u["id"],))
            sessions.revoke_all(c, u["id"], except_id=ctx["session"]["id"])
        c.execute("UPDATE sessions SET mfa_ok=true WHERE id=%s", (ctx["session"]["id"],))
        if u["role"] == "admin":
            audit.log(c, u["id"], "admin.mfa_ok", request)
    return {"status": "verified"}
