"""Profile-value engine. Pure functions: no network, no database.

Every number that decides money lives in CONFIG so it can be calibrated against real deals.
The defaults are starting assumptions for the Indian market, not facts.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import mean, median, pstdev

CATEGORIES = {  # id: (label, rate multiplier)
    "fashion": ("Fashion & style", 1.10),
    "beauty": ("Beauty & skincare", 1.20),
    "food": ("Food & cooking", 1.00),
    "fitness": ("Fitness & health", 1.10),
    "tech": ("Tech & gadgets", 1.30),
    "finance": ("Finance & business", 1.50),
    "travel": ("Travel", 1.00),
    "lifestyle": ("Lifestyle & vlogs", 1.00),
    "parenting": ("Parenting & family", 1.10),
    "home": ("Home & decor", 1.00),
    "education": ("Education & careers", 1.10),
    "gaming": ("Gaming", 0.90),
    "comedy": ("Comedy & entertainment", 0.80),
    "other": ("Something else", 0.90),
}

CONFIG = {
    "cpm_inr": 400,              # rupees per 1,000 expected reel views, before multipliers
    "view_cap": 3.0,             # views above 3x followers are not paid for (guards against one-off virals)
    "quality_floor": 0.6,        # score 0 -> x0.6, score 100 -> x1.4
    "quality_span": 0.8,
    "range": (0.8, 1.3),         # low / high around the midpoint
    "self_reported_factor": 0.8,  # unverified numbers get a 20% haircut
    "min_reel_rate": 500,
    "story_factor": 0.35,        # a set of 3 story frames, relative to one reel
    "post_factor": 0.55,         # a photo or carousel post, relative to one reel
    "bundle_factor": 1.3,        # reel + story set
    "ugc_base": 1500,            # UGC is priced on content quality, not audience
    "ugc_per_point": 35,
    "ugc_range": (0.8, 1.25),
    "assumed_view_rate": 0.12,   # used only when no view data exists
    "weights": {"audience": 0.15, "views": 0.30, "reach": 0.15,
                "engagement": 0.20, "consistency": 0.12, "activity": 0.08},
}

TIERS = [(10_000, "Nano"), (50_000, "Micro"), (250_000, "Mid-tier"),
         (1_000_000, "Macro"), (float("inf"), "Mega")]

LABELS = {"audience": "Audience size", "views": "Views", "reach": "Reach",
          "engagement": "Engagement", "consistency": "Consistency", "activity": "Recent activity"}

TIPS = {
    "views": "Your reels reach a small share of your followers. Put the payoff in the first two seconds and keep reels under 30 seconds.",
    "reach": "Post when your followers are online and use a few specific keywords in captions, since Instagram search reads them.",
    "engagement": "Ask one specific question in the caption or voiceover, and reply to comments in the first hour.",
    "consistency": "Aim for three posts a week for the next month. Brands prefer steady results over occasional spikes.",
    "activity": "Post something this week. Brands check recent activity before they pitch a creator.",
    "audience": "Collaborate with creators in your niche to grow. Views and engagement matter more than followers, so keep those strong.",
}

CREATOR_FLAGS = {"self_reported", "views_estimated", "few_posts", "sample_data"}


@dataclass
class Post:
    kind: str                      # "reel" | "post" | "carousel"
    ts: datetime
    views: int | None = None
    reach: int | None = None
    likes: int | None = None
    comments: int | None = None
    saves: int | None = None
    shares: int | None = None
    permalink: str | None = None
    thumb: str | None = None
    media_id: str | None = None
    product: str | None = None        # Instagram's media_product_type: FEED | REELS
    like_count: int | None = None     # raw counts from the media object, used when insights omit them
    comment_count: int | None = None
    extra: dict | None = None         # every insight metric Instagram returned (watch time, total_interactions, ...)

    def interactions(self) -> int:
        return sum(v or 0 for v in (self.likes, self.comments, self.saves, self.shares))

    def has_interactions(self) -> bool:
        return any(v is not None for v in (self.likes, self.comments, self.saves, self.shares))


# ------------------------------------------------------------------ helpers

def clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def log_score(x: float | None, low: float, high: float) -> float:
    """0 at `low`, 100 at `high`, log-scaled in between."""
    if not x or x <= 0:
        return 0.0
    return clamp(100 * math.log(x / low) / math.log(high / low))


def fmt(n: float) -> str:
    n = float(n)
    if n >= 1e6:
        return f"{n / 1e6:.1f}M".replace(".0M", "M")
    if n >= 1e3:
        return f"{n / 1e3:.1f}K".replace(".0K", "K")
    return str(int(n))


def nice(x: float) -> int:
    step = 50 if x < 5_000 else 500 if x < 50_000 else 1_000 if x < 500_000 else 5_000
    return int(round(x / step) * step)


def tier_for(followers: int) -> str:
    for cap, name in TIERS:
        if followers < cap:
            return name
    return "Mega"


def _range(mid: float, bounds: tuple[float, float]) -> dict:
    lo, hi = nice(mid * bounds[0]), nice(mid * bounds[1])
    return {"low": lo, "mid": nice(mid), "high": max(hi, lo)}


# ------------------------------------------------------------------ summaries

def summarize_posts(followers: int, posts: list[Post], now: datetime | None = None,
                    reach_28d: int | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    posts = sorted(posts, key=lambda p: p.ts, reverse=True)
    reels = [p for p in posts if p.kind == "reel"]
    pool = reels if sum(p.views is not None for p in reels) >= 3 else posts
    views = [p.views for p in pool if p.views is not None]
    reach = [p.reach for p in posts if p.reach is not None]
    inter = [p.interactions() for p in posts if p.has_interactions()]
    recent = [p for p in posts if (now - p.ts).days < 28]
    cv = pstdev(views) / mean(views) if len(views) >= 3 and mean(views) > 0 else 0.6
    return {
        "followers": followers,
        "reel_views": median(views) if views else None,
        "reach": median(reach) if reach else None,
        "interactions": median(inter) if inter else None,
        "ppw": len(recent) / 4,
        "days_since": (now - posts[0].ts).days if posts else 999,
        "view_cv": cv,
        "n_posts": len(posts),
        "reach_28d": reach_28d,
    }


def highlights(posts: list[Post], n: int = 3) -> dict:
    """Top posts by views (reach, then interactions as fallback) plus the format mix."""
    def key(p: Post):
        return (p.views if p.views is not None else -1, p.reach if p.reach is not None else -1, p.interactions())
    top = sorted(posts, key=key, reverse=True)[:n]
    mix: dict[str, int] = {}
    for p in posts:
        mix[p.kind] = mix.get(p.kind, 0) + 1
    return {
        "top_posts": [{"kind": p.kind, "date": p.ts.strftime("%Y-%m-%d"), "views": p.views, "reach": p.reach,
                       "likes": p.likes, "comments": p.comments, "saves": p.saves, "shares": p.shares,
                       "interactions": p.interactions(), "url": p.permalink, "thumb": p.thumb} for p in top],
        "post_mix": mix,
    }


def summary_from_manual(followers: int, reel_views: int, reach: int | None, likes: int,
                        comments: int, posts_per_week: float, days_since: int) -> dict:
    return {
        "followers": followers,
        "reel_views": reel_views or None,
        "reach": reach or None,
        "interactions": likes + comments,
        "ppw": posts_per_week,
        "days_since": days_since,
        "view_cv": 0.6,
        "n_posts": None,
        "reach_28d": None,
    }


# ------------------------------------------------------------------ the engine

def compute(summary: dict, category: str, source: str) -> dict:
    """source: 'instagram' (verified), 'self_reported' or 'sample'."""
    cfg = CONFIG
    f = max(1, int(summary["followers"]))
    flags: list[dict] = []

    def flag(code: str, text: str):
        flags.append({"code": code, "text": text})

    views = summary.get("reel_views")
    estimated = not views
    if estimated:
        views = f * cfg["assumed_view_rate"]
        flag("views_estimated", "No view data was available, so views are assumed from your follower count.")
    view_rate = views / f
    if view_rate > cfg["view_cap"]:
        flag("views_above_followers", "Views are more than 3x followers, so the rate is capped.")
    eff_views = min(views, f * cfg["view_cap"])

    comps: dict[str, tuple[float, str]] = {}
    comps["audience"] = (log_score(max(f, 500), 500, 1_000_000), f"{fmt(f)} followers")
    comps["views"] = (log_score(view_rate, 0.03, 1.0),
                      f"A typical reel gets {fmt(views)} views, {view_rate:.0%} of your followers"
                      + (" (assumed)" if estimated else ""))

    reach = summary.get("reach")
    if reach:
        comps["reach"] = (log_score(reach / f, 0.03, 0.8),
                          f"A typical post reaches {fmt(reach)} accounts, {reach / f:.0%} of followers")

    inter = summary.get("interactions")
    if inter is not None:
        if reach:
            er = inter / reach
            comps["engagement"] = (log_score(er, 0.01, 0.12),
                                   f"{er:.1%} of the accounts you reach like, comment, save or share")
            if er < 0.015:
                flag("low_engagement", "Very low engagement for the reach.")
        else:
            er = inter / f
            comps["engagement"] = (log_score(er, 0.003, 0.06),
                                   f"{er:.1%} of followers like or comment on a typical post")
            if f > 5_000 and er < 0.003:
                flag("low_engagement", "Very low engagement for the follower count.")

    ppw, days, cv = summary["ppw"], summary["days_since"], summary.get("view_cv", 0.6)
    freq = clamp(100 * ppw / 3.0)
    stab = clamp(100 * (1 - min(cv, 1.5) / 1.5))
    comps["consistency"] = (0.6 * freq + 0.4 * stab, f"{ppw:.1f} posts a week")
    comps["activity"] = (clamp(100 * (1 - (days - 3) / 42)) if days > 3 else 100.0,
                         "Posted today" if days == 0 else f"Last post {days} day{'s' if days != 1 else ''} ago")
    if days > 30:
        flag("inactive", "No post in the last 30 days.")
    if summary.get("n_posts") is not None and summary["n_posts"] < 6:
        flag("few_posts", "Fewer than 6 posts were available, so the estimate is less certain.")
    if f < 1_000:
        flag("small_audience", "Under 1,000 followers.")

    w = cfg["weights"]
    total_w = sum(w[k] for k in comps)
    score = sum(w[k] * comps[k][0] for k in comps) / total_w

    cm = CATEGORIES.get(category, CATEGORIES["other"])[1]
    quality = cfg["quality_floor"] + cfg["quality_span"] * score / 100
    reel_mid = eff_views / 1000 * cfg["cpm_inr"] * cm * quality
    if source == "self_reported":
        reel_mid *= cfg["self_reported_factor"]
        flag("self_reported", "Numbers were typed in, not read from Instagram. Connect Instagram for the full estimate.")
    if source == "sample":
        flag("sample_data", "Sample data, not a real account.")
    reel_mid = max(reel_mid, cfg["min_reel_rate"])

    rng = cfg["range"]
    rates = {
        "reel": _range(reel_mid, rng),
        "post": _range(reel_mid * cfg["post_factor"], rng),
        "story": _range(reel_mid * cfg["story_factor"], rng),
        "bundle": _range(reel_mid * cfg["bundle_factor"], rng),
        "ugc": _range((cfg["ugc_base"] + cfg["ugc_per_point"] * score) * math.sqrt(cm), cfg["ugc_range"]),
    }

    ordered = sorted(comps, key=lambda k: comps[k][0])
    tips = [TIPS[k] for k in ordered if comps[k][0] < 60][:3]

    return {
        "version": 1,
        "source": source,
        "score": int(round(score)),
        "tier": tier_for(f),
        "followers": f,
        "rates": rates,
        "components": [{"key": k, "label": LABELS[k], "score": int(round(s)), "detail": d,
                       "weight": w[k]} for k, (s, d) in comps.items()],
        "tips": tips,
        "flags": flags,
        "metrics": {
            "reel_views": round(views), "view_rate": round(view_rate, 4),
            "reach": round(reach) if reach else None,
            "interactions": round(inter) if inter is not None else None,
            "posts_per_week": round(ppw, 2), "days_since_last_post": days,
            "reach_28d": summary.get("reach_28d"),
        },
    }


DELIVERABLE_LABELS = {"reel": "Instagram reel", "post": "Feed post", "story": "Story set", "bundle": "Reel + stories bundle",
                      "ugc": "UGC video (no posting)"}


def match_campaigns(result: dict, category: str, campaigns) -> list[dict]:
    """Open campaigns this creator qualifies for, with an estimated payout capped at the brand's budget."""
    out = []
    for c in campaigns:
        if c["category"] not in ("any", category):
            continue
        if result["followers"] < (c["min_followers"] or 0) or result["score"] < (c["min_score"] or 0):
            continue
        r = result["rates"].get(c["deliverable"])
        if not r:
            continue
        cap = int(c["budget"])
        low, high = min(r["low"], cap), min(r["high"], cap)
        out.append({"id": c["id"], "brand": c["brand"], "title": c["title"], "brief": c["brief"],
                    "deliverable": c["deliverable"], "deliverable_label": DELIVERABLE_LABELS.get(c["deliverable"], c["deliverable"]),
                    "payout_low": low, "payout_high": high, "capped": r["high"] > cap})
    return sorted(out, key=lambda m: m["payout_high"], reverse=True)
