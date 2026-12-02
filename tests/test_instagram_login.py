"""Instagram API with Instagram Login, against a fake graph.instagram.com that follows the documented shapes."""
import json
import logging
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

os.environ["DATABASE_PATH"] = str(Path(tempfile.mkdtemp()) / "ig.db")
os.environ["ADMIN_KEY"] = "adm"
os.environ.pop("IG_LOGIN_APP_ID", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest
from fastapi.testclient import TestClient

import db
import igsync
import instagram as ig
import secrets_box
import settings

REAL = httpx.AsyncClient
ALLOWED_HOSTS = {"api.instagram.com", "graph.instagram.com"}   # nothing may ever talk to Facebook
BASE_VALUES = {"reach": 1000, "views": 3000, "accounts_engaged": 200, "total_interactions": 300,
               "likes": 250, "comments": 20, "shares": 15, "saves": 30}


def day_value(metric: str, d: date) -> int:
    return BASE_VALUES[metric] + d.toordinal() % 7


class FakeIG:
    """Behaves like the parts of Instagram we use. Flip attributes to simulate failures."""
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.followers = 52_000
        self.username = "Real.Creator"
        self.valid_tokens = {"LONG", "LONG2"}
        self.token_dead = False         # Instagram says the token is expired/revoked (code 190)
        self.rate_limited = False       # Instagram says slow down (code 80002)
        self.fail_metrics: set[str] = set()  # metrics Instagram rejects for this account
        self.empty_after_days = None    # account days older than this return an empty data set
        self.exchange_fails = False
        self.media_n = 12
        self.refresh_fails_with_190 = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        u = request.url
        assert u.host in ALLOWED_HOSTS, f"call to {u.host}"
        params = dict(u.params)
        if request.method == "POST":
            params.update(dict(p.split("=", 1) for p in request.content.decode().split("&")))
        self.calls.append((request.method, u.path, params))
        if u.host == "api.instagram.com":
            if self.exchange_fails or params.get("code") != "GOODCODE":
                return httpx.Response(400, json={"error_type": "OAuthException", "code": 400,
                                                 "error_message": "Matching code was not found or was already used"})
            return httpx.Response(200, json={"data": [{"access_token": "SHORT", "user_id": "1784",
                                                       "permissions": "instagram_business_basic,instagram_business_manage_insights"}]})
        path = u.path
        if path == "/access_token":
            assert params["grant_type"] == "ig_exchange_token" and params["client_secret"] == "igsecret"
            if params["access_token"] != "SHORT":
                return self.err(190, "Invalid OAuth access token", "OAuthException")
            return httpx.Response(200, json={"access_token": "LONG", "token_type": "bearer", "expires_in": 5183944})
        if path == "/refresh_access_token":
            assert params["grant_type"] == "ig_refresh_token"
            if self.refresh_fails_with_190 or params["access_token"] not in self.valid_tokens:
                return self.err(190, "Error validating access token", "OAuthException")
            return httpx.Response(200, json={"access_token": "LONG2", "token_type": "bearer", "expires_in": 5183944})
        if params.get("access_token") not in self.valid_tokens or self.token_dead:
            return self.err(190, "Error validating access token: Session has expired", "OAuthException")
        if self.rate_limited:
            return self.err(80002, "There have been too many calls to this Instagram account", "OAuthException")
        assert path.startswith(f"/{settings.IG_API_VERSION}/"), path
        path = path[len(settings.IG_API_VERSION) + 1:]
        if path == "/me":
            return httpx.Response(200, json={"user_id": "1784", "id": "scoped-9", "username": self.username,
                                             "account_type": "MEDIA_CREATOR", "followers_count": self.followers,
                                             "follows_count": 300, "media_count": 140})
        if path == "/1784/media":
            now = datetime.now(timezone.utc)
            data = [{"id": f"m{i}", "timestamp": (now - timedelta(days=2 * i + 1)).strftime("%Y-%m-%dT%H:%M:%S+0000"),
                     "media_type": "VIDEO" if i % 3 else "IMAGE", "media_product_type": "REELS" if i % 3 else "FEED",
                     "like_count": 800, "comments_count": 30, "permalink": f"https://www.instagram.com/p/x{i}/"}
                    for i in range(self.media_n)]
            return httpx.Response(200, json={"data": data})
        if path == "/1784/insights":
            return self.account_insights(params)
        if path.endswith("/insights"):
            metrics = params["metric"].split(",")
            if self.fail_metrics & set(metrics):
                return self.err(100, "(#100) The following metrics are not supported: " + ",".join(self.fail_metrics & set(metrics)))
            vals = {"views": 18_000, "reach": 14_000, "likes": 900, "comments": 35, "shares": 60, "saved": 120,
                    "total_interactions": 1_115, "ig_reels_avg_watch_time": 6_500, "ig_reels_video_view_total_time": 9_000_000}
            return httpx.Response(200, json={"data": [{"name": m, "period": "lifetime", "values": [{"value": vals[m]}]} for m in metrics]})
        return httpx.Response(404, json={"error": {"message": "unexpected " + path, "code": 100}})

    def account_insights(self, p):
        if p["metric"] == "follower_demographics":
            assert p["timeframe"] == "this_month" and p["metric_type"] == "total_value"
            b = p["breakdown"]
            vals = {"gender": [("F", 600), ("M", 380)], "age": [("18-24", 400), ("25-34", 500)], "country": [("IN", 800), ("US", 90)],
                    "city": [("Mumbai", 200)]}[b]
            res = [{"dimension_values": [v[0]], "value": v[1]} for v in vals]
            return httpx.Response(200, json={"data": [{"name": "follower_demographics", "total_value": {
                "breakdowns": [{"dimension_keys": [b], "results": res}]}}]})
        assert p["period"] == "day" and p["metric_type"] == "total_value"
        d = datetime.fromtimestamp(int(p["since"]), tz=timezone.utc).date()
        if self.empty_after_days is not None and (date.today() - d).days > self.empty_after_days:
            return httpx.Response(200, json={"data": []})  # Instagram returns an empty set, not zeros
        metrics = p["metric"].split(",")
        if self.fail_metrics & set(metrics):
            return self.err(100, "(#100) unsupported metric")
        return httpx.Response(200, json={"data": [{"name": m, "period": "day", "total_value": {"value": day_value(m, d)}} for m in metrics]})

    @staticmethod
    def err(code, msg, typ="GraphMethodException"):
        return httpx.Response(400, json={"error": {"message": msg, "type": typ, "code": code}})


@pytest.fixture(autouse=True)
def clean_slate():
    """Each test starts with an empty database and fresh per-IP rate-limit counters."""
    __import__("app")._hits.clear()
    con = sqlite3.connect(settings.DATABASE_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(db.SCHEMA)
    for t in [r["name"] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]:
        con.execute(f"DELETE FROM {t}")
    con.commit(); con.close()


@pytest.fixture
def fake(monkeypatch):
    f = FakeIG()
    monkeypatch.setattr(settings, "IG_LOGIN_APP_ID", "777")
    monkeypatch.setattr(settings, "IG_LOGIN_APP_SECRET", "igsecret")
    monkeypatch.setattr(settings, "LIVE", True)
    monkeypatch.setattr(settings, "TOKEN_ENCRYPTION_KEY", "k" * 40)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: REAL(transport=httpx.MockTransport(f), **kw))
    return f


def app_client():
    return TestClient(__import__("app").app, follow_redirects=False)


def start(c, handle="whoever", category="fashion"):
    r = c.post("/api/onboard", json={"handle": handle, "category": category, "consent": True, "method": "instagram"})
    assert r.status_code == 200, r.text
    return r.json()["url"]


def connect(c, handle="whoever"):
    state = httpx.URL(start(c, handle)).params["state"]
    r = c.get("/auth/instagram/callback", params={"code": "GOODCODE#_", "state": state})
    assert r.headers["location"].startswith("/c/"), r.headers["location"]
    cid, key = r.headers["location"][3:].split("?k=")
    return cid, key


def H(key):
    return {"X-Creator-Key": key}


def raw_rows(table):
    con = sqlite3.connect(settings.DATABASE_PATH)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(f"SELECT * FROM {table}")]
    finally:
        con.close()


# ---------------------------------------------------------------- authorization

def test_authorization_url_is_instagram_login_only(fake):
    url = start(app_client())
    assert url.startswith("https://www.instagram.com/oauth/authorize?")
    q = httpx.URL(url).params
    assert q["client_id"] == "777" and q["response_type"] == "code" and q["enable_fb_login"] == "false"
    assert q["scope"] == "instagram_business_basic,instagram_business_manage_insights"
    assert q["redirect_uri"] == settings.REDIRECT_URI and "facebook" not in url


def test_not_configured_without_encryption_key(fake, monkeypatch):
    monkeypatch.setattr(settings, "TOKEN_ENCRYPTION_KEY", "")
    r = app_client().post("/api/onboard", json={"handle": "a.b", "category": "tech", "consent": True, "method": "instagram"})
    assert r.status_code == 503 and r.json()["code"] == "not_configured"


def test_callback_errors(fake, monkeypatch):
    c = app_client()
    state = httpx.URL(start(c)).params["state"]
    assert c.get("/auth/instagram/callback", params={"error": "access_denied", "error_reason": "user_denied"}).headers["location"] == "/?error=denied"
    assert c.get("/auth/instagram/callback", params={"code": "GOODCODE", "state": "forged"}).headers["location"] == "/?error=expired"
    other = app_client()  # a different browser has no state cookie
    assert other.get("/auth/instagram/callback", params={"code": "GOODCODE", "state": state}).headers["location"] == "/?error=expired"
    fake.exchange_fails = True
    assert c.get("/auth/instagram/callback", params={"code": "GOODCODE", "state": state}).headers["location"] == "/?error=ig_failed"
    fake.exchange_fails = False
    state = httpx.URL(start(c)).params["state"]
    fake.media_n = 0
    assert c.get("/auth/instagram/callback", params={"code": "GOODCODE", "state": state}).headers["location"] == "/?error=no_media"
    fake.media_n = 12
    state = httpx.URL(start(c)).params["state"]
    fake.rate_limited = True
    assert c.get("/auth/instagram/callback", params={"code": "GOODCODE", "state": state}).headers["location"] == "/?error=rate_limited"


def test_missing_encryption_key_at_callback_stores_nothing(fake, monkeypatch):
    c = app_client()
    state = httpx.URL(start(c, "nokey.user")).params["state"]
    monkeypatch.setattr(settings, "TOKEN_ENCRYPTION_KEY", "")
    assert c.get("/auth/instagram/callback", params={"code": "GOODCODE", "state": state}).headers["location"] == "/?error=ig_failed"
    assert db.find_by_handle("real.creator") is None or not db.get_ig_token(db.find_by_handle("real.creator")["id"])


# ---------------------------------------------------------------- connect, storage, token handling

def test_connect_stores_everything_and_encrypts_the_token(fake):
    c = app_client()
    cid, key = connect(c)
    methods = [(m, p) for m, p, _ in fake.calls]
    assert ("POST", "/oauth/access_token") in methods and ("GET", "/access_token") in methods  # short -> long-lived
    acct = raw_rows("ig_accounts")[0]
    assert acct["creator_id"] == cid and acct["ig_user_id"] == "1784" and acct["username"] == "real.creator"
    assert acct["token_enc"] and acct["token_enc"] != "LONG" and secrets_box.unseal(acct["token_enc"]) == "LONG"
    assert acct["token_expires_at"] and acct["status"] == "active"
    # the token (long or short) appears nowhere in plaintext, in any table
    con = sqlite3.connect(settings.DATABASE_PATH)
    dump = "\n".join(con.iterdump())
    con.close()
    assert "LONG" not in dump and "SHORT" not in dump
    assert len(raw_rows("ig_media")) == 12 and raw_rows("ig_media_insights")
    days = raw_rows("ig_account_insights")
    assert len({r["day"] for r in days}) == igsync.BACKFILL_DAYS and {r["metric"] for r in days} == set(BASE_VALUES)
    assert {r["breakdown"] for r in raw_rows("ig_demographics")} == {"gender", "age", "country", "city"}
    assert raw_rows("ig_snapshots")  # history starts at the first sync
    cr = db.get_creator(cid, key)
    assert cr["source"] == "instagram" and cr["verified"] == 1


def test_overview_never_exposes_tokens_and_isolates_creators(fake):
    c = app_client()
    cid, key = connect(c)
    r = c.get(f"/api/creators/{cid}/instagram", headers=H(key))
    assert r.status_code == 200
    for needle in ("LONG", "SHORT", "token_enc", "access_token", "igsecret"):
        assert needle not in r.text
    body = r.json()
    assert body["connected"] and body["account"]["username"] == "real.creator" and body["account"]["followers"] == 52_000
    assert body["account"]["token_expires_at"] and len(body["media"]) > 0
    # the main creator JSON carries only a connected flag
    main = c.get(f"/api/creators/{cid}", params={"k": key}).text
    assert "LONG" not in main and '"ig"' in main
    # no key, wrong key, key in the URL: all refused
    assert c.get(f"/api/creators/{cid}/instagram").status_code == 404
    assert c.get(f"/api/creators/{cid}/instagram", headers=H("wrong")).status_code == 404
    assert c.get(f"/api/creators/{cid}/instagram", params={"k": key}).status_code == 404
    # another creator cannot see, refresh or disconnect this one
    other = c.post("/api/onboard", json={"handle": "other.person", "category": "food", "consent": True, "method": "manual",
                                         "stats": dict(followers=5000, reel_views=1500, likes=100, comments=5, posts_per_week=2, last_post="7")}).json()["url"]
    ocid, okey = other.split("/c/")[1].split("?k=")
    assert c.get(f"/api/creators/{cid}/instagram", headers=H(okey)).status_code == 404
    assert c.post(f"/api/creators/{cid}/instagram/sync", headers=H(okey)).status_code == 404
    assert c.delete(f"/api/creators/{cid}/instagram", headers=H(okey)).status_code == 404
    assert c.get(f"/api/creators/{ocid}/instagram", headers=H(okey)).json() == {"connected": False}
    assert db.get_ig_account(cid) is not None


def test_date_range_totals_and_period_comparison(fake):
    c = app_client()
    cid, key = connect(c)
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=6)
    r = c.get(f"/api/creators/{cid}/instagram", params={"from": start.isoformat(), "to": end.isoformat()}, headers=H(key)).json()
    assert r["range"]["days"] == 7 and r["range"]["prev_to"] == (start - timedelta(days=1)).isoformat()
    want = sum(day_value("reach", start + timedelta(days=i)) for i in range(7))
    prev_start = start - timedelta(days=7)
    prev = sum(day_value("reach", prev_start + timedelta(days=i)) for i in range(7))
    m = r["metrics"]["reach"]
    assert m["total"] == want and m["days_with_data"] == 7 and m["prev_total"] == prev
    assert m["change"] == pytest.approx(round((want / 7 - prev / 7) / (prev / 7), 4))
    assert [d["day"] for d in r["daily"]] == [(start + timedelta(days=i)).isoformat() for i in range(7)]
    # media are filtered by posting date
    inside = c.get(f"/api/creators/{cid}/instagram", params={"from": (end - timedelta(days=3)).isoformat(), "to": end.isoformat()}, headers=H(key)).json()
    assert 0 < len(inside["media"]) < 12
    # garbage and reversed ranges fall back to the default 28 days
    for q in ({"from": "nope", "to": "2020-01-01"}, {"from": end.isoformat(), "to": start.isoformat()}):
        assert c.get(f"/api/creators/{cid}/instagram", params=q, headers=H(key)).json()["range"]["days"] == 28


def test_missing_metrics_are_null_never_zero(fake):
    fake.fail_metrics = {"ig_reels_avg_watch_time", "shares"}
    fake.empty_after_days = 10
    c = app_client()
    cid, key = connect(c)
    r = c.get(f"/api/creators/{cid}/instagram", headers=H(key)).json()
    reels = [m for m in r["media"] if m["kind"] == "reel"]
    assert reels and all(m["avg_watch_ms"] is None and m["shares"] is None for m in reels)
    assert all(m["likes"] == 900 and m["views"] == 18_000 for m in reels)        # the rest still came through
    assert {"ig_reels_avg_watch_time", "shares"} <= set(r["unavailable"]["reel"])  # and we say what is missing
    assert "shares" in r["unavailable"]["account"] and "shares" not in {x["metric"] for x in raw_rows("ig_account_insights")}
    # days Instagram had nothing for have no rows at all, and coverage says so
    assert r["metrics"]["reach"]["days_with_data"] < r["range"]["days"] == 28
    assert all("reach" in d for d in r["daily"])
    assert not any(row["value"] == 0 for row in raw_rows("ig_account_insights"))


def test_demographics_need_100_followers(fake):
    fake.followers = 80
    c = app_client()
    cid, key = connect(c)
    r = c.get(f"/api/creators/{cid}/instagram", headers=H(key)).json()
    assert r["demographics"] == {} and "100+ followers" in r["unavailable"]["demographics_note"]
    assert not any(p.get("metric") == "follower_demographics" for _, _, p in fake.calls)


# ---------------------------------------------------------------- refresh, expiry, tokens

def age_sync(cid):
    con = sqlite3.connect(settings.DATABASE_PATH)
    con.execute("UPDATE ig_accounts SET last_synced_at=? WHERE creator_id=?", ("2020-01-01T00:00:00+00:00", cid))
    con.commit(); con.close()


def test_manual_sync_updates_data_and_is_throttled(fake):
    c = app_client()
    cid, key = connect(c)
    r = c.post(f"/api/creators/{cid}/instagram/sync", headers=H(key))
    assert r.status_code == 429 and r.json()["code"] == "too_soon"          # just synced at connect
    age_sync(cid)
    fake.followers = 53_500
    r = c.post(f"/api/creators/{cid}/instagram/sync", headers=H(key))
    assert r.status_code == 200 and r.json()["ok"]
    body = c.get(f"/api/creators/{cid}/instagram", headers=H(key)).json()
    assert body["account"]["followers"] == 53_500
    assert len(body["history"]) == 1 and body["history"][0]["followers_count"] == 53_500  # one snapshot per day, overwritten
    assert len(raw_rows("ig_media")) == 12                                    # upserted, not duplicated
    assert c.get(f"/api/creators/{cid}", params={"k": key}).json()["result"]["followers"] == 53_500  # score card re-scored


def test_history_keeps_one_snapshot_per_day(fake):
    c = app_client()
    cid, key = connect(c)
    con = sqlite3.connect(settings.DATABASE_PATH)
    con.execute("INSERT INTO ig_snapshots (creator_id, scope, ref, captured_at, data_json) VALUES (?,?,?,?,?)",
                (cid, "account", "", "2026-01-01T00:00:00+00:00", json.dumps({"followers_count": 40_000, "media_count": 100})))
    con.commit(); con.close()
    hist = c.get(f"/api/creators/{cid}/instagram", headers=H(key)).json()["history"]
    assert [h["followers_count"] for h in hist] == [40_000, 52_000]


def test_expired_token_marks_reauth_and_reconnect_recovers(fake):
    c = app_client()
    cid, key = connect(c)
    age_sync(cid)
    fake.token_dead = True
    r = c.post(f"/api/creators/{cid}/instagram/sync", headers=H(key))
    assert r.status_code == 401 and r.json()["code"] == "reauth_required"
    assert c.get(f"/api/creators/{cid}/instagram", headers=H(key)).json()["account"]["status"] == "reauth_required"
    n = len(fake.calls)
    assert c.post(f"/api/creators/{cid}/instagram/sync", headers=H(key)).status_code == 401
    assert len(fake.calls) == n                                               # no pointless calls with a dead token
    fake.token_dead = False
    cid2, key2 = connect(c)                                                   # the creator reconnects
    assert cid2 == cid and c.get(f"/api/creators/{cid}/instagram", headers=H(key2)).json()["account"]["status"] == "active"


def test_rate_limit_is_reported_not_treated_as_expiry(fake):
    c = app_client()
    cid, key = connect(c)
    age_sync(cid)
    fake.rate_limited = True
    r = c.post(f"/api/creators/{cid}/instagram/sync", headers=H(key))
    assert r.status_code == 429 and r.json()["code"] == "rate_limited"
    assert db.get_ig_account(cid)["status"] == "active"


def set_token_dates(cid, expires_in_days, refreshed_days_ago):
    now = datetime.now(timezone.utc)
    con = sqlite3.connect(settings.DATABASE_PATH)
    con.execute("UPDATE ig_accounts SET token_expires_at=?, token_refreshed_at=? WHERE creator_id=?",
                ((now + timedelta(days=expires_in_days)).isoformat(), (now - timedelta(days=refreshed_days_ago)).isoformat(), cid))
    con.commit(); con.close()


def test_token_refresh_rules(fake):
    c = app_client()
    cid, key = connect(c)
    refreshes = lambda: [1 for _, p, _ in fake.calls if p == "/refresh_access_token"]
    age_sync(cid); set_token_dates(cid, expires_in_days=50, refreshed_days_ago=10)   # plenty of life left
    assert c.post(f"/api/creators/{cid}/instagram/sync", headers=H(key)).status_code == 200 and not refreshes()
    age_sync(cid); set_token_dates(cid, expires_in_days=5, refreshed_days_ago=0)     # expiring, but under 24h old
    c.post(f"/api/creators/{cid}/instagram/sync", headers=H(key)); assert not refreshes()
    age_sync(cid); set_token_dates(cid, expires_in_days=5, refreshed_days_ago=3)     # expiring and old enough
    assert c.post(f"/api/creators/{cid}/instagram/sync", headers=H(key)).status_code == 200 and len(refreshes()) == 1
    assert db.get_ig_token(cid) == "LONG2"
    exp = datetime.fromisoformat(db.get_ig_account(cid)["token_expires_at"])
    assert exp > datetime.now(timezone.utc) + timedelta(days=55)


def test_scheduled_refresh_endpoint(fake):
    c = app_client()
    cid, key = connect(c)
    assert c.post("/api/admin/instagram/refresh-tokens").status_code == 401
    set_token_dates(cid, expires_in_days=4, refreshed_days_ago=5)
    r = c.post("/api/admin/instagram/refresh-tokens", headers={"X-Admin-Key": "adm"})
    assert r.json() == {"refreshed": 1, "failed": 0, "skipped": 0} and db.get_ig_token(cid) == "LONG2"
    set_token_dates(cid, expires_in_days=4, refreshed_days_ago=5)
    fake.refresh_fails_with_190 = True                                         # Instagram says the token is dead
    r = c.post("/api/admin/instagram/refresh-tokens", headers={"X-Admin-Key": "adm"})
    assert r.json()["failed"] == 1 and db.get_ig_account(cid)["status"] == "reauth_required"


# ---------------------------------------------------------------- disconnect, deletion, logs

def test_disconnect_removes_tokens_and_data_but_keeps_the_card(fake):
    c = app_client()
    cid, key = connect(c)
    assert c.delete(f"/api/creators/{cid}/instagram", headers=H(key)).json() == {"disconnected": True}
    for t in ("ig_accounts", "ig_media", "ig_media_insights", "ig_account_insights", "ig_demographics", "ig_snapshots"):
        assert raw_rows(t) == [], t
    assert db.get_ig_token(cid) is None
    assert c.get(f"/api/creators/{cid}/instagram", headers=H(key)).json() == {"connected": False}
    d = c.get(f"/api/creators/{cid}", params={"k": key}).json()
    assert d["source"] == "self_reported" and d["verified"] is False and d["ig"]["connected"] is False


def test_deleting_the_creator_deletes_instagram_data(fake):
    c = app_client()
    cid, key = connect(c)
    assert c.delete(f"/api/creators/{cid}", params={"k": key}).json() == {"deleted": True}
    for t in ("ig_accounts", "ig_media", "ig_media_insights", "ig_account_insights", "ig_demographics", "ig_snapshots"):
        assert raw_rows(t) == [], t


def test_tokens_never_reach_logs(fake, caplog):
    caplog.set_level(logging.DEBUG)
    c = app_client()
    cid, key = connect(c)
    age_sync(cid)
    fake.token_dead = True
    c.post(f"/api/creators/{cid}/instagram/sync", headers=H(key))
    fake.token_dead = False
    state = httpx.URL(start(c)).params["state"]
    fake.exchange_fails = True
    c.get("/auth/instagram/callback", params={"code": "GOODCODE", "state": state})
    for needle in ("LONG", "SHORT", "igsecret", "access_token="):
        assert needle not in caplog.text, needle


def test_metric_lists_match_the_documented_reference():
    assert "ig_reels_avg_watch_time" in ig.REEL_METRICS and "ig_reels_avg_watch_time" not in ig.FEED_METRICS
    assert "impressions" not in ig.ACCOUNT_METRICS + ig.REEL_METRICS + ig.FEED_METRICS  # deprecated by Meta
    assert not any(m.startswith("total_") and m in ("total_likes", "total_views", "total_comments") for m in ig.REEL_METRICS)  # Facebook Login only
