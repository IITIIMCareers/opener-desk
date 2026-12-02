"""Cadre backend: onboarding, Instagram sign-in callback, creator dashboard, admin list."""
import hmac
import json
import logging
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import db
import demo
import extract
import instagram as ig
import scoring
import settings

log = logging.getLogger("cadre")
BASE = Path(__file__).parent
app = FastAPI(title=settings.APP_NAME, docs_url=None, redoc_url=None)
_hits: dict[str, deque] = defaultdict(deque)


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code, self.message, self.status = code, message, status


@app.exception_handler(ApiError)
async def _api_error(_, exc: ApiError):
    return JSONResponse({"code": exc.code, "message": exc.message}, status_code=exc.status)


@app.middleware("http")
async def _headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Referrer-Policy"] = "no-referrer"  # dashboard URLs carry a private key
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path.startswith(("/c/", "/admin", "/api/")):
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
        if not settings.LIVE:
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
    try:
        token = await ig.exchange_code(code)
        data = await ig.fetch_all(token, prefer=pending["handle"])
        username = (data["profile"].get("username") or "").lower()
        followers = int(data["profile"].get("followers_count") or 0)
        if not username or not data["posts"]:
            raise ig.IGError("no username or no media")
    except ig.IGError as e:
        log.warning("instagram fetch failed: %s", e)
        return RedirectResponse("/?error=no_page" if isinstance(e, ig.NoPageError) else "/?error=ig_failed")
    summary = scoring.summarize_posts(followers, data["posts"], reach_28d=data["reach_28d"])
    result = scoring.compute(summary, pending["category"], "instagram")
    result.update(scoring.highlights(data["posts"]))
    cid, key = db.save_creator(handle=username, claimed_handle=pending["handle"], category=pending["category"],
                               contact=pending["contact"], ref=pending["ref"], source="instagram",
                               verified=True, result=result)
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
    }


@app.get("/api/creators/{cid}")
def get_creator(cid: str, k: str = ""):
    row = db.get_creator(cid, k)
    if not row:
        raise ApiError("not_found", "This link isn't valid. Open the link you were given after signing up.", 404)
    return creator_view(row)


@app.delete("/api/creators/{cid}")
def delete_creator(cid: str, k: str = ""):
    if not db.get_creator(cid, k):
        raise ApiError("not_found", "This link isn't valid.", 404)
    db.delete_creator(cid)
    return {"deleted": True}


# ---------------------------------------------------------------- admin API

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
