"""Post-publishing Shorts performance monitor (1h/3h/6h/24h/48h/7d snapshots) & historical recommendations."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.logger import get_logger
from services.api_health_service import API_FIX_HINTS, get_api_block, is_permanent_api_error, mark_api_blocked
from services.youtube_analytics_service import fetch_shorts_video_metrics
from services.youtube_auth import get_auth_status

logger = get_logger("shorts_monitoring")

SNAPSHOT_WINDOWS: tuple[tuple[str, int], ...] = (
    ("1h", 1),
    ("3h", 3),
    ("6h", 6),
    ("24h", 24),
    ("48h", 48),
    ("7d", 168),
)


def _parse_iso_utc(raw: str | None) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def get_due_snapshot_windows(
    published_at_utc: datetime,
    recorded_windows: set[str],
    now_utc: datetime | None = None,
) -> list[str]:
    """Return ordered snapshot windows (1h, 3h, 6h, 24h, 48h, 7d) that are due and unrecorded."""
    ref_now = now_utc or datetime.now(timezone.utc)
    if published_at_utc.tzinfo is None:
        published_at_utc = published_at_utc.replace(tzinfo=timezone.utc)
    elapsed_hours = (ref_now - published_at_utc).total_seconds() / 3600.0
    if elapsed_hours < 0:
        return []
    return [
        label
        for label, req_hours in SNAPSHOT_WINDOWS
        if elapsed_hours >= req_hours and label not in recorded_windows
    ]


def run_post_publish_monitoring(
    config: AppConfig,
    *,
    now_utc: datetime | None = None,
    trigger_source: str = "manual",
) -> dict[str, Any]:
    """Collect due 1h-7d performance snapshots for uploaded videos. Never modifies or deletes published videos."""
    if not get_auth_status(config)["authenticated"]:
        return {
            "ok": False,
            "snapshots_collected": 0,
            "skipped": 0,
            "message": "Skipped post-publish monitoring: YouTube OAuth not connected (no fake metrics generated).",
        }

    block = get_api_block(config, "youtube_analytics")
    if block is not None:
        return {
            "ok": False,
            "snapshots_collected": 0,
            "skipped": 0,
            "errors": [],
            "message": (
                f"Skipped post-publish monitoring until {block['until']}: YouTube Analytics API is not set up. "
                + API_FIX_HINTS["youtube_analytics"]
            ),
        }

    ref_now = now_utc or datetime.now(timezone.utc)
    history = db.list_publishing_history(config.db_path, limit=100)
    existing_analytics = db.list_analytics_records(config.db_path, limit=500)

    recorded_by_vid: dict[str, set[str]] = {}
    for row in existing_analytics:
        vid = str(row.get("youtube_video_id") or "").strip()
        win = str(row.get("snapshot_window") or "").strip()
        if vid and win and win != "daily":
            recorded_by_vid.setdefault(vid, set()).add(win)

    collected = 0
    skipped = 0
    errors: list[str] = []

    seen_vids: set[str] = set()
    api_blocked = False
    for pub in history:
        if api_blocked:
            break
        yt_vid = str(pub.get("youtube_video_id") or "").strip()
        if not yt_vid or yt_vid in seen_vids:
            continue
        seen_vids.add(yt_vid)

        pub_ts = _parse_iso_utc(pub.get("published_at") or pub.get("attempted_at"))
        if pub_ts is None:
            skipped += 1
            continue

        due = get_due_snapshot_windows(pub_ts, recorded_by_vid.get(yt_vid, set()), now_utc=ref_now)
        if not due:
            skipped += 1
            continue

        for window_label in due:
            try:
                fetch_shorts_video_metrics(
                    config,
                    yt_vid,
                    snapshot_window=window_label,
                    idea_id=int(pub["idea_id"]) if pub.get("idea_id") else None,
                    save_to_db=True,
                )
                collected += 1
            except StudioError as exc:
                errors.append(f"{yt_vid}@{window_label}: {exc}")
                logger.warning(
                    "Post-publish analytics snapshot failed",
                    extra={"context": {"video_id": yt_vid, "window": window_label, "error": str(exc)[:200]}},
                )
                if is_permanent_api_error(exc):
                    # Every other call would fail the same way: stop now and tell the user how to fix it.
                    mark_api_blocked(config, "youtube_analytics", exc)
                    api_blocked = True
                    break

    msg = f"Collected {collected} post-publish snapshot(s); {skipped} video(s) up to date ({trigger_source})."
    logger.info("Post-publish monitoring run finished", extra={"context": {"collected": collected, "skipped": skipped, "errors": len(errors)}})
    return {
        "ok": len(errors) == 0,
        "snapshots_collected": collected,
        "skipped": skipped,
        "errors": errors,
        "message": msg,
    }


def build_performance_recommendations(db_path: Path) -> dict[str, Any]:
    """Generate grounded recommendations for hooks, topics, formats, and publish hours from real analytics."""
    records = db.list_analytics_records(db_path, limit=500)
    ideas = {int(i["id"]): i for i in db.list_video_ideas(db_path)}
    history = db.list_publishing_history(db_path, limit=200)
    pub_hour_by_vid: dict[str, int] = {}
    for h in history:
        vid = str(h.get("youtube_video_id") or "").strip()
        dt = _parse_iso_utc(h.get("published_at") or h.get("attempted_at"))
        if vid and dt and vid not in pub_hour_by_vid:
            pub_hour_by_vid[vid] = dt.hour

    # Deduplicate latest real non-null snapshot per uploaded video
    latest_by_vid: dict[str, dict[str, Any]] = {}
    for row in records:
        vid = str(row.get("youtube_video_id") or "").strip()
        if not vid or row.get("views") is None:
            continue
        prev = latest_by_vid.get(vid)
        if prev is None or int(row.get("views") or 0) >= int(prev.get("views") or 0):
            latest_by_vid[vid] = row

    if len(latest_by_vid) < 1:
        return {
            "has_sufficient_data": False,
            "summary": "Insufficient real YouTube Analytics data yet. Connect OAuth and collect post-publish snapshots before applying metric-driven adjustments.",
            "recommended_hooks": [],
            "recommended_categories": [],
            "recommended_formats": [],
            "recommended_publish_hours_utc": [],
        }

    category_stats: dict[str, list[float]] = {}
    format_stats: dict[str, list[float]] = {}
    hour_stats: dict[int, list[float]] = {}
    hook_winners: list[tuple[float, str, str]] = []

    for vid, metric in latest_by_vid.items():
        views = float(metric.get("views") or 0)
        # Weight by how much of the video people watched only when YouTube reported it; never assume a value.
        pct = metric.get("avg_percentage_viewed")
        score = views * (float(pct) / 100.0) if pct is not None else views
        idea_id = metric.get("idea_id")
        idea = ideas.get(int(idea_id)) if idea_id else None
        if idea:
            cat = str(idea.get("category") or "AI")
            fmt = str(idea.get("script_format") or "Shorts (30-60s)")
            category_stats.setdefault(cat, []).append(score)
            format_stats.setdefault(fmt, []).append(score)
            hook_txt = str(idea.get("selected_hook") or idea.get("script_hook") or "").strip()
            if hook_txt:
                hook_winners.append((score, hook_txt, idea["title"]))
        if vid in pub_hour_by_vid:
            hour_stats.setdefault(pub_hour_by_vid[vid], []).append(score)

    best_cats = sorted(category_stats.items(), key=lambda kv: sum(kv[1]) / len(kv[1]), reverse=True)
    best_fmts = sorted(format_stats.items(), key=lambda kv: sum(kv[1]) / len(kv[1]), reverse=True)
    best_hours = sorted(hour_stats.items(), key=lambda kv: sum(kv[1]) / len(kv[1]), reverse=True)
    hook_winners.sort(key=lambda x: x[0], reverse=True)

    return {
        "has_sufficient_data": True,
        "videos_analyzed": len(latest_by_vid),
        "summary": f"Based on {len(latest_by_vid)} published video(s) with verified YouTube Analytics metrics.",
        "recommended_hooks": [f"{h[1]} (from '{h[2]}')" for h in hook_winners[:3]],
        "recommended_categories": [c[0] for c in best_cats[:3]],
        "recommended_formats": [f[0] for f in best_fmts[:2]],
        "recommended_publish_hours_utc": [f"{hr:02d}:00 UTC" for hr, _ in best_hours[:3]],
    }
