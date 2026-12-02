"""Instagram: handle parsing, Business Login (OAuth) and Graph API reads.

Uses the official Instagram Graph API through Facebook Login for Business (Unified login). Nothing here scrapes Instagram.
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
log = logging.getLogger("cadre.instagram")

GRAPH = f"https://graph.facebook.com/{settings.IG_API_VERSION}"
SCOPES = "instagram_basic,instagram_manage_insights,pages_show_list,pages_read_engagement,business_management"
IG_SCOPES = "instagram_business_basic,instagram_business_manage_insights"  # Instagram Login: no Facebook Page involved
GRAPH_IG = f"https://graph.instagram.com/{settings.IG_API_VERSION}"
HANDLE_RE = re.compile(r"^[a-z0-9._]{1,30}$")
RESERVED = {"p", "reel", "reels", "tv", "explore", "accounts", "direct", "about", "legal",
            "developer", "web", "s", "share", "hashtag", "locations", "challenge"}


class IGError(Exception):
    pass


class NoPageError(IGError):
    """Login worked but no Facebook Page with a linked Instagram professional account was shared."""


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
    if settings.IG_LOGIN:
        return "https://www.instagram.com/oauth/authorize?" + urlencode({
            "client_id": settings.IG_LOGIN_APP_ID, "redirect_uri": settings.REDIRECT_URI,
            "response_type": "code", "scope": IG_SCOPES, "state": state})
    p = {"client_id": settings.IG_APP_ID, "redirect_uri": settings.REDIRECT_URI,
         "response_type": "code", "state": state}
    if settings.FB_CONFIG_ID:      # Facebook Login for Business: permissions live in the configuration
        p["config_id"] = settings.FB_CONFIG_ID
        p["override_default_response_type"] = "true"
    else:
        p["scope"] = SCOPES
    return f"https://www.facebook.com/{settings.IG_API_VERSION}/dialog/oauth?" + urlencode(p)


async def exchange_code(code: str) -> str:
    code = code.split("#")[0]
    if settings.IG_LOGIN:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post("https://api.instagram.com/oauth/access_token", data={
                "client_id": settings.IG_LOGIN_APP_ID, "client_secret": settings.IG_LOGIN_APP_SECRET,
                "grant_type": "authorization_code", "redirect_uri": settings.REDIRECT_URI, "code": code})
        try:
            body = r.json()
        except ValueError:
            raise IGError("token exchange returned non-JSON")
        if isinstance(body, dict) and isinstance(body.get("data"), list) and body["data"]:
            body = body["data"][0]  # some API versions wrap the token in a data array
        if r.status_code != 200 or not isinstance(body, dict) or not body.get("access_token"):
            detail = body.get("error_message") if isinstance(body, dict) else None
            raise IGError(f"token exchange failed: {detail or r.status_code}")
        return body["access_token"]
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(GRAPH + "/oauth/access_token", params={
            "client_id": settings.IG_APP_ID, "client_secret": settings.IG_APP_SECRET,
            "redirect_uri": settings.REDIRECT_URI, "code": code})
    try:
        body = r.json()
    except ValueError:
        raise IGError("token exchange returned non-JSON")
    if r.status_code != 200:
        err = body.get("error", {}) if isinstance(body, dict) else {}
        raise IGError(f"token exchange failed: {err.get('message') or r.status_code}")
    if not body.get("access_token"):
        raise IGError("token exchange returned no token")
    return body["access_token"]


# ------------------------------------------------------------------ Graph reads

async def _get(c: httpx.AsyncClient, path: str, token: str, params: dict | None = None) -> dict:
    try:
        r = await c.get((GRAPH_IG if settings.IG_LOGIN else GRAPH) + path, params={**(params or {}), "access_token": token})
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


async def fetch_all(token: str, limit: int = 25, prefer: str | None = None) -> dict:
    """Returns {'profile': {...}, 'posts': [Post], 'reach_28d': int | None}."""
    async with httpx.AsyncClient(timeout=20) as c:
        if settings.IG_LOGIN:  # the token belongs to the Instagram account itself: no Page lookup
            profile = await _get(c, "/me", token, {"fields": "user_id,username,name,account_type,followers_count,media_count"})
            profile["id"] = profile.get("user_id") or profile.get("id")
            return await _read_account(c, token, profile, limit)
        fields = "id,username,name,profile_picture_url,followers_count,media_count"
        pages = (await _get(c, "/me/accounts", token, {
            "fields": f"name,instagram_business_account{{{fields}}},connected_instagram_account{{id,username}}",
            "limit": 50})).get("data", [])
        accounts = []
        for p in pages:
            acc = p.get("instagram_business_account")
            if not acc and p.get("connected_instagram_account", {}).get("id"):  # older linking method
                try:
                    acc = await _get(c, "/" + p["connected_instagram_account"]["id"], token, {"fields": fields})
                except IGError:
                    acc = None
            if acc:
                accounts.append(acc)
        if not accounts:
            try:  # diagnostics only: which permissions were actually granted (no secrets)
                perms = (await _get(c, "/me/permissions", token)).get("data", [])
                granted = sorted(x["permission"] for x in perms if x.get("status") == "granted")
            except IGError:
                granted = ["?"]
            log.warning("no IG account found: %d pages returned, granted permissions: %s", len(pages), ",".join(granted))
            raise NoPageError("no Instagram professional account linked to a Facebook Page")
        profile = next((a for a in accounts if (a.get("username") or "").lower() == (prefer or "").lower()),
                       accounts[0])
        return await _read_account(c, token, profile, limit)


async def _read_account(c: httpx.AsyncClient, token: str, profile: dict, limit: int) -> dict:
    uid = profile["id"]
    media = (await _get(c, f"/{uid}/media", token, {
        "fields": "id,media_type,media_product_type,timestamp,like_count,comments_count,permalink,thumbnail_url,media_url",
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
                    saves=ins.get("saved"), shares=ins.get("shares"),
                    permalink=m.get("permalink"), thumb=m.get("thumbnail_url") or m.get("media_url"))

    posts = [p for p in await asyncio.gather(*[one(m) for m in media]) if p]
    reach_28d = None
    try:
        now = int(time.time())
        d = await _get(c, f"/{uid}/insights", token, {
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
