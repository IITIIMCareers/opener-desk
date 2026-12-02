"""Connects the Instagram client to the database: first sync after login, manual refresh, token upkeep, dashboard data.

Rules this module keeps:
 * A metric Instagram does not return gets no row. It is shown as "not available", never as 0 and never estimated.
 * Tokens leave the database only inside this process (db.get_ig_token) and are never returned or logged.
 * Every read and write is scoped by creator_id.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timedelta, timezone

import httpx

import db
import instagram as ig
import scoring

log = logging.getLogger("cadre.sync")
BACKFILL_DAYS = 30        # conservative window for per-day account insights
RECHECK_DAYS = 3          # Instagram data can lag up to 48h, so the latest days are fetched again each sync
REFRESH_WITHIN_DAYS = 15  # refresh long-lived tokens that expire within this many days
MIN_TOKEN_AGE = timedelta(hours=24)  # Instagram refuses to refresh a token younger than 24h


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def score(data: dict, category: str) -> dict:
    p = data["profile"]
    summary = scoring.summarize_posts(int(p.get("followers_count") or 0), data["posts"], reach_28d=data["reach_28d"])
    result = scoring.compute(summary, category, "instagram")
    result.update(scoring.highlights(data["posts"]))
    return result


def _media_rows(posts: list[scoring.Post]) -> list[dict]:
    return [{"media_id": p.media_id, "media_type": p.kind, "product_type": p.product,
             "posted_at": p.ts.astimezone(timezone.utc).isoformat(timespec="seconds"), "permalink": p.permalink,
             "thumb": p.thumb, "like_count": p.like_count, "comments_count": p.comment_count,
             "insights": {k: v for k, v in (p.extra or {}).items() if isinstance(v, (int, float))}}
            for p in posts if p.media_id]


async def _account_days(token: str, uid: str, creator_id: str, unsupported: dict) -> tuple[dict, bool]:
    """Per-day account totals for days we don't have yet (plus the most recent few). Returns (days, rate_limited)."""
    today = _utc_today()
    have = db.ig_account_days(creator_id, (today - timedelta(days=BACKFILL_DAYS)).isoformat(), today.isoformat())
    want = []
    for back in range(1, BACKFILL_DAYS + 1):  # yesterday and earlier: today is still filling in
        d = today - timedelta(days=back)
        if d.isoformat() not in have or back <= RECHECK_DAYS:
            want.append(d)
    out: dict[str, dict] = {}
    limited = False
    sem = asyncio.Semaphore(3)
    async with httpx.AsyncClient(timeout=25) as c:
        async def one(d: date):
            nonlocal limited
            if limited:
                return
            start = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
            async with sem:
                try:
                    vals = await ig.account_window(c, token, uid, start, start + 86399, unsupported)
                except ig.RateLimitedError:
                    limited = True
                    return
                except ig.AuthExpiredError:
                    raise
                except ig.IGError as e:
                    log.info("account window %s failed: %s", d, e)
                    return
            if vals:
                out[d.isoformat()] = vals
        await asyncio.gather(*[one(d) for d in want])
    return out, limited


async def persist(creator_id: str, token: str, data: dict) -> dict:
    """Stores everything fetched for a creator. Returns a small report (unavailable metrics, rate-limit flag)."""
    profile, unsupported = data["profile"], data["unsupported"]
    days, limited = await _account_days(token, profile["id"], creator_id, unsupported)
    demographics: dict[str, list] = {}
    if int(profile.get("followers_count") or 0) >= ig.MIN_FOLLOWERS_FOR_DEMOGRAPHICS:
        try:
            async with httpx.AsyncClient(timeout=25) as c:
                demographics = await ig.follower_demographics(c, token, profile["id"], unsupported)
        except ig.RateLimitedError:
            limited = True
    else:
        db.clear_ig_demographics(creator_id)
    unavailable = {k: sorted(v) for k, v in unsupported.items() if v}
    if int(profile.get("followers_count") or 0) < ig.MIN_FOLLOWERS_FOR_DEMOGRAPHICS:
        unavailable["demographics_note"] = "Instagram only provides follower demographics for accounts with 100+ followers."
    db.save_ig_sync(creator_id, profile=profile, media=_media_rows(data["posts"]), account_days=days,
                    demographics=demographics, unavailable=unavailable)
    return {"unavailable": unavailable, "rate_limited": limited, "days_fetched": len(days)}


async def connect(creator_id: str, token: str, expires_in: int, data: dict) -> dict:
    """First sync right after a successful login."""
    p = data["profile"]
    db.upsert_ig_account(creator_id, ig_user_id=p["id"], username=(p.get("username") or "").lower(),
                         account_type=p.get("account_type"), followers=p.get("followers_count"),
                         follows=p.get("follows_count"), media_count=p.get("media_count"), token=token,
                         expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in))
    return await persist(creator_id, token, data)


def _needs_refresh(acct) -> bool:
    try:
        exp = datetime.fromisoformat(acct["token_expires_at"])
        last = datetime.fromisoformat(acct["token_refreshed_at"])
    except (TypeError, ValueError):
        return False
    now = datetime.now(timezone.utc)
    return exp - now < timedelta(days=REFRESH_WITHIN_DAYS) and now - last >= MIN_TOKEN_AGE


async def _ensure_fresh_token(creator_id: str, token: str, acct) -> str:
    if not _needs_refresh(acct):
        return token
    try:
        new, expires_in = await ig.refresh_token(token)
    except ig.AuthExpiredError:
        raise
    except ig.IGError as e:
        log.warning("token refresh failed for %s: %s", creator_id, e)  # not fatal: the old token may still work
        return token
    db.replace_ig_token(creator_id, new, datetime.now(timezone.utc) + timedelta(seconds=expires_in))
    return new


async def refresh(creator_id: str, category: str) -> dict:
    """Manual or scheduled re-sync. Marks the connection 'reauth_required' if Instagram says the token is dead."""
    acct = db.get_ig_account(creator_id)
    token = db.get_ig_token(creator_id) if acct else None
    if not acct or not token:
        raise ig.AuthExpiredError("no usable token stored")
    if acct["status"] == "reauth_required":
        raise ig.AuthExpiredError(acct["last_error"] or "reconnect required")
    try:
        token = await _ensure_fresh_token(creator_id, token, acct)
        data = await ig.fetch_all(token, limit=50)
        report = await persist(creator_id, token, data)
        db.update_creator_result(creator_id, score(data, category))
        return report
    except ig.AuthExpiredError as e:
        db.set_ig_status(creator_id, "reauth_required", str(e))
        raise


async def refresh_expiring_tokens(within_days: int = REFRESH_WITHIN_DAYS) -> dict:
    """For a scheduled job: keeps every connected creator's token alive without waiting for them to open the app."""
    done = failed = skipped = 0
    for row in db.ig_tokens_expiring(within_days):
        acct = db.get_ig_account(row["creator_id"])
        token = db.get_ig_token(row["creator_id"])
        if not acct or not token or not _needs_refresh(acct):
            skipped += 1
            continue
        try:
            new, expires_in = await ig.refresh_token(token)
            db.replace_ig_token(row["creator_id"], new, datetime.now(timezone.utc) + timedelta(seconds=expires_in))
            done += 1
        except ig.AuthExpiredError as e:
            db.set_ig_status(row["creator_id"], "reauth_required", str(e))
            failed += 1
        except ig.IGError as e:
            log.warning("scheduled refresh failed for %s: %s", row["creator_id"], e)
            failed += 1
    return {"refreshed": done, "failed": failed, "skipped": skipped}


# ------------------------------------------------------------------ dashboard data

SUM_METRICS = ig.ACCOUNT_METRICS


def parse_range(frm: str | None, to: str | None) -> tuple[date, date]:
    """Inclusive date range. Defaults to the last 28 complete days. Bad or reversed input falls back to the default."""
    default_end = _utc_today() - timedelta(days=1)
    try:
        end = date.fromisoformat(to) if to else default_end
        start = date.fromisoformat(frm) if frm else end - timedelta(days=27)
    except ValueError:
        end, start = default_end, default_end - timedelta(days=27)
    if start > end or (end - start).days > 365:
        end, start = default_end, default_end - timedelta(days=27)
    return start, end


def _totals(days: dict, start: date, end: date) -> dict:
    n = (end - start).days + 1
    out = {}
    for m in SUM_METRICS:
        vals = [days[d.isoformat()][m] for i in range(n) if (d := start + timedelta(days=i)).isoformat() in days
                and m in days[d.isoformat()]]
        out[m] = {"total": sum(vals) if vals else None, "days_with_data": len(vals),
                  "per_day": (sum(vals) / len(vals)) if vals else None}
    return out


def overview(creator_id: str, frm: str | None, to: str | None) -> dict:
    acct = db.get_ig_account(creator_id)
    if not acct:
        return {"connected": False}
    start, end = parse_range(frm, to)
    n = (end - start).days + 1
    pstart, pend = start - timedelta(days=n), start - timedelta(days=1)
    days = db.ig_account_days(creator_id, pstart.isoformat(), end.isoformat())
    cur, prev = _totals(days, start, end), _totals(days, pstart, pend)
    metrics = {}
    for m in SUM_METRICS:
        c, p = cur[m], prev[m]
        # Compare per-day averages so a period with fewer synced days is not unfairly low.
        change = None
        if c["per_day"] is not None and p["per_day"]:
            change = round((c["per_day"] - p["per_day"]) / p["per_day"], 4)
        metrics[m] = {"total": c["total"], "days_with_data": c["days_with_data"], "prev_total": p["total"],
                      "prev_days_with_data": p["days_with_data"], "change": change}
    media = []
    for row, ins in db.ig_media_between(creator_id, start.isoformat(), end.isoformat()):
        likes = ins.get("likes") if ins.get("likes") is not None else row["like_count"]
        comments = ins.get("comments") if ins.get("comments") is not None else row["comments_count"]
        media.append({"id": row["media_id"], "kind": row["media_type"], "posted_at": row["posted_at"],
                      "permalink": row["permalink"] if (row["permalink"] or "").startswith("https://") else None,
                      "views": ins.get("views"), "reach": ins.get("reach"), "likes": likes, "comments": comments,
                      "shares": ins.get("shares"), "saves": ins.get("saved"),
                      "interactions": ins.get("total_interactions"),
                      "avg_watch_ms": ins.get("ig_reels_avg_watch_time"),
                      "total_watch_ms": ins.get("ig_reels_video_view_total_time")})
    return {
        "connected": True,
        "account": {"username": acct["username"], "id": acct["ig_user_id"], "account_type": acct["account_type"],
                    "followers": acct["followers_count"], "follows": acct["follows_count"],
                    "media_count": acct["media_count"], "status": acct["status"], "last_error": acct["last_error"],
                    "connected_at": acct["connected_at"], "last_synced_at": acct["last_synced_at"],
                    "token_expires_at": (acct["token_expires_at"] or "")[:10] or None},
        "range": {"from": start.isoformat(), "to": end.isoformat(), "days": n,
                  "prev_from": pstart.isoformat(), "prev_to": pend.isoformat()},
        "metrics": metrics,
        "daily": [{"day": d, **{k: v for k, v in days[d].items() if k in SUM_METRICS}}
                  for d in sorted(days) if start.isoformat() <= d <= end.isoformat()],
        "demographics": db.ig_demographics_for(creator_id),
        "media": media,
        "history": db.ig_account_history(creator_id),
        "unavailable": json.loads(acct["unavailable_json"] or "{}"),
    }
