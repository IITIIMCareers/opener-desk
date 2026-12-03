"""Outgoing email behind one function. Only dev/test backends exist until a provider is chosen."""
import logging
import smtplib
import ssl
from email.message import EmailMessage

import settings
from core.errors import ApiError

log = logging.getLogger("cadre.mail")
OUTBOX: list[dict] = []  # used by the "memory" backend in tests


def available() -> bool:
    if settings.EMAIL_BACKEND == "smtp":
        return bool(settings.SMTP_HOST and settings.SMTP_USER and settings.SMTP_PASSWORD and settings.MAIL_FROM)
    return settings.EMAIL_BACKEND in ("console", "memory")


def require_available() -> None:
    if not available():
        raise ApiError("email_unavailable", "Sign-up is not open yet: email delivery is not set up.", 503)


def send(to: str, subject: str, body: str) -> None:
    be = settings.EMAIL_BACKEND
    if be == "memory":
        OUTBOX.append({"to": to, "subject": subject, "body": body})
    elif be == "console" and settings.APP_ENV != "production":
        log.warning("EMAIL to=%s subject=%s\n%s", to, subject, body)  # never enabled in production
    elif be == "smtp" and available():
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = settings.MAIL_FROM, to, subject.replace("\n", " ")[:200]
        msg.set_content(body)
        try:
            with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as s:
                s.starttls(context=ssl.create_default_context())  # never sends the password unencrypted
                s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
                s.send_message(msg)
        except (smtplib.SMTPException, OSError):
            log.error("SMTP send failed for a %s message", subject[:30])  # no recipient, link or password in the log
    # "disabled": nothing is sent and nothing is logged
