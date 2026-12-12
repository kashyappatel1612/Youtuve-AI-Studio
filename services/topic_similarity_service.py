"""Duplicate / repetitive topic detection by meaning-bearing words, not exact titles.

"5 AI tools for students" and "5 Free AI Tools Every Student Needs" share the same subject words
(ai, tool, student) even though the titles differ, so they are flagged as the same topic.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core import database as db

DUPLICATE_THRESHOLD = 0.6  # treat as the same topic
SIMILAR_THRESHOLD = 0.45  # worth a warning

_STOPWORDS = {
    # English filler and title words that don't define a topic
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "by", "at", "from", "is", "are",
    "be", "it", "its", "this", "that", "these", "those", "you", "your", "we", "our", "my", "i", "me",
    "how", "what", "why", "when", "which", "who", "can", "will", "do", "does", "use", "using", "vs",
    "best", "top", "new", "free", "every", "need", "needs", "must", "know", "ultimate", "complete",
    "guide", "explained", "tips", "tricks", "easy", "simple", "secret", "secrets", "really", "actually",
    "full", "step", "steps", "way", "ways", "things", "thing", "more", "most", "less", "than", "into",
    "about", "should", "never", "always", "just", "only", "now", "today", "here", "there", "make",
    # Hinglish fillers
    "kaise", "kya", "kyu", "kyun", "hai", "hain", "ke", "ki", "ka", "ko", "se", "me", "mein", "aur",
    "ye", "yeh", "wo", "woh", "apne", "apna", "apni", "sab", "sabse", "bhi", "nahi", "karo", "kare",
    "karein", "karna", "jaane", "jaaniye", "seekho", "sikho",
    # Hindi (Devanagari) fillers
    "कैसे", "क्या", "क्यों", "है", "हैं", "के", "की", "का", "को", "से", "में", "और", "यह", "ये", "वो",
    "अपने", "अपना", "सबसे", "भी", "नहीं",
}

_TOKEN_RE = re.compile(r"[a-z0-9]+|[ऀ-ॿ]+")


def topic_tokens(title: str) -> set[str]:
    """Subject words of a title: lowercased, fillers and bare numbers removed, simple plural folding."""
    tokens: set[str] = set()
    for raw in _TOKEN_RE.findall((title or "").lower()):
        if raw in _STOPWORDS or raw.isdigit():
            continue
        word = raw
        if word.isascii() and len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        tokens.add(word)
    return tokens


def topic_similarity(title_a: str, title_b: str) -> float:
    """0..1 similarity: average of Jaccard and overlap-of-the-shorter-title."""
    a, b = topic_tokens(title_a), topic_tokens(title_b)
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if not inter:
        return 0.0
    jaccard = inter / len(a | b)
    overlap = inter / min(len(a), len(b))
    return round((jaccard + overlap) / 2, 2)


def find_similar_topics(
    db_path: Path,
    title: str,
    exclude_id: int | None = None,
    threshold: float = SIMILAR_THRESHOLD,
    limit: int = 3,
    existing: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Existing videos (including archived and published ones) whose topic matches ``title``."""
    ideas = existing if existing is not None else db.list_video_ideas(db_path, include_archived=True)
    matches: list[dict[str, Any]] = []
    for idea in ideas:
        if exclude_id is not None and int(idea["id"]) == int(exclude_id):
            continue
        sim = topic_similarity(title, str(idea.get("title") or ""))
        if sim >= threshold:
            matches.append(
                {
                    "idea_id": int(idea["id"]),
                    "title": idea.get("title", ""),
                    "similarity": sim,
                    "stage": idea.get("current_stage", ""),
                    "archived": bool(idea.get("is_archived")),
                    "duplicate": sim >= DUPLICATE_THRESHOLD,
                }
            )
    matches.sort(key=lambda m: m["similarity"], reverse=True)
    return matches[:limit]


def duplicate_warning(matches: list[dict[str, Any]]) -> str:
    if not matches:
        return ""
    top = matches[0]
    kind = "Very likely the same topic as" if top["duplicate"] else "Similar to"
    extra = f" (+{len(matches) - 1} more)" if len(matches) > 1 else ""
    return f"{kind} #{top['idea_id']} \"{top['title']}\" ({int(top['similarity'] * 100)}% match){extra}."
