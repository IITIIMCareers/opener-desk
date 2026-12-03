import json

from fastapi import Request


def log(c, admin_id, action: str, request: Request | None = None, *, target_type=None, target_id=None,
        reason=None, before=None, after=None) -> None:
    """Appends to admin_activity_logs. Never put secrets or tokens in before/after."""
    c.execute(
        "INSERT INTO admin_activity_logs (admin_user_id, action, target_type, target_id, reason, before, after, ip, user_agent) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (admin_id, action, target_type, str(target_id) if target_id else None, reason,
         json.dumps(before) if before is not None else None, json.dumps(after) if after is not None else None,
         request.client.host if request and request.client else None,
         (request.headers.get("user-agent", "")[:300] if request else None)))
