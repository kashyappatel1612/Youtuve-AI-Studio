"""Real channel performance: video statistics, audience retention, format/topic comparison, next topics.

Everything here comes from YouTube (Data API statistics, Analytics API reports) and your own studio
records. When there isn't enough real data the functions say so instead of estimating.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.exceptions import ValidationError
from core.logger import get_logger
from services.topic_similarity_service import topic_tokens
from services.youtube_client import execute_youtube_request

logger = get_logger("channel_performance")

YOUTUBE_DATA_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_ANALYTICS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
CHANNEL_STATS_PREF = "channel_stats_latest"
STATS_SOURCE = "YouTube Data API"
MIN_VIDEOS_FOR_COMPARISON = 3
MIN_MEDIAN_VIEWS_FOR_COMPARISON = 20  # below this, differences between videos are just noise
SHORTS_MAX_SECONDS = 180


def parse_iso_duration(raw: str) -> int:
    """'PT1M5S' -> 65 seconds."""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", raw or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def sync_channel_video_stats(config: AppConfig, max_videos: int = 50) -> dict[str, Any]:
    """Fetch subscriber/view totals and lifetime stats of your latest uploads (about 3 quota units).

    Stored as one 'lifetime' row per video per day, linked to the studio video when it was uploaded
    from here.
    """
    ch = execute_youtube_request(
        config=config, method="GET", url=f"{YOUTUBE_DATA_BASE}/channels",
        params={"part": "snippet,statistics,contentDetails", "mine": "true"},
    ).json()
    items = ch.get("items") or []
    if not items:
        raise ValidationError("No YouTube channel found for the connected account.")
    channel = items[0]
    stats = channel.get("statistics") or {}
    channel_info = {
        "title": (channel.get("snippet") or {}).get("title", ""),
        "subscribers": None if stats.get("hiddenSubscriberCount") else _int(stats.get("subscriberCount")),
        "total_views": _int(stats.get("viewCount")),
        "video_count": _int(stats.get("videoCount")),
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    db.set_preference(config.db_path, CHANNEL_STATS_PREF, json.dumps(channel_info))

    uploads = ((channel.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads", "")
    videos: list[dict[str, Any]] = []
    if uploads:
        pl = execute_youtube_request(
            config=config, method="GET", url=f"{YOUTUBE_DATA_BASE}/playlistItems",
            params={"part": "contentDetails", "playlistId": uploads, "maxResults": max(1, min(int(max_videos), 50))},
        ).json()
        ids = [i["contentDetails"]["videoId"] for i in pl.get("items") or [] if (i.get("contentDetails") or {}).get("videoId")]
        if ids:
            vr = execute_youtube_request(
                config=config, method="GET", url=f"{YOUTUBE_DATA_BASE}/videos",
                params={"part": "snippet,statistics,contentDetails", "id": ",".join(ids)},
            ).json()
            for v in vr.get("items") or []:
                st = v.get("statistics") or {}
                sn = v.get("snippet") or {}
                videos.append({
                    "video_id": v.get("id", ""),
                    "title": sn.get("title", ""),
                    "published_at": sn.get("publishedAt", ""),
                    "duration_sec": parse_iso_duration((v.get("contentDetails") or {}).get("duration", "")),
                    "views": _int(st.get("viewCount")),
                    "likes": _int(st.get("likeCount")),  # None when the channel hides likes
                    "comments": _int(st.get("commentCount")),  # None when comments are off
                })
    today = date.today().isoformat()
    rows = [
        {
            "metric_date": today, "youtube_video_id": v["video_id"], "source": STATS_SOURCE,
            "snapshot_window": "lifetime", "views": v["views"], "likes": v["likes"], "comments": v["comments"],
            "status_note": f"Lifetime stats; {v['duration_sec']}s; published {v['published_at'][:10]}",
        }
        for v in videos if v["video_id"]
    ]
    if rows:
        db.save_analytics_reports(config.db_path, rows)
    # Remember titles/durations/publish dates for videos that weren't uploaded from the studio.
    meta = {v["video_id"]: {k: v[k] for k in ("title", "published_at", "duration_sec")} for v in videos}
    db.set_preference(config.db_path, "channel_video_meta", json.dumps(meta, ensure_ascii=False))
    logger.info("Synced channel video stats", extra={"context": {"videos": len(videos)}})
    return {"channel": channel_info, "videos": videos}


def latest_channel_stats(db_path: Path) -> dict[str, Any] | None:
    raw = db.get_preference(db_path, CHANNEL_STATS_PREF, "")
    try:
        return json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return None


def fetch_audience_retention(config: AppConfig, video_id: str, published_at: str = "") -> dict[str, Any]:
    """Audience retention curve for one video (YouTube Analytics). Empty when YouTube has no data yet."""
    vid = (video_id or "").strip()
    if not vid:
        raise ValidationError("video_id is required.")
    start = (published_at or "")[:10] or (date.today() - timedelta(days=365)).isoformat()
    resp = execute_youtube_request(
        config=config, method="GET", url=YOUTUBE_ANALYTICS_URL,
        params={
            "ids": "channel==MINE", "startDate": start, "endDate": date.today().isoformat(),
            "metrics": "audienceWatchRatio,relativeRetentionPerformance",
            "dimensions": "elapsedVideoTimeRatio", "filters": f"video=={vid}",
        },
        timeout=30,
    ).json()
    headers = [c.get("name", "") for c in resp.get("columnHeaders") or []]
    points = [dict(zip(headers, r)) for r in resp.get("rows") or []]
    curve = [
        {"position_pct": round(float(p["elapsedVideoTimeRatio"]) * 100, 1),
         "still_watching_pct": round(float(p["audienceWatchRatio"]) * 100, 1),
         "vs_similar_videos": (round(float(p["relativeRetentionPerformance"]), 2)
                               if p.get("relativeRetentionPerformance") is not None else None)}
        for p in points if p.get("elapsedVideoTimeRatio") is not None and p.get("audienceWatchRatio") is not None
    ]
    return {"video_id": vid, "curve": curve, "summary": summarize_retention(curve)}


def summarize_retention(curve: list[dict[str, Any]]) -> list[str]:
    """Plain findings from a retention curve (nothing when there is no curve)."""
    if not curve:
        return ["YouTube has no retention data for this video yet (it appears after enough views, usually 1-3 days)."]

    def at(pct: float) -> float:
        return min(curve, key=lambda p: abs(p["position_pct"] - pct))["still_watching_pct"]

    early, middle, end = at(10), at(50), at(95)
    notes = [f"{early:.0f}% still watching at 10%, {middle:.0f}% at the middle, {end:.0f}% near the end."]
    if early < 60:
        notes.append("Many viewers leave in the first 10%: the opening hook isn't holding them. Get to the point in the first sentence.")
    if middle < early * 0.6:
        notes.append("A big drop before the middle: cut slow parts or repeated points in the first half.")
    rel = [p["vs_similar_videos"] for p in curve if p.get("vs_similar_videos") is not None]
    if rel:
        avg_rel = sum(rel) / len(rel)
        notes.append(
            "Keeps viewers better than similar YouTube videos." if avg_rel > 0.55
            else "Keeps viewers worse than similar YouTube videos." if avg_rel < 0.45
            else "Keeps viewers about as well as similar YouTube videos."
        )
    return notes


def _parse_dt(raw: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def collect_video_performance(db_path: Path) -> list[dict[str, Any]]:
    """One row per uploaded video with its latest real lifetime stats, linked to studio data when known."""
    records = db.list_analytics_records(db_path, limit=5000)
    ideas = {int(i["id"]): i for i in db.list_video_ideas(db_path)}
    try:
        meta = json.loads(db.get_preference(db_path, "channel_video_meta", "") or "{}")
    except json.JSONDecodeError:
        meta = {}
    history = db.list_publishing_history(db_path, limit=500)
    idea_by_vid = {str(h["youtube_video_id"]): int(h["idea_id"]) for h in history if h.get("youtube_video_id")}

    latest: dict[str, dict[str, Any]] = {}
    retention: dict[str, float] = {}
    for row in records:
        vid = str(row.get("youtube_video_id") or "")
        if not vid:
            continue
        if row.get("avg_percentage_viewed") is not None and vid not in retention:
            retention[vid] = float(row["avg_percentage_viewed"])
        if row.get("source") != STATS_SOURCE or row.get("views") is None:
            continue
        prev = latest.get(vid)
        if prev is None or str(row.get("metric_date")) > str(prev.get("metric_date")):
            latest[vid] = row

    now = datetime.now(timezone.utc)
    out: list[dict[str, Any]] = []
    for vid, row in latest.items():
        info = meta.get(vid) or {}
        idea_id = row.get("idea_id") or idea_by_vid.get(vid)
        idea = ideas.get(int(idea_id)) if idea_id else None
        published = _parse_dt(info.get("published_at", ""))
        age_days = max(1.0, (now - published).total_seconds() / 86400) if published else None
        duration = int(info.get("duration_sec") or 0)
        if idea is not None:
            is_short = str(idea.get("script_format") or "").startswith("Shorts")
        else:
            is_short = 0 < duration <= SHORTS_MAX_SECONDS
        views = int(row["views"])
        out.append({
            "video_id": vid,
            "title": info.get("title") or (idea or {}).get("seo_title") or (idea or {}).get("title") or vid,
            "idea_id": int(idea_id) if idea_id else None,
            "category": (idea or {}).get("category") or "",
            "format": "Shorts" if is_short else "Long-form",
            "views": views,
            "likes": row.get("likes"),
            "comments": row.get("comments"),
            "age_days": round(age_days, 1) if age_days else None,
            "views_per_day": round(views / age_days, 1) if age_days else None,
            "like_rate_pct": round(100 * row["likes"] / views, 2) if views and row.get("likes") is not None else None,
            "avg_percentage_viewed": retention.get(vid),
            "hook": str((idea or {}).get("selected_hook") or (idea or {}).get("script_hook") or ""),
        })
    out.sort(key=lambda r: (r["views_per_day"] or 0), reverse=True)
    return out


def _summ(rows: list[dict[str, Any]]) -> dict[str, Any]:
    vpd = [r["views_per_day"] for r in rows if r["views_per_day"] is not None]
    ret = [r["avg_percentage_viewed"] for r in rows if r["avg_percentage_viewed"] is not None]
    likes = [r["like_rate_pct"] for r in rows if r["like_rate_pct"] is not None]
    return {
        "videos": len(rows),
        "median_views": int(median([r["views"] for r in rows])) if rows else 0,
        "median_views_per_day": round(median(vpd), 1) if vpd else None,
        "avg_percent_viewed": round(sum(ret) / len(ret), 1) if ret else None,
        "median_like_rate_pct": round(median(likes), 2) if likes else None,
    }


def build_performance_report(db_path: Path) -> dict[str, Any]:
    """Compare formats, categories and title words using only real stats; suggest what to make next."""
    rows = collect_video_performance(db_path)
    typical_views = median([r["views"] for r in rows]) if rows else 0
    report: dict[str, Any] = {
        "videos": rows,
        "has_enough_data": len(rows) >= MIN_VIDEOS_FOR_COMPARISON and typical_views >= MIN_MEDIAN_VIEWS_FOR_COMPARISON,
    }
    if not rows:
        report["summary"] = "No real video statistics yet. Connect YouTube and click 'Refresh channel stats'."
        report.update(formats={}, categories={}, winning_words=[], next_topics=[], recommendations=[])
        return report

    formats = {f: _summ([r for r in rows if r["format"] == f]) for f in ("Shorts", "Long-form")}
    formats = {k: v for k, v in formats.items() if v["videos"]}
    cats: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if r["category"]:
            cats.setdefault(r["category"], []).append(r)
    categories = {k: _summ(v) for k, v in cats.items()}
    report.update(formats=formats, categories=categories)

    recommendations: list[str] = []
    next_topics: list[dict[str, Any]] = []
    winning_words: list[str] = []
    if len(rows) < MIN_VIDEOS_FOR_COMPARISON:
        report["summary"] = (
            f"Only {len(rows)} video(s) with real stats. Comparisons need at least {MIN_VIDEOS_FOR_COMPARISON}; "
            "keep publishing and refresh stats."
        )
    elif not report["has_enough_data"]:
        report["summary"] = (
            f"{len(rows)} videos, but a typical one has only {typical_views:.0f} views so far. Comparing topics or "
            f"formats means something once a typical video passes {MIN_MEDIAN_VIEWS_FOR_COMPARISON} views; refresh again in a few days."
        )
    else:
        overall = median([r["views_per_day"] for r in rows if r["views_per_day"] is not None] or [0])
        report["summary"] = f"Based on {len(rows)} uploaded videos. Typical video: {overall:.1f} views/day."
        # Formats are compared by how each does against the channel's own typical video, not against each other's raw views.
        for fmt, s in formats.items():
            if s["videos"] >= 2 and s["median_views_per_day"] is not None and overall:
                ratio = s["median_views_per_day"] / overall
                if ratio >= 1.3:
                    recommendations.append(f"{fmt} do {ratio:.1f}x your typical views/day ({s['videos']} videos): make more {fmt}.")
        good_cats = sorted(
            ((c, s) for c, s in categories.items() if s["videos"] >= 2 and s["median_views_per_day"] is not None),
            key=lambda kv: kv[1]["median_views_per_day"], reverse=True,
        )
        if good_cats and overall and good_cats[0][1]["median_views_per_day"] >= overall * 1.2:
            c, s = good_cats[0]
            recommendations.append(f"'{c}' is your strongest category ({s['median_views_per_day']} views/day median over {s['videos']} videos).")
        # Title words that appear in above-typical videos more than in below-typical ones.
        above = [r for r in rows if (r["views_per_day"] or 0) > overall]
        below = [r for r in rows if (r["views_per_day"] or 0) <= overall]
        count_above: dict[str, int] = {}
        count_below: dict[str, int] = {}
        for r in above:
            for t in topic_tokens(r["title"]):
                count_above[t] = count_above.get(t, 0) + 1
        for r in below:
            for t in topic_tokens(r["title"]):
                count_below[t] = count_below.get(t, 0) + 1
        winning_words = [
            w for w, n in sorted(count_above.items(), key=lambda kv: kv[1], reverse=True)
            if n >= 2 and n > count_below.get(w, 0)
        ][:8]
        if winning_words:
            recommendations.append("Words in your better-performing titles: " + ", ".join(winning_words) + ".")
        ret_rows = [r for r in rows if r["avg_percentage_viewed"] is not None]
        if ret_rows:
            low = [r for r in ret_rows if r["avg_percentage_viewed"] < 40]
            if low:
                recommendations.append(
                    f"{len(low)} video(s) keep viewers for under 40% of their length: tighten the first 10 seconds and cut repeats."
                )
        for r in rows[:3]:
            if overall and (r["views_per_day"] or 0) >= overall * 1.5:
                next_topics.append({
                    "seed": r["title"],
                    "why": f"{r['views_per_day']} views/day ({(r['views_per_day'] or 0) / overall:.1f}x your typical video)",
                    "format": r["format"],
                    "category": r["category"],
                })
    report.update(recommendations=recommendations, next_topics=next_topics, winning_words=winning_words)
    return report
