"""Real YouTube demand / competition data for topic research (YouTube Data API v3).

Everything here is measured from live search results; nothing is estimated by AI. When no access is
available (no YOUTUBE_API_KEY and no connected channel) the result says so and scoring falls back to
the AI's judgement, clearly labelled.

Quota: one topic costs about 102 units (search.list 100 + videos.list 1 + channels.list 1) out of the
default 10,000 a day. An upload costs about 1,600, so a 5-topic research run leaves plenty for uploads.
"""

from __future__ import annotations

import math
import os
import statistics
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from config.settings import AppConfig
from core.logger import get_logger, redact_sensitive_text

logger = get_logger("youtube_market")

API_BASE = "https://www.googleapis.com/youtube/v3"
QUOTA_UNITS_PER_TOPIC = 102
_CACHE_TTL_SECONDS = 6 * 3600
_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}

BIG_CHANNEL_SUBSCRIBERS = 1_000_000
VIRAL_VIEWS = 1_000_000
RECENT_DAYS = 90


def _access(config: AppConfig) -> tuple[str, str, str]:
    """Return (mode, credential, reason). mode is "key", "oauth" or "" (no access)."""
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if api_key:
        return "key", api_key, ""
    try:
        from services.youtube_auth import get_auth_status, get_valid_access_token

        status = get_auth_status(config)
        scopes = " ".join(status.get("scopes") or [])
        if status.get("authenticated") and "youtube.readonly" in scopes:
            return "oauth", get_valid_access_token(config), ""
        if status.get("authenticated"):
            return "", "", "Your connected channel lacks read access; reconnect YouTube in Settings."
    except Exception as exc:  # noqa: BLE001 - any auth problem means "no access", reported to the user
        return "", "", redact_sensitive_text(f"YouTube login could not be used: {exc}")
    return "", "", (
        "No YouTube access: connect your channel in Settings (or set YOUTUBE_API_KEY) to score topics "
        "with real YouTube data."
    )


def youtube_research_available(config: AppConfig) -> tuple[bool, str]:
    mode, _, reason = _access(config)
    return bool(mode), reason


def _get(endpoint: str, params: dict[str, Any], mode: str, credential: str, timeout: int = 12) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    query = dict(params)
    if mode == "key":
        query["key"] = credential
    else:
        headers["Authorization"] = f"Bearer {credential}"
    resp = requests.get(f"{API_BASE}/{endpoint}", params=query, headers=headers, timeout=timeout)
    if resp.status_code == 403 and "quota" in resp.text.lower():
        raise RuntimeError("YouTube API daily quota is used up; real data will be available again tomorrow.")
    resp.raise_for_status()
    return resp.json()


def _parse_time(raw: str) -> datetime | None:
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _clamp(value: float, low: float = 0.0, high: float = 10.0) -> float:
    return round(max(low, min(high, value)), 1)


def score_market(videos: list[dict[str, Any]], total_results: int, now: datetime | None = None) -> dict[str, Any]:
    """Turn measured search results into 0-10 demand / competition / opportunity scores.

    demand       - median views per day of the videos YouTube ranks for this search (log scale:
                   10/day = 2, 100/day = 4, 1,000/day = 6, 10,000/day = 8).
    competition  - how much of the first page belongs to 1M+ subscriber channels and 1M+ view videos,
                   plus how crowded the search is.
    opportunity  - high demand that is not locked up by big channels.
    """
    now = now or datetime.now(timezone.utc)
    per_day: list[float] = []
    views: list[int] = []
    recent = big = viral = 0
    for vid in videos:
        v = int(vid.get("views") or 0)
        views.append(v)
        published = _parse_time(str(vid.get("published_at") or ""))
        age_days = max(1.0, (now - published).total_seconds() / 86400) if published else 365.0
        per_day.append(v / age_days)
        if published and (now - published) <= timedelta(days=RECENT_DAYS):
            recent += 1
        if int(vid.get("subscribers") or 0) >= BIG_CHANNEL_SUBSCRIBERS:
            big += 1
        if v >= VIRAL_VIEWS:
            viral += 1
    n = len(videos)
    if n == 0:
        return {"sample_size": 0, "demand_score": 0.0, "competition_score": 0.0, "opportunity_score": 0.0}
    median_vpd = statistics.median(per_day)
    demand = _clamp(2.0 * math.log10(median_vpd + 1))
    crowd = min(1.0, total_results / 500_000) if total_results else 0.0
    competition = _clamp(10 * (0.5 * big / n + 0.3 * viral / n + 0.2 * crowd))
    opportunity = _clamp(0.6 * demand + 0.4 * (10 - competition))
    return {
        "sample_size": n,
        "median_views": int(statistics.median(views)),
        "median_views_per_day": round(median_vpd, 1),
        "recent_share": round(recent / n, 2),
        "big_channel_share": round(big / n, 2),
        "viral_share": round(viral / n, 2),
        "demand_score": demand,
        "competition_score": competition,
        "opportunity_score": opportunity,
        "trending": recent / n >= 0.4,
    }


def fetch_market_signals(
    config: AppConfig,
    query: str,
    is_short: bool = False,
    region: str = "IN",
    language: str = "",
    max_results: int = 10,
) -> dict[str, Any]:
    """Search YouTube for ``query`` and measure demand and competition from the real results.

    Returns {"available": False, "reason": ...} when there is no access or the request fails.
    """
    clean_q = " ".join(str(query or "").split())[:120]
    fmt = "shorts" if is_short else "long"
    cache_key = (clean_q.lower(), fmt, region)
    cached = _CACHE.get(cache_key)
    if cached and time.time() - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]

    mode, credential, reason = _access(config)
    if not mode:
        return {"available": False, "reason": reason, "query": clean_q}
    try:
        search_params: dict[str, Any] = {
            "part": "snippet",
            "q": clean_q,
            "type": "video",
            "maxResults": max(1, min(max_results, 25)),
            "order": "relevance",
            "regionCode": region,
            # Shorts are under 4 minutes; long-form explainers are usually 4-20 minutes.
            "videoDuration": "short" if is_short else "medium",
        }
        if language:
            search_params["relevanceLanguage"] = language
        search = _get("search", search_params, mode, credential)
        total_results = int((search.get("pageInfo") or {}).get("totalResults") or 0)
        ids = [it.get("id", {}).get("videoId") for it in search.get("items", [])]
        ids = [i for i in ids if i]
        videos: list[dict[str, Any]] = []
        if ids:
            vids = _get("videos", {"part": "snippet,statistics", "id": ",".join(ids)}, mode, credential)
            channel_ids = sorted({it["snippet"].get("channelId", "") for it in vids.get("items", []) if it.get("snippet")})
            subs: dict[str, int] = {}
            if channel_ids:
                chans = _get("channels", {"part": "statistics", "id": ",".join(channel_ids[:50])}, mode, credential)
                for ch in chans.get("items", []):
                    stats = ch.get("statistics") or {}
                    if not stats.get("hiddenSubscriberCount"):
                        subs[ch.get("id", "")] = int(stats.get("subscriberCount") or 0)
            for it in vids.get("items", []):
                snip = it.get("snippet") or {}
                stats = it.get("statistics") or {}
                videos.append(
                    {
                        "title": str(snip.get("title", ""))[:150],
                        "channel": str(snip.get("channelTitle", ""))[:80],
                        "published_at": str(snip.get("publishedAt", "")),
                        "views": int(stats.get("viewCount") or 0),
                        "subscribers": subs.get(snip.get("channelId", ""), 0),
                        "url": f"https://www.youtube.com/watch?v={it.get('id', '')}",
                    }
                )
    except Exception as exc:  # noqa: BLE001 - network/API errors become an honest "not available"
        msg = redact_sensitive_text(f"YouTube search failed: {exc}")
        logger.warning(msg)
        return {"available": False, "reason": msg, "query": clean_q}

    result: dict[str, Any] = {
        "available": True,
        "source": "YouTube Data API v3 (search + videos + channels)",
        "query": clean_q,
        "format": fmt,
        "region": region,
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_results_estimate": total_results,
        "quota_units": QUOTA_UNITS_PER_TOPIC,
        "top_videos": sorted(videos, key=lambda v: v["views"], reverse=True)[:5],
    }
    result.update(score_market(videos, total_results))
    _CACHE[cache_key] = (time.time(), result)
    return result


def describe_signals(signals: dict[str, Any]) -> str:
    """One-line plain summary for the UI and the AI prompt."""
    if not signals.get("available"):
        return signals.get("reason") or "No YouTube data."
    if not signals.get("sample_size"):
        return f"YouTube returned no {signals.get('format', '')} videos for this search (very low demand or too niche)."
    level = lambda s: "high" if s >= 7 else ("medium" if s >= 4 else "low")  # noqa: E731
    trend = " Many results are recent (trending)." if signals.get("trending") else ""
    return (
        f"Demand {level(signals['demand_score'])} ({signals['demand_score']}/10: median "
        f"{signals['median_views_per_day']:,.0f} views/day, median {signals['median_views']:,} views); "
        f"competition {level(signals['competition_score'])} ({signals['competition_score']}/10: "
        f"{int(signals['big_channel_share'] * 100)}% of top results from 1M+ subscriber channels).{trend}"
    )
