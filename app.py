"""Cadre backend: onboarding, Instagram sign-in callback, creator dashboard, admin list."""
import hmac
import json
import logging
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import db
import demo
import extract
import igsync
import instagram as ig
import scoring
import secrets_box
import settings

log = logging.getLogger("cadre")
BASE = Path(__file__).parent
app = FastAPI(title=settings.APP_NAME, docs_url=None, redoc_url=None, openapi_url=None)
_hits: dict[str, deque] = defaultdict(deque)


from core.errors import ApiError  # noqa: E402  (shared with the auth module)


from auth.admin_routes import router as _admin_router  # noqa: E402
from auth.routes import router as _auth_router  # noqa: E402
from auth.setup import router as _setup_router  # noqa: E402
from auth.google import router as _google_router  # noqa: E402
from auth.card import router as _card_router  # noqa: E402

app.include_router(_auth_router)
app.include_router(_admin_router)
app.include_router(_setup_router)
app.include_router(_google_router)
app.include_router(_card_router)


@app.exception_handler(ApiError)
async def _api_error(_, exc: ApiError):
    return JSONResponse({"code": exc.code, "message": exc.message}, status_code=exc.status)


@app.middleware("http")
async def _headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Referrer-Policy"] = "no-referrer"  # dashboard URLs carry a private key
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path == "/app" or request.url.path.startswith("/app/"):
        # The built frontend has no inline scripts, so scripts can be locked to our own origin.
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
            "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'")
        resp.headers["X-Frame-Options"] = "DENY"
    if request.url.path.startswith(("/c/", "/admin", "/api/", "/app")):
        resp.headers["X-Robots-Tag"] = "noindex"
        resp.headers["Cache-Control"] = "no-store"
    return resp


def limit(request: Request, bucket: str, per_hour: int) -> None:
    ip = request.client.host if request.client else "?"
    q = _hits[f"{bucket}:{ip}"]
    now = time.time()
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= per_hour:
        raise ApiError("rate_limited", "Too many attempts. Try again in a while.", 429)
    q.append(now)


def normalize_contact(raw: str) -> Optional[str]:
    s = (raw or "").strip()
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", s) and len(s) <= 120:
        return s.lower()
    digits = re.sub(r"\D", "", s)
    if len(digits) == 10:  # India-first: a bare 10-digit number is an Indian mobile
        return "+91" + digits
    if 11 <= len(digits) <= 15:
        return "+" + digits
    return None


# ---------------------------------------------------------------- models

class ManualStats(BaseModel):
    followers: int = Field(ge=1, le=1_000_000_000)
    reel_views: int = Field(ge=0, le=1_000_000_000)
    reach: Optional[int] = Field(default=None, ge=0, le=1_000_000_000)
    likes: int = Field(ge=0, le=100_000_000)
    comments: int = Field(ge=0, le=100_000_000)
    posts_per_week: float = Field(ge=0, le=50)
    last_post: Literal["3", "7", "14", "30", "60"] = "7"


class OnboardIn(BaseModel):
    handle: str
    category: str
    contact: str = ""
    consent: bool = False
    method: Literal["instagram", "manual", "demo"] = "instagram"
    ref: str = Field(default="", max_length=60)
    stats: Optional[ManualStats] = None


def guard_admin(x_admin_key: str = Header(default="")):
    if not settings.ADMIN_KEY:
        raise ApiError("admin_disabled", "Set ADMIN_KEY to enable the admin page.", 503)
    if not hmac.compare_digest(x_admin_key.encode(), settings.ADMIN_KEY.encode()):
        raise ApiError("unauthorized", "Wrong admin key.", 401)


def clean_ref(ref: str) -> str:
    return re.sub(r"[^\w.-]", "", ref)[:60]


# ---------------------------------------------------------------- pages

def page(name: str) -> FileResponse:
    return FileResponse(BASE / "static" / name)


@app.get("/healthz")
def healthz():
    """Liveness for Render. Returns no configuration, versions or secrets."""
    return {"ok": True}


SPA_DIR = (BASE / "static" / "app").resolve()


@app.get("/app")
@app.get("/app/{path:path}")
def spa(path: str = ""):
    """Serves the React app: real files (assets) as-is, every other path gets index.html so client routes work."""
    index = SPA_DIR / "index.html"
    if not index.exists():
        return JSONResponse({"code": "not_built", "message": "Frontend is not built."}, status_code=404)
    f = (SPA_DIR / path).resolve()
    if path and f.is_file() and SPA_DIR in f.parents:  # stays inside the app folder (no ../ tricks)
        return FileResponse(f)
    if path.startswith("assets/"):
        return JSONResponse({"code": "not_found", "message": "Not found."}, status_code=404)
    return FileResponse(index)


@app.get("/readyz")
def readyz():
    """Is the accounts database reachable and migrated? Says only yes/no, never why (no hostnames, errors or secrets)."""
    from core import pg
    if not pg.configured():
        return {"ok": True, "accounts": "off"}
    try:
        with pg.conn() as c:
            c.execute("SELECT 1 FROM users LIMIT 1")
        from auth import mailer
        return {"ok": True, "accounts": "ready", "email": "ready" if mailer.available() else "not_configured"}
    except Exception:
        log.exception("readyz: accounts database check failed")  # details go to the server log only
        return JSONResponse({"ok": False, "accounts": "unavailable"}, status_code=503)


@app.get("/")
@app.get("/join")
@app.get("/c/{cid}")
def index(cid: str = ""):
    return page("index.html")


@app.get("/admin")
def admin_page():
    return page("admin.html")


@app.get("/privacy")
def privacy():
    return page("privacy.html")


# ---------------------------------------------------------------- creator API

@app.get("/api/config")
def config():
    return {
        "appName": settings.APP_NAME, "live": settings.LIVE, "demo": settings.DEMO_MODE,
        "preview": bool(settings.IG_DISCOVERY_USER_ID and settings.IG_DISCOVERY_TOKEN),
        "extract": bool(settings.ANTHROPIC_API_KEY),
        "accounts": __import__("core.pg", fromlist=["pg"]).configured(),
        "google": __import__("core.pg", fromlist=["pg"]).configured() and bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET),  # shows Sign in / Create account links
        "categories": [{"id": k, "label": v[0]} for k, v in scoring.CATEGORIES.items()],
    }


@app.get("/api/preview")
async def preview(request: Request, handle: str = ""):
    limit(request, "preview", 60)
    h = ig.parse_handle(handle)
    if not h:
        raise ApiError("bad_handle", "That doesn't look like an Instagram handle or profile link.")
    return {"handle": h, "preview": await ig.discover(h)}


class ShotIn(BaseModel):
    media_type: str = Field(max_length=20)
    data: str = Field(max_length=extract.MAX_B64_CHARS)


class ExtractIn(BaseModel):
    images: list[ShotIn] = Field(max_length=extract.MAX_IMAGES)


@app.post("/api/extract")
async def extract_numbers(body: ExtractIn, request: Request):
    """Screenshots in, numbers out. Nothing is saved; the creator checks the numbers and submits the form."""
    limit(request, "extract", 10)
    try:
        return {"stats": await extract.read_screenshots([i.model_dump() for i in body.images])}
    except extract.ExtractError as e:
        raise ApiError(e.code, e.message, e.status)


@app.post("/api/onboard")
async def onboard(body: OnboardIn, request: Request):
    limit(request, "onboard", 20)
    handle = ig.parse_handle(body.handle)
    if not handle:
        raise ApiError("bad_handle", "Paste your profile link (instagram.com/yourname) or type your @handle.")
    if body.category not in scoring.CATEGORIES:
        raise ApiError("bad_category", "Pick the category that fits your content best.")
    contact = "instagram-dm"  # we reach creators by Instagram DM, so no phone or email is collected
    if not body.consent:
        raise ApiError("no_consent", "Please tick the consent box to continue.")
    ref = clean_ref(body.ref)

    if body.method == "instagram":
        if not settings.LIVE or not secrets_box.ready():
            raise ApiError("not_configured", "Instagram sign-in isn't set up on this server yet.", 503)
        state = db.create_pending(handle, body.category, contact, ref)
        resp = JSONResponse({"next": "redirect", "url": ig.auth_url(state)})
        # Binds the sign-in to this browser, so a callback can't be completed from another session.
        resp.set_cookie("rc_state", state, max_age=1800, httponly=True, samesite="lax",
                        secure=settings.BASE_URL.startswith("https"))
        return resp

    existing = db.find_by_handle(handle)
    if existing and existing["verified"]:
        raise ApiError("handle_verified", "This account is already connected. Use Connect Instagram to update it.", 409)

    if body.method == "demo":
        if not settings.DEMO_MODE:
            raise ApiError("not_found", "Sample mode is off.", 404)
        followers, posts = demo.synthetic(handle)
        result = scoring.compute(scoring.summarize_posts(followers, posts), body.category, "sample")
        result.update(scoring.highlights(posts))
        source, verified = "sample", False
    else:
        s = body.stats
        if not s:
            raise ApiError("bad_stats", "Fill in your numbers to get an estimate.")
        summary = scoring.summary_from_manual(s.followers, s.reel_views, s.reach, s.likes, s.comments,
                                              s.posts_per_week, int(s.last_post))
        result = scoring.compute(summary, body.category, "self_reported")
        source, verified = "self_reported", False

    cid, key = db.save_creator(handle=handle, claimed_handle=handle, category=body.category, contact=contact,
                               ref=ref, source=source, verified=verified, result=result)
    return {"next": "dashboard", "url": f"/c/{cid}?k={key}"}


@app.get("/auth/instagram/callback")
async def ig_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error or not code:
        return RedirectResponse("/?error=denied")
    cookie = request.cookies.get("rc_state", "")
    pending = db.pop_pending(state) if cookie and hmac.compare_digest(cookie.encode(), state.encode()) else None
    if not pending:
        return RedirectResponse("/?error=expired")
    if not secrets_box.ready():
        log.error("TOKEN_ENCRYPTION_KEY is not set; refusing to store an Instagram token")
        return RedirectResponse("/?error=ig_failed")
    try:
        short = await ig.exchange_code(code)
        token, expires_in = await ig.extend_token(short)          # 60-day token; the short one is discarded
        data = await ig.fetch_all(token, limit=50)
        username = (data["profile"].get("username") or "").lower()
        if not username or not data["posts"]:
            return RedirectResponse("/?error=no_media" if username else "/?error=ig_failed")
    except ig.RateLimitedError as e:
        log.warning("instagram rate limited during sign-in: %s", e)
        return RedirectResponse("/?error=rate_limited")
    except ig.IGError as e:
        log.warning("instagram sign-in failed: %s", e)  # message holds Instagram's error text, never a token or URL
        return RedirectResponse("/?error=ig_failed")
    result = igsync.score(data, pending["category"])
    cid, key = db.save_creator(handle=username, claimed_handle=pending["handle"], category=pending["category"],
                               contact=pending["contact"], ref=pending["ref"], source="instagram",
                               verified=True, result=result)
    try:
        await igsync.connect(cid, token, expires_in, data)
    except ig.IGError as e:  # the score card is saved; the insights tables fill on the first manual refresh
        log.warning("first insights sync incomplete: %s", e)
    resp = RedirectResponse(f"/c/{cid}?k={key}")
    resp.delete_cookie("rc_state")
    return resp


def creator_view(row) -> dict:
    return {
        "id": row["id"], "handle": row["handle"], "source": row["source"], "verified": bool(row["verified"]),
        "category": row["category"], "category_label": scoring.CATEGORIES.get(row["category"], ("", 0))[0],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "handle_mismatch": bool(row["claimed_handle"] and row["claimed_handle"] != row["handle"]),
        "result": json.loads(row["result_json"]), "live": settings.LIVE,
        "matches": scoring.match_campaigns(json.loads(row["result_json"]), row["category"], db.list_campaigns(True)),
        "ig": _ig_state(row["id"]),
    }


def _ig_state(cid: str) -> dict:
    a = db.get_ig_account(cid)
    return {"connected": bool(a), "status": a["status"] if a else None}


@app.get("/api/creators/{cid}")
def get_creator(cid: str, k: str = ""):
    row = db.get_creator(cid, k)
    if not row:
        raise ApiError("not_found", "This link isn't valid. Open the link you were given after signing up.", 404)
    return creator_view(row)


def creator_from_header(cid: str, x_creator_key: str = Header(default="")):
    """Instagram insights routes take the creator's private key in a header, so it never lands in access logs."""
    row = db.get_creator(cid, x_creator_key)
    if not row:
        raise ApiError("not_found", "This link isn't valid. Open the link you were given after signing up.", 404)
    return row


@app.get("/api/creators/{cid}/instagram")
def ig_overview(request: Request, cid: str, row=Depends(creator_from_header)):
    limit(request, "ig_read", 240)
    qp = request.query_params
    return igsync.overview(cid, qp.get("from"), qp.get("to"))


@app.post("/api/creators/{cid}/instagram/sync")
async def ig_sync(request: Request, cid: str, row=Depends(creator_from_header)):
    limit(request, "ig_sync", 20)
    acct = db.get_ig_account(cid)
    if not acct:
        raise ApiError("not_connected", "Instagram isn't connected.", 409)
    last = acct["last_synced_at"]
    if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < 30:
        raise ApiError("too_soon", "Just refreshed. Give it a few seconds.", 429)
    try:
        report = await igsync.refresh(cid, row["category"])
    except ig.AuthExpiredError:
        raise ApiError("reauth_required", "Instagram access expired or was removed. Please reconnect Instagram.", 401)
    except ig.RateLimitedError:
        raise ApiError("rate_limited", "Instagram is asking us to slow down. Try again in a few minutes.", 429)
    except ig.IGError as e:
        log.warning("manual sync failed for %s: %s", cid, e)
        raise ApiError("sync_failed", "We couldn't refresh from Instagram just now. Try again shortly.", 502)
    return {"ok": True, **report}


@app.delete("/api/creators/{cid}/instagram")
def ig_disconnect(cid: str, row=Depends(creator_from_header)):
    """Removes the stored token and everything synced from Instagram. The valuation card stays, as self-reported."""
    db.delete_ig_data(cid)
    db.set_creator_source(cid, "self_reported", False)
    return {"disconnected": True}


@app.delete("/api/creators/{cid}")
def delete_creator(cid: str, k: str = ""):
    if not db.get_creator(cid, k):
        raise ApiError("not_found", "This link isn't valid.", 404)
    db.delete_creator(cid)
    return {"deleted": True}


# ---------------------------------------------------------------- admin API

@app.post("/api/admin/instagram/refresh-tokens", dependencies=[Depends(guard_admin)])
async def admin_refresh_tokens():
    """Call from a daily scheduled job (Render Cron). Extends every long-lived token that is close to expiry."""
    return await igsync.refresh_expiring_tokens()


@app.get("/api/admin/creators", dependencies=[Depends(guard_admin)])
def admin_creators():
    out = []
    for row in db.list_creators():
        r = json.loads(row["result_json"])
        out.append({
            "id": row["id"], "created_at": row["created_at"], "handle": row["handle"],
            "claimed_handle": row["claimed_handle"], "category": row["category"],
            "category_label": scoring.CATEGORIES.get(row["category"], ("", 0))[0],
            "contact": row["contact"], "ref": row["ref"], "source": row["source"],
            "verified": bool(row["verified"]), "followers": row["followers"], "score": row["score"],
            "tier": r["tier"], "rates": r["rates"], "flags": [f["code"] for f in r["flags"]],
            "metrics": r["metrics"], "post_mix": r.get("post_mix") or {},
            "top_posts": r.get("top_posts") or [],
        })
    return {"creators": out}


class CampaignIn(BaseModel):
    brand: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=120)
    brief: str = Field(default="", max_length=600)
    category: str = "any"
    deliverable: Literal["reel", "post", "story", "bundle", "ugc"] = "reel"
    budget: int = Field(gt=0, le=10_000_000)
    min_followers: int = Field(default=0, ge=0)
    min_score: int = Field(default=0, ge=0, le=100)


@app.get("/api/admin/campaigns", dependencies=[Depends(guard_admin)])
def admin_campaigns():
    return {"campaigns": [dict(r) for r in db.list_campaigns()]}


@app.post("/api/admin/campaigns", dependencies=[Depends(guard_admin)])
def admin_add_campaign(body: CampaignIn):
    if body.category != "any" and body.category not in scoring.CATEGORIES:
        raise ApiError("bad_category", "Unknown category.")
    return {"id": db.add_campaign(**body.model_dump())}


@app.post("/api/admin/campaigns/{cid}/toggle", dependencies=[Depends(guard_admin)])
def admin_toggle_campaign(cid: str, active: bool):
    db.set_campaign_active(cid, active)
    return {"ok": True}


@app.delete("/api/admin/campaigns/{cid}", dependencies=[Depends(guard_admin)])
def admin_delete_campaign(cid: str):
    db.delete_campaign(cid)
    return {"ok": True}


@app.get("/admin/campaigns")
def admin_campaigns_page():
    return page("campaigns.html")


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
