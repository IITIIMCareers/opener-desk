"""Outgoing email behind one function. send() returns (ok, reason) and records every attempt in mail_events.

Reasons are short, safe strings (never a recipient, link, key or password), so admins can read them in the admin page.
"""
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage

import httpx

import settings
from core.errors import ApiError

log = logging.getLogger("cadre.mail")
OUTBOX: list[dict] = []  # used by the "memory" backend in tests


def problems() -> list[str]:
    """Names of settings that stop sending (names and rules only, never values)."""
    be, out = settings.EMAIL_BACKEND, []
    if be == "webhook":
        if not settings.MAIL_WEBHOOK_URL.startswith("https://"):
            out.append("MAIL_WEBHOOK_URL (must start with https://)")
        if len(settings.MAIL_WEBHOOK_SECRET) < 16:
            out.append("MAIL_WEBHOOK_SECRET (needs 16+ characters)")
    elif be == "smtp":
        out += [n for n in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM") if not getattr(settings, n)]
    elif be not in ("console", "memory"):
        out.append("EMAIL_BACKEND (set it to webhook)")
    return out


def available() -> bool:
    return not problems()


def require_available() -> None:
    if not available():
        raise ApiError("email_unavailable", "Sign-up is not open yet: email delivery is not set up.", 503)


def _record(ok: bool, reason: str, purpose: str) -> None:
    try:  # best effort: a logging problem must never break sign-up
        from core import pg
        if pg.configured():
            with pg.conn() as c:
                c.execute("INSERT INTO mail_events (purpose, ok, reason) VALUES (%s,%s,%s)", (purpose[:40], ok, reason[:200]))
                c.execute("DELETE FROM mail_events WHERE created_at < now() - interval '30 days'")
    except Exception:
        log.warning("could not record mail event")


def _classify_relay(r: httpx.Response) -> tuple[bool, str]:
    if r.status_code != 200:
        return False, f"relay answered HTTP {r.status_code}"
    try:
        d = r.json()
    except ValueError:
        t = r.text[:3000].lower()
        if "script function not found" in t:
            return False, "relay deployment has no doPost: redeploy the script with the doPost function (New version)"
        if "accounts.google.com" in t or "sign in" in t:
            return False, "relay wants a Google sign-in: set the web app access to Anyone"
        return False, "relay returned a page that is not JSON: check the URL ends in /exec and access is Anyone"
    if d.get("ok") is True:
        return True, "sent through the relay"
    code = re.sub(r"[^a-z_]", "", str(d.get("error", "unknown")).lower())[:30] or "unknown"
    hint = {"forbidden": " (secret differs from MAIL_SECRET in the script's properties)",
            "failed": " (the script could not send: approve its permissions, check Gmail limits)"}.get(code, "")
    return False, f"relay refused: {code}{hint}"


def send(to: str, subject: str, body: str, purpose: str = "other") -> tuple[bool, str]:
    be = settings.EMAIL_BACKEND
    ok, reason = False, "email is disabled"
    if problems():
        ok, reason = False, "not configured: " + "; ".join(problems())
    elif be == "memory":
        OUTBOX.append({"to": to, "subject": subject, "body": body})
        ok, reason = True, "memory"
    elif be == "console":
        if settings.APP_ENV != "production":
            log.warning("EMAIL to=%s subject=%s\n%s", to, subject, body)  # never enabled in production
            ok, reason = True, "console"
        else:
            ok, reason = False, "console backend is not allowed in production"
    elif be == "smtp":
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = settings.MAIL_FROM, to, subject.replace("\n", " ")[:200]
        msg.set_content(body)
        try:
            with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as s:
                s.starttls(context=ssl.create_default_context())  # never sends the password unencrypted
                s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
                s.send_message(msg)
            ok, reason = True, "sent over SMTP"
        except (smtplib.SMTPException, OSError) as e:
            ok, reason = False, f"smtp failed ({type(e).__name__}); free hosts such as Render block SMTP, use webhook"
    elif be == "webhook":
        try:
            r = httpx.post(settings.MAIL_WEBHOOK_URL, timeout=20, follow_redirects=True, json={
                "secret": settings.MAIL_WEBHOOK_SECRET, "to": to, "subject": subject.replace("\n", " ")[:200], "body": body})
            ok, reason = _classify_relay(r)
        except httpx.HTTPError as e:
            ok, reason = False, f"relay unreachable ({type(e).__name__})"
    if not ok:
        log.error("Mail not sent (%s): %s", purpose, reason)
    _record(ok, reason, purpose)
    return ok, reason
