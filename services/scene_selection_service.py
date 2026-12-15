"""Choose a licensed visual for each scene and music for each video (Phase 3).

Order for a scene: your media library first, then stock sources, then AI pictures, then a text slide.
Library items are ranked by how well their title and tags match the scene's keywords, then by shape,
resolution and how recently they were used. Nothing here guesses a licence: library items were checked
when they were added, and anything with a licence problem or a missing file is never offered.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from config.settings import AppConfig
from core.exceptions import StudioError
from core.logger import get_logger
from services.media_library_service import MEDIA_CATEGORIES, get_media, list_media

logger = get_logger("scene_selection")

AI_PROVIDERS = frozenset({"cloudflare_ai", "gemini_imagen", "ai_generated"})
RENDERABLE_VIDEO_SUFFIXES = {".mp4", ".mov"}  # what the PyAV renderer reads for clips
RECENT_DAYS = 14
MIN_STOCK_SIDE = 1000  # AI pictures and rawpixel files are 1024 px: soft in 1080p, far better than a text slide

_STOP = frozenset(
    """a an the and or but if then than that this these those there their they them we you your our
    for from with without into onto over under about above below between through during before after
    of on in at to by as is are was were be been being has have had do does did not no yes can could
    will would should may might must just very more most less much many few some any each every all
    its it's it he she his her him who whom what which when where why how also only even still such
    own same other another new old one two three first last next like get got make made use used using
    video videos scene scenes image images picture photo photos shot clip footage style cinematic
    concept background abstract modern realistic high quality detailed view close closeup up now today""".split()
)

# Extra words that point to a media category (the category's own label and search words count too).
_CATEGORY_HINTS: dict[str, tuple[str, ...]] = {
    "technology": ("tech", "ai", "robot", "computer", "software", "data", "digital", "code", "chip", "internet",
                   "phone", "smartphone", "app", "cyber", "network", "server", "gadget", "machine", "algorithm"),
    "business": ("money", "market", "stock", "startup", "company", "economy", "bank", "investment", "career",
                 "office", "meeting", "sales", "trading", "price", "crypto", "finance", "business"),
    "nature": ("forest", "river", "ocean", "sea", "animal", "wildlife", "climate", "tree", "plant", "mountain",
               "weather", "environment", "earth", "water", "rain"),
    "space": ("space", "planet", "galaxy", "star", "moon", "mars", "rocket", "nasa", "astronaut", "universe",
              "orbit", "satellite", "cosmos", "telescope"),
    "science": ("science", "lab", "laboratory", "research", "experiment", "physics", "chemistry", "biology",
                "health", "medical", "brain", "dna", "education", "school", "study", "student"),
    "history": ("history", "ancient", "war", "empire", "king", "museum", "historical", "century", "mystery",
                "temple", "ruins", "civilization"),
    "lifestyle": ("people", "life", "family", "friends", "food", "travel", "home", "habit", "sleep", "fitness",
                  "relationship", "health"),
    "motivation": ("success", "motivation", "goal", "discipline", "dream", "achieve", "winner", "mindset",
                   "growth", "focus", "sunrise", "hustle"),
    "cities": ("city", "street", "building", "architecture", "skyline", "urban", "traffic", "road", "bridge",
               "town", "night"),
    "cinematic": ("cinematic", "aerial", "landscape", "drone", "sunset", "epic"),
}

_MUSIC_HINTS: dict[str, tuple[str, ...]] = {
    "technology": ("tech", "technology", "ai", "future", "futuristic", "digital", "science", "software", "robot",
                   "computer", "data", "innovation", "gadget"),
    "corporate": ("business", "finance", "money", "career", "professional", "corporate", "market", "startup",
                  "economy", "investment", "productivity"),
    "documentary": ("history", "story", "documentary", "explainer", "education", "informative", "facts",
                    "explained", "how", "why"),
    "suspense": ("mystery", "dark", "tension", "crime", "suspense", "secret", "scary", "horror", "unsolved",
                 "danger", "conspiracy"),
    "motivational": ("motivation", "success", "energetic", "upbeat", "discipline", "goal", "mindset",
                     "inspiring", "hustle", "habit"),
    "ambient": ("calm", "nature", "relaxing", "chill", "peaceful", "meditation", "sleep", "slow"),
    "cinematic": ("epic", "cinematic", "emotional", "inspiring", "hopeful", "dramatic", "space", "universe"),
}


# ---------------------------------------------------------------- words and keywords

def words(text: str) -> list[str]:
    """Lower-case English words worth matching (stop words dropped, simple plurals folded)."""
    out: list[str] = []
    for w in re.findall(r"[a-z][a-z0-9]+", (text or "").lower()):
        if len(w) < 3 and w != "ai":
            continue
        if w.endswith("ies") and len(w) > 4:
            w = w[:-3] + "y"
        elif w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
            w = w[:-1]
        if w not in _STOP:
            out.append(w)
    return out


def scene_terms(scene: dict[str, Any]) -> dict[str, Any]:
    """The scene's search phrases and match words: keywords count most, the narration a little."""
    phrases = [str(k).strip() for k in (scene.get("stock_keywords") or []) if str(k).strip()][:3]
    key = set()
    for p in phrases:
        key.update(words(p))
    context = set(words(f"{scene.get('narration', '')} {scene.get('script_visual_hint', '')}")) - key
    return {"phrases": phrases, "key": key, "context": context}


def media_category_for(idea: dict[str, Any], scenes: list[dict[str, Any]] | None = None) -> str:
    """The media category that best fits the video (used for new downloads and as a ranking hint)."""
    text = f"{idea.get('category', '')} {idea.get('title', '')} {idea.get('niche', '')}"
    for sc in scenes or []:
        text += " " + " ".join(str(k) for k in sc.get("stock_keywords") or [])
    bag = Counter(words(text))
    best, best_score = "cinematic", 0.0
    for key, (label, search) in MEDIA_CATEGORIES.items():
        vocab = set(words(label)) | set(words(" ".join(search))) | set(_CATEGORY_HINTS.get(key, ()))
        score = sum(n for w, n in bag.items() if w in vocab)
        if key in words(str(idea.get("category", ""))):
            score += 3
        if score > best_score:
            best, best_score = key, score
    return best


# ---------------------------------------------------------------- library ranking

def _orient_for(aspect: str) -> str:
    return "portrait" if aspect == "9:16" else "landscape"


def _recent(iso: str | None, days: int = RECENT_DAYS) -> bool:
    if not iso:
        return False
    try:
        when = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - when < timedelta(days=days)


def asset_words(asset: dict[str, Any]) -> set[str]:
    return set(words(f"{asset.get('title', '')} {' '.join(asset.get('tags') or [])}"))


def score_asset(asset: dict[str, Any], terms: dict[str, Any], *, aspect: str, category: str) -> dict[str, Any]:
    """Score one library item for a scene. Returns score, matched words and plain reasons."""
    have = asset_words(asset)
    key_hits = sorted(terms["key"] & have)
    ctx_hits = sorted(terms["context"] & have)
    score = 3.0 * len(key_hits) + 1.0 * len(ctx_hits)
    reasons: list[str] = []
    if key_hits or ctx_hits:
        reasons.append("Matches " + ", ".join((key_hits + ctx_hits)[:5]))
    if asset.get("category") == category:
        score += 1.5
        reasons.append(f"Category {asset.get('category_label') or category}")
    want = _orient_for(aspect)
    shape = asset.get("orientation") or ""
    if shape == want:
        score += 2
        reasons.append("Right shape")
    elif shape in {"portrait", "landscape"}:
        score -= 2
        reasons.append("Other shape (cropped)")
    longest = max(int(asset.get("width") or 0), int(asset.get("height") or 0))
    if asset.get("low_res"):
        score -= 2
        reasons.append("Low resolution")
    elif longest >= 1920:
        score += 1
    if asset.get("kind") == "video":
        score += 1
        reasons.append("Moving clip")
    if asset.get("provider") in AI_PROVIDERS:
        score -= 2
        reasons.append("AI picture")
    if asset.get("favourite"):
        score += 1
        reasons.append("Favourite")
    if asset.get("duplicate_of"):
        score -= 1
    used = int(asset.get("usage_count") or 0)
    if _recent(asset.get("last_used_at")):
        score -= 2
        reasons.append("Used recently")
    elif used == 0:
        score += 0.5
        reasons.append("Not used yet")
    score -= min(1.5, 0.25 * used)
    strong = bool(key_hits) or len(ctx_hits) >= 2
    return {"score": round(score, 2), "matched": key_hits + ctx_hits, "strong_match": strong, "reasons": reasons}


def _usable(asset: dict[str, Any]) -> str:
    """Why a library item can't go in a video, or '' if it can."""
    if asset.get("problems"):
        return asset["problems"][0]
    if asset.get("kind") == "video" and Path(asset["file_path"]).suffix.lower() not in RENDERABLE_VIDEO_SUFFIXES:
        return "Clip format the renderer can't read (use MP4 or MOV)."
    return ""


def rank_library_for_scene(
    config: AppConfig,
    idea: dict[str, Any],
    scene: dict[str, Any],
    *,
    aspect: str,
    category: str = "",
    exclude_ids: set[int] | None = None,
    library: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Every usable library picture and clip, best match first, each with its score and reasons."""
    terms = scene_terms(scene)
    category = category or media_category_for(idea, [scene])
    exclude = exclude_ids or set()
    out: list[dict[str, Any]] = []
    for asset in library if library is not None else list_media(config.db_path):
        if _usable(asset):
            continue
        ranked = {**asset, **score_asset(asset, terms, aspect=aspect, category=category)}
        ranked["in_this_video"] = int(asset["id"]) in exclude
        out.append(ranked)
    out.sort(key=lambda a: (a["in_this_video"], not a["strong_match"], -a["score"], a.get("last_used_at") or "", a["id"]))
    return out


def pick_library_asset(
    config: AppConfig,
    idea: dict[str, Any],
    scene: dict[str, Any],
    *,
    aspect: str,
    exclude_ids: set[int],
    ai: str = "exclude",
    library: list[dict[str, Any]] | None = None,
    kind: str = "",
) -> dict[str, Any] | None:
    """The best library item that clearly matches the scene and isn't already in this video.

    ai: "exclude" (real photos and clips only), "only" (reuse earlier AI pictures) or "any".
    kind: "video" or "image" to take only clips or only pictures ("" for either).
    """
    for cand in rank_library_for_scene(config, idea, scene, aspect=aspect, exclude_ids=exclude_ids, library=library):
        if cand["in_this_video"] or not cand["strong_match"] or (kind and cand.get("kind") != kind):
            continue
        is_ai = cand.get("provider") in AI_PROVIDERS
        if (ai == "exclude" and is_ai) or (ai == "only" and not is_ai):
            continue
        return cand
    return None


# ---------------------------------------------------------------- Openverse (no key) for a scene

def find_openverse_picture(
    config: AppConfig,
    scene: dict[str, Any],
    *,
    aspect: str,
    category: str,
    exclude_ids: set[int],
    metrics: dict[str, Any],
) -> int | None:
    """Search Openverse photographs for the scene's keywords and add the best clear match to the library.

    Only CC0, CC BY and Public Domain photos (the search itself filters that, and the licence is read
    again by id before download). A result must share a keyword with the scene in its title or tags.
    Returns the library id, or None.
    """
    from services.media_sources_service import download_media, search_media

    if metrics.get("openverse_blocked"):
        return None
    terms = scene_terms(scene)
    queries = list(terms["phrases"][:2])
    if terms["phrases"]:
        short = " ".join(words(terms["phrases"][0])[:2])
        if short and short not in queries:
            queries.append(short)
    orient = _orient_for(aspect)
    for query in queries[:3]:
        metrics["openverse_calls"] = int(metrics.get("openverse_calls", 0)) + 1
        try:
            found = search_media(config, "openverse", "image", category, query=query, orient=orient)
        except StudioError as exc:
            metrics["openverse_blocked"] = True  # busy, offline or refused: don't keep asking during this run
            logger.warning("Openverse scene search skipped", extra={"context": {"query": query, "error": str(exc)}})
            return None
        best, best_score = None, 0
        for cand in found.get("results") or []:
            if cand.get("in_library_id") and int(cand["in_library_id"]) in exclude_ids:
                continue
            longest = max(int(cand.get("width") or 0), int(cand.get("height") or 0))
            if longest and longest < MIN_STOCK_SIDE:
                continue
            have = set(words(f"{cand.get('title', '')} {' '.join(cand.get('tags') or [])}"))
            hits = len(terms["key"] & have) * 3 + len(terms["context"] & have)
            if hits > best_score:
                best, best_score = cand, hits
        if best is None or best_score < 3:
            continue
        if best.get("in_library_id"):
            return int(best["in_library_id"])
        try:
            ok, msg, asset_id = download_media(config, "openverse", "image", str(best["id"]), category)
        except StudioError as exc:
            logger.warning("Openverse download skipped", extra={"context": {"id": best.get("id"), "error": str(exc)}})
            continue
        if asset_id is not None and int(asset_id) not in exclude_ids:
            metrics["openverse_added"] = int(metrics.get("openverse_added", 0)) + (1 if ok else 0)
            saved = get_media(config.db_path, int(asset_id)) or {}
            if max(int(saved.get("width") or 0), int(saved.get("height") or 0)) < MIN_STOCK_SIDE:
                # The file turned out smaller than listed: keep it in the library, but don't blur this scene with it.
                exclude_ids.add(int(asset_id))
                logger.info("Openverse picture too small for a scene", extra={"context": {"id": best.get("id")}})
                continue
            return int(asset_id)
        logger.info("Openverse result not used", extra={"context": {"id": best.get("id"), "message": msg}})
    return None


# ---------------------------------------------------------------- Wikimedia Commons clips (no key) for a scene

def clip_search_queries(scene: dict[str, Any]) -> list[str]:
    """Short searches work best on Commons: each keyword phrase, then its first two words."""
    terms = scene_terms(scene)
    out: list[str] = []
    for phrase in terms["phrases"][:3]:
        for q in (phrase, " ".join(words(phrase)[:2])):
            q = q.strip()
            if q and q.lower() not in {o.lower() for o in out}:
                out.append(q)
    return out[:4]


def score_clip_candidate(cand: dict[str, Any], terms: dict[str, Any], *, aspect: str, need_sec: float) -> float:
    """How well a Commons clip fits a scene. 0 means it must not be used.

    A scene keyword has to appear in the clip's title or categories; words that only appear in its longer
    description, or match only the narration, add a little but never qualify a clip on their own.
    """
    named = set(words(f"{cand.get('title', '')} {' '.join(cand.get('tags') or [])}"))
    described = set(words(str(cand.get("description") or ""))) - named
    key_named = terms["key"] & named
    if not key_named:
        return 0.0
    hits = 3 * len(key_named) + 1 * len(terms["key"] & described) + 1 * len(terms["context"] & (named | described))
    from services.media_library_service import orientation

    score = float(hits)
    shape = orientation(cand.get("width"), cand.get("height"))
    want = _orient_for(aspect)
    score += 2 if shape == want else (0 if shape == "square" else -1)
    dur = float(cand.get("duration_seconds") or 0)
    score += 1.5 if dur >= need_sec + 1 else (-2 if dur < 0.6 * need_sec else 0)
    longest = max(int(cand.get("width") or 0), int(cand.get("height") or 0))
    score += 1 if longest >= 1920 else (-1 if longest < 1280 else 0)
    return score


def find_wikimedia_clip(
    config: AppConfig,
    scene: dict[str, Any],
    *,
    aspect: str,
    category: str,
    exclude_ids: set[int],
    metrics: dict[str, Any],
) -> int | None:
    """Search Wikimedia Commons footage for the scene and add the best clear match to the library.

    Only CC0, CC BY and Public Domain clips without extra restrictions (checked in the search and read
    again by id before download). A clip must share a keyword with the scene. Returns the library id.
    """
    from services.media_sources_service import download_media, search_media

    if metrics.get("wikimedia_blocked"):
        return None
    terms = scene_terms(scene)
    need = float(scene.get("duration_sec") or 0) or 6.0
    tried: set[str] = set()
    for query in clip_search_queries(scene):
        metrics["wikimedia_calls"] = int(metrics.get("wikimedia_calls", 0)) + 1
        try:
            found = search_media(config, "wikimedia", "video", category, query=query, orient="any")
        except StudioError as exc:
            metrics["wikimedia_blocked"] = True  # busy, offline or refused: don't keep asking during this run
            logger.warning("Wikimedia clip search skipped", extra={"context": {"query": query, "error": str(exc)}})
            return None
        ranked = sorted(
            ((score_clip_candidate(c, terms, aspect=aspect, need_sec=need), c) for c in found.get("results") or []
             if c["id"] not in tried and not (c.get("in_library_id") and int(c["in_library_id"]) in exclude_ids)),
            key=lambda sc: -sc[0],
        )
        for score, best in ranked[:2]:
            if score <= 0:
                break
            tried.add(best["id"])
            if best.get("in_library_id"):
                return int(best["in_library_id"])
            try:
                ok, msg, asset_id = download_media(config, "wikimedia", "video", str(best["id"]), category)
            except StudioError as exc:
                logger.warning("Wikimedia clip download skipped", extra={"context": {"id": best.get("id"), "error": str(exc)}})
                if "busy" in str(exc).lower() or "rate limit" in str(exc).lower():
                    metrics["wikimedia_blocked"] = True  # asked to slow down: the rest of this run uses other sources
                    return None
                continue
            if asset_id is not None and int(asset_id) not in exclude_ids:
                metrics["wikimedia_added"] = int(metrics.get("wikimedia_added", 0)) + (1 if ok else 0)
                return int(asset_id)
            logger.info("Wikimedia clip not used", extra={"context": {"id": best.get("id"), "message": msg}})
    return None


# ---------------------------------------------------------------- music

def music_category_for(idea: dict[str, Any], scenes: list[dict[str, Any]] | None = None) -> tuple[str, list[str]]:
    """The music category that fits the script's topic and the scenes' moods, plus the mood words seen."""
    from services.music_library_service import MUSIC_CATEGORIES

    moods = Counter()
    for sc in scenes or []:
        moods.update(words(str(sc.get("mood") or "")))
    topic = Counter(words(f"{idea.get('category', '')} {idea.get('title', '')} {idea.get('niche', '')}"))
    best, best_score = "documentary", 0.0
    for key, (label, search, track_moods) in MUSIC_CATEGORIES.items():
        vocab = set(words(label)) | set(search) | set(track_moods) | set(_MUSIC_HINTS.get(key, ()))
        score = 2 * sum(n for w, n in topic.items() if w in vocab) + sum(n for w, n in moods.items() if w in vocab) / max(1, len(scenes or []))
        if score > best_score:
            best, best_score = key, score
    return best, [w for w, _ in moods.most_common(4)]


def rank_music_for_idea(db_path: Path, idea: dict[str, Any], scenes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Licence-clean tracks ranked for this video: category from the topic and moods, then rotation."""
    from services.music_library_service import MUSIC_CATEGORIES, usable_tracks

    category, mood_words = music_category_for(idea, scenes)
    cat_moods = set(MUSIC_CATEGORIES[category][2])
    ranked: list[dict[str, Any]] = []
    for t in usable_tracks(db_path):
        score, reasons = 0.0, []
        if t["category"] == category:
            score += 3
            reasons.append(f"Fits {MUSIC_CATEGORIES[category][0]}")
        mood = set(words(t.get("mood") or "")) | set(words(" ".join(t.get("tags") or [])))
        if mood & (set(mood_words) | cat_moods):
            score += 2
            reasons.append("Mood " + ", ".join(sorted(mood & (set(mood_words) | cat_moods))[:3]))
        used = int(t.get("usage_count") or 0)
        if _recent(t.get("last_used_at"), 7):
            score -= 2
            reasons.append("Used in the last week")
        elif used == 0:
            score += 0.5
            reasons.append("Not used yet")
        score -= min(1.5, 0.3 * used)
        if t.get("favourite"):
            score += 0.5
        ranked.append({**t, "score": round(score, 2), "reasons": reasons})
    seed = int(idea.get("id") or 0)
    ranked.sort(key=lambda t: (-t["score"], t.get("last_used_at") or "", (t["id"] + seed) % 997))
    return {"category": category, "category_label": MUSIC_CATEGORIES[category][0], "moods": mood_words, "tracks": ranked}


def auto_music_for_idea(config: AppConfig, idea: dict[str, Any]) -> dict[str, Any] | None:
    """The track "Automatic" music uses for this video (None when the library has no usable track)."""
    from services.auto_visuals_service import load_scenes_manifest

    manifest = load_scenes_manifest(config, int(idea["id"])) or {}
    ranked = rank_music_for_idea(config.db_path, idea, list(manifest.get("scenes") or []))
    return ranked["tracks"][0] if ranked["tracks"] else None
