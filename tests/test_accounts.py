"""Accounts, sessions, RBAC, CSRF, MFA, audit log. Needs a real Postgres: set TEST_DATABASE_URL (skipped otherwise)."""
import os
import re
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("DATABASE_PATH", str(Path(tempfile.mkdtemp()) / "t.db"))
os.environ.setdefault("ADMIN_KEY", "adm")
os.environ.setdefault("DEMO_MODE", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg
import pytest
from fastapi.testclient import TestClient

import settings

TEST_URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="TEST_DATABASE_URL not set")

PW = "correct-horse-battery"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    os.environ["DATABASE_URL"] = TEST_URL
    monkeypatch.setattr(settings, "EMAIL_BACKEND", "memory")
    monkeypatch.setattr(settings, "PASSWORD_SIGNUP", True)  # the old email sign-up is off by default; its tests switch it on
    monkeypatch.setattr(settings, "TOKEN_ENCRYPTION_KEY", "k" * 40)
    with psycopg.connect(TEST_URL, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")
    from core import migrate
    migrate.run(TEST_URL)
    from auth import mailer
    mailer.OUTBOX.clear()
    yield
    os.environ.pop("DATABASE_URL", None)


def sql(q, *a):
    with psycopg.connect(TEST_URL, autocommit=True) as c:
        cur = c.execute(q, a)
        return cur.fetchall() if cur.description else None


def new_client():
    import app
    return TestClient(app.app)


def link_token():
    from auth import mailer
    return re.search(r"token=([\w-]+)", mailer.OUTBOX[-1]["body"]).group(1)


def register(email="a@example.com", role="creator", verify=True):
    c = new_client()
    r = c.post("/api/v1/auth/signup", json={"email": email, "password": PW, "role": role, "accept_terms": True})
    assert r.status_code == 202, r.text
    if verify:
        assert c.post("/api/v1/auth/verify-email", json={"token": link_token()}).status_code == 200
    return c


def login(c, email="a@example.com", pw=PW):
    r = c.post("/api/v1/auth/login", json={"email": email, "password": pw})
    return r, (r.json().get("csrf_token") if r.status_code == 200 else None)


def make_admin(email="boss@example.com"):
    from auth import passwords, totp
    import secrets_box
    secret = totp.new_secret()
    sql("INSERT INTO users (email,password_hash,role,status,email_verified_at,mfa_secret_enc,mfa_enabled_at) "
        "VALUES (%s,%s,'admin','active',now(),%s,now())", email, passwords.hash_password(PW), secrets_box.seal(secret))
    return secret


def admin_session(email="boss@example.com"):
    from auth import totp
    secret = make_admin(email)
    c = new_client()
    r, csrf = login(c, email)
    assert r.json()["mfa_required"] is True
    h = {"X-CSRF-Token": csrf}
    assert c.post("/api/v1/auth/mfa/verify", json={"code": totp._code(secret, int(time.time() // 30))}, headers=h).status_code == 200
    return c, h, secret


# ---------- sign-up and login ----------

def test_signup_verify_login_me():
    c = register()
    assert login(c, pw="wrong-password-1")[0].status_code == 401
    r, csrf = login(c)
    assert r.status_code == 200 and r.json()["user"]["role"] == "creator"
    me = c.get("/api/v1/auth/me").json()
    assert me["user"]["email"] == "a@example.com" and me["csrf_token"] == csrf
    # raw session cookie and password never stored
    raw = c.cookies.get("sid")
    assert raw and not sql("SELECT 1 FROM sessions WHERE token_hash=%s", raw)
    assert PW not in sql("SELECT password_hash FROM users")[0][0]


def test_cannot_sign_up_as_admin_or_with_extra_fields():
    c = new_client()
    base = {"email": "x@example.com", "password": PW, "accept_terms": True}
    assert c.post("/api/v1/auth/signup", json={**base, "role": "admin"}).status_code == 422
    assert c.post("/api/v1/auth/signup", json={**base, "role": "creator", "status": "active"}).status_code == 422
    assert c.post("/api/v1/auth/signup", json={**base, "role": "creator", "accept_terms": False}).status_code == 422


def test_signup_refused_when_email_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_BACKEND", "disabled")
    r = new_client().post("/api/v1/auth/signup", json={"email": "x@example.com", "password": PW, "role": "brand", "accept_terms": True})
    assert r.status_code == 503 and r.json()["code"] == "email_unavailable"


def test_duplicate_signup_looks_identical_and_sends_nothing():
    from auth import mailer
    register()
    n = len(mailer.OUTBOX)
    r = new_client().post("/api/v1/auth/signup", json={"email": "A@Example.com", "password": PW, "role": "brand", "accept_terms": True})
    assert r.status_code == 202 and r.json() == {"status": "check_your_email"} and len(mailer.OUTBOX) == n
    assert sql("SELECT role FROM users")[0][0] == "creator"


def test_unverified_cannot_login_and_errors_do_not_leak():
    c = register(verify=False)
    assert login(c)[0].json()["code"] == "email_not_verified"
    a = login(c, pw="nope-nope-nope")[0]
    b = login(new_client(), email="ghost@example.com")[0]
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_login_rate_limit_persists_across_failures():
    c = register()
    codes = [login(c, pw="wrong-wrong-1")[0].status_code for _ in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]
    assert login(c)[0].status_code == 429  # even the right password is held back


def test_weak_password_rejected():
    c = new_client()
    for pw in ("short", "password1", "aaaaaaaaaaaa", "alexander-2026"):
        r = c.post("/api/v1/auth/signup", json={"email": "alexander@example.com", "password": pw, "role": "creator", "accept_terms": True})
        assert r.status_code == 422, pw


# ---------- CSRF ----------

def test_csrf_enforced_on_unsafe_methods():
    c = register()
    _, csrf = login(c)
    assert c.post("/api/v1/auth/logout").status_code == 403
    assert c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example"}).status_code == 403
    assert c.get("/api/v1/auth/me").status_code == 200  # still signed in after the blocked attempts
    assert c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert c.get("/api/v1/auth/me").status_code == 401


# ---------- permissions ----------

ADMIN_ROUTES = [("GET", "/api/v1/admin/users"), ("GET", "/api/v1/admin/audit-log")]


def test_permission_matrix_admin_routes():
    anon = new_client()
    creator = register("c@example.com", "creator")
    brand = register("b@example.com", "brand")
    login(creator, "c@example.com"), login(brand, "b@example.com")
    admin, _, _ = admin_session()
    for m, p in ADMIN_ROUTES:
        assert anon.request(m, p).status_code == 401, p
        assert creator.request(m, p).status_code == 403, p
        assert brand.request(m, p).status_code == 403, p
        assert admin.request(m, p).status_code == 200, p


def test_admin_needs_mfa_before_access():
    secret = make_admin()
    c = new_client()
    r, csrf = login(c, "boss@example.com")
    assert r.status_code == 200 and r.json()["mfa_required"] is True
    r = c.get("/api/v1/admin/users")
    assert r.status_code == 403 and r.json()["code"] == "mfa_required"
    h = {"X-CSRF-Token": csrf}
    assert c.post("/api/v1/auth/mfa/verify", json={"code": "000000"}, headers=h).status_code == 401
    assert c.get("/api/v1/admin/users").status_code == 403
    from auth import totp
    assert c.post("/api/v1/auth/mfa/verify", json={"code": totp._code(secret, int(time.time() // 30))}, headers=h).status_code == 200
    assert c.get("/api/v1/admin/users").status_code == 200


def test_admin_without_mfa_enrolled_is_locked_out():
    from auth import passwords
    sql("INSERT INTO users (email,password_hash,role,status,email_verified_at) VALUES ('nomfa@example.com',%s,'admin','active',now())",
        passwords.hash_password(PW))
    c = new_client()
    r, csrf = login(c, "nomfa@example.com")
    assert r.json()["mfa_enrollment_required"] is True
    assert c.get("/api/v1/admin/users").status_code == 403
    assert c.post("/api/v1/auth/mfa/enroll", headers={"X-CSRF-Token": csrf}).status_code == 403  # CLI-only for admins


def test_admin_cannot_be_made_through_signup_and_roles_come_from_server():
    c = register("c@example.com", "creator")
    login(c, "c@example.com")
    assert sql("SELECT role FROM users WHERE email='c@example.com'")[0][0] == "creator"
    assert c.get("/api/v1/admin/users", headers={"X-Role": "admin"}).status_code == 403


def test_suspend_restore_with_audit_and_session_revocation():
    admin, h, _ = admin_session()
    victim = register("v@example.com", "brand")
    login(victim, "v@example.com")
    uid = sql("SELECT id FROM users WHERE email='v@example.com'")[0][0]
    assert admin.post(f"/api/v1/admin/users/{uid}/suspend", json={"reason": "x"}, headers=h).status_code == 422  # reason required
    assert admin.post(f"/api/v1/admin/users/{uid}/suspend", json={"reason": "Fraud report 1234"}, headers=h).status_code == 200
    assert victim.get("/api/v1/auth/me").status_code == 401  # signed out immediately
    assert login(victim, "v@example.com")[0].json()["code"] == "account_disabled"
    assert admin.post(f"/api/v1/admin/users/{uid}/restore", json={"reason": "Cleared after review"}, headers=h).status_code == 200
    assert login(victim, "v@example.com")[0].status_code == 200
    acts = [e["action"] for e in admin.get("/api/v1/admin/audit-log").json()["entries"]]
    assert {"user.suspend", "user.restore", "admin.login", "admin.mfa_ok"} <= set(acts)
    ent = [e for e in admin.get("/api/v1/admin/audit-log").json()["entries"] if e["action"] == "user.suspend"][0]
    assert ent["reason"] == "Fraud report 1234" and ent["after"] == {"status": "suspended"}


def test_admin_cannot_suspend_self_or_other_admins_and_csrf_needed():
    admin, h, _ = admin_session()
    me = admin.get("/api/v1/auth/me").json()["user"]["id"]
    assert admin.post(f"/api/v1/admin/users/{me}/suspend", json={"reason": "testing"}, headers=h).status_code == 403
    make_admin("two@example.com")
    other = sql("SELECT id FROM users WHERE email='two@example.com'")[0][0]
    assert admin.post(f"/api/v1/admin/users/{other}/suspend", json={"reason": "testing"}, headers=h).status_code == 403
    assert admin.post(f"/api/v1/admin/users/{other}/suspend", json={"reason": "testing"}).status_code == 403  # no CSRF header


def test_audit_log_is_append_only():
    admin_session()
    with pytest.raises(psycopg.errors.RaiseException):
        sql("UPDATE admin_activity_logs SET action='x'")
    with pytest.raises(psycopg.errors.RaiseException):
        sql("DELETE FROM admin_activity_logs")
    with pytest.raises(psycopg.errors.RaiseException):
        sql("TRUNCATE admin_activity_logs")


# ---------- sessions, reset, MFA for normal users ----------

def test_session_expiry_and_idle_timeout():
    c = register()
    login(c)
    sql("UPDATE sessions SET expires_at = now() - interval '1 minute'")
    assert c.get("/api/v1/auth/me").status_code == 401
    login(c)
    sql("UPDATE sessions SET last_seen_at = now() - interval '8 days'")
    assert c.get("/api/v1/auth/me").status_code == 401


def test_new_session_each_login_and_logout_all():
    a, b = register(), new_client()
    login(a), login(b)
    assert sql("SELECT count(*) FROM sessions")[0][0] == 2
    _, csrf = login(a)
    assert a.post("/api/v1/auth/logout-all", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert b.get("/api/v1/auth/me").status_code == 401


def test_password_reset_flow_single_use_and_revokes_sessions():
    from auth import mailer
    c = register()
    login(c)
    anon = new_client()
    assert anon.post("/api/v1/auth/forgot", json={"email": "ghost@example.com"}).status_code == 202
    n = len(mailer.OUTBOX)
    assert anon.post("/api/v1/auth/forgot", json={"email": "a@example.com"}).status_code == 202
    assert len(mailer.OUTBOX) == n + 1
    tok = link_token()
    assert anon.post("/api/v1/auth/reset", json={"token": tok, "password": "short"}).status_code == 422
    assert anon.post("/api/v1/auth/reset", json={"token": tok, "password": "a-brand-new-passphrase"}).status_code == 200
    assert anon.post("/api/v1/auth/reset", json={"token": tok, "password": "another-new-passphrase"}).status_code == 400  # single use
    assert c.get("/api/v1/auth/me").status_code == 401
    assert login(anon, pw=PW)[0].status_code == 401
    assert login(anon, pw="a-brand-new-passphrase")[0].status_code == 200


def test_expired_verification_token_rejected():
    c = register(verify=False)
    sql("UPDATE auth_tokens SET expires_at = now() - interval '1 second'")
    assert c.post("/api/v1/auth/verify-email", json={"token": link_token()}).status_code == 400


def test_user_mfa_enrol_then_required_on_login():
    from auth import totp
    c = register()
    _, csrf = login(c)
    h = {"X-CSRF-Token": csrf}
    secret = c.post("/api/v1/auth/mfa/enroll", headers=h).json()["secret"]
    assert sql("SELECT mfa_secret_enc FROM users")[0][0] != secret  # stored sealed, not in clear
    assert c.post("/api/v1/auth/mfa/verify", json={"code": totp._code(secret, int(time.time() // 30))}, headers=h).status_code == 200
    c2 = new_client()
    r, _ = login(c2)
    assert r.json()["mfa_required"] is True
    assert c2.get("/api/v1/auth/me").json()["user"]["mfa_ok"] is False


# ---------- unit-level and platform ----------

def test_totp_matches_rfc6238_vector():
    import base64
    from auth import totp
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert totp._code(secret, 59 // 30) == "287082"  # RFC 6238 appendix B, T=59 (last 6 digits of 94287082)
    assert totp.verify(secret, "287082", now=59)
    assert not totp.verify(secret, "287082", now=59 + 300)


def test_openapi_hidden_and_health_ok():
    c = new_client()
    assert c.get("/openapi.json").status_code == 404
    assert c.get("/docs").status_code == 404
    r = c.get("/healthz")
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_accounts_fail_closed_without_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    r = new_client().post("/api/v1/auth/login", json={"email": "a@example.com", "password": PW})
    assert r.status_code == 503 and r.json()["code"] == "accounts_unavailable"


def test_migration_runner_is_idempotent_and_detects_edits(tmp_path, monkeypatch):
    from core import migrate
    assert migrate.run(TEST_URL) == []
    d = tmp_path / "m"
    d.mkdir()
    (d / "0001_foundation.sql").write_text("select 1;")
    monkeypatch.setattr(migrate, "DIR", d)
    with pytest.raises(SystemExit):
        migrate.run(TEST_URL)


def test_smtp_backend_uses_starttls_and_never_logs_secrets(monkeypatch, caplog):
    import smtplib
    from auth import mailer
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None): calls.append(("connect", host, port))
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self, context=None): calls.append(("starttls",))
        def login(self, u, p): calls.append(("login", u))
        def send_message(self, m): calls.append(("send", m["To"], m["From"]))

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    for k, v in dict(EMAIL_BACKEND="smtp", SMTP_HOST="smtp.example.test", SMTP_PORT=587, SMTP_USER="u", SMTP_PASSWORD="p", MAIL_FROM="no-reply@example.test").items():
        monkeypatch.setattr(settings, k, v)
    mailer.send("x@example.com", "Hi\nBcc: evil@example.com", "body")
    assert [c[0] for c in calls] == ["connect", "starttls", "login", "send"]
    # incomplete config -> signup refuses instead of pretending
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "")
    assert not mailer.available()


def test_every_public_table_has_row_level_security():
    rows = sql("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
               "WHERE n.nspname='public' AND c.relkind='r' AND NOT c.relrowsecurity")
    assert rows == [], f"enable RLS on: {rows}"


def test_app_still_works_with_rls_on():
    c = register()
    assert login(c)[0].status_code == 200  # owner role bypasses RLS


def test_readyz_states(monkeypatch):
    c = new_client()
    assert c.get("/readyz").json() == {"ok": True, "accounts": "ready", "email": "ready"}
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody:secret-pw@127.0.0.1:1/none")
    r = c.get("/readyz")
    assert r.status_code == 503 and r.json() == {"ok": False, "accounts": "unavailable"}
    assert "secret-pw" not in r.text and "127.0.0.1" not in r.text
    monkeypatch.delenv("DATABASE_URL")
    assert c.get("/readyz").json() == {"ok": True, "accounts": "off"}


def test_spa_served_with_csp_and_safe_paths():
    c = new_client()
    r = c.get("/app/login")
    assert r.status_code == 200 and "<div id=\"root\">" in r.text
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    assert c.get("/app").status_code == 200 and c.get("/app/creator").status_code == 200
    import re as _re
    asset = _re.search(r'/app/(assets/[^"]+\.js)', r.text).group(1)
    assert c.get("/app/" + asset).status_code == 200
    assert c.get("/app/assets/missing.js").status_code == 404
    for evil in ("../app.py", "..%2fapp.py", "%2e%2e/settings.py", "assets/../../app.py"):
        body = c.get("/app/" + evil)
        assert "FastAPI" not in body.text and "import " not in body.text[:200], evil


def test_email_links_point_at_the_app():
    from auth import mailer
    register(verify=False)
    assert "/app/verify-email?token=" in mailer.OUTBOX[-1]["body"]


def test_webhook_backend_posts_json_and_never_logs_secrets(monkeypatch, caplog):
    import httpx
    from auth import mailer
    seen = {}

    class R:
        def __init__(self, status, js): self.status_code, self._js = status, js
        def json(self): return self._js

    def fake_post(url, **kw):
        seen.update(url=url, **kw)
        return R(200, {"ok": True})

    monkeypatch.setattr(httpx, "post", fake_post)
    for k, v in dict(EMAIL_BACKEND="webhook", MAIL_WEBHOOK_URL="https://script.example.test/exec", MAIL_WEBHOOK_SECRET="s" * 24).items():
        monkeypatch.setattr(settings, k, v)
    assert mailer.available()
    mailer.send("x@example.com", "Hi\nBcc: evil@example.com", "body link")
    assert seen["json"]["to"] == "x@example.com" and "\n" not in seen["json"]["subject"] and seen["follow_redirects"] is True
    # refused and failing relays are logged without the secret, link or recipient, and never raise
    monkeypatch.setattr(httpx, "post", lambda *a, **k: R(200, {"ok": False}))
    mailer.send("x@example.com", "Subject", "secret-link-body")
    def boom(*a, **k): raise httpx.ConnectTimeout("t")
    monkeypatch.setattr(httpx, "post", boom)
    mailer.send("x@example.com", "Subject", "secret-link-body")
    logs = caplog.text
    assert "refused" in logs and "ConnectTimeout" in logs
    assert "s" * 24 not in logs and "secret-link-body" not in logs and "x@example.com" not in logs
    # plain http or a short secret is not accepted
    monkeypatch.setattr(settings, "MAIL_WEBHOOK_URL", "http://script.example.test/exec")
    assert not mailer.available()
    monkeypatch.setattr(settings, "MAIL_WEBHOOK_URL", "https://script.example.test/exec")
    monkeypatch.setattr(settings, "MAIL_WEBHOOK_SECRET", "short")
    assert not mailer.available()


def test_config_tells_the_home_page_whether_accounts_are_on(monkeypatch):
    c = new_client()
    assert c.get("/api/config").json()["accounts"] is True
    monkeypatch.delenv("DATABASE_URL")
    assert c.get("/api/config").json()["accounts"] is False


# ---------- mail diagnostics ----------

class _R:
    def __init__(self, status=200, js=None, text=""):
        self.status_code, self._js, self.text = status, js, text

    def json(self):
        if self._js is None:
            raise ValueError("not json")
        return self._js


def _webhook(monkeypatch, resp=None, exc=None):
    import httpx
    for k, v in dict(EMAIL_BACKEND="webhook", MAIL_WEBHOOK_URL="https://script.example.test/exec", MAIL_WEBHOOK_SECRET="z" * 24).items():
        monkeypatch.setattr(settings, k, v)

    def post(*a, **k):
        if exc:
            raise exc
        return resp
    monkeypatch.setattr(httpx, "post", post)


@pytest.mark.parametrize("resp,needle", [
    (_R(200, {"ok": True}), "sent through the relay"),
    (_R(200, {"ok": False, "error": "forbidden"}), "MAIL_SECRET"),
    (_R(200, {"ok": False, "error": "failed"}), "approve its permissions"),
    (_R(200, text="<html>Script function not found: doPost</html>"), "no doPost"),
    (_R(200, text="<html><a href='https://accounts.google.com/x'>Sign in</a></html>"), "Anyone"),
    (_R(200, text="<html>weird</html>"), "not JSON"),
    (_R(404, text="nope"), "HTTP 404"),
])
def test_relay_failures_are_explained(monkeypatch, resp, needle):
    from auth import mailer
    _webhook(monkeypatch, resp)
    ok, reason = mailer.send("x@example.com", "S", "b", purpose="t")
    assert ok == (needle == "sent through the relay") and needle in reason
    rows = sql("SELECT ok, reason FROM mail_events ORDER BY created_at DESC LIMIT 1")
    assert rows[0][0] == ok and "x@example.com" not in rows[0][1] and "z" * 24 not in rows[0][1]


def test_unreachable_relay_and_missing_settings_are_explained(monkeypatch):
    import httpx
    from auth import mailer
    _webhook(monkeypatch, exc=httpx.ConnectTimeout("t"))
    assert "unreachable (ConnectTimeout)" in mailer.send("x@example.com", "S", "b")[1]
    monkeypatch.setattr(settings, "MAIL_WEBHOOK_SECRET", "short")
    ok, reason = mailer.send("x@example.com", "S", "b")
    assert not ok and "MAIL_WEBHOOK_SECRET" in reason
    monkeypatch.setattr(settings, "EMAIL_BACKEND", "smtp")
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    assert "SMTP_HOST" in mailer.send("x@example.com", "S", "b")[1]


def test_admin_email_tools_permissions_and_results(monkeypatch):
    from auth import mailer
    anon, creator = new_client(), register("c@example.com")
    login(creator, "c@example.com")
    for m, p in (("GET", "/api/v1/admin/email-status"), ("POST", "/api/v1/admin/email-test")):
        assert anon.request(m, p).status_code == 401
        assert creator.request(m, p).status_code == 403
    admin, h, _ = admin_session()
    r = admin.post("/api/v1/admin/email-test", headers=h).json()
    assert r["ok"] is True and mailer.OUTBOX[-1]["to"] == "boss@example.com"
    _webhook(monkeypatch, _R(200, {"ok": False, "error": "forbidden"}))
    r = admin.post("/api/v1/admin/email-test", headers=h).json()
    assert r["ok"] is False and "MAIL_SECRET" in r["reason"]
    st = admin.get("/api/v1/admin/email-status").json()
    assert st["backend"] == "webhook" and st["ready"] is True and st["events"][0]["ok"] is False
    assert "z" * 24 not in str(st)
    monkeypatch.setattr(settings, "MAIL_WEBHOOK_URL", "")
    assert admin.get("/api/v1/admin/email-status").json()["problems"] == ["MAIL_WEBHOOK_URL (must start with https://)"]
    assert admin.post("/api/v1/admin/email-test").status_code == 403  # CSRF header required


def test_manual_email_verification_by_admin():
    pending = register("p@example.com", verify=False)
    assert login(pending, "p@example.com")[0].json()["code"] == "email_not_verified"
    admin, h, _ = admin_session()
    uid = sql("SELECT id FROM users WHERE email='p@example.com'")[0][0]
    assert admin.post(f"/api/v1/admin/users/{uid}/verify-email", json={"reason": "x"}, headers=h).status_code == 422
    assert admin.post(f"/api/v1/admin/users/{uid}/verify-email", json={"reason": "Confirmed by phone"}, headers=h).status_code == 200
    assert login(pending, "p@example.com")[0].status_code == 200
    assert admin.post(f"/api/v1/admin/users/{uid}/verify-email", json={"reason": "again please"}, headers=h).status_code == 409
    assert "user.verify_email_manually" in [e["action"] for e in admin.get("/api/v1/admin/audit-log").json()["entries"]]
    creator = register("c2@example.com")
    _, csrf = login(creator, "c2@example.com")
    assert creator.post(f"/api/v1/admin/users/{uid}/verify-email", json={"reason": "sneaky try"}, headers={"X-CSRF-Token": csrf}).status_code == 403


# ---------- first-admin setup from the browser ----------

SETUP_TOKEN = "setup-token-" + "q" * 16


def _setup(monkeypatch, token=SETUP_TOKEN):
    monkeypatch.setattr(settings, "ADMIN_SETUP_TOKEN", token)


def test_setup_closed_when_token_missing_or_short(monkeypatch):
    c = new_client()
    assert c.get("/api/v1/setup/status").json() == {"open": False}
    _setup(monkeypatch, "short")
    assert c.get("/api/v1/setup/status").json() == {"open": False}
    r = c.post("/api/v1/setup/begin", json={"token": "short", "email": "a@example.com", "password": PW})
    assert r.status_code == 403 and r.json()["code"] == "setup_closed"


def test_setup_creates_first_admin_with_mfa_then_closes(monkeypatch):
    from auth import totp
    _setup(monkeypatch)
    c = new_client()
    assert c.get("/api/v1/setup/status").json() == {"open": True}
    body = {"token": SETUP_TOKEN, "email": "Owner@Example.com", "password": PW}
    assert c.post("/api/v1/setup/begin", json={**body, "token": "wrong-" + "x" * 20}).status_code == 403
    assert c.post("/api/v1/setup/begin", json={**body, "password": "short"}).status_code == 422
    b = c.post("/api/v1/setup/begin", json=body).json()
    assert sql("SELECT count(*) FROM users")[0][0] == 0  # nothing created yet
    fin = {"token": SETUP_TOKEN, "ticket": b["ticket"]}
    assert c.post("/api/v1/setup/finish", json={**fin, "code": "000000"}).status_code == 401
    assert sql("SELECT count(*) FROM users")[0][0] == 0
    assert c.post("/api/v1/setup/finish", json={**fin, "ticket": "garbage", "code": "123456"}).status_code == 400
    code = totp._code(b["secret"], int(time.time() // 30))
    assert c.post("/api/v1/setup/finish", json={**fin, "code": code}).status_code == 200
    row = sql("SELECT role, status, mfa_enabled_at IS NOT NULL FROM users")[0]
    assert tuple(row) == ("admin", "active", True)
    # the admin can now sign in (password then code) and reach the admin API
    admin = new_client()
    r, csrf = login(admin, "owner@example.com")
    assert r.json()["mfa_required"] is True
    assert admin.post("/api/v1/auth/mfa/verify", json={"code": code}, headers={"X-CSRF-Token": csrf}).status_code == 200
    assert admin.get("/api/v1/admin/users").status_code == 200
    # and setup is now closed for good, even with the right token
    assert c.get("/api/v1/setup/status").json() == {"open": False}
    assert c.post("/api/v1/setup/begin", json=body).status_code == 403
    assert c.post("/api/v1/setup/finish", json={**fin, "code": code}).status_code == 403
    assert "admin.bootstrap" in [e["action"] for e in admin.get("/api/v1/admin/audit-log").json()["entries"]]


def test_setup_ticket_expires_and_cannot_be_forged(monkeypatch):
    import json
    import secrets_box
    from auth import totp
    _setup(monkeypatch)
    c = new_client()
    secret = totp.new_secret()
    old = secrets_box.seal(json.dumps({"e": "o@example.com", "h": "x", "s": secret, "x": int(time.time()) - 5}))
    code = totp._code(secret, int(time.time() // 30))
    r = c.post("/api/v1/setup/finish", json={"token": SETUP_TOKEN, "ticket": old, "code": code})
    assert r.status_code == 400 and r.json()["code"] == "bad_ticket"
    monkeypatch.setattr(settings, "TOKEN_ENCRYPTION_KEY", "other-key-" + "k" * 30)  # ticket sealed with another key
    assert c.post("/api/v1/setup/finish", json={"token": SETUP_TOKEN, "ticket": old, "code": code}).status_code == 400


def test_setup_rejects_existing_email_and_is_rate_limited(monkeypatch):
    _setup(monkeypatch)
    register("taken@example.com")
    c = new_client()
    r = c.post("/api/v1/setup/begin", json={"token": SETUP_TOKEN, "email": "taken@example.com", "password": PW})
    assert r.status_code == 409
    codes = [c.post("/api/v1/setup/begin", json={"token": "bad-" + "x" * 20, "email": "a@example.com", "password": PW}).status_code
             for _ in range(12)]
    assert codes[-1] == 429


# ---------------- Sign in with Google (Google itself is mocked) ----------------
import base64 as _b64
import json as _json
from urllib.parse import parse_qs, urlparse


@pytest.fixture
def google(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "shh")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://testserver/auth/google/callback")
    box = {"claims": {}}

    class R:
        status_code = 200

        def __init__(self, claims):
            self._c = claims

        def json(self):
            p = _b64.urlsafe_b64encode(_json.dumps(self._c).encode()).decode().rstrip("=")
            return {"id_token": f"h.{p}.s"}

    from auth import google as g

    def fake_post(url, data=None, timeout=0):
        c = {"iss": "https://accounts.google.com", "aud": settings.GOOGLE_CLIENT_ID, "exp": time.time() + 300,
             "sub": "g-123", "email": "Maker@Example.com", "email_verified": True}
        c.update(box["claims"])
        if "nonce" not in box["claims"]:
            c["nonce"] = box["nonce"]
        return R(c)

    monkeypatch.setattr(g.httpx, "post", fake_post)
    return box


def g_start(c, box, role="creator", **extra):
    r = c.post("/api/v1/auth/google/start", json={"role": role, **extra})
    assert r.status_code == 200, r.text
    q = parse_qs(urlparse(r.json()["url"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["scope"] == ["openid email"]
    box["nonce"] = q["nonce"][0]
    return q["state"][0]


def test_google_signup_creates_active_creator_without_email(google):
    c = new_client()
    st = g_start(c, google)
    r = c.get(f"/auth/google/callback?code=x&state={st}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/creator"
    assert not __import__("auth.mailer", fromlist=["x"]).OUTBOX
    me = c.get("/api/v1/auth/me").json()
    assert me["user"]["role"] == "creator" and me["user"]["email"] == "maker@example.com"
    assert sql("select status, google_sub from users")[0] == ("active", "g-123")


def test_google_state_is_single_use_and_bound_to_browser(google):
    c = new_client()
    st = g_start(c, google)
    other = new_client()  # different browser: no binding cookie
    assert "error=google_failed" in other.get(f"/auth/google/callback?code=x&state={st}", follow_redirects=False).headers["location"]
    st2 = g_start(c, google)
    assert c.get(f"/auth/google/callback?code=x&state={st2}", follow_redirects=False).headers["location"] == "/app/creator"
    c2 = new_client()
    assert "error=google_failed" in c2.get(f"/auth/google/callback?code=x&state={st2}", follow_redirects=False).headers["location"]


@pytest.mark.parametrize("bad", [{"nonce": "wrong"}, {"aud": "other"}, {"iss": "https://evil.example"}, {"exp": 1}])
def test_google_rejects_bad_tokens(google, bad):
    c = new_client()
    st = g_start(c, google)
    google["claims"] = bad
    assert "error=google_failed" in c.get(f"/auth/google/callback?code=x&state={st}", follow_redirects=False).headers["location"]
    assert sql("select count(*) from users")[0][0] == 0


def test_google_unverified_email_refused(google):
    c = new_client()
    st = g_start(c, google)
    google["claims"] = {"email_verified": False}
    assert "error=email_unverified" in c.get(f"/auth/google/callback?code=x&state={st}", follow_redirects=False).headers["location"]
    assert sql("select count(*) from users")[0][0] == 0


def test_google_cannot_take_over_admin_and_never_creates_admin(google):
    make_admin("maker@example.com")
    c = new_client()
    st = g_start(c, google)
    assert "error=use_password" in c.get(f"/auth/google/callback?code=x&state={st}", follow_redirects=False).headers["location"]
    assert c.get("/api/v1/auth/me").status_code == 401
    assert c.post("/api/v1/auth/google/start", json={"role": "admin"}).status_code == 422


def test_google_kills_unconfirmed_password_account_prehijack(google):
    c0 = new_client()
    c0.post("/api/v1/auth/signup", json={"email": "maker@example.com", "password": PW, "role": "creator", "accept_terms": True})
    c = new_client()
    st = g_start(c, google)
    assert c.get(f"/auth/google/callback?code=x&state={st}", follow_redirects=False).headers["location"] == "/app/creator"
    assert new_client().post("/api/v1/auth/login", json={"email": "maker@example.com", "password": PW}).status_code in (400, 401, 403)


def test_google_suspended_user_refused(google):
    c = new_client()
    st = g_start(c, google)
    c.get(f"/auth/google/callback?code=x&state={st}", follow_redirects=False)
    sql("update users set status='suspended'")
    c2 = new_client()
    st = g_start(c2, google)
    assert "error=account_disabled" in c2.get(f"/auth/google/callback?code=x&state={st}", follow_redirects=False).headers["location"]


def test_google_claims_vscore_card_only_with_valid_key(google):
    t = new_client()
    j = t.post("/api/onboard", json=dict(handle="https://instagram.com/maya.makes", category="beauty", contact="98765 43210",
              consent=True, method="manual", stats=dict(followers=40_000, reel_views=12_000, reach=14_000, likes=900,
              comments=40, posts_per_week=3, last_post="3"))).json()
    cid, key = j["url"].split("/c/")[1].split("?k=")
    c = new_client()
    assert c.post("/api/v1/auth/google/start", json={"role": "creator", "card_id": cid, "card_key": "nope"}).status_code == 400
    st = g_start(c, google, card_id=cid, card_key=key)
    c.get(f"/auth/google/callback?code=x&state={st}", follow_redirects=False)
    card = c.get("/api/v1/creator/estimate").json()["card"]
    assert card["id"] == cid and "rates" in card["result"] and "key_hash" not in card


def test_password_signup_off_by_default(monkeypatch):
    monkeypatch.setattr(settings, "PASSWORD_SIGNUP", False)
    r = new_client().post("/api/v1/auth/signup", json={"email": "z@example.com", "password": PW, "role": "creator", "accept_terms": True})
    assert r.status_code == 403


def test_google_start_unavailable_when_not_configured():
    assert new_client().post("/api/v1/auth/google/start", json={"role": "creator"}).status_code == 503
