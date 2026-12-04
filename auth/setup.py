"""One-time creation of the FIRST admin from the browser, for people who cannot run the command line tool.

Safe by construction:
- only works while ADMIN_SETUP_TOKEN is set AND no admin exists (the first admin closes it for good);
- needs the token (constant-time compare), is rate limited, and the account is only created after a valid
  authenticator code, so two-step verification is always on from the start;
- nothing is stored between the two steps: the pending details travel in a sealed, expiring ticket.
"""
import hmac
import json
import time

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

import secrets_box
import settings
from auth import audit, passwords, totp
from core import pg, ratelimit
from core.errors import ApiError

router = APIRouter(prefix="/api/v1/setup", tags=["setup"])
TICKET_TTL = 15 * 60


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BeginIn(Strict):
    token: str = Field(max_length=200)
    email: str
    password: str = Field(max_length=128)


class FinishIn(Strict):
    token: str = Field(max_length=200)
    ticket: str = Field(max_length=2000)
    code: str = Field(max_length=12)


def _admin_exists(c) -> bool:
    return c.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone() is not None


def _is_open() -> bool:
    if len(settings.ADMIN_SETUP_TOKEN) < 20 or not pg.configured():
        return False
    with pg.conn() as c:
        return not _admin_exists(c)


def _check_token(given: str) -> None:
    if not hmac.compare_digest(given.encode(), settings.ADMIN_SETUP_TOKEN.encode()):
        raise ApiError("forbidden", "That setup token is not right.", 403)


def _guard(request: Request) -> None:
    ratelimit.hit(f"setup:ip:{request.client.host if request.client else '?'}", 10, 3600)
    if not secrets_box.ready():
        raise ApiError("setup_unavailable", "TOKEN_ENCRYPTION_KEY must be set first.", 503)
    if not _is_open():
        raise ApiError("setup_closed", "Setup is closed.", 403)  # same answer whether disabled or already done


@router.get("/status")
def status():
    return {"open": _is_open()}


@router.post("/begin")
def begin(body: BeginIn, request: Request):
    _guard(request)
    _check_token(body.token)
    email = passwords.clean_email(body.email)
    passwords.check_policy(body.password, email)
    with pg.conn() as c:
        if c.execute("SELECT 1 FROM users WHERE email=%s", (email,)).fetchone():
            raise ApiError("email_in_use", "That email already has an account. Use a different address for the admin.", 409)
    secret = totp.new_secret()
    ticket = secrets_box.seal(json.dumps({"e": email, "h": passwords.hash_password(body.password), "s": secret,
                                          "x": int(time.time()) + TICKET_TTL}))
    return {"secret": secret, "otpauth_uri": totp.uri(secret, email, settings.APP_NAME), "ticket": ticket}


@router.post("/finish")
def finish(body: FinishIn, request: Request):
    _guard(request)
    _check_token(body.token)
    raw = secrets_box.unseal(body.ticket)
    try:
        t = json.loads(raw) if raw else None
    except ValueError:
        t = None
    if not t or t.get("x", 0) < time.time():
        raise ApiError("bad_ticket", "This setup step expired. Start again.", 400)
    if not totp.verify(t["s"], body.code):
        raise ApiError("bad_code", "That code is not right. Check the time on your phone and try again.", 401)
    with pg.conn() as c:
        c.execute("SELECT pg_advisory_xact_lock(727002)")  # two setups at once cannot both win
        if _admin_exists(c):
            raise ApiError("setup_closed", "Setup is closed.", 403)
        row = c.execute(
            "INSERT INTO users (email, password_hash, role, status, email_verified_at, mfa_secret_enc, mfa_enabled_at) "
            "VALUES (%s,%s,'admin','active',now(),%s,now()) ON CONFLICT (email) DO NOTHING RETURNING id",
            (t["e"], t["h"], secrets_box.seal(t["s"]))).fetchone()
        if not row:
            raise ApiError("email_in_use", "That email already has an account.", 409)
        audit.log(c, row["id"], "admin.bootstrap", request)
    return {"status": "admin_created"}
