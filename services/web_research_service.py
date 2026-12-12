"""Lightweight web & optional YouTube source retrieval for the Research Agent."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import quote

import requests

from core.logger import get_logger, redact_sensitive_text

logger = get_logger("web_research")

_HEADERS = {"User-Agent": "YouTubeAIStudio/1.0 (ResearchAgent; +local)"}


@dataclass(frozen=True)
class SourceReference:
    """A real external reference fetched during topic research."""

    source_name: str
    title: str
    url: str
    snippet: str
    reliability_note: str


@dataclass
class ResearchEvidenceBundle:
    """Container of fetched external references, optional competitors, and warnings."""

    query: str
    references: list[SourceReference] = field(default_factory=list)
    competing_videos: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def fetch_wikipedia_sources(query: str, max_results: int = 3, timeout: int = 8) -> tuple[list[SourceReference], str | None]:
    """Query Wikipedia's public search API for reliable background references."""
    try:
        resp = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": max_results,
                "format": "json",
            },
            headers=_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        items = resp.json().get("query", {}).get("search", [])
        refs: list[SourceReference] = []
        for item in items:
            title = str(item.get("title", "")).strip()
            raw_snippet = str(item.get("snippet", "")).replace('<span class="searchmatch">', "").replace("</span>", "")
            if title:
                refs.append(
                    SourceReference(
                        source_name="Wikipedia",
                        title=title,
                        url=f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}",
                        snippet=raw_snippet[:350],
                        reliability_note="Encyclopedic background source (verify primary citations)",
                    )
                )
        return refs, None
    except requests.RequestException as exc:
        return [], redact_sensitive_text(f"Wikipedia lookup unavailable: {exc}")


def fetch_hackernews_sources(query: str, max_results: int = 3, timeout: int = 8) -> tuple[list[SourceReference], str | None]:
    """Query Hacker News Algolia API for real tech/AI/business discussions."""
    try:
        resp = requests.get(
            "https://hn.algolia.com/api/v1/search",
            params={"query": query, "tags": "story", "hitsPerPage": max_results},
            headers=_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        hits = resp.json().get("hits", [])
        refs: list[SourceReference] = []
        for hit in hits:
            title = str(hit.get("title") or "").strip()
            url = str(hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID', '')}").strip()
            points = hit.get("points")
            comments = hit.get("num_comments")
            if title:
                refs.append(
                    SourceReference(
                        source_name="Hacker News",
                        title=title,
                        url=url,
                        snippet=f"HN community discussion (points: {points}, comments: {comments}).",
                        reliability_note="Tech community signal (verify linked primary article)",
                    )
                )
        return refs, None
    except requests.RequestException as exc:
        return [], redact_sensitive_text(f"Hacker News lookup unavailable: {exc}")


def fetch_duckduckgo_instant(query: str, timeout: int = 8) -> tuple[list[SourceReference], str | None]:
    """Query DuckDuckGo Instant Answer API for quick topic definitions/URLs."""
    try:
        resp = requests.get(
            "https://api.duckduckgo.com/",
            params={"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"},
            headers=_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        refs: list[SourceReference] = []
        abstract = str(data.get("AbstractText") or "").strip()
        abstract_url = str(data.get("AbstractURL") or "").strip()
        heading = str(data.get("Heading") or query).strip()
        if abstract and abstract_url:
            refs.append(
                SourceReference(
                    source_name=str(data.get("AbstractSource") or "DuckDuckGo Instant Answer"),
                    title=heading,
                    url=abstract_url,
                    snippet=abstract[:350],
                    reliability_note="Reference summary (verify primary source)",
                )
            )
        return refs, None
    except requests.RequestException as exc:
        return [], redact_sensitive_text(f"DuckDuckGo lookup unavailable: {exc}")


def fetch_youtube_competitors(query: str, max_results: int = 5, timeout: int = 8) -> tuple[list[dict[str, str]], str | None]:
    """Query YouTube Data API v3 search ONLY when YOUTUBE_API_KEY is configured."""
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if not api_key:
        return [], (
            "YOUTUBE_API_KEY not configured — competing YouTube videos were not queried "
            "(no competitor stats fabricated)."
        )

    try:
        resp = requests.get(
            "https://www.googleapis.com/youtube/v3/search",
            params={
                "part": "snippet",
                "q": query,
                "type": "video",
                "maxResults": max_results,
                "key": api_key,
            },
            headers=_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        items = resp.json().get("items", [])
        videos: list[dict[str, str]] = []
        for item in items:
            snippet = item.get("snippet", {})
            vid_id = item.get("id", {}).get("videoId", "")
            if vid_id:
                videos.append(
                    {
                        "title": str(snippet.get("title", "")),
                        "channel": str(snippet.get("channelTitle", "")),
                        "published_at": str(snippet.get("publishedAt", "")),
                        "url": f"https://www.youtube.com/watch?v={vid_id}",
                    }
                )
        return videos, None
    except requests.RequestException as exc:
        return [], redact_sensitive_text(f"YouTube Data API search failed: {exc}")


def gather_research_evidence(query: str) -> ResearchEvidenceBundle:
    """Gather real external references and optional YouTube competitors without inventing data."""
    bundle = ResearchEvidenceBundle(query=query)

    for fetcher in (fetch_wikipedia_sources, fetch_hackernews_sources):
        refs, warn = fetcher(query)
        bundle.references.extend(refs)
        if warn:
            bundle.warnings.append(warn)

    ddg_refs, ddg_warn = fetch_duckduckgo_instant(query)
    bundle.references.extend(ddg_refs)
    if ddg_warn:
        bundle.warnings.append(ddg_warn)

    competitors, yt_warn = fetch_youtube_competitors(query)
    bundle.competing_videos.extend(competitors)
    if yt_warn:
        bundle.warnings.append(yt_warn)

    logger.info(
        "Gathered external research evidence",
        extra={
            "context": {
                "query": query,
                "references_count": len(bundle.references),
                "competitors_count": len(bundle.competing_videos),
                "warnings_count": len(bundle.warnings),
            }
        },
    )
    return bundle
