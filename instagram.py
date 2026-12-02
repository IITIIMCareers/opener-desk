"""Instagram API with Instagram Login (graph.instagram.com). No Facebook Login, no Facebook Page.

Docs: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login
Nothing here scrapes Instagram. Access tokens are never logged: error messages carry codes and Instagram's own
error text only, never request URLs (which contain the token as a query parameter).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlencode, urlparse

import httpx

import settings
from scoring import Post

logging.getLogger("httpx").setLevel(logging.WARNING)  # request URLs contain access tokens
log = logging.getLogger("cadre.instagram")

GRAPH = f"https://graph.instagram.com/{settings.IG_API_VERSION}"
GRAPH_UNVERSIONED = "https://graph.instagram.com"          # access_token and refresh_access_token take no version
AUTHORIZE = "https://www.instagram.com/oauth/authorize"
TOKEN_URL = "https://api.instagram.com/oauth/access_token"
SCOPES = "instagram_business_basic,instagram_business_manage_insights"
HANDLE_RE = re.compile(r"^[a-z0-9._]{1,30}$")
RESERVED = {"p", "reel", "reels", "tv", "explore", "accounts", "direct", "about", "legal",
            "developer", "web", "s", "share", "hashtag", "locations", "challenge"}

# Metric lists per media product type, from the Instagram Media Insights reference. Stories are not synced (their
# insights expire after 24 hours). A metric Instagram refuses for an account is dropped for the rest of that sync
# and reported to the creator as unavailable; it is never replaced by a made-up value.
REEL_METRICS = ["views", "reach", "likes", "comments", "shares", "saved", "total_interactions",
                "ig_reels_avg_watch_time", "ig_reels_video_view_total_time"]
FEED_METRICS = ["views", "reach", "likes", "comments", "shares", "saved", "total_interactions"]
ACCOUNT_METRICS = ["reach", "views", "accounts_engaged", "total_interactions", "likes", "comments", "shares", "saves"]
DEMOGRAPHIC_BREAKDOWNS = ["gender", "age", "country", "city"]
MIN_FOLLOWERS_FOR_DEMOGRAPHICS = 100  # documented minimum for follower_demographics

# Meta's general rate-limit error codes (app, user and Instagram business-use-case limits).
RATE_CODES = {4, 17, 32, 613, 80002}


class IGError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class AuthExpiredError(IGError):
    """Token expired, revoked, or the user removed the app (OAuthException code 190). Reconnecting fixes it."""


class RateLimitedError(IGError):
    """Instagram asked us to slow down. Try again later."""


class NoPageError(IGError):
    """Kept as the 'not a professional account' signal for the callback; no Facebook Page is involved."""


# ------------------------------------------------------------------ handles

def parse_handle(raw: str | None) -> str | None:
    """Accepts @name, name, instagram.com/name, share links with ?igsh=..., instagram.com/_u/name."""
    s = (raw or "").strip()
    if not s or len(s) > 300:
        return None
    if re.search(r"instagram\.com|instagr\.am|^https?://", s, re.I):
        if not re.match(r"^https?://", s, re.I):
            s = "https://" + s
        try:
            u = urlparse(s)
        except ValueError:
            return None
        host = (u.hostname or "").lower()
        if not (host in ("instagram.com", "instagr.am") or host.endswith((".instagram.com", ".instagr.am"))):
            return None
        parts = [p for p in u.path.split("/") if p]
        if not parts:
            return None
        first = parts[0].lower()
        if first in ("_u", "stories") and len(parts) > 1:
            cand = parts[1]
        elif first in RESERVED:
            return None
        else:
            cand = parts[0]
    else:
        cand = s.lstrip("@")
    cand = cand.strip().lower()
    if not HANDLE_RE.match(cand) or cand.startswith(".") or cand.endswith(".") or ".." in cand:
        return None
    return cand


# ------------------------------------------------------------------ OAuth and tokens

def auth_url(state: str) -> str:
    """Instagram's own authorization screen. enable_fb_login=false hides the Facebook option on its login page."""
    return AUTHORIZE + "?" + urlencode({
        "client_id": settings.IG_LOGIN_APP_ID, "redirect_uri": settings.REDIRECT_URI, "response_type": "code",
        "scope": SCOPES, "state": state, "enable_fb_login": "false"})


def _raise_for(body, status: int, where: str) -> None:
    """Turns an Instagram error payload into the right exception. Never includes URLs or tokens."""
    err = body.get("error") if isinstance(body, dict) else None
    err = err if isinstance(err, dict) else {}
    code = err.get("code") if isinstance(err.get("code"), int) else (body.get("code") if isinstance(body, dict) and isinstance(body.get("code"), int) else None)
    msg = err.get("message") or (body.get("error_message") if isinstance(body, dict) else None) or f"HTTP {status}"
    msg = f"{where}: {msg}"[:300]
    if code == 190 or (err.get("type") == "OAuthException" and code == 190):
        raise AuthExpiredError(msg, code)
    if status == 429 or code in RATE_CODES:
        raise RateLimitedError(msg, code)
    raise IGError(msg, code)


async def exchange_code(code: str) -> str:
    """Authorization code -> short-lived token (valid 1 hour)."""
    code = code.split("#")[0]  # Instagram appends '#_' to the redirect; it is not part of the code
    async with httpx.AsyncClient(timeout=20) as c:
        try:
            r = await c.post(TOKEN_URL, data={
                "client_id": settings.IG_LOGIN_APP_ID, "client_secret": settings.IG_LOGIN_APP_SECRET,
                "grant_type": "authorization_code", "redirect_uri": settings.REDIRECT_URI, "code": code})
        except httpx.HTTPError as e:
            raise IGError(f"token exchange network error: {type(e).__name__}")
    try:
        body = r.json()
    except ValueError:
        raise IGError("token exchange returned non-JSON")
    if isinstance(body, dict) and isinstance(body.get("data"), list) and body["data"]:
        body = body["data"][0]  # documented response shape: {"data": [{"access_token", "user_id", "permissions"}]}
    if r.status_code != 200 or not isinstance(body, dict) or not body.get("access_token"):
        _raise_for(body, r.status_code, "token exchange")
        raise IGError("token exchange returned no token")
    return body["access_token"]


async def _token_call(url: str, params: dict, where: str) -> tuple[str, int]:
    async with httpx.AsyncClient(timeout=20) as c:
        try:
            r = await c.get(url, params=params)
        except httpx.HTTPError as e:
            raise IGError(f"{where} network error: {type(e).__name__}")
    try:
        body = r.json()
    except ValueError:
        raise IGError(f"{where} returned non-JSON")
    if r.status_code != 200 or not isinstance(body, dict) or not body.get("access_token"):
        _raise_for(body, r.status_code, where)
        raise IGError(f"{where} returned no token")
    return body["access_token"], int(body.get("expires_in") or 5_184_000)  # 60 days if Instagram omits it


async def extend_token(short_token: str) -> tuple[str, int]:
    """Short-lived token -> long-lived token (60 days). Server-side only: it needs the app secret."""
    return await _token_call(GRAPH_UNVERSIONED + "/access_token", {
        "grant_type": "ig_exchange_token", "client_secret": settings.IG_LOGIN_APP_SECRET,
        "access_token": short_token}, "long-lived token exchange")


async def refresh_token(token: str) -> tuple[str, int]:
    """Long-lived token -> fresh 60 days. Works only if the token is 24h+ old and not yet expired."""
    return await _token_call(GRAPH_UNVERSIONED + "/refresh_access_token", {
        "grant_type": "ig_refresh_token", "access_token": token}, "token refresh")


# ------------------------------------------------------------------ Graph reads

async def _get(c: httpx.AsyncClient, path: str, token: str, params: dict | None = None, *, retries: int = 1) -> dict:
    for attempt in range(retries + 1):
        try:
            r = await c.get(GRAPH + path, params={**(params or {}), "access_token": token})
        except httpx.HTTPError as e:
            raise IGError(f"network error: {type(e).__name__}")
        try:
            body = r.json()
        except ValueError:
            raise IGError(f"non-JSON response ({r.status_code})")
        if r.status_code == 200:
            return body
        try:
            _raise_for(body, r.status_code, path.rsplit("/", 1)[-1] or "request")
        except RateLimitedError:
            if attempt < retries:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            raise
    raise IGError("unreachable")


def _metric_value(item: dict):
    """Value of one insights entry, or None when Instagram returned nothing (it returns empty data, not 0)."""
    tv = item.get("total_value")
    if isinstance(tv, dict) and isinstance(tv.get("value"), (int, float)):
        return tv["value"]
    vals = item.get("values")
    if isinstance(vals, list) and vals and isinstance(vals[0], dict) and isinstance(vals[0].get("value"), (int, float)):
        return vals[0]["value"]
    return None


async def _insights_with_probe(c, token, path, metrics, extra, unsupported: set) -> dict:
    """Ask for all still-supported metrics at once; if Instagram rejects the set, probe one by one and remember the
    rejected ones so later calls skip them. Auth and rate-limit errors always propagate."""
    want = [m for m in metrics if m not in unsupported]
    if not want:
        return {}

    def parse(d):
        return {x["name"]: v for x in d.get("data", []) if (v := _metric_value(x)) is not None}

    try:
        return parse(await _get(c, path, token, {**extra, "metric": ",".join(want)}))
    except (AuthExpiredError, RateLimitedError):
        raise
    except IGError:
        pass
    out: dict = {}
    for m in want:
        try:
            out.update(parse(await _get(c, path, token, {**extra, "metric": m})))
        except (AuthExpiredError, RateLimitedError):
            raise
        except IGError as e:
            log.info("metric %s unavailable: %s", m, e)
            unsupported.add(m)
    return out


async def media_insights(c, token, media_id: str, product: str, unsupported: dict[str, set]) -> dict:
    kind = "reel" if product == "REELS" else "feed"
    metrics = REEL_METRICS if kind == "reel" else FEED_METRICS
    return await _insights_with_probe(c, token, f"/{media_id}/insights", metrics, {}, unsupported.setdefault(kind, set()))


async def account_window(c, token, uid: str, since: int, until: int, unsupported: dict[str, set]) -> dict:
    """Account totals for [since, until] (unix seconds). Empty dict if Instagram has nothing for the window."""
    return await _insights_with_probe(c, token, f"/{uid}/insights", ACCOUNT_METRICS,
                                      {"period": "day", "metric_type": "total_value", "since": since, "until": until},
                                      unsupported.setdefault("account", set()))


async def follower_demographics(c, token, uid: str, unsupported: dict[str, set]) -> dict[str, list]:
    """Top groups per breakdown (gender, age, country, city). Needs 100+ followers; fewer returns nothing."""
    out: dict[str, list] = {}
    bad = unsupported.setdefault("demographics", set())
    for b in DEMOGRAPHIC_BREAKDOWNS:
        if b in bad:
            continue
        try:
            d = await _get(c, f"/{uid}/insights", token, {"metric": "follower_demographics", "period": "lifetime",
                                                          "timeframe": "this_month", "metric_type": "total_value",
                                                          "breakdown": b})
        except (AuthExpiredError, RateLimitedError):
            raise
        except IGError as e:
            log.info("demographic %s unavailable: %s", b, e)
            bad.add(b)
            continue
        rows = []
        for item in d.get("data", []):
            for bd in (item.get("total_value") or {}).get("breakdowns", []):
                for res in bd.get("results", []):
                    dv, v = res.get("dimension_values") or [], res.get("value")
                    if dv and isinstance(v, (int, float)):
                        rows.append({"label": str(dv[-1]), "value": v})
        if rows:
            out[b] = sorted(rows, key=lambda r: -r["value"])[:10]
    return out


def _kind(m: dict) -> str:
    if m.get("media_product_type") == "REELS" or m.get("media_type") == "VIDEO":
        return "reel"
    return "carousel" if m.get("media_type") == "CAROUSEL_ALBUM" else "post"


PROFILE_FIELDS = "user_id,username,name,account_type,followers_count,follows_count,media_count"
MEDIA_FIELDS = "id,media_type,media_product_type,timestamp,like_count,comments_count,permalink,thumbnail_url,media_url"


async def fetch_profile(c, token) -> dict:
    p = await _get(c, "/me", token, {"fields": PROFILE_FIELDS})
    if isinstance(p.get("data"), list) and p["data"]:  # some responses wrap the object in a data array
        p = p["data"][0]
    p["id"] = str(p.get("user_id") or p.get("id") or "")
    if not p["id"]:
        raise IGError("profile response had no user id")
    return p


async def fetch_all(token: str, limit: int = 25, unsupported: dict[str, set] | None = None) -> dict:
    """Profile, recent media and per-media insights. Returns {'profile', 'posts': [Post], 'reach_28d', 'unsupported'}."""
    unsupported = unsupported if unsupported is not None else {}
    async with httpx.AsyncClient(timeout=25) as c:
        profile = await fetch_profile(c, token)
        uid = profile["id"]
        media: list[dict] = []
        params = {"fields": MEDIA_FIELDS, "limit": min(limit, 50)}
        for _ in range(3):  # follow paging, but never fetch more than `limit` items
            page = await _get(c, f"/{uid}/media", token, params)
            media += page.get("data", [])
            after = ((page.get("paging") or {}).get("cursors") or {}).get("after")
            if len(media) >= limit or not after or not (page.get("paging") or {}).get("next"):
                break
            params = {**params, "after": after}
        media = media[:limit]
        sem = asyncio.Semaphore(4)

        async def one(m: dict) -> Post | None:
            try:
                ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
            except (KeyError, ValueError):
                return None
            async with sem:
                try:
                    ins = await media_insights(c, token, m["id"], m.get("media_product_type") or "FEED", unsupported)
                except RateLimitedError:
                    ins = {}  # keep what we have; the sync reports the rate limit
            pick = lambda a, b: ins.get(a) if ins.get(a) is not None else m.get(b)  # noqa: E731
            return Post(kind=_kind(m), ts=ts, views=ins.get("views"), reach=ins.get("reach"),
                        likes=pick("likes", "like_count"), comments=pick("comments", "comments_count"),
                        saves=ins.get("saved"), shares=ins.get("shares"), permalink=m.get("permalink"),
                        thumb=m.get("thumbnail_url") or m.get("media_url"), media_id=m["id"],
                        product=m.get("media_product_type"), like_count=m.get("like_count"),
                        comment_count=m.get("comments_count"), extra=ins)

        posts = [p for p in await asyncio.gather(*[one(m) for m in media]) if p]
        reach_28d = None
        try:
            now = int(time.time())
            d = await _get(c, f"/{uid}/insights", token, {"metric": "reach", "period": "day", "metric_type": "total_value",
                                                          "since": now - 28 * 86400, "until": now})
            reach_28d = _metric_value(d["data"][0])
        except (AuthExpiredError):
            raise
        except (IGError, KeyError, IndexError, TypeError):
            pass
    return {"profile": profile, "posts": posts, "reach_28d": reach_28d, "unsupported": unsupported}


# ------------------------------------------------------------------ optional public preview

_cache: dict[str, tuple[float, dict | None]] = {}


async def discover(handle: str) -> dict | None:
    """Public name / followers / photo of another professional account (Business Discovery). Optional and off by default."""
    if not (settings.IG_DISCOVERY_USER_ID and settings.IG_DISCOVERY_TOKEN):
        return None
    hit = _cache.get(handle)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    out = None
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            d = await _get(c, f"/{settings.IG_DISCOVERY_USER_ID}", settings.IG_DISCOVERY_TOKEN, {
                "fields": "business_discovery.username(%s){username,name,profile_picture_url,followers_count}" % handle})
        bd = d.get("business_discovery") or {}
        if bd.get("username"):
            out = {"name": bd.get("name"), "followers": bd.get("followers_count"),
                   "picture": bd.get("profile_picture_url")}
    except IGError as e:
        log.info("discovery miss for %s: %s", handle, e)
    _cache[handle] = (time.time(), out)
    return out
