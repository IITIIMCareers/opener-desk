"""Admin-only endpoints for this phase: user list, suspend/restore, audit log. All guarded by role + MFA + CSRF."""
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from auth import audit, mailer, sessions
from auth.deps import require_role
from core import pg, ratelimit
from core.errors import ApiError

router = APIRouter(prefix="/api/v1/admin", tags=["admin"], dependencies=[Depends(require_role("admin"))])


class ReasonIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=5, max_length=500)


@router.get("/users")
def users(role: Optional[str] = Query(None, pattern="^(creator|brand|admin)$"), limit: int = Query(50, ge=1, le=200),
          offset: int = Query(0, ge=0)):
    with pg.conn() as c:
        rows = c.execute(
            "SELECT id, email, role, status, email_verified_at, mfa_enabled_at, last_login_at, created_at FROM users "
            "WHERE (%s::text IS NULL OR role=%s) ORDER BY created_at DESC LIMIT %s OFFSET %s",
            (role, role, limit, offset)).fetchall()
    return {"users": [{**r, "id": str(r["id"])} for r in rows]}


def _set_status(user_id: UUID, new: str, allowed_from: str, action: str, body: ReasonIn, request: Request, ctx):
    if str(user_id) == str(ctx["user"]["id"]):
        raise ApiError("forbidden", "You cannot change your own account status.", 403)
    with pg.conn() as c:
        row = c.execute("SELECT id, role, status FROM users WHERE id=%s FOR UPDATE", (user_id,)).fetchone()
        if not row:
            raise ApiError("not_found", "No such user.", 404)
        if row["role"] == "admin":
            raise ApiError("forbidden", "Admin accounts are managed with the command line tool.", 403)
        if row["status"] != allowed_from:
            raise ApiError("bad_state", f"User is {row['status']}, not {allowed_from}.", 409)
        c.execute("UPDATE users SET status=%s, updated_at=now() WHERE id=%s", (new, user_id))
        if new == "suspended":
            sessions.revoke_all(c, user_id)
        audit.log(c, ctx["user"]["id"], action, request, target_type="user", target_id=user_id,
                  reason=body.reason, before={"status": allowed_from}, after={"status": new})
    return {"status": new}


@router.post("/users/{user_id}/suspend")
def suspend(user_id: UUID, body: ReasonIn, request: Request, ctx=Depends(require_role("admin"))):
    return _set_status(user_id, "suspended", "active", "user.suspend", body, request, ctx)


@router.post("/users/{user_id}/restore")
def restore(user_id: UUID, body: ReasonIn, request: Request, ctx=Depends(require_role("admin"))):
    return _set_status(user_id, "active", "suspended", "user.restore", body, request, ctx)


@router.get("/audit-log")
def audit_log(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    with pg.conn() as c:
        rows = c.execute(
            "SELECT id, admin_user_id, action, target_type, target_id, reason, before, after, created_at "
            "FROM admin_activity_logs ORDER BY created_at DESC LIMIT %s OFFSET %s", (limit, offset)).fetchall()
    return {"entries": [{**r, "id": str(r["id"]), "admin_user_id": str(r["admin_user_id"]) if r["admin_user_id"] else None}
                        for r in rows]}


@router.get("/email-status")
def email_status():
    """Why mail might not be working, without exposing any value: setting names and recent outcomes only."""
    import settings
    events, table_ok = [], True
    try:
        with pg.conn() as c:
            events = c.execute("SELECT created_at, purpose, ok, reason FROM mail_events ORDER BY created_at DESC LIMIT 15").fetchall()
    except Exception:
        table_ok = False  # migration 0003 not applied yet
    return {"backend": settings.EMAIL_BACKEND, "ready": mailer.available(), "problems": mailer.problems(),
            "events_available": table_ok, "events": events}


@router.post("/email-test")
def email_test(request: Request, ctx=Depends(require_role("admin"))):
    """Sends a test message to the signed-in admin's own address and returns the real outcome."""
    ratelimit.hit(f"emailtest:{ctx['user']['id']}", 5, 600)
    ok, reason = mailer.send(ctx["user"]["email"], "Test email", "If you can read this, outgoing email works.", purpose="admin_test")
    with pg.conn() as c:
        audit.log(c, ctx["user"]["id"], "email.test", request, after={"ok": ok})
    return {"ok": ok, "reason": reason}


@router.post("/users/{user_id}/verify-email")
def verify_email_manually(user_id: UUID, body: ReasonIn, request: Request, ctx=Depends(require_role("admin"))):
    """Fallback when mail is broken: an admin confirms a pending user's email by hand (recorded with a reason)."""
    with pg.conn() as c:
        row = c.execute("SELECT id, status FROM users WHERE id=%s FOR UPDATE", (user_id,)).fetchone()
        if not row:
            raise ApiError("not_found", "No such user.", 404)
        if row["status"] != "pending_email":
            raise ApiError("bad_state", f"User is {row['status']}, not waiting for email confirmation.", 409)
        c.execute("UPDATE users SET status='active', email_verified_at=now(), updated_at=now() WHERE id=%s", (user_id,))
        audit.log(c, ctx["user"]["id"], "user.verify_email_manually", request, target_type="user", target_id=user_id,
                  reason=body.reason, before={"status": "pending_email"}, after={"status": "active"})
    return {"status": "active"}
