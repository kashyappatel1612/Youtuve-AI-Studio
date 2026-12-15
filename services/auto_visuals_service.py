"""Auto Visuals pipeline: 4-8s SRT scene splitting, Gemini prompts, stock/Imagen fetching, caching & safety checks."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

import requests

from config.settings import AppConfig, VALID_VISUAL_MODES, ensure_runtime_dirs, load_config
from core import database as db
from core.exceptions import AIProviderError, StudioError
from core.logger import get_logger, setup_logging
from services.ai_providers import GeminiProvider, parse_json_response
from services.asset_service import SUPPORTED_IMAGE_EXTENSIONS, SUPPORTED_VIDEO_EXTENSIONS, inspect_asset_file
from services.media_library_service import add_media_asset, get_media
from services.project_service import invalidate_downstream_approvals, submit_for_approval
from services.thumbnail_service import BRAND_PALETTES, load_brand_profile
from services.video_production_service import (
    assemble_auto_visuals_video,
    parse_srt_cues,
)
from services.visual_sourcing_service import _clean_scene_keywords, _render_scene_card_bytes

logger = get_logger("auto_visuals")

_RETRYABLE_HTTP_CODES = frozenset({429, 502, 503, 504})

# Image providers whose quota is used up for this run, mapped to a plain-language reason. Set when a
# provider answers that there is NO quota left (Gemini free tier "limit: 0", Cloudflare's daily free
# allocation used up). Retrying can't help, so the rest of the run skips that provider instead of
# waiting ~10s per scene.
_IMAGE_QUOTA_BLOCK: dict[str, str] = {}

FREE_TIER_IMAGE_HINT = (
    "Your Gemini API key has no image quota (Google's free tier allows 0 image generations). "
    "Turn on billing for the key's project in Google AI Studio, or set up the free Cloudflare "
    "image service (CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN in .env)."
)
CLOUDFLARE_DAILY_LIMIT_HINT = (
    "Cloudflare's free daily image allowance is used up; it resets every day (00:00 UTC). "
    "Run Auto Visuals again tomorrow to replace the remaining text cards."
)
DEFAULT_CLOUDFLARE_IMAGE_MODEL = "@cf/black-forest-labs/flux-1-schnell"


def _is_hard_quota_error(resp: requests.Response) -> bool:
    """429 that means 'no quota left on this plan/day', not a short-term rate limit."""
    if resp.status_code != 429:
        return False
    body = (resp.text or "").lower()
    return (
        "limit: 0" in body
        or ("free_tier" in body and "exceeded your current quota" in body)
        or "daily free allocation" in body
    )


def image_quota_block_reason() -> str:
    return " ".join(dict.fromkeys(_IMAGE_QUOTA_BLOCK.values()))


def cloudflare_image_configured() -> bool:
    return bool(os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip() and os.getenv("CLOUDFLARE_API_TOKEN", "").strip())

COPYRIGHTED_CHARACTER_TERMS: tuple[str, ...] = (
    "mickey mouse",
    "minnie mouse",
    "donald duck",
    "spider-man",
    "spiderman",
    "iron man",
    "captain america",
    "thor",
    "hulk",
    "avengers",
    "thanos",
    "batman",
    "superman",
    "wonder woman",
    "joker",
    "harley quinn",
    "harry potter",
    "hermione",
    "voldemort",
    "hogwarts",
    "darth vader",
    "luke skywalker",
    "yoda",
    "baby yoda",
    "grogu",
    "star wars",
    "pikachu",
    "pokemon",
    "charizard",
    "naruto",
    "sasuke",
    "goku",
    "vegeta",
    "luffy",
    "mario",
    "luigi",
    "sonic",
    "spongebob",
    "elsa",
    "frozen",
    "barbie",
    "minion",
    "minions",
    "shrek",
    "doraemon",
    "shinchan",
    "chhota bheem",
)

REAL_PEOPLE_TERMS: tuple[str, ...] = (
    "elon musk",
    "jeff bezos",
    "mark zuckerberg",
    "bill gates",
    "sam altman",
    "sundar pichai",
    "satya nadella",
    "tim cook",
    "jensen huang",
    "taylor swift",
    "narendra modi",
    "rahul gandhi",
    "donald trump",
    "joe biden",
    "barack obama",
    "virat kohli",
    "ms dhoni",
    "sachin tendulkar",
    "rohit sharma",
    "shah rukh khan",
    "salman khan",
    "amitabh bachchan",
    "cristiano ronaldo",
    "lionel messi",
    "mrbeast",
    "kim kardashian",
    "kanye west",
    "rihanna",
    "beyonce",
)

SAFETY_PROMPT_GUARDRAIL = (
    "no copyrighted characters, no real recognizable people, no celebrities, no logos, no watermarks"
)
# Subtitles are burned in separately, and text inside AI images usually comes out garbled.
IMAGE_TEXT_GUARDRAIL = "no text, no letters, no captions, no UI labels"
TEXT_CARD_PROVIDER = "studio_card"


def is_text_card_scene(scene: dict[str, Any], known_license_source: str = "") -> bool:
    """True when a scene's visual is the offline text-card fallback rather than a real picture/clip."""
    return (
        str(scene.get("provider") or "").lower() == TEXT_CARD_PROVIDER
        or "scene card" in str(scene.get("license_source") or "").lower()
        or "scene card" in known_license_source.lower()
    )


def get_project_draft_dir(config: AppConfig, idea_id: int) -> Path:
    """Return content/drafts/idea_<id>/ directory for a project."""
    return config.drafts_dir / f"idea_{int(idea_id)}"


def get_project_assets_cache_dir(config: AppConfig, idea_id: int) -> Path:
    """Return content/drafts/idea_<id>/assets/ directory for cached scene assets."""
    return get_project_draft_dir(config, idea_id) / "assets"


def get_scenes_json_path(config: AppConfig, idea_id: int) -> Path:
    """Return content/drafts/idea_<id>/scenes.json path."""
    return get_project_draft_dir(config, idea_id) / "scenes.json"


def screen_prompt_for_safety(text: str) -> tuple[str, bool, list[str]]:
    """Detect and neutralize copyrighted characters and real-person likeness references."""
    cleaned = (text or "").strip()
    reasons: list[str] = []

    for term in COPYRIGHTED_CHARACTER_TERMS:
        pattern = re.compile(rf"\b{re.escape(term)}\b", flags=re.IGNORECASE)
        if pattern.search(cleaned):
            cleaned = pattern.sub("original stylized fictional character", cleaned)
            reasons.append(f"Neutralized copyrighted character/franchise term: '{term}'")

    for person in REAL_PEOPLE_TERMS:
        pattern = re.compile(rf"\b{re.escape(person)}\b", flags=re.IGNORECASE)
        if pattern.search(cleaned):
            cleaned = pattern.sub("anonymous silhouette presenter", cleaned)
            reasons.append(f"Neutralized real identifiable person reference: '{person}'")

    celebrity_phrase = re.compile(
        r"\b(photorealistic|portrait|face|photo)\s+of\s+[A-Z][a-z]+\s+[A-Z][a-z]+\b"
    )
    if celebrity_phrase.search(cleaned):
        cleaned = celebrity_phrase.sub("stylized anonymous figure", cleaned)
        reasons.append("Neutralized named portrait/person pattern")

    if re.search(r"\b(real person|celebrity|celebrities|famous actor|politician)\b", cleaned, flags=re.IGNORECASE):
        cleaned = re.sub(
            r"\b(real person|celebrity|celebrities|famous actor|politician)\b",
            "abstract editorial character",
            cleaned,
            flags=re.IGNORECASE,
        )
        reasons.append("Neutralized generic real-person/celebrity phrasing")

    return cleaned, bool(reasons), reasons


def _split_long_cue(cue: dict[str, Any], target_sec: float = 6.0, min_sec: float = 4.0) -> list[dict[str, Any]]:
    """Split an overly long SRT cue (>8s) into 4-8s chunks proportionally by word count."""
    start = float(cue["start"])
    end = float(cue["end"])
    dur = max(0.5, end - start)
    text = str(cue.get("text") or "").strip()
    words = text.split()
    if dur <= 8.0 or len(words) < 4:
        return [{"start": start, "end": end, "text": text}]

    parts = max(2, int(round(dur / target_sec)))
    while dur / parts > 8.0:
        parts += 1
    while parts > 1 and (dur / parts) < min_sec:
        parts -= 1

    chunk_size = max(1, len(words) // parts)
    out: list[dict[str, Any]] = []
    cursor = start
    step = round(dur / parts, 2)
    for idx in range(parts):
        w_start = idx * chunk_size
        w_end = len(words) if idx == parts - 1 else (idx + 1) * chunk_size
        chunk_end = end if idx == parts - 1 else round(min(end, cursor + step), 2)
        out.append(
            {
                "start": round(cursor, 2),
                "end": round(chunk_end, 2),
                "text": " ".join(words[w_start:w_end]) or text,
            }
        )
        cursor = chunk_end
    return out


# "clips" mode: a few longer scenes, each one moving clip (a 45 s Short becomes 3-4 clips).
CLIP_SCENE_MIN_SEC = 9.0
CLIP_SCENE_MAX_SEC = 16.0


def scene_lengths_for_mode(mode: str) -> tuple[float, float]:
    return (CLIP_SCENE_MIN_SEC, CLIP_SCENE_MAX_SEC) if mode == "clips" else (4.0, 8.0)


def split_srt_into_scenes(
    idea: dict[str, Any],
    srt_path: Path | None = None,
    min_sec: float = 4.0,
    max_sec: float = 8.0,
) -> list[dict[str, Any]]:
    """Group SRT cues (or script fallback) into 4-8s timed scenes preserving SRT timestamps."""
    resolved_srt = srt_path or (
        Path(idea["voiceover_subtitle_path"]) if idea.get("voiceover_subtitle_path") else None
    )
    raw_cues = parse_srt_cues(resolved_srt) if resolved_srt and resolved_srt.exists() else []
    script_scenes = list(idea.get("script_scenes") or [])

    normalized_cues: list[dict[str, Any]] = []
    for cue in raw_cues:
        normalized_cues.extend(_split_long_cue(cue, target_sec=6.0, min_sec=min_sec))

    grouped: list[dict[str, Any]] = []
    if normalized_cues:
        cur_start = float(normalized_cues[0]["start"])
        cur_end = float(normalized_cues[0]["end"])
        cur_texts: list[str] = [str(normalized_cues[0]["text"]).strip()]

        for cue in normalized_cues[1:]:
            cue_start = float(cue["start"])
            cue_end = float(cue["end"])
            cur_dur = cur_end - cur_start
            combined_dur = cue_end - cur_start

            # Keep accumulating until we hit at least min_sec, staying within max_sec when already >= min_sec.
            if cur_dur < min_sec or combined_dur <= max_sec:
                if cur_dur >= min_sec and combined_dur > max_sec:
                    grouped.append({"start": round(cur_start, 2), "end": round(cur_end, 2), "text": " ".join(cur_texts)})
                    cur_start = cue_start
                    cur_end = cue_end
                    cur_texts = [str(cue["text"]).strip()]
                else:
                    cur_end = cue_end
                    if str(cue["text"]).strip():
                        cur_texts.append(str(cue["text"]).strip())
            else:
                grouped.append({"start": round(cur_start, 2), "end": round(cur_end, 2), "text": " ".join(cur_texts)})
                cur_start = cue_start
                cur_end = cue_end
                cur_texts = [str(cue["text"]).strip()]

        grouped.append({"start": round(cur_start, 2), "end": round(cur_end, 2), "text": " ".join(cur_texts)})

        # Merge a tiny trailing scene (< min_sec) into the previous one if the result isn't too long
        if len(grouped) >= 2 and (grouped[-1]["end"] - grouped[-1]["start"]) < min_sec:
            if (grouped[-1]["end"] - grouped[-2]["start"]) <= max(9.0, max_sec * 1.25):
                grouped[-2]["end"] = grouped[-1]["end"]
                grouped[-2]["text"] = f"{grouped[-2]['text']} {grouped[-1]['text']}".strip()
                grouped.pop()
    else:
        # Script fallback when SRT does not exist
        full_text = str(idea.get("script_draft") or idea.get("title") or "Visual story").strip()
        words = full_text.split()
        total_dur = float(idea.get("voiceover_duration") or 0.0)
        if total_dur <= 0:
            total_dur = max(6.0, round(max(10, len(words)) / 2.3, 2))
        scene_count = max(1, int(round(total_dur / ((min_sec + max_sec) / 2))))
        step = round(total_dur / scene_count, 2)
        chunk = max(1, len(words) // scene_count)
        cursor = 0.0
        for idx in range(scene_count):
            end_s = round(total_dur, 2) if idx == scene_count - 1 else round(cursor + step, 2)
            w_slice = words[idx * chunk : (len(words) if idx == scene_count - 1 else (idx + 1) * chunk)]
            grouped.append({"start": round(cursor, 2), "end": end_s, "text": " ".join(w_slice) or full_text})
            cursor = end_s

    # Subtitle cues skip the pauses between sentences. Each scene runs until the next one starts (the
    # first from 0s, the last to the end of the voiceover), so the pictures last as long as the voice.
    if grouped:
        grouped[0]["start"] = 0.0
        for cur, nxt in zip(grouped, grouped[1:]):
            cur["end"] = nxt["start"]
        audio_str = str(idea.get("voiceover_audio_path") or "").strip()
        if audio_str and Path(audio_str).exists():
            from services.tts_providers import measure_audio_duration

            audio_len = measure_audio_duration(Path(audio_str))
            if audio_len > float(grouped[-1]["end"]):
                grouped[-1]["end"] = round(audio_len, 2)

    scenes: list[dict[str, Any]] = []
    for idx, seg in enumerate(grouped, start=1):
        start_s = round(float(seg["start"]), 2)
        end_s = round(max(start_s + 0.5, float(seg["end"])), 2)
        dur_s = round(end_s - start_s, 2)
        hint_scene = (
            script_scenes[min(idx - 1, len(script_scenes) - 1)]
            if script_scenes
            else {}
        )
        scenes.append(
            {
                "scene_number": idx,
                "start_sec": start_s,
                "end_sec": end_s,
                "duration_sec": dur_s,
                "narration": seg["text"].strip(),
                "script_visual_hint": str(hint_scene.get("visuals") or "").strip(),
                "visual_prompt": "",
                "stock_keywords": [],
                "mood": "engaging",
                "style": "",
                "provider": "",
                "asset_type": "image",
                "asset_path": "",
                "license_status": "",
                "license_source": "",
                "attribution_text": "",
                "external_id": "",
                "cached": False,
                "safety_flagged": False,
                "safety_notes": [],
            }
        )
    return scenes


def save_scenes_manifest(
    config: AppConfig,
    idea_id: int,
    scenes: list[dict[str, Any]],
    visual_mode: str,
    visual_style: str,
    usage_metrics: dict[str, Any] | None = None,
) -> Path:
    """Persist scene metadata and asset mappings to content/drafts/idea_<id>/scenes.json."""
    draft_dir = get_project_draft_dir(config, idea_id)
    draft_dir.mkdir(parents=True, exist_ok=True)
    scenes_path = get_scenes_json_path(config, idea_id)
    payload = {
        "idea_id": int(idea_id),
        "visual_mode": visual_mode,
        "visual_style": visual_style,
        "scene_count": len(scenes),
        "any_safety_flagged": any(bool(s.get("safety_flagged")) for s in scenes),
        "usage_metrics": usage_metrics or {},
        "scenes": scenes,
    }
    scenes_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return scenes_path


def load_scenes_manifest(config: AppConfig, idea_id: int) -> dict[str, Any] | None:
    """Load content/drafts/idea_<id>/scenes.json if present."""
    path = get_scenes_json_path(config, idea_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _request_with_retry(
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: int = 30,
    max_retries: int = 3,
    api_name: str = "external_api",
) -> requests.Response:
    """Perform HTTP request with exponential backoff on rate limits (429) and transient errors."""
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        start_ts = time.monotonic()
        try:
            resp = requests.request(
                method=method.upper(),
                url=url,
                params=params,
                headers=headers,
                json=json_body,
                timeout=timeout,
            )
            elapsed_ms = int((time.monotonic() - start_ts) * 1000)
            if _is_hard_quota_error(resp):
                logger.warning(
                    "API quota is zero for this key/plan; not retrying",
                    extra={"context": {"api": api_name, "status_code": resp.status_code}},
                )
                resp.raise_for_status()
            if resp.status_code in _RETRYABLE_HTTP_CODES and attempt < max_retries:
                retry_after = resp.headers.get("Retry-After", "")
                delay = (
                    min(10.0, float(retry_after))
                    if retry_after.isdigit()
                    else (1.5 * (2**attempt))
                )
                logger.warning(
                    "API rate-limited or busy; retrying",
                    extra={
                        "context": {
                            "api": api_name,
                            "status_code": resp.status_code,
                            "attempt": attempt + 1,
                            "delay_sec": delay,
                        }
                    },
                )
                time.sleep(delay)
                continue
            resp.raise_for_status()
            logger.info(
                "External visual API request succeeded",
                extra={"context": {"api": api_name, "status_code": resp.status_code, "elapsed_ms": elapsed_ms}},
            )
            return resp
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_exc = exc
            if attempt < max_retries:
                delay = 1.5 * (2**attempt)
                logger.warning(
                    "Transient visual API request error; retrying",
                    extra={"context": {"api": api_name, "attempt": attempt + 1, "delay_sec": delay}},
                )
                time.sleep(delay)
                continue
            raise

    assert last_exc is not None
    raise last_exc


# Words in a script's visual hint that describe the camera or the edit, not something a camera can film.
_SHOT_WORDS = frozenset(
    """fast paced slow cinematic shot shots close closeup wide aerial drone footage scene clip clips cut cuts
    transition transitioning zoom zooming pan panning motion graphics graphic animation animated overlay
    overlaying split screen showing shows show followed following then quick quickly montage sequence
    view views angle angles frame framed b roll broll text title titles logo icon icons style visual visuals
    looking moving passing glowing ticking highlighting displaying featuring depicting vs versus""".split()
)
_HINT_BREAKS = re.compile(r"[,.;:!?()\[\]'\"]|\b(?:of|with|into|onto|on|in|at|by|and|or|to|from|for|over|under|"
                          r"a|an|the|its|their|his|her|while|as|then|followed)\b", re.I)


def offline_stock_keywords(hint: str, fallback: str = "") -> list[str]:
    """Up to three short, filmable search phrases from a script's visual hint, without any AI call.

    "Close-up of a sensor on a railway track, followed by an engineer" -> ["sensor", "railway track", "engineer"].
    """
    from services.scene_selection_service import words as _words

    phrases: list[str] = []
    for chunk in _HINT_BREAKS.split(hint or ""):
        run: list[str] = []
        # Camera words, verbs (-ing) and adverbs (-ly) end a noun phrase too.
        for w in [*re.findall(r"[a-z][a-z0-9]+", (chunk or "").lower().replace("-", " ")), "|"]:
            if w == "|" or w in _SHOT_WORDS or w.endswith(("ing", "ly")) or not (_words(w) or w == "ai"):
                phrase = " ".join(run[-2:])  # the last words of a noun phrase name the thing ("express train")
                if phrase and phrase not in phrases:
                    phrases.append(phrase)
                run = []
            else:
                run.append(w)
    if not phrases and fallback:
        return offline_stock_keywords(fallback)
    return phrases[:3]


def enrich_scenes_with_gemini(
    config: AppConfig,
    idea: dict[str, Any],
    scenes: list[dict[str, Any]],
    visual_style: str | None = None,
    usage_metrics: dict[str, Any] | None = None,
    allow_external_apis: bool = True,
) -> list[dict[str, Any]]:
    """Populate visual_prompt, 2-3 stock_keywords, and mood per scene with global VISUAL_STYLE & safety guard."""
    style = (visual_style or config.visual_style).strip()
    metrics = usage_metrics if usage_metrics is not None else {}
    metrics.setdefault("gemini_prompt_calls", 0)
    metrics.setdefault("estimated_cost_usd", 0.0)

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip() if allow_external_apis else ""
    enriched_by_num: dict[int, dict[str, Any]] = {}

    if gemini_key and scenes:
        gemini = GeminiProvider(
            api_key=gemini_key,
            model_name=config.gemini_model,
            timeout=config.ai_request_timeout,
        )
        scene_inputs = [
            {
                "scene_number": s["scene_number"],
                "start_sec": s["start_sec"],
                "end_sec": s["end_sec"],
                "narration": s["narration"][:260],
                "hint": s.get("script_visual_hint", "")[:160],
            }
            for s in scenes
        ]
        sys_prompt = (
            "You are a faceless YouTube visual director. For each scene JSON item, return strict JSON "
            "with key `scenes` (list of objects with `scene_number`, `visual_prompt`, `stock_keywords` "
            "(2 to 3 concise stock search phrases in English, 1 to 3 words each, naming concrete things a camera "
            "can film such as 'city traffic', 'ocean waves' or 'typing keyboard', never abstract ideas), `mood`). Maintain this exact consistent visual style "
            f"across EVERY scene: '{style}'. NEVER depict copyrighted characters, brands, logos, or real recognizable people."
        )
        usr_prompt = json.dumps(
            {
                "video_title": idea.get("title", ""),
                "category": idea.get("category", "Technology"),
                "global_visual_style": style,
                "scenes": scene_inputs,
            },
            ensure_ascii=False,
        )
        try:
            raw = gemini.generate(sys_prompt, usr_prompt, json_mode=True, temperature=0.4)
            metrics["gemini_prompt_calls"] = int(metrics["gemini_prompt_calls"]) + 1
            metrics["estimated_cost_usd"] = round(float(metrics["estimated_cost_usd"]) + 0.002, 5)
            parsed = parse_json_response(raw)
            for item in parsed.get("scenes") or []:
                if isinstance(item, dict) and item.get("scene_number") is not None:
                    enriched_by_num[int(item["scene_number"])] = item
            logger.info(
                "Gemini enriched scene prompts",
                extra={
                    "context": {
                        "idea_id": idea.get("id"),
                        "model": config.gemini_model,
                        "scene_count": len(scenes),
                        "gemini_prompt_calls": metrics["gemini_prompt_calls"],
                        "estimated_cost_usd": metrics["estimated_cost_usd"],
                    }
                },
            )
        except (AIProviderError, ValueError, KeyError) as exc:
            logger.warning(
                "Gemini scene enrichment unavailable; falling back to local visual prompt builder",
                extra={"context": {"error": str(exc)}},
            )

    out_scenes: list[dict[str, Any]] = []
    for scene in scenes:
        num = int(scene["scene_number"])
        ai_item = enriched_by_num.get(num, {})
        raw_prompt = str(ai_item.get("visual_prompt") or "").strip()
        if not raw_prompt:
            cue = scene.get("script_visual_hint") or scene.get("narration") or idea.get("title", "technology scene")
            raw_prompt = f"{cue.strip()}, {style}"
        elif style.lower() not in raw_prompt.lower():
            raw_prompt = f"{raw_prompt}, {style}"

        safe_prompt, flagged, notes = screen_prompt_for_safety(raw_prompt)
        safe_narration, narr_flagged, narr_notes = screen_prompt_for_safety(scene.get("narration", ""))
        all_flagged = flagged or narr_flagged
        all_notes = list(dict.fromkeys([*notes, *narr_notes]))
        if SAFETY_PROMPT_GUARDRAIL not in safe_prompt:
            safe_prompt = f"{safe_prompt}, {SAFETY_PROMPT_GUARDRAIL}"

        raw_kws = ai_item.get("stock_keywords") or []
        if not isinstance(raw_kws, list) or not raw_kws:
            # No AI answer for this scene: pick the filmable things named in the script's visual hint.
            raw_kws = offline_stock_keywords(
                str(scene.get("script_visual_hint") or ""), f"{idea.get('title', '')} {idea.get('category', '')}"
            ) or [_clean_scene_keywords(str(idea.get("title") or ""), str(idea.get("category") or "technology"))]
        cleaned_kws: list[str] = []
        for kw in raw_kws[:3]:
            s_kw, kw_flag, kw_notes = screen_prompt_for_safety(str(kw))
            if kw_flag:
                all_flagged = True
                all_notes.extend(kw_notes)
            if s_kw.strip():
                cleaned_kws.append(s_kw.strip()[:60])
        if not cleaned_kws:
            cleaned_kws = ["modern technology abstract", "futuristic studio backdrop"]

        mood = str(ai_item.get("mood") or "cinematic informative").strip()[:40]
        updated = dict(scene)
        updated["visual_prompt"] = safe_prompt
        updated["stock_keywords"] = cleaned_kws[:3]
        updated["mood"] = mood
        updated["style"] = style
        updated["safety_flagged"] = all_flagged
        updated["safety_notes"] = list(dict.fromkeys(all_notes))
        out_scenes.append(updated)

    return out_scenes


UNVERIFIED_LICENSE_STATUS = "Unverified"


def _known_asset_license(config: AppConfig, idea_id: int, scene_num: int, file_path: Path) -> dict[str, Any]:
    """Return the licence fields of the existing MediaAsset row for this scene file, if any."""
    try:
        target = file_path.resolve()
    except OSError:
        target = file_path
    for item in db.list_media_assets(config.db_path, idea_id):
        same_scene = item.get("scene_number") == int(scene_num)
        try:
            same_file = bool(item.get("file_path")) and Path(item["file_path"]).resolve() == target
        except OSError:
            same_file = False
        if same_file or (same_scene and item.get("license_status")):
            return item
    return {}


def _find_cached_scene_asset(assets_dir: Path, scene_num: int) -> Path | None:
    """Return existing cached asset file for `scene_<NN>` if present and non-empty."""
    if not assets_dir.exists():
        return None
    prefix = f"scene_{int(scene_num):02d}"
    for candidate in sorted(assets_dir.glob(f"{prefix}*")):
        if not candidate.is_file() or candidate.stat().st_size == 0:
            continue
        suffix = candidate.suffix.lower()
        if suffix in SUPPORTED_IMAGE_EXTENSIONS or suffix in SUPPORTED_VIDEO_EXTENSIONS:
            return candidate
    return None


def _try_pexels_stock(
    keywords: list[str],
    orientation: str,
    api_key: str,
    videos_only: bool = False,
) -> dict[str, Any] | None:
    """Try Pexels video clips first, then Pexels photos."""
    headers = {"Authorization": api_key}
    for query in keywords:
        # 1. Pexels Video search
        try:
            resp = _request_with_retry(
                "GET",
                "https://api.pexels.com/videos/search",
                params={"query": query, "per_page": 2, "orientation": orientation},
                headers=headers,
                timeout=15,
                api_name="pexels_video",
            )
            videos = resp.json().get("videos") or []
            for vid in videos:
                files = vid.get("video_files") or []
                mp4_files = [f for f in files if (f.get("file_type") or "").startswith("video/mp4") and f.get("link")]
                mp4_files.sort(key=lambda f: int(f.get("width") or 0), reverse=True)
                target = next((f for f in mp4_files if 640 <= int(f.get("width") or 0) <= 1920), mp4_files[0] if mp4_files else None)
                if target:
                    dl = _request_with_retry("GET", target["link"], timeout=45, api_name="pexels_video_dl")
                    user_info = (vid.get("user") or {}).get("name") or "Pexels Creator"
                    page_url = str(vid.get("url") or target["link"])
                    return {
                        "bytes": dl.content,
                        "ext": ".mp4",
                        "asset_type": "video",
                        "license_status": "Royalty-Free",
                        "license_source": page_url,
                        "external_id": str(vid.get("id") or ""),
                        "provider": "pexels",
                        "attribution": f"Video by {user_info} on Pexels ({page_url})",
                    }
        except (requests.ConnectionError, requests.Timeout) as exc:
            logger.warning("Pexels video lookup skipped", extra={"context": {"query": query, "error": str(exc)}})

        if videos_only:
            continue
        # 2. Pexels Photo search fallback
        try:
            resp = _request_with_retry(
                "GET",
                "https://api.pexels.com/v1/search",
                params={"query": query, "per_page": 2, "orientation": orientation},
                headers=headers,
                timeout=15,
                api_name="pexels_photo",
            )
            photos = resp.json().get("photos") or []
            if photos:
                photo = photos[0]
                src = photo.get("src") or {}
                img_url = src.get("large2x") or src.get("large") or src.get("original") or ""
                if img_url:
                    dl = _request_with_retry("GET", img_url, timeout=30, api_name="pexels_photo_dl")
                    photographer = str(photo.get("photographer") or "Pexels Contributor")
                    page_url = str(photo.get("url") or img_url)
                    return {
                        "bytes": dl.content,
                        "ext": ".jpg",
                        "asset_type": "image",
                        "license_status": "Royalty-Free",
                        "license_source": page_url,
                        "external_id": str(photo.get("id") or ""),
                        "provider": "pexels",
                        "attribution": f"Photo by {photographer} on Pexels ({page_url})",
                    }
        except (requests.ConnectionError, requests.Timeout) as exc:
            logger.warning("Pexels photo lookup skipped", extra={"context": {"query": query, "error": str(exc)}})
    return None


def _try_pixabay_stock(
    keywords: list[str],
    orientation: str,
    api_key: str,
    videos_only: bool = False,
) -> dict[str, Any] | None:
    """Try Pixabay videos first, then Pixabay photos."""
    px_orientation = "vertical" if orientation == "portrait" else "horizontal"
    for query in keywords:
        # 1. Pixabay Video API
        try:
            resp = _request_with_retry(
                "GET",
                "https://pixabay.com/api/videos/",
                params={"key": api_key, "q": query, "per_page": 3, "safesearch": "true"},
                timeout=15,
                api_name="pixabay_video",
            )
            hits = resp.json().get("hits") or []
            for hit in hits:
                vids = hit.get("videos") or {}
                chosen = vids.get("medium") or vids.get("small") or vids.get("large") or {}
                vid_url = str(chosen.get("url") or "")
                if vid_url:
                    dl = _request_with_retry("GET", vid_url, timeout=45, api_name="pixabay_video_dl")
                    user_name = str(hit.get("user") or "Pixabay Contributor")
                    page_url = str(hit.get("pageURL") or vid_url)
                    return {
                        "bytes": dl.content,
                        "ext": ".mp4",
                        "asset_type": "video",
                        "license_status": "Royalty-Free",
                        "license_source": page_url,
                        "external_id": str(hit.get("id") or ""),
                        "provider": "pixabay",
                        "attribution": f"Video by {user_name} on Pixabay ({page_url})",
                    }
        except (requests.ConnectionError, requests.Timeout) as exc:
            logger.warning("Pixabay video lookup skipped", extra={"context": {"query": query, "error": str(exc)}})

        if videos_only:
            continue
        # 2. Pixabay Image API
        try:
            resp = _request_with_retry(
                "GET",
                "https://pixabay.com/api/",
                params={
                    "key": api_key,
                    "q": query,
                    "image_type": "photo",
                    "orientation": px_orientation,
                    "per_page": 3,
                    "safesearch": "true",
                },
                timeout=15,
                api_name="pixabay_photo",
            )
            hits = resp.json().get("hits") or []
            if hits:
                hit = hits[0]
                img_url = str(hit.get("largeImageURL") or hit.get("webformatURL") or "")
                if img_url:
                    dl = _request_with_retry("GET", img_url, timeout=30, api_name="pixabay_photo_dl")
                    user_name = str(hit.get("user") or "Pixabay Contributor")
                    page_url = str(hit.get("pageURL") or img_url)
                    return {
                        "bytes": dl.content,
                        "ext": ".jpg",
                        "asset_type": "image",
                        "license_status": "Royalty-Free",
                        "license_source": page_url,
                        "external_id": str(hit.get("id") or ""),
                        "provider": "pixabay",
                        "attribution": f"Photo by {user_name} on Pixabay ({page_url})",
                    }
        except (requests.ConnectionError, requests.Timeout) as exc:
            logger.warning("Pixabay photo lookup skipped", extra={"context": {"query": query, "error": str(exc)}})
    return None


def _try_gemini_imagen(
    config: AppConfig,
    prompt: str,
    aspect_ratio: str,
    api_key: str,
) -> dict[str, Any] | None:
    """Generate a single scene image using Gemini Imagen (:predict) or Gemini native image model."""
    model = (config.gemini_image_model or "gemini-3.1-flash-image").strip()
    if f"gemini:{api_key}" in _IMAGE_QUOTA_BLOCK:
        return None
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    try:
        if "imagen" in model.lower():
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:predict"
            payload = {
                "instances": [{"prompt": prompt}],
                "parameters": {
                    "sampleCount": 1,
                    "aspectRatio": aspect_ratio if aspect_ratio in {"16:9", "9:16", "1:1"} else "16:9",
                },
            }
            resp = _request_with_retry(
                "POST", url, headers=headers, json_body=payload, timeout=60, api_name="gemini_imagen"
            )
            preds = resp.json().get("predictions") or []
            if not preds:
                return None
            b64 = str(preds[0].get("bytesBase64Encoded") or "")
            if not b64:
                return None
            return {
                "bytes": base64.b64decode(b64),
                "ext": ".png",
                "asset_type": "image",
                "license_status": "Original Creation",
                "license_source": f"Generated via Google {model}",
                "external_id": hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:12],
                "provider": "gemini_imagen",
                "attribution": f"AI-generated visual ({model})",
            }

        # Gemini native image generation fallback endpoint
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseModalities": ["IMAGE", "TEXT"],
                "imageConfig": {
                    "aspectRatio": aspect_ratio if aspect_ratio in {"16:9", "9:16", "1:1"} else "16:9",
                },
            },
        }
        resp = _request_with_retry(
            "POST", url, headers=headers, json_body=payload, timeout=60, api_name="gemini_image_gen"
        )
        candidates = resp.json().get("candidates") or []
        for cand in candidates:
            for part in cand.get("content", {}).get("parts") or []:
                inline = part.get("inlineData") or {}
                b64 = inline.get("data") or ""
                if b64:
                    mime = str(inline.get("mimeType") or "image/png").lower()
                    ext = ".jpg" if "jpeg" in mime else ".png"
                    return {
                        "bytes": base64.b64decode(b64),
                        "ext": ext,
                        "asset_type": "image",
                        "license_status": "Original Creation",
                        "license_source": f"Generated via Google {model}",
                        "external_id": hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:12],
                        "provider": "gemini_imagen",
                        "attribution": f"AI-generated visual ({model})",
                    }
    except requests.RequestException as exc:
        safe_err = str(exc).replace(api_key, "***")
        logger.warning("Gemini/Imagen API error", extra={"context": {"model": model, "error": safe_err}})
        resp_obj = getattr(exc, "response", None)
        if resp_obj is not None and _is_hard_quota_error(resp_obj):
            _IMAGE_QUOTA_BLOCK[f"gemini:{api_key}"] = FREE_TIER_IMAGE_HINT
    return None


def _try_cloudflare_image(prompt: str, aspect_ratio: str) -> dict[str, Any] | None:
    """Generate one image with Cloudflare Workers AI (free daily allowance); None if unavailable.

    Needs CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN (a token with the "Workers AI" permission).
    FLUX schnell returns a square JPEG; the renderer crops it to 16:9 / 9:16, so the prompt asks for a
    centred subject.
    """
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not (account_id and token) or f"cloudflare:{account_id}" in _IMAGE_QUOTA_BLOCK:
        return None
    model = os.getenv("CLOUDFLARE_IMAGE_MODEL", "").strip() or DEFAULT_CLOUDFLARE_IMAGE_MODEL
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
    framing = "subject centred, important details in the middle" if aspect_ratio == "9:16" else "wide scene, subject centred"
    try:
        resp = _request_with_retry(
            "POST",
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json_body={"prompt": f"{prompt}. {framing}"[:2048], "steps": 6},
            timeout=90,
            api_name="cloudflare_workers_ai",
        )
        b64 = str((resp.json().get("result") or {}).get("image") or "")
        if not b64:
            logger.warning("Cloudflare image response had no image", extra={"context": {"model": model}})
            return None
        return {
            "bytes": base64.b64decode(b64),
            "ext": ".jpg",
            "asset_type": "image",
            "license_status": "Original Creation",
            "license_source": f"Generated via Cloudflare Workers AI ({model})",
            "external_id": hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:12],
            "provider": "cloudflare_ai",
            "attribution": f"AI-generated visual ({model})",
        }
    except (requests.RequestException, ValueError) as exc:
        safe_err = str(exc).replace(token, "***").replace(account_id, "<account>")
        logger.warning("Cloudflare image API error", extra={"context": {"model": model, "error": safe_err}})
        resp_obj = getattr(exc, "response", None)
        if resp_obj is not None and _is_hard_quota_error(resp_obj):
            _IMAGE_QUOTA_BLOCK[f"cloudflare:{account_id}"] = CLOUDFLARE_DAILY_LIMIT_HINT
    return None


def generate_ai_image(config: AppConfig, prompt: str, aspect_ratio: str, gemini_key: str = "") -> dict[str, Any] | None:
    """One AI image from the first provider that works: Gemini (if keyed), then Cloudflare (if set up)."""
    hit = _try_gemini_imagen(config, prompt, aspect_ratio, gemini_key) if gemini_key else None
    if hit is None and cloudflare_image_configured():
        hit = _try_cloudflare_image(prompt, aspect_ratio)
    return hit


def _sync_scene_asset_db(
    config: AppConfig,
    idea_id: int,
    scene_num: int,
    asset_type: str,
    file_path: Path,
    license_status: str,
    license_source: str,
    attribution: str,
    provider: str,
    external_id: str,
) -> int:
    """Replace any previous SQLite MediaAsset row for `scene_num` and register the active cached file."""
    existing = db.list_media_assets(config.db_path, idea_id)
    for item in existing:
        if item.get("scene_number") == int(scene_num):
            db.delete_media_asset(config.db_path, int(item["id"]))

    width, height = inspect_asset_file(file_path, asset_type)
    sha256_hex = hashlib.sha256(file_path.read_bytes()).hexdigest()
    return db.add_media_asset(
        db_path=config.db_path,
        idea_id=idea_id,
        asset_type=asset_type,
        file_path=str(file_path),
        scene_number=int(scene_num),
        license_status=license_status,
        license_source=license_source or "Original",
        rights_notes=attribution,
        width=width,
        height=height,
        sha256=sha256_hex,
        provider=provider,
        external_id=external_id,
        attribution_text=attribution,
    )


def acquire_scene_visual(config: AppConfig, idea: dict[str, Any], scene: dict[str, Any], *, visual_mode: str,
                         **kwargs: Any) -> dict[str, Any]:
    """Get the scene's visual (see _acquire_scene_visual). In "clips" mode a scene that ends up with a
    picture instead of a moving clip is marked ``clip_fallback`` so the page can say so."""
    updated = _acquire_scene_visual(config, idea, scene, visual_mode=visual_mode, **kwargs)
    updated["clip_fallback"] = visual_mode == "clips" and updated.get("asset_type") != "video"
    return updated


def _acquire_scene_visual(
    config: AppConfig,
    idea: dict[str, Any],
    scene: dict[str, Any],
    *,
    visual_mode: str,
    aspect_ratio: str = "16:9",
    force_regenerate: bool = False,
    allow_card_fallback: bool = True,
    allow_external_apis: bool = True,
    usage_metrics: dict[str, Any] | None = None,
    exclude_library_ids: set[int] | None = None,
    library: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Acquire or reuse cached visual asset for a single scene according to VISUAL_MODE.

    Order: the cached file for this scene, then your media library (best keyword match not already in
    this video), then stock (Pexels/Pixabay with a key, then Openverse photos), then AI pictures, then a
    text slide. New stock and AI pictures are also saved into the library so later videos can reuse them.
    ``exclude_library_ids`` holds library items already used by other scenes of this video.
    """
    from services.scene_selection_service import (
        find_openverse_picture,
        find_wikimedia_clip,
        media_category_for,
        pick_library_asset,
    )

    idea_id = int(idea["id"])
    scene_num = int(scene["scene_number"])
    assets_dir = get_project_assets_cache_dir(config, idea_id)
    assets_dir.mkdir(parents=True, exist_ok=True)
    metrics = usage_metrics if usage_metrics is not None else {}
    metrics.setdefault("ai_image_calls", 0)
    metrics.setdefault("stock_api_calls", 0)
    metrics.setdefault("cache_hits", 0)
    metrics.setdefault("estimated_cost_usd", 0.0)

    metrics.setdefault("card_fallbacks", 0)
    metrics.setdefault("cards_upgraded", 0)
    metrics.setdefault("library_hits", 0)
    exclude = exclude_library_ids if exclude_library_ids is not None else set()
    category = media_category_for(idea, [scene])
    lib_steps = {"ai_image": ("only",), "stock": ("exclude",), "hybrid": ("exclude", "only"),
                 "clips": ("exclude", "only")}.get(visual_mode, ())

    def _library(ai: str) -> dict[str, Any] | None:
        try:
            return pick_library_asset(config, idea, scene, aspect=aspect_ratio, exclude_ids=exclude, ai=ai, library=library)
        except Exception as exc:  # noqa: BLE001 - the library is an extra source; never fail the scene over it
            logger.warning("Library lookup skipped", extra={"context": {"scene": scene_num, "error": str(exc)}})
            return None

    orientation = "portrait" if aspect_ratio == "9:16" else "landscape"
    pexels_key = os.getenv("PEXELS_API_KEY", "").strip() if allow_external_apis else ""
    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip() if allow_external_apis else ""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip() if allow_external_apis else ""
    cloudflare_ok = allow_external_apis and cloudflare_image_configured()
    can_get_real_visual = (visual_mode in {"ai_image", "hybrid"} and bool(gemini_key or cloudflare_ok)) or (
        visual_mode in {"stock", "hybrid"} and bool(pexels_key or pixabay_key)
    ) or (visual_mode == "clips" and allow_external_apis)

    keywords = list(scene.get("stock_keywords") or []) or [
        _clean_scene_keywords(scene.get("visual_prompt", ""), idea.get("title", "technology"))
    ]

    result: dict[str, Any] | None = None

    def _try_stock() -> dict[str, Any] | None:
        hit = None
        if pexels_key:
            metrics["stock_api_calls"] = int(metrics["stock_api_calls"]) + 1
            hit = _try_pexels_stock(keywords, orientation=orientation, api_key=pexels_key)
        if hit is None and pixabay_key:
            metrics["stock_api_calls"] = int(metrics["stock_api_calls"]) + 1
            hit = _try_pixabay_stock(keywords, orientation=orientation, api_key=pixabay_key)
        return hit

    def _try_ai() -> dict[str, Any] | None:
        if not gemini_key and not cloudflare_ok:
            return None
        metrics["ai_image_calls"] = int(metrics["ai_image_calls"]) + 1
        base_prompt = scene.get("visual_prompt") or f"{scene.get('narration', '')}, {config.visual_style}"
        img_hit = generate_ai_image(
            config,
            prompt=(
                f"One single cinematic still image, {orientation} composition, clear focal subject: "
                f"{base_prompt}. {IMAGE_TEXT_GUARDRAIL}."
            ),
            aspect_ratio=aspect_ratio,
            gemini_key=gemini_key,
        )
        if img_hit is not None and img_hit.get("provider") != "cloudflare_ai":
            metrics["estimated_cost_usd"] = round(float(metrics["estimated_cost_usd"]) + 0.03, 5)
        return img_hit

    def _try_openverse() -> dict[str, Any] | None:
        if not allow_external_apis:
            return None
        asset_id = find_openverse_picture(config, scene, aspect=aspect_ratio, category=category, exclude_ids=exclude, metrics=metrics)
        return get_media(config.db_path, asset_id) if asset_id is not None else None

    def _library_clip() -> dict[str, Any] | None:
        try:
            return pick_library_asset(config, idea, scene, aspect=aspect_ratio, exclude_ids=exclude, ai="exclude",
                                      library=library, kind="video")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Library clip lookup skipped", extra={"context": {"scene": scene_num, "error": str(exc)}})
            return None

    def _try_stock_video() -> dict[str, Any] | None:
        hit = None
        if pexels_key:
            metrics["stock_api_calls"] = int(metrics["stock_api_calls"]) + 1
            hit = _try_pexels_stock(keywords, orientation=orientation, api_key=pexels_key, videos_only=True)
        if hit is None and pixabay_key:
            metrics["stock_api_calls"] = int(metrics["stock_api_calls"]) + 1
            hit = _try_pixabay_stock(keywords, orientation=orientation, api_key=pixabay_key, videos_only=True)
        return hit

    def _try_wikimedia() -> dict[str, Any] | None:
        if not allow_external_apis:
            return None
        asset_id = find_wikimedia_clip(config, scene, aspect=aspect_ratio, category=category, exclude_ids=exclude, metrics=metrics)
        return get_media(config.db_path, asset_id) if asset_id is not None else None

    # "clips" mode: your library's clips, then stock clips (with a key), then Wikimedia Commons footage.
    clip_steps: list[tuple[str, Any]] = [("library", _library_clip), ("new", _try_stock_video), ("library", _try_wikimedia)]

    def _first_clip() -> tuple[str, dict[str, Any]] | None:
        for kind, step in clip_steps:
            found = step()
            if found is not None:
                return kind, found
        return None

    # Cache hit check: never regenerate or re-download existing scene asset unless forced.
    # Exception: a cached text card is only a fallback, so try again for a real visual when a source
    # is configured now (otherwise one failed run would leave the video as text slides forever).
    cached_file = None if force_regenerate else _find_cached_scene_asset(assets_dir, scene_num)
    upgrading_card = False
    if cached_file is not None:
        known_src = str(_known_asset_license(config, idea_id, scene_num, cached_file).get("license_source") or "")
        if is_text_card_scene(scene, known_src) and (can_get_real_visual or any(_library(ai) for ai in lib_steps)):
            upgrading_card = True
            cached_file = None
    # In clips mode a scene that has a picture from an earlier run gets another try for a moving clip;
    # if none is found the picture stays (no new AI picture is made for a scene that already has one).
    pre_found: tuple[str, dict[str, Any]] | None = None
    if cached_file is not None and visual_mode == "clips" and cached_file.suffix.lower() not in SUPPORTED_VIDEO_EXTENSIONS:
        pre_found = _first_clip()
        if pre_found is not None:
            cached_file = None
    if cached_file is not None:
        metrics["cache_hits"] = int(metrics["cache_hits"]) + 1
        asset_type = "video" if cached_file.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS else "image"
        updated = dict(scene)
        updated["asset_path"] = str(cached_file)
        updated["asset_type"] = asset_type
        updated["cached"] = True
        updated["provider"] = updated.get("provider") or "cached"
        if not updated.get("license_status"):
            # Reuse the licence recorded when this file was first created/registered. Never assume
            # "Original Creation" for a file whose origin we don't know (it may be someone else's image).
            known = _known_asset_license(config, idea_id, scene_num, cached_file)
            updated["license_status"] = known.get("license_status") or UNVERIFIED_LICENSE_STATUS
            updated["license_source"] = updated.get("license_source") or known.get("license_source") or (
                f"Cached file {cached_file.name}: licence not recorded - confirm it before publishing"
            )
            if known.get("attribution_text") and not updated.get("attribution_text"):
                updated["attribution_text"] = known["attribution_text"]
        updated["license_source"] = updated.get("license_source") or f"Cached ({cached_file.name})"
        _sync_scene_asset_db(
            config=config,
            idea_id=idea_id,
            scene_num=scene_num,
            asset_type=asset_type,
            file_path=cached_file,
            license_status=updated["license_status"],
            license_source=updated["license_source"],
            attribution=updated.get("attribution_text") or updated["license_source"],
            provider=updated["provider"],
            external_id=updated.get("external_id") or "",
        )
        return updated

    if force_regenerate:
        old_cached = _find_cached_scene_asset(assets_dir, scene_num)
        if old_cached and old_cached.exists():
            old_cached.unlink(missing_ok=True)

    steps: list[tuple[str, Any]] = []
    if pre_found is not None:
        steps = [(pre_found[0], lambda: pre_found[1])]
    elif visual_mode == "clips":
        steps = [*clip_steps, ("library", lambda: _library("exclude")), ("library", _try_openverse),
                 ("library", lambda: _library("only")), ("new", _try_ai)]
    elif visual_mode == "ai_image":
        steps = [("library", lambda: _library("only")), ("new", _try_ai)]
    elif visual_mode == "stock":
        steps = [("library", lambda: _library("exclude")), ("new", _try_stock), ("library", _try_openverse)]
    elif visual_mode == "hybrid":
        steps = [("library", lambda: _library("exclude")), ("new", _try_stock), ("library", _try_openverse),
                 ("library", lambda: _library("only")), ("new", _try_ai)]
    for kind, step in steps:
        found = step()
        if found is None:
            continue
        if kind == "library":
            used = _use_library_asset(config, idea, scene, found, assets_dir)
            exclude.add(int(found["id"]))
            metrics["library_hits"] = int(metrics["library_hits"]) + 1
            if upgrading_card:
                metrics["cards_upgraded"] = int(metrics["cards_upgraded"]) + 1
            return used
        result = found
        break

    if result is None and allow_card_fallback:
        metrics["card_fallbacks"] = int(metrics["card_fallbacks"]) + 1
        width, height = (1080, 1920) if aspect_ratio == "9:16" else (1280, 720)
        brand = load_brand_profile(config.db_path)
        palette_names = list(BRAND_PALETTES.keys())
        p_idx = palette_names.index(brand.default_palette) if brand.default_palette in palette_names else 0
        palette_name = palette_names[(p_idx + scene_num - 1) % len(palette_names)]
        headline = " ".join(str(scene.get("narration") or idea.get("title") or "Scene").split()[:7])
        png_bytes = _render_scene_card_bytes(
            scene_num=scene_num,
            total_scenes=max(scene_num, len(idea.get("script_scenes") or []) or scene_num),
            category=str(idea.get("category") or "AI"),
            headline=headline,
            visual_cue=str(scene.get("visual_prompt") or ""),
            width=width,
            height=height,
            palette_name=palette_name,
            brand_name=brand.brand_name,
        )
        result = {
            "bytes": png_bytes,
            "ext": ".png",
            "asset_type": "image",
            "license_status": "Original Creation",
            "license_source": "Studio Pillow Scene Card (Offline/Fallback)",
            "external_id": f"card_{scene_num}",
            "provider": "studio_card",
            "attribution": "Original Pillow graphic generated by YouTube AI Studio",
        }

    if result is None:
        raise StudioError(
            f"No visual asset could be obtained for Scene #{scene_num} under VISUAL_MODE={visual_mode}."
        )

    if upgrading_card and result.get("provider") != TEXT_CARD_PROVIDER:
        metrics["cards_upgraded"] = int(metrics["cards_upgraded"]) + 1
    # Remove the old file for this scene first: a new picture may have a different extension
    # (e.g. .jpg or .mp4 replacing a .png card) and the stale one would otherwise win the cache lookup.
    for stale in assets_dir.glob(f"scene_{scene_num:02d}.*"):
        stale.unlink(missing_ok=True)
    out_file = assets_dir / f"scene_{scene_num:02d}{result['ext']}"
    out_file.write_bytes(result["bytes"])

    _sync_scene_asset_db(
        config=config,
        idea_id=idea_id,
        scene_num=scene_num,
        asset_type=result["asset_type"],
        file_path=out_file,
        license_status=result["license_status"],
        license_source=result["license_source"],
        attribution=result["attribution"],
        provider=result["provider"],
        external_id=result["external_id"],
    )

    updated = dict(scene)
    updated["asset_path"] = str(out_file)
    updated["asset_type"] = result["asset_type"]
    updated["provider"] = result["provider"]
    updated["license_status"] = result["license_status"]
    updated["license_source"] = result["license_source"]
    updated["attribution_text"] = result["attribution"]
    updated["external_id"] = result["external_id"]
    updated["cached"] = False
    updated["library_asset_id"] = None
    updated["from_library"] = False
    updated["match_reasons"] = []
    if result.get("provider") != TEXT_CARD_PROVIDER:
        lib_id = _save_hit_to_library(config, idea, scene, result, category)
        if lib_id is not None:
            updated["library_asset_id"] = lib_id
            exclude.add(lib_id)
    return updated


def _use_library_asset(
    config: AppConfig, idea: dict[str, Any], scene: dict[str, Any], asset: dict[str, Any], assets_dir: Path
) -> dict[str, Any]:
    """Copy a library item into this video's scene folder and record its licence for the scene."""
    scene_num = int(scene["scene_number"])
    src = Path(asset["file_path"])
    for stale in assets_dir.glob(f"scene_{scene_num:02d}.*"):
        stale.unlink(missing_ok=True)
    dest = assets_dir / f"scene_{scene_num:02d}{src.suffix.lower()}"
    shutil.copyfile(src, dest)
    credit = asset.get("attribution_text") or asset.get("license_source") or ""
    _sync_scene_asset_db(
        config=config,
        idea_id=int(idea["id"]),
        scene_num=scene_num,
        asset_type=asset["kind"],
        file_path=dest,
        license_status=asset["license_status"],
        license_source=asset.get("license_source") or asset.get("source_url") or "Media library",
        attribution=credit or "Media library",
        provider=asset.get("provider") or "library",
        external_id=asset.get("external_id") or f"library_{asset['id']}",
    )
    updated = dict(scene)
    updated.update(
        asset_path=str(dest),
        asset_type=asset["kind"],
        provider=asset.get("provider") or "library",
        license_status=asset["license_status"],
        license_source=asset.get("license_source") or asset.get("source_url") or "Media library",
        attribution_text=credit,
        external_id=asset.get("external_id") or "",
        cached=False,
        library_asset_id=int(asset["id"]),
        from_library=True,
        match_reasons=list(asset.get("reasons") or [])[:4],
    )
    return updated


def _save_hit_to_library(
    config: AppConfig, idea: dict[str, Any], scene: dict[str, Any], result: dict[str, Any], category: str
) -> int | None:
    """Keep a new stock or AI picture in the media library (licence included) so it can be reused."""
    try:
        keywords = [str(k) for k in scene.get("stock_keywords") or []][:3]
        title = (keywords[0] if keywords else str(scene.get("narration") or idea.get("title") or "Scene"))[:120]
        is_ai = result.get("provider") in {"cloudflare_ai", "gemini_imagen"}
        external = hashlib.sha256(result["bytes"]).hexdigest()[:16] if is_ai else str(result.get("external_id") or "")
        source = str(result.get("license_source") or "")
        ok, _msg, asset_id = add_media_asset(
            config,
            f"scene{result['ext']}",
            result["bytes"],
            title=title.strip().capitalize() or "Scene",
            category=category,
            license_status=result["license_status"],
            license_source=source,
            attribution_text="" if is_ai else str(result.get("attribution") or ""),
            creator="AI picture" if is_ai else "",
            provider=str(result.get("provider") or ""),
            external_id=external,
            source_url=source if source.startswith("http") else "",
            proof={"saved_from": f"video {idea.get('id')} scene {scene.get('scene_number')}", "licence": result["license_status"],
                   "source": source, "credit": result.get("attribution") or "", "prompt": scene.get("visual_prompt") or ""},
            tags=sorted({w for k in keywords for w in k.lower().split() if len(w) > 2})[:12],
        )
        return int(asset_id) if asset_id is not None else None
    except Exception as exc:  # noqa: BLE001 - saving a copy for later must never fail the scene
        logger.warning("Could not save the new picture to the library", extra={"context": {"error": str(exc)}})
        return None


def run_auto_visuals_for_idea(
    config: AppConfig,
    idea: dict[str, Any],
    *,
    visual_mode_override: str | None = None,
    visual_style_override: str | None = None,
    aspect_ratio_override: str | None = None,
    force_regenerate: bool = False,
    allow_card_fallback: bool = True,
    allow_external_apis: bool = True,
    flag_for_approval: bool = True,
) -> dict[str, Any]:
    """Generate scenes.json from SRT/script, enrich via Gemini, fetch/cache visuals, and flag for review."""
    idea_id = int(idea["id"])
    mode = (visual_mode_override or config.visual_mode or "hybrid").strip().lower()
    if mode not in VALID_VISUAL_MODES:
        mode = "hybrid"
    style = (visual_style_override or config.visual_style).strip()
    aspect = aspect_ratio_override or (
        "9:16"
        if (idea.get("script_format") == "Shorts (30-60s)" or idea.get("target_format") == "Shorts (30-60s)")
        else "16:9"
    )

    if mode == "manual":
        return {
            "ok": True,
            "idea_id": idea_id,
            "visual_mode": mode,
            "message": "VISUAL_MODE=manual: auto-visuals skipped so manual uploads are preserved.",
            "scenes_json_path": "",
            "scenes": [],
            "usage_metrics": {},
        }

    usage_metrics: dict[str, Any] = {
        "gemini_prompt_calls": 0,
        "ai_image_calls": 0,
        "stock_api_calls": 0,
        "cache_hits": 0,
        "card_fallbacks": 0,
        "cards_upgraded": 0,
        "estimated_cost_usd": 0.0,
    }

    _IMAGE_QUOTA_BLOCK.clear()  # re-check once per run (billing may have been turned on since)
    existing_manifest = None if force_regenerate else load_scenes_manifest(config, idea_id)
    if existing_manifest and (str(existing_manifest.get("visual_mode") or "") == "clips") != (mode == "clips"):
        # Switching between pictures and clips changes how the video is cut into scenes, so the old
        # scenes (and their cached files, numbered by scene) can't be reused.
        existing_manifest = None
        force_regenerate = True
    if existing_manifest and existing_manifest.get("scenes"):
        scenes = list(existing_manifest["scenes"])
        card_scenes = [s for s in scenes if is_text_card_scene(s)]
        if card_scenes and allow_external_apis and os.getenv("GEMINI_API_KEY", "").strip():
            # These scenes will be retried for real pictures: give them fresh image prompts first
            # (old manifests may hold the raw script hint, which describes montages/logos).
            fresh = {
                int(s["scene_number"]): s
                for s in enrich_scenes_with_gemini(
                    config, idea, card_scenes, visual_style=style,
                    usage_metrics=usage_metrics, allow_external_apis=allow_external_apis,
                )
            }
            scenes = [fresh.get(int(s["scene_number"]), s) for s in scenes]
    else:
        min_sec, max_sec = scene_lengths_for_mode(mode)
        raw_scenes = split_srt_into_scenes(idea, min_sec=min_sec, max_sec=max_sec)
        scenes = enrich_scenes_with_gemini(
            config,
            idea,
            raw_scenes,
            visual_style=style,
            usage_metrics=usage_metrics,
            allow_external_apis=allow_external_apis,
        )

    from services.media_library_service import list_media

    used_library: set[int] = set()
    if not force_regenerate:
        used_library = {int(s["library_asset_id"]) for s in scenes if s.get("library_asset_id")}
    try:
        library_snapshot = list_media(config.db_path)
    except Exception:  # noqa: BLE001 - an unreadable library just means no library picks this run
        library_snapshot = []
    acquired_scenes: list[dict[str, Any]] = []
    for scene in scenes:
        acquired = acquire_scene_visual(
            config,
            idea,
            scene,
            visual_mode=mode,
            aspect_ratio=aspect,
            force_regenerate=force_regenerate,
            allow_card_fallback=allow_card_fallback,
            allow_external_apis=allow_external_apis,
            usage_metrics=usage_metrics,
            exclude_library_ids=used_library,
            library=library_snapshot,
        )
        acquired_scenes.append(acquired)

    scenes_json_path = save_scenes_manifest(
        config,
        idea_id,
        acquired_scenes,
        visual_mode=mode,
        visual_style=style,
        usage_metrics=usage_metrics,
    )

    safety_count = sum(1 for s in acquired_scenes if s.get("safety_flagged"))
    logger.info(
        "Auto Visuals completed",
        extra={
            "context": {
                "idea_id": idea_id,
                "visual_mode": mode,
                "scene_count": len(acquired_scenes),
                "safety_flagged_scenes": safety_count,
                **usage_metrics,
            }
        },
    )
    db.log_activity(
        db_path=config.db_path,
        idea_id=idea_id,
        stage="Visuals",
        action="Auto Visuals Generated",
        details=(
            f"mode={mode}, scenes={len(acquired_scenes)}, cached={usage_metrics['cache_hits']}, "
            f"safety_flags={safety_count}, est_cost=${usage_metrics['estimated_cost_usd']:.4f}"
        ),
    )

    if safety_count > 0:
        db.create_notification(
            db_path=config.db_path,
            idea_id=idea_id,
            title=f"Safety Review Required (Project #{idea_id})",
            message=f"{safety_count} scene prompt(s) triggered copyright/real-person safety filtering and must be reviewed in Approval Center.",
            level="warning",
        )

    if flag_for_approval:
        submit_for_approval(
            config.db_path,
            idea_id,
            "Publishing Approval",
            config.ffmpeg_enabled,
        )
        db.create_pending_approval_request(
            db_path=config.db_path,
            idea_id=idea_id,
            gate_stage="Publishing Approval",
            reviewer_notes=f"Auto Visuals ready ({len(acquired_scenes)} scenes, safety_flags={safety_count})",
        )

    return {
        "ok": True,
        "idea_id": idea_id,
        "visual_mode": mode,
        "visual_style": style,
        "scenes_json_path": str(scenes_json_path),
        "scenes": acquired_scenes,
        "safety_flagged_count": safety_count,
        "usage_metrics": usage_metrics,
        "message": _auto_visuals_summary(acquired_scenes, usage_metrics, mode),
    }


def _auto_visuals_summary(scenes: list[dict[str, Any]], metrics: dict[str, Any], mode: str) -> str:
    """Plain summary that says clearly when scenes are only text cards, and why."""
    total = len(scenes)
    cards = sum(1 for s in scenes if is_text_card_scene(s))
    msg = f"Auto Visuals ready: {total - cards} of {total} scene(s) have real pictures or clips."
    if mode == "clips":
        clips = sum(1 for s in scenes if s.get("asset_type") == "video")
        msg = f"Visuals ready: {clips} of {total} scene(s) are moving clips."
        if clips < total:
            msg += (f" No matching clip was found for {total - clips} scene(s), so they use a picture"
                    " (add your own clips to the Media Library, or pick one for the scene).")
    if metrics.get("cards_upgraded"):
        msg += f" Replaced {metrics['cards_upgraded']} old text card(s) with real visuals."
    if cards:
        has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip()) or cloudflare_image_configured()
        has_stock = bool(os.getenv("PEXELS_API_KEY", "").strip() or os.getenv("PIXABAY_API_KEY", "").strip())
        if mode == "stock" and not has_stock:
            why = "VISUAL_MODE=stock but no PEXELS_API_KEY or PIXABAY_API_KEY is set."
        elif not has_gemini and not has_stock:
            why = (
                "No image source is configured: set up Cloudflare (CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN), "
                "GEMINI_API_KEY with billing, or PEXELS_API_KEY / PIXABAY_API_KEY in .env."
            )
        elif image_quota_block_reason() and not has_stock:
            why = image_quota_block_reason()
        else:
            why = "The image/stock request failed for those scenes (see logs/studio.log); run Auto Visuals again to retry them."
        msg += f" {cards} scene(s) are plain text cards. {why}"
    return msg


def regenerate_single_scene_visual(
    config: AppConfig,
    idea_id: int,
    scene_number: int,
    *,
    prompt_override: str | None = None,
    visual_mode_override: str | None = None,
    allow_card_fallback: bool = True,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Regenerate only one scene's visual asset without disturbing other cached scenes."""
    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        return False, f"Project #{idea_id} not found.", None

    manifest = load_scenes_manifest(config, idea_id)
    if not manifest or not manifest.get("scenes"):
        return False, "scenes.json not found yet. Run Auto Visuals first.", None

    scenes = list(manifest["scenes"])
    idx = next((i for i, s in enumerate(scenes) if int(s["scene_number"]) == int(scene_number)), None)
    if idx is None:
        return False, f"Scene #{scene_number} not found in scenes.json.", None

    target_scene = dict(scenes[idx])
    if prompt_override is not None and prompt_override.strip():
        safe_p, flagged, notes = screen_prompt_for_safety(prompt_override.strip())
        target_scene["visual_prompt"] = (
            f"{safe_p}, {SAFETY_PROMPT_GUARDRAIL}" if SAFETY_PROMPT_GUARDRAIL not in safe_p else safe_p
        )
        target_scene["safety_flagged"] = bool(flagged)
        target_scene["safety_notes"] = notes
        target_scene["stock_keywords"] = [
            _clean_scene_keywords(safe_p, idea.get("category", "technology")),
            *list(target_scene.get("stock_keywords") or [])[:1],
        ]

    mode = (visual_mode_override or manifest.get("visual_mode") or config.visual_mode or "hybrid").strip().lower()
    aspect = (
        "9:16"
        if (idea.get("script_format") == "Shorts (30-60s)" or idea.get("target_format") == "Shorts (30-60s)")
        else (idea.get("video_aspect_ratio") or "16:9")
    )
    usage_metrics: dict[str, Any] = {}
    taken = {int(s["library_asset_id"]) for s in scenes if s.get("library_asset_id")}
    updated_scene = acquire_scene_visual(
        config,
        idea,
        target_scene,
        visual_mode=mode if mode != "manual" else "hybrid",
        aspect_ratio=aspect,
        force_regenerate=True,
        allow_card_fallback=allow_card_fallback,
        usage_metrics=usage_metrics,
        exclude_library_ids=taken,
    )
    scenes[idx] = updated_scene
    save_scenes_manifest(
        config,
        idea_id,
        scenes,
        visual_mode=mode,
        visual_style=str(manifest.get("visual_style") or config.visual_style),
        usage_metrics=usage_metrics,
    )
    invalidate_downstream_approvals(
        config.db_path,
        idea_id,
        "Video Rendering",
        f"Regenerated visual for scene #{scene_number}",
    )
    return True, f"Regenerated Scene #{scene_number} via {updated_scene['provider']}.", updated_scene


MIN_SCENE_SEC = 1.0


def edit_scene(
    config: AppConfig,
    idea_id: int,
    scene_number: int,
    *,
    motion: str | None = None,
    transition: str | None = None,
    duration: float | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Change one scene's camera motion, its transition into the next scene, or its length.

    Length moves the cut with the next scene (the previous one for the last scene), so the video keeps
    the voiceover's length and stays in sync. Each scene keeps at least 1 s.
    """
    from services.render_motion import MOTIONS, TRANSITIONS

    manifest = load_scenes_manifest(config, idea_id)
    if not manifest or not manifest.get("scenes"):
        return False, "Create the video's scenes first.", None
    scenes = [dict(s) for s in manifest["scenes"]]
    idx = next((i for i, s in enumerate(scenes) if int(s["scene_number"]) == int(scene_number)), None)
    if idx is None:
        return False, f"Scene #{scene_number} not found.", None
    sc = scenes[idx]
    changes: list[str] = []
    if motion is not None:
        if motion != "auto" and motion not in MOTIONS:
            return False, f"Unknown motion '{motion}'.", None
        sc["motion"] = None if motion == "auto" else motion
        changes.append(f"motion {motion.replace('_', ' ')}")
    if transition is not None:
        if transition != "auto" and transition not in TRANSITIONS:
            return False, f"Unknown transition '{transition}'.", None
        sc["transition"] = None if transition == "auto" else transition
        changes.append(f"transition {transition.replace('_', ' ')}")
    if duration is not None:
        if len(scenes) < 2:
            return False, "A video with one scene takes the voiceover's length.", None
        other = idx + 1 if idx + 1 < len(scenes) else idx - 1
        cur = float(sc.get("duration_sec") or 0)
        pair = cur + float(scenes[other].get("duration_sec") or 0)
        new = round(max(MIN_SCENE_SEC, min(float(duration), pair - MIN_SCENE_SEC)), 2)
        if pair < 2 * MIN_SCENE_SEC:
            return False, "These scenes are too short to move the cut.", None
        sc["duration_sec"] = new
        scenes[other]["duration_sec"] = round(pair - new, 2)
        t = float(scenes[0].get("start_sec") or 0)
        for s in scenes:  # keep start/end in step with the new lengths
            s["start_sec"] = round(t, 3)
            t += float(s.get("duration_sec") or 0)
            s["end_sec"] = round(t, 3)
        changes.append(f"length {new:.1f}s (scene {scenes[other]['scene_number']} now {pair - new:.1f}s)")
    if not changes:
        return False, "Nothing to change.", None
    save_scenes_manifest(
        config,
        idea_id,
        scenes,
        visual_mode=str(manifest.get("visual_mode") or config.visual_mode),
        visual_style=str(manifest.get("visual_style") or config.visual_style),
        usage_metrics=manifest.get("usage_metrics"),
    )
    invalidate_downstream_approvals(config.db_path, idea_id, "Video Rendering", f"Scene #{scene_number}: " + ", ".join(changes))
    return True, f"Scene {scene_number}: " + ", ".join(changes) + ".", scenes[idx]


def _scene_aspect(idea: dict[str, Any]) -> str:
    if idea.get("script_format") == "Shorts (30-60s)" or idea.get("target_format") == "Shorts (30-60s)":
        return "9:16"
    return str(idea.get("video_aspect_ratio") or "16:9")


def library_candidates_for_scene(config: AppConfig, idea_id: int, scene_number: int) -> dict[str, Any]:
    """Library pictures and clips ranked for one scene, marking the ones other scenes already use."""
    from services.scene_selection_service import media_category_for, rank_library_for_scene, scene_terms

    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        raise StudioError(f"Project #{idea_id} not found.")
    manifest = load_scenes_manifest(config, idea_id) or {}
    scenes = list(manifest.get("scenes") or [])
    scene = next((s for s in scenes if int(s.get("scene_number") or 0) == int(scene_number)), None)
    if scene is None:
        raise StudioError(f"Scene #{scene_number} not found. Create the video's scenes first.")
    taken = {int(s["library_asset_id"]): int(s["scene_number"]) for s in scenes
             if s.get("library_asset_id") and int(s["scene_number"]) != int(scene_number)}
    category = media_category_for(idea, [scene])
    ranked = rank_library_for_scene(config, idea, scene, aspect=_scene_aspect(idea), category=category, exclude_ids=set(taken))
    for item in ranked:
        item["used_in_scene"] = taken.get(int(item["id"]))
        item["current"] = int(item["id"]) == int(scene.get("library_asset_id") or 0)
    return {"keywords": scene_terms(scene)["phrases"], "category": category, "candidates": ranked}


def use_library_asset_for_scene(
    config: AppConfig, idea_id: int, scene_number: int, asset_id: int
) -> tuple[bool, str, dict[str, Any] | None]:
    """Put one library picture or clip on a scene (refused if another scene of this video uses it)."""
    from services.scene_selection_service import _usable

    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        return False, f"Project #{idea_id} not found.", None
    manifest = load_scenes_manifest(config, idea_id)
    if not manifest or not manifest.get("scenes"):
        return False, "Create the video's scenes first.", None
    scenes = list(manifest["scenes"])
    idx = next((i for i, s in enumerate(scenes) if int(s["scene_number"]) == int(scene_number)), None)
    if idx is None:
        return False, f"Scene #{scene_number} not found.", None
    asset = get_media(config.db_path, int(asset_id))
    if asset is None:
        return False, "That item isn't in your media library.", None
    problem = _usable(asset)
    if problem:
        return False, f"Can't use \"{asset['title']}\": {problem}", None
    other = next((int(s["scene_number"]) for s in scenes
                  if int(s.get("library_asset_id") or 0) == int(asset_id) and int(s["scene_number"]) != int(scene_number)), None)
    if other is not None:
        return False, f"Scene {other} already uses \"{asset['title']}\". Each item is used once per video.", None
    assets_dir = get_project_assets_cache_dir(config, idea_id)
    assets_dir.mkdir(parents=True, exist_ok=True)
    updated = _use_library_asset(config, idea, scenes[idx], {**asset, "reasons": ["Chosen by you"]}, assets_dir)
    scenes[idx] = updated
    save_scenes_manifest(
        config,
        idea_id,
        scenes,
        visual_mode=str(manifest.get("visual_mode") or config.visual_mode),
        visual_style=str(manifest.get("visual_style") or config.visual_style),
        usage_metrics=manifest.get("usage_metrics"),
    )
    invalidate_downstream_approvals(config.db_path, idea_id, "Video Rendering", f"Library item chosen for scene #{scene_number}")
    return True, f"Scene {scene_number} now uses \"{asset['title']}\".", updated


def replace_single_scene_visual(
    config: AppConfig,
    idea_id: int,
    scene_number: int,
    filename: str,
    raw_bytes: bytes,
    license_status: str = "Original Creation",
    license_source: str = "Manual Upload Override",
) -> tuple[bool, str, dict[str, Any] | None]:
    """Replace one scene's visual in content/drafts/idea_<id>/assets/ via manual upload."""
    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        return False, f"Project #{idea_id} not found.", None
    manifest = load_scenes_manifest(config, idea_id)
    if not manifest or not manifest.get("scenes"):
        return False, "scenes.json not found yet. Generate scenes first.", None
    if not raw_bytes:
        return False, "Uploaded file cannot be empty.", None

    suffix = Path(filename).suffix.lower()
    if suffix in SUPPORTED_VIDEO_EXTENSIONS:
        asset_type = "video"
    elif suffix in SUPPORTED_IMAGE_EXTENSIONS:
        asset_type = "image"
    else:
        return False, f"Unsupported extension '{suffix}'. Use PNG, JPG, WEBP, MP4, or MOV.", None

    scenes = list(manifest["scenes"])
    idx = next((i for i, s in enumerate(scenes) if int(s["scene_number"]) == int(scene_number)), None)
    if idx is None:
        return False, f"Scene #{scene_number} not found in scenes.json.", None

    assets_dir = get_project_assets_cache_dir(config, idea_id)
    assets_dir.mkdir(parents=True, exist_ok=True)
    old = _find_cached_scene_asset(assets_dir, scene_number)
    if old and old.exists():
        old.unlink(missing_ok=True)

    dest = assets_dir / f"scene_{int(scene_number):02d}{suffix}"
    dest.write_bytes(raw_bytes)
    _sync_scene_asset_db(
        config=config,
        idea_id=idea_id,
        scene_num=scene_number,
        asset_type=asset_type,
        file_path=dest,
        license_status=license_status,
        license_source=license_source or "Manual Override",
        attribution=license_source or "Manual upload override",
        provider="manual_override",
        external_id=dest.name,
    )

    updated = dict(scenes[idx])
    updated["asset_path"] = str(dest)
    updated["asset_type"] = asset_type
    updated["provider"] = "manual_override"
    updated["license_status"] = license_status
    updated["license_source"] = license_source
    updated["cached"] = False
    updated["library_asset_id"] = None
    updated["from_library"] = False
    scenes[idx] = updated
    save_scenes_manifest(
        config,
        idea_id,
        scenes,
        visual_mode=str(manifest.get("visual_mode") or config.visual_mode),
        visual_style=str(manifest.get("visual_style") or config.visual_style),
        usage_metrics=manifest.get("usage_metrics"),
    )
    invalidate_downstream_approvals(
        config.db_path,
        idea_id,
        "Video Rendering",
        f"Manually replaced visual for scene #{scene_number}",
    )
    return True, f"Replaced Scene #{scene_number} with '{dest.name}'.", updated


def _main_cli() -> int:
    parser = argparse.ArgumentParser(description="YouTube AI Studio Auto Visuals CLI")
    parser.add_argument("--idea-id", type=int, required=True, help="Project ID in SQLite")
    parser.add_argument("--mode", choices=["ai_image", "stock", "hybrid", "clips", "manual"], default=None)
    parser.add_argument("--style", default=None, help="Override global VISUAL_STYLE")
    parser.add_argument("--force", action="store_true", help="Ignore asset cache and regenerate all scenes")
    parser.add_argument("--regenerate-scene", type=int, default=None, help="Regenerate only this scene number")
    parser.add_argument("--preview-scenes", action="store_true", help="Print scenes.json summary")
    parser.add_argument("--assemble", action="store_true", help="Assemble content/drafts/idea_<id>/final.mp4")
    args = parser.parse_args()

    cfg = load_config()
    ensure_runtime_dirs(cfg)
    setup_logging(cfg.logs_dir, cfg.log_level)

    if args.preview_scenes:
        manifest = load_scenes_manifest(cfg, args.idea_id)
        if not manifest:
            print(f"No scenes.json found for Project #{args.idea_id}.")
            return 1
        print(f"Project #{args.idea_id} | mode={manifest['visual_mode']} | scenes={manifest['scene_count']}")
        for sc in manifest.get("scenes") or []:
            print(
                f"  Scene {sc['scene_number']} [{sc['start_sec']}s-{sc['end_sec']}s] "
                f"({sc['provider']}) {sc['mood']} | {Path(sc['asset_path']).name if sc.get('asset_path') else 'missing'}"
            )
        return 0

    if args.regenerate_scene is not None:
        ok, msg, _ = regenerate_single_scene_visual(
            cfg,
            args.idea_id,
            args.regenerate_scene,
            visual_mode_override=args.mode,
        )
        print(msg)
        if not ok:
            return 1
    else:
        idea = db.get_video_idea(cfg.db_path, args.idea_id)
        if not idea:
            print(f"Project #{args.idea_id} not found.")
            return 1
        res = run_auto_visuals_for_idea(
            cfg,
            idea,
            visual_mode_override=args.mode,
            visual_style_override=args.style,
            force_regenerate=args.force,
        )
        print(res["message"])

    if args.assemble:
        ok_asm, msg_asm, out_path = assemble_auto_visuals_video(cfg, args.idea_id)
        print(f"{'OK' if ok_asm else 'EXPORT'}: {msg_asm}")
        if out_path:
            print(f"Artifact: {out_path}")
        return 0 if ok_asm else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main_cli())
