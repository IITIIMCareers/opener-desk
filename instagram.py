"""Instagram: handle parsing, Business Login (OAuth) and Graph API reads.

Uses the official "Instagram API with Instagram Login". Nothing here scrapes Instagram.
Access tokens are used once during onboarding and are never stored or logged.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlparse

import httpx

import settings
from scoring import Post

logging.getLogger("httpx").setLevel(logging.WARNING)  # request URLs contain access tokens
log = logging.getLogger("ratecard.instagram")

GRAPH = f"https://graph.instagram.com/{settings.IG_API_VERSION}"
SCOPES = "instagram_business_basic,instagram_business_manage_insights"
HANDLE_RE = re.compile(r"^[a-z0-9._]{1,30}$")
RESERVED = {"p", "reel", "reels", "tv", "explore", "accounts", "direct", "about", "legal",
            "developer", "web", "s", "share", "hashtag", "locations", "challenge"}


class IGError(Exception):
    pass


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


# ------------------------------------------------------------------ OAuth

def auth_url(state: str) -> str:
    q = urlencode({"client_id": settings.IG_APP_ID, "redirect_uri": settings.REDIRECT_URI,
                   "response_type": "code", "scope": SCOPES, "state": state})
    return "https://www.instagram.com/oauth/authorize?" + q


async def exchange_code(code: str) -> str:
    code = code.split("#")[0]
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post("https://api.instagram.com/oauth/access_token", data={
            "client_id": settings.IG_APP_ID, "client_secret": settings.IG_APP_SECRET,
            "grant_type": "authorization_code", "redirect_uri": settings.REDIRECT_URI, "code": code})
    try:
        body = r.json()
    except ValueError:
        raise IGError("token exchange returned non-JSON")
    if r.status_code != 200:
        raise IGError(f"token exchange failed: {body.get('error_message') or body.get('error') or r.status_code}")
    if isinstance(body.get("data"), list) and body["data"]:
        body = body["data"][0]
    if not body.get("access_token"):
        raise IGError("token exchange returned no token")
    return body["access_token"]


# ------------------------------------------------------------------ Graph reads

async def _get(c: httpx.AsyncClient, path: str, token: str, params: dict | None = None) -> dict:
    try:
        r = await c.get(GRAPH + path, params={**(params or {}), "access_token": token})
    except httpx.HTTPError as e:
        raise IGError(f"network error: {type(e).__name__}")
    try:
        body = r.json()
    except ValueError:
        raise IGError(f"non-JSON response ({r.status_code})")
    if r.status_code != 200:
        err = body.get("error", {}) if isinstance(body, dict) else {}
        raise IGError(f"{path}: {err.get('message', r.status_code)}")
    return body


METRIC_SETS = ["reach,views,likes,comments,shares,saved", "reach,views", "reach"]


async def _post_insights(c, token, media_id) -> dict:
    for metrics in METRIC_SETS:  # unsupported metrics fail the whole call, so step down
        try:
            d = await _get(c, f"/{media_id}/insights", token, {"metric": metrics})
        except IGError:
            continue
        return {x["name"]: (x.get("values") or [{}])[0].get("value") for x in d.get("data", [])}
    return {}


def _kind(m: dict) -> str:
    if m.get("media_product_type") == "REELS" or m.get("media_type") == "VIDEO":
        return "reel"
    return "carousel" if m.get("media_type") == "CAROUSEL_ALBUM" else "post"


async def fetch_all(token: str, limit: int = 25) -> dict:
    """Returns {'profile': {...}, 'posts': [Post], 'reach_28d': int | None}."""
    async with httpx.AsyncClient(timeout=20) as c:
        profile = await _get(c, "/me", token, {
            "fields": "user_id,username,name,account_type,profile_picture_url,followers_count,media_count"})
        media = (await _get(c, "/me/media", token, {
            "fields": "id,media_type,media_product_type,timestamp,like_count,comments_count",
            "limit": limit})).get("data", [])
        sem = asyncio.Semaphore(6)

        async def one(m: dict) -> Post | None:
            try:
                ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
            except (KeyError, ValueError):
                return None
            async with sem:
                ins = await _post_insights(c, token, m["id"])
            pick = lambda a, b: ins.get(a) if ins.get(a) is not None else m.get(b)  # noqa: E731
            return Post(kind=_kind(m), ts=ts, views=ins.get("views"), reach=ins.get("reach"),
                        likes=pick("likes", "like_count"), comments=pick("comments", "comments_count"),
                        saves=ins.get("saved"), shares=ins.get("shares"))

        posts = [p for p in await asyncio.gather(*[one(m) for m in media]) if p]
        reach_28d = None
        try:
            now = int(time.time())
            d = await _get(c, "/me/insights", token, {
                "metric": "reach", "period": "day", "metric_type": "total_value",
                "since": now - 28 * 86400, "until": now})
            reach_28d = d["data"][0]["total_value"]["value"]
        except (IGError, KeyError, IndexError, TypeError):
            pass
    return {"profile": profile, "posts": posts, "reach_28d": reach_28d}


# ------------------------------------------------------------------ optional public preview

_cache: dict[str, tuple[float, dict | None]] = {}


async def discover(handle: str) -> dict | None:
    """Public name / followers / photo of another professional account (Business Discovery)."""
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
