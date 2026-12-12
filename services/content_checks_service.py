"""Content checks used by the pre-publishing quality audit.

Each function looks at one thing a viewer would notice (opening hook, subtitles, repeated scenes,
thumbnail, hashtags, audio/video sync) and returns plain findings: a status, what was found and how to
fix it. They never change files or the database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat

from services.topic_similarity_service import topic_similarity, topic_tokens


@dataclass
class Finding:
    status: str  # PASS | WARN | FAIL
    details: str
    fix: str = ""


# ---------------------------------------------------------------- opening hook

_WEAK_OPENERS = re.compile(
    r"^\s*(namaste|namaskar|hello|hi\b|hey\b|welcome|doston|dosto|friends|guys|"
    r"aaj\s+(ke|hum|main|mai|mein)|in\s+this\s+video|is\s+video\s+(mein|me)|today\s+(we|i)|so\s+today|"
    r"नमस्ते|नमस्कार|दोस्तों|आज\s+हम|इस\s+वीडियो\s+में)",
    re.IGNORECASE,
)
_HOOK_SIGNALS = re.compile(
    r"(\?|\d|\b(you|your|aap|aapka|aapke|aapki|tum|tumhara|stop|never|mistake|mistakes|galti|galat|"
    r"truth|sach|vs|lekin|but|without|bina|secret|nobody|koi\s+nahi|before|pehle)\b|आप|क्या|गलती|सच)",
    re.IGNORECASE,
)


def first_sentence(text: str) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    match = re.search(r"(.+?[.?!।])(\s|$)", text)
    return (match.group(1) if match else text)[:300]


def check_opening_hook(opening_text: str, is_short: bool) -> Finding:
    """The first sentence decides whether viewers stay; judge it the way a scrolling viewer would."""
    sentence = first_sentence(opening_text)
    if not sentence:
        return Finding("WARN", "No opening line found.", "Start with one sentence that states the problem or payoff.")
    words = len(sentence.split())
    problems: list[str] = []
    if _WEAK_OPENERS.search(sentence):
        problems.append("opens with a greeting/introduction instead of the point")
    if not _HOOK_SIGNALS.search(sentence):
        problems.append("has no question, number, contrast or 'you' to pull the viewer in")
    limit = 20 if is_short else 30  # roughly 6-8 seconds of speech
    if words > limit:
        problems.append(f"is {words} words long (aim for under {limit} so the point lands in the first few seconds)")
    preview = sentence if len(sentence) <= 90 else sentence[:87] + "..."
    if not problems:
        return Finding("PASS", f'"{preview}"')
    return Finding(
        "WARN",
        f'"{preview}" ' + "; ".join(problems),
        "Rewrite the first line as a direct question or a surprising fact about the viewer's problem, "
        "e.g. 'Kya aap bhi roz 2 ghante ... par waste karte ho?' Then regenerate the voiceover.",
    )


# ---------------------------------------------------------------- subtitles

def _norm_tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[\wऀ-ॿ']+", (text or "").lower()) if t]


def check_subtitle_accuracy(narration: str, cues: list[dict[str, Any]]) -> Finding:
    """Do the subtitles say what the script says, and are they readable at normal speed?"""
    if not cues:
        return Finding("FAIL", "No subtitle cues.", "Regenerate the voiceover to rebuild the subtitles.")
    srt_tokens = _norm_tokens(" ".join(str(c.get("text") or "") for c in cues))
    script_tokens = _norm_tokens(narration)
    problems: list[str] = []
    fix = ""
    match_pct = 100
    if script_tokens:
        match_pct = round(100 * SequenceMatcher(None, script_tokens[:4000], srt_tokens[:4000], autojunk=False).ratio())
        if match_pct < 90:
            problems.append(f"subtitles match only {match_pct}% of the current script")
            fix = "The script was probably edited after the voiceover. Regenerate the voiceover so audio and subtitles match the script."
    fast = [
        c for c in cues
        if float(c["end"]) - float(c["start"]) > 0
        and len(str(c.get("text") or "")) / (float(c["end"]) - float(c["start"])) > 22
    ]
    if len(fast) > max(1, len(cues) // 10):
        problems.append(f"{len(fast)} subtitle lines flash by too fast to read")
        fix = fix or "Slow the voice a little (speech rate -5%) or shorten long sentences, then regenerate the voiceover."
    if not problems:
        return Finding("PASS", f"{len(cues)} lines, {match_pct}% match with the script")
    return Finding("WARN", "; ".join(problems), fix)


# ---------------------------------------------------------------- scenes

def _average_hash(path: Path) -> int | None:
    try:
        with Image.open(path) as img:
            small = img.convert("L").resize((8, 8))
            pixels = list(small.getdata())
    except (OSError, ValueError):
        return None
    mean = sum(pixels) / 64.0
    return sum(1 << i for i, p in enumerate(pixels) if p >= mean)


def check_scene_variety(scenes: list[dict[str, Any]], is_short: bool) -> list[tuple[str, Finding]]:
    """Repeated pictures, repeated lines, too many text slides and over-long still shots."""
    results: list[tuple[str, Finding]] = []
    if not scenes:
        return results
    numbered = [(int(s.get("scene_number") or i + 1), s) for i, s in enumerate(scenes)]

    # Same or near-identical picture used for different scenes.
    seen_path: dict[str, int] = {}
    hashes: list[tuple[int, int]] = []
    repeats: list[str] = []
    for num, scene in numbered:
        path = str(scene.get("asset_path") or "")
        if not path:
            continue
        key = str(Path(path).resolve()).lower()
        if key in seen_path:
            repeats.append(f"{seen_path[key]}&{num}")
            continue
        seen_path[key] = num
        # Text slides share one template, so they look alike by design; they're counted under "Real Visuals".
        is_card = str(scene.get("provider") or "") == "studio_card"
        if not is_card and str(scene.get("asset_type") or "image") == "image" and Path(path).exists():
            h = _average_hash(Path(path))
            if h is not None:
                for other_num, other_h in hashes:
                    if bin(h ^ other_h).count("1") <= 3:
                        repeats.append(f"{other_num}&{num}")
                        break
                hashes.append((num, h))
    # Repeated narration lines.
    lines = [(num, str(s.get("narration") or "")) for num, s in numbered if len(str(s.get("narration") or "").split()) >= 6]
    said_twice = [
        f"{a}&{b}"
        for i, (a, text_a) in enumerate(lines)
        for b, text_b in lines[i + 1:]
        if topic_similarity(text_a, text_b) >= 0.8
    ]
    if repeats or said_twice:
        parts = []
        if repeats:
            parts.append("same picture in scenes " + ", ".join(repeats[:6]))
        if said_twice:
            parts.append("nearly the same line in scenes " + ", ".join(said_twice[:6]))
        results.append(("Repeated Scenes", Finding(
            "WARN", "; ".join(parts),
            "Use 'Redo one scene' in the Video step with a different prompt, and cut repeated lines from the script.",
        )))
    else:
        results.append(("Repeated Scenes", Finding("PASS", f"{len(scenes)} scenes, no repeats")))

    cards = [num for num, s in numbered if str(s.get("provider") or "") == "studio_card"]
    share = len(cards) / len(scenes)
    if share > 0.5:
        results.append(("Real Visuals", Finding(
            "WARN", f"{len(cards)} of {len(scenes)} scenes are text slides, not pictures",
            "Add a picture source (Cloudflare or Gemini key in .env, or upload your own) and click Create video again.",
        )))
    else:
        results.append(("Real Visuals", Finding("PASS", f"{len(scenes) - len(cards)} of {len(scenes)} scenes have pictures")))

    still_limit = 6.0 if is_short else 12.0
    long_stills = [
        num for num, s in numbered
        if str(s.get("asset_type") or "image") == "image" and float(s.get("duration_sec") or 0) > still_limit
    ]
    if long_stills:
        results.append(("Scene Pacing", Finding(
            "WARN",
            f"{len(long_stills)} still picture(s) stay on screen over {still_limit:.0f}s (scenes {', '.join(map(str, long_stills[:8]))})",
            "Split long scenes into two in the script, or use a video clip there, so the picture changes more often.",
        )))
    else:
        results.append(("Scene Pacing", Finding("PASS", f"No still longer than {still_limit:.0f}s")))
    return results


# ---------------------------------------------------------------- thumbnail

YOUTUBE_THUMBNAIL_MAX_BYTES = 2 * 1024 * 1024


def check_thumbnail_quality(image_path: str, overlay_text: str = "", is_short: bool = False) -> Finding:
    path = Path(image_path or "")
    if not path.is_file():
        return Finding("FAIL", "No thumbnail image.", "Create thumbnails in the Thumbnail step and pick one.")
    size = path.stat().st_size
    problems: list[str] = []
    failed = False
    try:
        with Image.open(path) as img:
            width, height = img.size
            stat = ImageStat.Stat(img.convert("L").resize((320, int(320 * height / max(width, 1)) or 1)))
    except OSError as exc:
        return Finding("FAIL", f"Thumbnail can't be opened: {exc}", "Create the thumbnail again.")
    brightness, contrast = stat.mean[0], stat.stddev[0]
    if size > YOUTUBE_THUMBNAIL_MAX_BYTES:
        failed = True
        problems.append(f"file is {size / 1048576:.1f} MB; YouTube refuses thumbnails over 2 MB")
    ratio = width / max(height, 1)
    if width < 640 and height < 640:
        failed = True
        problems.append(f"{width}x{height} is below YouTube's 640px minimum")
    elif not is_short and abs(ratio - 16 / 9) > 0.03:
        problems.append(f"{width}x{height} is not 16:9, so YouTube adds black bars")
    elif not is_short and width < 1280:
        problems.append(f"{width}x{height}; 1280x720 looks sharper")
    if brightness < 45:
        problems.append("very dark, hard to see on a phone")
    if contrast < 30:
        problems.append("low contrast, text and subject won't stand out")
    words = len((overlay_text or "").split())
    if words > 5:
        problems.append(f"{words} words of text; 2-4 big words are readable at phone size")
    if any("ऀ" <= ch <= "ॿ" for ch in overlay_text or ""):
        from services.caption_service import can_draw_devanagari

        if not can_draw_devanagari():
            failed = True
            problems.append("Hindi letters can't be drawn correctly on this PC (they appear jumbled)")
    if not problems:
        return Finding("PASS", f"{width}x{height}, {size // 1024} KB, clear and readable")
    return Finding(
        "FAIL" if failed else "WARN",
        "; ".join(problems),
        "In the Thumbnail step, edit the text to 2-4 words (English letters for Hindi videos), pick a brighter "
        "background and re-render.",
    )


# ---------------------------------------------------------------- hashtags

FORMAT_HASHTAGS = frozenset({"shorts", "youtubeshorts", "hinglish", "hindi", "english"})


def _hashtag_words(tag: str) -> list[str]:
    tag = tag.lstrip("#")
    parts = re.findall(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+|[ऀ-ॿ]+", tag)
    return [p.lower() for p in parts if p] or [tag.lower()]


def irrelevant_hashtags(hashtags: str, context_text: str) -> list[str]:
    """Hashtags that have nothing to do with what the video says (misleading, or no help in search)."""
    context_tokens = topic_tokens(context_text) | set(_norm_tokens(context_text))
    squashed = re.sub(r"[^\wऀ-ॿ]", "", (context_text or "").lower())
    out: list[str] = []
    for tag in re.findall(r"#[\wऀ-ॿ]+", hashtags or ""):
        bare = tag[1:].lower()
        if bare in FORMAT_HASHTAGS or (len(bare) >= 3 and bare in squashed):
            continue
        words = [w for w in _hashtag_words(tag) if len(w) >= 2]
        relevant = any(
            w in context_tokens
            or (len(w) >= 5 and any(t.startswith(w[:5]) for t in context_tokens if len(t) >= 5))
            for w in words
        )
        if not relevant:
            out.append(tag)
    return out


def check_hashtag_relevance(hashtags: str, context_text: str) -> Finding:
    tags = re.findall(r"#[\wऀ-ॿ]+", hashtags or "")
    if not tags:
        return Finding("WARN", "No hashtags.", "Add 3-5 hashtags about the topic in the SEO step.")
    off_topic = irrelevant_hashtags(hashtags, context_text)
    if off_topic:
        return Finding(
            "WARN",
            f"Not about this video: {' '.join(off_topic)}",
            "Remove hashtags the video doesn't cover. Off-topic tags can count as misleading metadata under "
            "YouTube's spam policy and don't bring the right viewers.",
        )
    return Finding("PASS", f"{len(tags)} on-topic hashtag(s)")


# ---------------------------------------------------------------- audio/video sync

def check_av_sync(video_path: str) -> Finding | None:
    """Compare the picture and sound lengths inside the finished MP4 (None if it can't be read)."""
    try:
        import av

        with av.open(str(video_path)) as container:
            v = container.streams.video[0] if container.streams.video else None
            a = container.streams.audio[0] if container.streams.audio else None
            if v is None:
                return None
            if a is None:
                return Finding("FAIL", "The video has no sound track.", "Create the video again after the voiceover is ready.")

            def _len(stream: Any) -> float:
                if stream.duration is not None and stream.time_base is not None:
                    return float(stream.duration * stream.time_base)
                return float(container.duration or 0) / 1_000_000

            v_len, a_len = _len(v), _len(a)
    except Exception:  # noqa: BLE001
        return None
    if v_len <= 0 or a_len <= 0:
        return None
    diff = abs(v_len - a_len)
    if diff > 1.0:
        return Finding(
            "WARN",
            f"picture {v_len:.1f}s vs sound {a_len:.1f}s ({diff:.1f}s apart)",
            "Create the video again so the scenes are re-timed to the current voiceover.",
        )
    return Finding("PASS", f"picture {v_len:.1f}s, sound {a_len:.1f}s")
