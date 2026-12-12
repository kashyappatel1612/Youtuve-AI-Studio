"""Animated "word-pop" captions burned into video frames.

Shows 2-4 words at a time in large bold text with a dark outline; the word being spoken turns
yellow and each new group slides up slightly as it appears. Uses per-word timings from the
voiceover (``*.words.json``); for older voiceovers without them, word times are spread across each
SRT cue by word length.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, features

from services.audio_quality_service import load_word_timings

HIGHLIGHT = (255, 214, 0, 255)
TEXT = (255, 255, 255, 255)
OUTLINE = (0, 0, 0, 255)
SLIDE_SEC = 0.12
_SENTENCE_END = (".", "?", "!", ",", "\u0964", "\u0965")

_FONT_CANDIDATES = (
    "C:/Windows/Fonts/seguibl.ttf",  # Segoe UI Black
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


def has_devanagari(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097f" for ch in text)


def can_draw_devanagari() -> bool:
    """Pillow needs libraqm (text shaping) to join Hindi letters correctly; without it they come out jumbled."""
    try:
        return bool(features.check("raqm"))
    except Exception:  # noqa: BLE001
        return False


@lru_cache(maxsize=16)
def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for candidate in _FONT_CANDIDATES:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _words_from_cues(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Approximate word times inside each SRT cue, proportional to word length."""
    words: list[dict[str, Any]] = []
    for cue in cues:
        tokens = str(cue.get("text") or "").split()
        if not tokens:
            continue
        start, end = float(cue["start"]), float(cue["end"])
        weights = [len(t) + 1 for t in tokens]
        total = float(sum(weights))
        cursor = start
        for tok, weight in zip(tokens, weights):
            span = (end - start) * weight / total
            words.append({"w": tok, "s": round(cursor, 3), "e": round(cursor + span, 3)})
            cursor += span
    return words


def build_caption_pages(words: list[dict[str, Any]], max_words: int = 3) -> list[dict[str, Any]]:
    """Group timed words into short on-screen pages (break at punctuation, pauses or max_words)."""
    pages: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []
    for idx, word in enumerate(words):
        current.append(word)
        nxt = words[idx + 1] if idx + 1 < len(words) else None
        gap = (float(nxt["s"]) - float(word["e"])) if nxt else 0.0
        if nxt is None or len(current) >= max_words or str(word["w"]).endswith(_SENTENCE_END) or gap >= 0.35:
            pages.append({"words": current, "s": float(current[0]["s"]), "e": float(current[-1]["e"])})
            current = []
    # Hold each page until the next starts (short gaps only), so captions don't flicker.
    for idx in range(len(pages) - 1):
        nxt_start = pages[idx + 1]["s"]
        if nxt_start - pages[idx]["e"] < 0.6:
            pages[idx]["e"] = nxt_start
    return pages


def prepare_caption_track(
    subtitle_path: str | Path | None, srt_cues: list[dict[str, Any]], vertical: bool
) -> tuple[list[dict[str, Any]], str]:
    """Return (pages, note). Pages is empty when captions should not be burned in; note says why."""
    srt = Path(subtitle_path) if subtitle_path else None
    words = load_word_timings(srt) or _words_from_cues(srt_cues)
    if not words:
        return [], ""
    if has_devanagari(" ".join(str(w["w"]) for w in words[:40])) and not can_draw_devanagari():
        return [], (
            "Hindi (Devanagari) captions were not burned in: this PC's Pillow has no text-shaping "
            "support, so Hindi letters would be jumbled. Upload the SRT file as YouTube captions instead."
        )
    return build_caption_pages(words, max_words=3 if vertical else 4), ""


def _active_page(pages: list[dict[str, Any]], t_sec: float, hint: int) -> int:
    """Index of the page showing at t_sec (pages are time-ordered; ``hint`` speeds sequential lookups)."""
    start = hint if 0 <= hint < len(pages) and pages[hint]["s"] <= t_sec else 0
    for idx in range(start, len(pages)):
        page = pages[idx]
        if page["s"] <= t_sec <= page["e"]:
            return idx
        if page["s"] > t_sec:
            break
    return -1


def _layout_lines(draw: ImageDraw.ImageDraw, tokens: list[str], font: Any, stroke: int, max_width: int) -> list[list[int]]:
    """Split token indices into at most two centred lines that fit ``max_width``."""
    space = draw.textlength(" ", font=font)
    widths = [draw.textlength(t, font=font) + 2 * stroke for t in tokens]
    if sum(widths) + space * (len(tokens) - 1) <= max_width or len(tokens) < 2:
        return [list(range(len(tokens)))]
    best = len(tokens) // 2
    return [list(range(best)), list(range(best, len(tokens)))]


def draw_captions(frame: Image.Image, t_sec: float, pages: list[dict[str, Any]], hint: int = 0) -> tuple[Image.Image, int]:
    """Draw the caption page active at ``t_sec`` onto ``frame``. Returns (frame, page index for next hint)."""
    if not pages:
        return frame, hint
    idx = _active_page(pages, t_sec, hint)
    if idx < 0:
        return frame, hint
    page = pages[idx]
    width, height = frame.size
    vertical = height > width
    size = int(width * 0.095) if vertical else int(height * 0.08)
    font = _font(max(18, size))
    stroke = max(2, size // 11)
    tokens = [str(w["w"]) for w in page["words"]]
    out = frame.copy()
    draw = ImageDraw.Draw(out, "RGBA")
    lines = _layout_lines(draw, tokens, font, stroke, int(width * 0.88))
    space = draw.textlength(" ", font=font)
    line_h = int(size * 1.18)
    block_h = line_h * len(lines)
    # Shorts: above YouTube's bottom UI (likes/description); long-form: lower third.
    centre_y = int(height * (0.68 if vertical else 0.80))
    slide = max(0.0, 1.0 - (t_sec - page["s"]) / SLIDE_SEC) if t_sec >= page["s"] else 0.0
    y = centre_y - block_h // 2 + int(slide * size * 0.25)
    for line in lines:
        line_w = sum(draw.textlength(tokens[i], font=font) for i in line) + space * (len(line) - 1)
        x = (width - line_w) / 2
        for i in line:
            word = page["words"][i]
            speaking = float(word["s"]) <= t_sec < float(word["e"]) or (
                i == len(tokens) - 1 and t_sec >= float(word["s"])
            )
            draw.text(
                (x, y), tokens[i], font=font, fill=HIGHLIGHT if speaking else TEXT,
                stroke_width=stroke, stroke_fill=OUTLINE,
            )
            x += draw.textlength(tokens[i], font=font) + space
        y += line_h
    return out, idx
