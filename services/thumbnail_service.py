"""Professional Pillow thumbnail composer, concept generator, and branding manager."""

from __future__ import annotations

import json
import os
import re
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from config.settings import AppConfig
from core import database as db
from core.exceptions import AIProviderError, StudioError
from core.logger import get_logger
from services.ai_providers import AIProvider, get_ai_provider, parse_json_response

logger = get_logger("thumbnail_service")

THUMBNAIL_FORMATS: dict[str, tuple[int, int]] = {
    "16:9 Long-form": (1280, 720),
    "9:16 Shorts": (1080, 1920),
}
# Older UI labels that mean the same size.
_FORMAT_ALIASES: dict[str, str] = {"9:16 Shorts Cover": "9:16 Shorts"}

# "Impact" is the default: one huge 2-4 word headline that is readable at phone size.
LAYOUT_STYLES: tuple[str, ...] = (
    "Impact",
    "Bold Split",
    "Framed Card",
    "Editorial Gradient",
)

# Thumbnail text is read in about a second on a phone: keep it to a few big words.
MAX_HEADLINE_WORDS = 5

_STOPWORDS = frozenset(
    "a an the and or but of to in on for with from by at as is are was were be been this that these those "
    "it its your you our we how what why when which who into about every should can will just".split()
)


def normalize_thumbnail_format(format_type: str) -> str:
    fmt = _FORMAT_ALIASES.get(format_type, format_type)
    return fmt if fmt in THUMBNAIL_FORMATS else "16:9 Long-form"


def _significant_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z0-9$%'+.#\u0900-\u097f-]+", text) if w.lower().strip(".") not in _STOPWORDS]


def short_hook_from_title(title: str, max_words: int = 3) -> str:
    """Turn a long video title into a 2-5 word thumbnail headline that complements it.

    'Speech Tech Evolution: 1982 DOS vs 2024 AI' -> '1982 DOS VS 2024 AI'
    'AI Boom vs Railway Mania: Is the Tech Bubble...' -> 'AI BOOM VS RAILWAY MANIA'
    '5 AI Tools Every College Student Should Use' -> '5 AI TOOLS'
    """
    clean = re.sub(r"[\(\[].*?[\)\]]", " ", title or "").strip()
    vs_parts = re.split(r"\s+vs\.?\s+", clean, maxsplit=1, flags=re.IGNORECASE)
    if len(vs_parts) == 2:
        left = vs_parts[0].split(":")[-1]
        right = vs_parts[1].split(":")[0].split("?")[0]
        left_words = _significant_words(left)[-2:]
        right_words = _significant_words(right)[:2]
        if left_words and right_words:
            return " ".join([*left_words, "VS", *right_words]).upper()
    segment = re.split(r"[:?|\u2013\u2014-]\s", clean, maxsplit=1)[0]
    words = _significant_words(segment) or _significant_words(clean)
    return " ".join(words[:max_words]).upper() or "WATCH THIS"


def _is_text_card_asset(asset: dict[str, Any]) -> bool:
    """Scene cards are slides of script text: as a thumbnail background they look like a cropped document."""
    source = str(asset.get("license_source") or "").lower()
    name = Path(str(asset.get("file_path") or "")).name.lower()
    return (
        "scene card" in source
        or str(asset.get("provider") or "").lower() == "studio_card"
        or bool(re.search(r"_card\.(png|jpe?g)$", name))
    )


def pick_thumbnail_background(idea: dict[str, Any]) -> str | None:
    """Best existing picture for the thumbnail: a real image, never a text scene card."""
    for asset in idea.get("media_assets") or []:
        if asset.get("asset_type") != "image" or _is_text_card_asset(asset):
            continue
        path = str(asset.get("file_path") or "")
        if path and Path(path).exists():
            return path
    return None


@dataclass(frozen=True)
class BrandPalette:
    """High-contrast accessible color palette for channel branding."""

    name: str
    bg_primary: tuple[int, int, int]
    bg_secondary: tuple[int, int, int]
    accent: tuple[int, int, int]
    text_primary: tuple[int, int, int]
    text_muted: tuple[int, int, int]
    badge_text: tuple[int, int, int]


BRAND_PALETTES: dict[str, BrandPalette] = {
    "Midnight Indigo & Amber": BrandPalette(
        name="Midnight Indigo & Amber",
        bg_primary=(15, 23, 42),
        bg_secondary=(30, 41, 82),
        accent=(245, 158, 11),
        text_primary=(248, 250, 252),
        text_muted=(203, 213, 225),
        badge_text=(15, 23, 42),
    ),
    "Carbon & Emerald": BrandPalette(
        name="Carbon & Emerald",
        bg_primary=(17, 24, 28),
        bg_secondary=(24, 54, 48),
        accent=(16, 185, 129),
        text_primary=(249, 250, 251),
        text_muted=(209, 213, 219),
        badge_text=(10, 25, 20),
    ),
    "Deep Slate & Cyan": BrandPalette(
        name="Deep Slate & Cyan",
        bg_primary=(12, 20, 33),
        bg_secondary=(22, 58, 84),
        accent=(34, 211, 238),
        text_primary=(248, 250, 252),
        text_muted=(186, 230, 253),
        badge_text=(12, 20, 33),
    ),
    "Warm Charcoal & Coral": BrandPalette(
        name="Warm Charcoal & Coral",
        bg_primary=(26, 22, 28),
        bg_secondary=(64, 34, 44),
        accent=(251, 113, 133),
        text_primary=(255, 250, 250),
        text_muted=(228, 212, 216),
        badge_text=(26, 22, 28),
    ),
}


@dataclass(frozen=True)
class ChannelBrandProfile:
    """Consistent channel branding configuration stored in SQLite preferences."""

    brand_name: str
    brand_tagline: str
    default_palette: str


def load_brand_profile(db_path: Path) -> ChannelBrandProfile:
    """Load consistent channel branding settings from SQLite."""
    return ChannelBrandProfile(
        brand_name=db.get_preference(db_path, "brand_name", "YouTube AI Studio") or "YouTube AI Studio",
        brand_tagline=db.get_preference(db_path, "brand_tagline", "Clear Insights · Zero Hype")
        or "Clear Insights · Zero Hype",
        default_palette=db.get_preference(db_path, "brand_palette", "Midnight Indigo & Amber")
        or "Midnight Indigo & Amber",
    )


def save_brand_profile(
    db_path: Path,
    brand_name: str,
    brand_tagline: str,
    default_palette: str,
) -> None:
    """Persist consistent channel branding settings in SQLite."""
    db.set_preference(db_path, "brand_name", brand_name.strip()[:80] or "YouTube AI Studio")
    db.set_preference(db_path, "brand_tagline", brand_tagline.strip()[:100])
    palette = default_palette if default_palette in BRAND_PALETTES else "Midnight Indigo & Amber"
    db.set_preference(db_path, "brand_palette", palette)
    db.log_activity(db_path, "Thumbnail", "Branding Updated", f"Brand={brand_name}, Palette={palette}")


def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a crisp TrueType font on Windows with safe fallback."""
    windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        ["segoeuib.ttf", "arialbd.ttf", "calibrib.ttf", "DejaVuSans-Bold.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf", "calibri.ttf", "DejaVuSans.ttf"]
    )
    for fname in candidates:
        fpath = windir / fname
        if fpath.exists():
            try:
                return ImageFont.truetype(str(fpath), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().lower()).strip("_")
    return slug[:36] or "thumb"


def _draw_gradient_background(width: int, height: int, palette: BrandPalette) -> Image.Image:
    """Render a lightweight vertical+diagonal gradient background."""
    base = Image.new("RGB", (width, height), palette.bg_primary)
    draw = ImageDraw.Draw(base)
    r1, g1, b1 = palette.bg_primary
    r2, g2, b2 = palette.bg_secondary
    steps = max(1, height // 4)
    for step in range(steps):
        y0 = int((step / steps) * height)
        y1 = int(((step + 1) / steps) * height) + 1
        t = step / steps
        col = (
            int(r1 + (r2 - r1) * t),
            int(g1 + (g2 - g1) * t),
            int(b1 + (b2 - b1) * t),
        )
        draw.rectangle([0, y0, width, y1], fill=col)
    return base


def _apply_background_asset(
    canvas: Image.Image,
    bg_asset_path: str | None,
    width: int,
    height: int,
    layout_style: str,
    palette: BrandPalette,
) -> Image.Image:
    """Composite an authorized visual asset cleanly with contrast scrims."""
    if not bg_asset_path or not Path(bg_asset_path).exists():
        return canvas

    try:
        with Image.open(bg_asset_path) as raw_img:
            asset = raw_img.convert("RGB")
            if layout_style == "Bold Split" and width > height:
                # Place image on right 46% with rounded/clean frame
                panel_w = int(width * 0.44)
                panel_h = int(height * 0.78)
                fitted = ImageOps.fit(asset, (panel_w, panel_h), method=Image.Resampling.LANCZOS)
                px = width - panel_w - int(width * 0.04)
                py = (height - panel_h) // 2
                draw = ImageDraw.Draw(canvas)
                draw.rectangle([px - 6, py - 6, px + panel_w + 6, py + panel_h + 6], fill=palette.accent)
                canvas.paste(fitted, (px, py))
                return canvas
            if layout_style == "Bold Split" and height > width:
                # Place framed media panel in lower 36% for 9:16 vertical Shorts covers
                panel_w = int(width * 0.86)
                panel_h = int(height * 0.34)
                fitted = ImageOps.fit(asset, (panel_w, panel_h), method=Image.Resampling.LANCZOS)
                px = (width - panel_w) // 2
                py = int(height * 0.56)
                draw = ImageDraw.Draw(canvas)
                draw.rectangle([px - 6, py - 6, px + panel_w + 6, py + panel_h + 6], fill=palette.accent)
                canvas.paste(fitted, (px, py))
                return canvas

            fitted_full = ImageOps.fit(asset, (width, height), method=Image.Resampling.LANCZOS).convert("RGBA")
            scrim = Image.new("RGBA", (width, height), (*palette.bg_primary, 178))
            composited = Image.alpha_composite(fitted_full, scrim).convert("RGB")
            return composited
    except OSError as exc:
        logger.warning("Could not composite background asset", extra={"context": {"error": str(exc)}})
        return canvas


_YOUTUBE_THUMB_MAX_BYTES = 2 * 1024 * 1024


def _has_devanagari(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097f" for ch in text or "")


def drawable_hook(text: str, fallback: str = "") -> str:
    """Thumbnail text this PC can draw: Hindi letters are dropped when Pillow can't shape them."""
    from services.caption_service import can_draw_devanagari

    text = (text or "").strip()
    if not _has_devanagari(text) or can_draw_devanagari():
        return text
    roman = " ".join(w for w in text.split() if not _has_devanagari(w))
    return roman or fallback


def _save_within_youtube_limit(canvas: Image.Image, output_path: Path) -> None:
    """Save as PNG; if YouTube's 2 MB thumbnail limit is exceeded, reduce colours until it fits."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG", optimize=True)
    if output_path.stat().st_size > _YOUTUBE_THUMB_MAX_BYTES:
        canvas.convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT).save(
            output_path, format="PNG", optimize=True
        )


def compose_thumbnail_image(
    output_path: Path,
    format_type: str,
    headline_text: str,
    subtext: str,
    badge_label: str,
    brand_name: str,
    palette_name: str = "Midnight Indigo & Amber",
    layout_style: str = "Impact",
    bg_asset_path: str | None = None,
    highlight_word: str = "",
) -> tuple[int, int]:
    """Compose a readable, high-contrast YouTube thumbnail PNG using Pillow."""
    from services.caption_service import can_draw_devanagari

    if _has_devanagari(f"{headline_text} {subtext}") and not can_draw_devanagari():
        raise StudioError(
            "This PC can't draw Hindi (Devanagari) letters correctly, so the thumbnail text would look jumbled. "
            "Write the thumbnail text in English letters (e.g. 'AI SE PAISE?')."
        )
    width, height = THUMBNAIL_FORMATS[normalize_thumbnail_format(format_type)]
    palette = BRAND_PALETTES.get(palette_name, BRAND_PALETTES["Midnight Indigo & Amber"])
    is_vertical = height > width

    if layout_style == "Impact" or layout_style not in LAYOUT_STYLES:
        canvas = _compose_impact(
            width, height, palette, headline_text, subtext, badge_label, brand_name, bg_asset_path, highlight_word
        )
        _save_within_youtube_limit(canvas, output_path)
        return width, height

    canvas = _draw_gradient_background(width, height, palette)
    canvas = _apply_background_asset(canvas, bg_asset_path, width, height, layout_style, palette)
    draw = ImageDraw.Draw(canvas)

    margin_x = int(width * 0.06)
    margin_y = int(height * 0.07)

    # Subtle geometric brand accent frame
    if layout_style == "Framed Card":
        inset = int(min(width, height) * 0.035)
        draw.rectangle(
            [inset, inset, width - inset, height - inset],
            outline=palette.accent,
            width=max(4, inset // 5),
        )
    elif layout_style == "Editorial Gradient":
        bar_w = max(14, int(width * 0.015))
        draw.rectangle([0, 0, bar_w, height], fill=palette.accent)
    else:
        draw.rectangle([0, height - 14, width, height], fill=palette.accent)

    # Fonts scaled cleanly for 1280x720 vs 1080x1920
    badge_font = _load_font(30 if not is_vertical else 40, bold=True)
    headline_font = _load_font(84 if not is_vertical else 96, bold=True)
    sub_font = _load_font(34 if not is_vertical else 44, bold=False)
    brand_font = _load_font(28 if not is_vertical else 36, bold=True)

    # Category pill badge at top-left
    clean_badge = (badge_label or "TECH").strip().upper()[:24]
    b_box = draw.textbbox((0, 0), clean_badge, font=badge_font)
    bw = (b_box[2] - b_box[0]) + 36
    bh = (b_box[3] - b_box[1]) + 22
    draw.rounded_rectangle(
        [margin_x, margin_y, margin_x + bw, margin_y + bh],
        radius=12,
        fill=palette.accent,
    )
    draw.text((margin_x + 18, margin_y + 11 - b_box[1]), clean_badge, font=badge_font, fill=palette.badge_text)

    # Headline wrapping & hierarchy
    has_split_panel = (
        layout_style == "Bold Split"
        and not is_vertical
        and bool(bg_asset_path)
        and Path(bg_asset_path).exists()
    )
    max_chars_per_line = 14 if has_split_panel else (16 if is_vertical else 22)
    clean_headline = (headline_text or "Original Video Guide").strip()[:90]
    wrapped_lines = textwrap.wrap(clean_headline, width=max_chars_per_line)[:4]

    cursor_y = margin_y + bh + (42 if not is_vertical else 90)
    line_gap = 18 if not is_vertical else 26
    for line in wrapped_lines:
        l_box = draw.textbbox((0, 0), line, font=headline_font)
        lh = l_box[3] - l_box[1]
        # Crisp dark shadow for legibility
        draw.text((margin_x + 4, cursor_y + 4), line, font=headline_font, fill=(0, 0, 0))
        draw.text((margin_x, cursor_y), line, font=headline_font, fill=palette.text_primary)
        cursor_y += lh + line_gap

    # Accent divider + supporting subtext
    cursor_y += 12
    draw.rectangle([margin_x, cursor_y, margin_x + int(width * 0.14), cursor_y + 8], fill=palette.accent)
    cursor_y += 28

    if subtext.strip():
        sub_wrap = textwrap.wrap(subtext.strip()[:140], width=28 if has_split_panel else (28 if is_vertical else 42))[:3]
        for sline in sub_wrap:
            s_box = draw.textbbox((0, 0), sline, font=sub_font)
            draw.text((margin_x + 2, cursor_y + 2), sline, font=sub_font, fill=(0, 0, 0))
            draw.text((margin_x, cursor_y), sline, font=sub_font, fill=palette.text_muted)
            cursor_y += (s_box[3] - s_box[1]) + 12

    # Consistent channel branding pill at bottom-left
    clean_brand = (brand_name or "YouTube AI Studio").strip()[:40]
    br_box = draw.textbbox((0, 0), clean_brand, font=brand_font)
    br_w = (br_box[2] - br_box[0]) + 34
    br_h = (br_box[3] - br_box[1]) + 20
    br_y = height - margin_y - br_h
    draw.rounded_rectangle(
        [margin_x, br_y, margin_x + br_w, br_y + br_h],
        radius=10,
        fill=palette.bg_secondary,
        outline=palette.accent,
        width=2,
    )
    draw.text((margin_x + 17, br_y + 10 - br_box[1]), clean_brand, font=brand_font, fill=palette.text_primary)

    _save_within_youtube_limit(canvas, output_path)
    return width, height


def _wrap_to_width(
    draw: ImageDraw.ImageDraw, words: list[str], font: Any, max_width: int
) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if current and draw.textlength(trial, font=font) > max_width:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)
    return lines


def _fit_headline(
    draw: ImageDraw.ImageDraw,
    words: list[str],
    box_w: int,
    box_h: int,
    max_lines: int,
    max_size: int,
    min_size: int = 40,
) -> tuple[Any, list[str], int]:
    """Largest bold font size at which the headline fits the box; returns (font, lines, line_height)."""
    for size in range(max_size, min_size - 1, -6):
        font = _load_font(size, bold=True)
        lines = _wrap_to_width(draw, words, font, box_w)
        line_h = int(size * 1.08)
        widest = max((draw.textlength(ln, font=font) for ln in lines), default=0)
        if len(lines) <= max_lines and line_h * len(lines) <= box_h and widest <= box_w:
            return font, lines, line_h
    font = _load_font(min_size, bold=True)
    return font, _wrap_to_width(draw, words, font, box_w)[:max_lines], int(min_size * 1.08)


def _compose_impact(
    width: int,
    height: int,
    palette: BrandPalette,
    headline_text: str,
    subtext: str,
    badge_label: str,
    brand_name: str,
    bg_asset_path: str | None,
    highlight_word: str,
) -> Image.Image:
    """Big-text layout: 2-5 huge words with a thick outline and one accent-coloured highlight word."""
    is_vertical = height > width
    has_image = bool(bg_asset_path and Path(bg_asset_path).exists())

    canvas = _draw_gradient_background(width, height, palette).convert("RGBA")
    if has_image:
        try:
            with Image.open(str(bg_asset_path)) as raw_img:
                photo = ImageOps.fit(raw_img.convert("RGB"), (width, height), method=Image.Resampling.LANCZOS)
            canvas = photo.convert("RGBA")
        except OSError as exc:
            logger.warning("Could not load thumbnail background", extra={"context": {"error": str(exc)}})
            has_image = False
    if not has_image:
        # Soft accent glow gives the plain background depth and a focal point.
        glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(glow)
        r = int(max(width, height) * 0.42)
        cx, cy = (int(width * 0.82), int(height * 0.5)) if not is_vertical else (int(width * 0.5), int(height * 0.78))
        gdraw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*palette.accent, 95))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=max(width, height) // 9))
        canvas = Image.alpha_composite(canvas, glow)

    # Darken the text side so the headline stays readable over any picture.
    shade = Image.new("L", (width, height), 0)
    sdraw = ImageDraw.Draw(shade)
    if is_vertical:
        span = int(height * 0.62)
        for y in range(span):
            sdraw.line([(0, y), (width, y)], fill=int(225 * (1 - y / span) ** 1.2))
    else:
        span = int(width * (0.78 if has_image else 0.6))
        for x in range(span):
            sdraw.line([(x, 0), (x, height)], fill=int(230 * (1 - x / span) ** 1.1))
    dark = Image.new("RGBA", (width, height), (*palette.bg_primary, 255))
    dark.putalpha(shade)
    canvas = Image.alpha_composite(canvas, dark)
    draw = ImageDraw.Draw(canvas)

    margin_x = int(width * 0.055)
    margin_y = int(height * 0.07 if not is_vertical else height * 0.06)

    words = (headline_text or "Watch This").upper().split()[:MAX_HEADLINE_WORDS]
    if is_vertical:
        box_w, box_h, max_lines, max_size = int(width * 0.88), int(height * (0.42 if has_image else 0.6)), 4, 260
    else:
        box_w = int(width * (0.6 if has_image else 0.86))
        box_h, max_lines, max_size = int(height * 0.66), 3, 200
    font, lines, line_h = _fit_headline(draw, words, box_w, box_h, max_lines, max_size)

    hl = (highlight_word or (words[-1] if words else "")).upper().strip(".,!?:")
    stroke = max(4, int(line_h / 13))
    block_h = line_h * len(lines)
    if is_vertical and has_image:
        top = margin_y + int(height * 0.08)  # picture stays visible in the lower half
    else:
        top = (height - block_h) // 2 - int(height * 0.03)

    # Small badge above the headline.
    clean_badge = (badge_label or "").strip().upper()[:22]
    if clean_badge:
        badge_font = _load_font(int(line_h * 0.24) if not is_vertical else 44, bold=True)
        bb = draw.textbbox((0, 0), clean_badge, font=badge_font)
        bw, bh = bb[2] - bb[0] + 32, bb[3] - bb[1] + 22
        by = max(margin_y // 2, top - bh - int(line_h * 0.18))
        draw.rounded_rectangle([margin_x, by, margin_x + bw, by + bh], radius=10, fill=palette.accent)
        draw.text((margin_x + 16, by + 11 - bb[1]), clean_badge, font=badge_font, fill=palette.badge_text)

    y = top
    for line in lines:
        x = margin_x
        for i, word in enumerate(line.split()):
            token = word if i == 0 else f" {word}"
            fill = palette.accent if word.strip(".,!?:").upper() == hl else (255, 255, 255)
            draw.text((x, y), token, font=font, fill=fill, stroke_width=stroke, stroke_fill=(0, 0, 0))
            x += draw.textlength(token, font=font)
        y += line_h

    # Optional very short supporting line (long sentences are unreadable at phone size).
    if subtext and len(subtext.split()) <= 5:
        sub_font = _load_font(max(28, int(line_h * 0.3)), bold=True)
        sb = draw.textbbox((0, 0), subtext.upper(), font=sub_font)
        sy = y + int(line_h * 0.12)
        draw.rectangle([margin_x, sy, margin_x + (sb[2] - sb[0]) + 28, sy + (sb[3] - sb[1]) + 20], fill=(0, 0, 0))
        draw.text((margin_x + 14, sy + 10 - sb[1]), subtext.upper(), font=sub_font, fill=palette.accent)

    clean_brand = (brand_name or "").strip()[:32]
    if clean_brand:
        brand_font = _load_font(24 if not is_vertical else 34, bold=True)
        bb = draw.textbbox((0, 0), clean_brand, font=brand_font)
        bx = width - (bb[2] - bb[0]) - margin_x
        by = height - (bb[3] - bb[1]) - int(margin_y * 0.8)
        draw.text((bx, by - bb[1]), clean_brand, font=brand_font, fill=(255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0))

    draw.rectangle([0, height - 10, width, height], fill=palette.accent)
    return canvas.convert("RGB")


def generate_local_thumbnail_concepts(idea: dict[str, Any], brand: ChannelBrandProfile) -> list[dict[str, str]]:
    """Create 3 honest Impact-style concepts: same short hook, different emphasis and colour (an A/B set)."""
    title = str(idea.get("title") or "Practical Guide").strip()
    category = str(idea.get("category") or "AI").strip()
    title_hook = drawable_hook(short_hook_from_title(title), fallback=category.upper())
    # The SEO step's thumbnail-text recommendation (complements the title) wins when there is one.
    seo_hook = drawable_hook(str(idea.get("seo_thumbnail_text") or ""))
    hook = seo_hook or title_hook
    hook_words = hook.split()

    # A second angle: the part after the colon, if the title has one ("X: Y" -> Y), else the title hook.
    after_colon = title.split(":", 1)[1] if ":" in title else ""
    alt_hook = drawable_hook(short_hook_from_title(after_colon)) if after_colon.strip() else ""
    if not alt_hook or alt_hook == hook:
        alt_hook = title_hook if title_hook != hook else hook

    palettes = list(BRAND_PALETTES.keys())
    default_pal = brand.default_palette if brand.default_palette in BRAND_PALETTES else palettes[0]
    alt_pal = next((p for p in palettes if p != default_pal), palettes[0])

    return [
        {
            "variant_label": "Variant A - Big Hook",
            "headline_text": hook,
            "highlight_word": hook_words[-1] if hook_words else "",
            "subtext": "",
            "badge_label": category,
            "concept_notes": "Short hook in huge type; last word highlighted.",
            "layout_style": "Impact",
            "theme_palette": default_pal,
        },
        {
            "variant_label": "Variant B - Colour Test",
            "headline_text": hook,
            "highlight_word": hook_words[0] if hook_words else "",
            "subtext": "",
            "badge_label": "",
            "concept_notes": "Same hook, different colour and highlighted word, to compare which gets more clicks.",
            "layout_style": "Impact",
            "theme_palette": alt_pal,
        },
        {
            "variant_label": "Variant C - Second Angle",
            "headline_text": alt_hook,
            "highlight_word": alt_hook.split()[-1] if alt_hook.split() else "",
            "subtext": "",
            "badge_label": category,
            "concept_notes": "Uses the other half of the title as the hook.",
            "layout_style": "Impact",
            "theme_palette": default_pal,
        },
    ]


def generate_ai_thumbnail_concepts(
    config: AppConfig,
    idea: dict[str, Any],
    brand: ChannelBrandProfile,
    provider_override: str | None = None,
    provider_instance: AIProvider | None = None,
) -> list[dict[str, str]]:
    """Ask the configured AIProvider for 3 original thumbnail concepts grounded in the video."""
    provider = provider_instance or get_ai_provider(config, provider_override=provider_override)
    system_prompt = (
        "You are a YouTube Thumbnail Art Director for a faceless channel. Thumbnails are seen at phone size "
        "for about one second next to the title. Create 3 original, honest concepts. Rules: overlay text is "
        "2 to 4 BIG words; it must NOT repeat the title, it should add curiosity or emotion the title lacks "
        "(e.g. a number, a contrast, a result, a short question). Pick one word to highlight in colour. "
        "Write overlay text in Roman (English) letters only, even for Hindi videos. "
        "NEVER use misleading clickbait or fake claims. Return ONLY valid JSON."
    )
    user_prompt = f"""Video details:
- Title: {idea.get('title', '')}
- Category: {idea.get('category', 'AI')}
- Notes: {idea.get('notes', '')}
- Opening Hook: {idea.get('script_hook', '')}
- Channel Brand: {brand.brand_name}

Return JSON:
{{
  "concepts": [
    {{
      "variant_label": "Variant A - ...",
      "headline_text": "2-4 punchy honest words that complement (not repeat) the title",
      "highlight_word": "the one word from headline_text to colour",
      "subtext": "optional, at most 3 words, or empty",
      "badge_label": "1-2 word badge or empty",
      "background_prompt": "one striking image idea for the background: a single clear subject, no text, no logos, no real people",
      "concept_notes": "Why a viewer would click this for this exact video",
      "layout_style": "Impact"
    }}
  ]
}}"""

    raw = provider.generate(system_prompt=system_prompt, user_prompt=user_prompt, json_mode=True, temperature=0.5)
    parsed = parse_json_response(raw)
    items = parsed.get("concepts")
    if not isinstance(items, list) or not items:
        raise AIProviderError("AI provider did not return a 'concepts' list.")

    palettes = list(BRAND_PALETTES.keys())
    concepts: list[dict[str, str]] = []
    for idx, item in enumerate(items[:3]):
        if not isinstance(item, dict):
            continue
        layout = str(item.get("layout_style") or "Impact")
        if layout not in LAYOUT_STYLES:
            layout = "Impact"
        headline = drawable_hook(" ".join(str(item.get("headline_text") or "").split()[:MAX_HEADLINE_WORDS]))
        concepts.append(
            {
                "variant_label": str(item.get("variant_label") or f"Variant {chr(65 + idx)}")[:80],
                "headline_text": headline or drawable_hook(
                    short_hook_from_title(str(idea.get("title", ""))), fallback=str(idea.get("category") or "AI").upper()
                ),
                "highlight_word": str(item.get("highlight_word") or "").strip()[:30],
                "background_prompt": str(item.get("background_prompt") or "").strip()[:400],
                "subtext": str(item.get("subtext") or "")[:140],
                "badge_label": str(item.get("badge_label") or idea.get("category", "AI"))[:24],
                "concept_notes": str(item.get("concept_notes") or "").strip(),
                "layout_style": layout,
                "theme_palette": brand.default_palette if idx < 2 else palettes[(idx + 1) % len(palettes)],
            }
        )
    if not concepts:
        raise AIProviderError("No valid thumbnail concepts parsed from AI response.")
    return concepts


def generate_ai_thumbnail_background(
    config: AppConfig, idea: dict[str, Any], format_type: str, background_prompt: str = ""
) -> str | None:
    """Generate one background picture (Gemini, else Cloudflare); None if unavailable or it fails."""
    from services.auto_visuals_service import cloudflare_image_configured, generate_ai_image  # heavy module

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key and not cloudflare_image_configured():
        logger.info("AI thumbnail background skipped: no Gemini key or Cloudflare image service configured")
        return None

    is_vertical = normalize_thumbnail_format(format_type) == "9:16 Shorts"
    subject = background_prompt or f"a striking visual metaphor for: {idea.get('title', '')}"
    empty_side = "the top half" if is_vertical else "the left half"
    prompt = (
        f"YouTube thumbnail background. {subject}. One bold, clear subject placed on the "
        f"{'bottom' if is_vertical else 'right'} side; keep {empty_side} simple and darker for large headline text. "
        "Vivid saturated colours, strong contrast, cinematic lighting, sharp focus. "
        "No text, no letters, no logos, no watermarks, no real or famous people."
    )
    result = generate_ai_image(config, prompt, "9:16" if is_vertical else "16:9", api_key)
    if not result:
        return None
    out = config.thumbnails_dir / "backgrounds" / f"idea_{idea['id']}_bg_{result['external_id']}{result['ext']}"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(result["bytes"])
    return str(out)


def create_thumbnail_variations(
    config: AppConfig,
    idea: dict[str, Any],
    format_type: str = "16:9 Long-form",
    use_ai_concepts: bool = False,
    bg_asset_path: str | None = None,
    provider_override: str | None = None,
    provider_instance: AIProvider | None = None,
    ai_background: bool = False,
) -> tuple[bool, str, list[int]]:
    """Generate, compose with Pillow, and save multiple thumbnail variations in SQLite.

    ai_background=True asks the Gemini image model (GEMINI_API_KEY) for one background picture,
    shared by all variations, when no custom/real image is available.
    """
    try:
        brand = load_brand_profile(config.db_path)
        chosen_fmt = normalize_thumbnail_format(format_type)

        if use_ai_concepts:
            concepts = generate_ai_thumbnail_concepts(
                config=config,
                idea=idea,
                brand=brand,
                provider_override=provider_override,
                provider_instance=provider_instance,
            )
        else:
            concepts = generate_local_thumbnail_concepts(idea, brand)

        bg_note = ""
        if not bg_asset_path and ai_background:
            bg_asset_path = generate_ai_thumbnail_background(
                config, idea, chosen_fmt, next((c.get("background_prompt", "") for c in concepts if c.get("background_prompt")), "")
            )
            if not bg_asset_path:
                from services.auto_visuals_service import image_quota_block_reason

                bg_note = " AI background picture failed: " + (
                    image_quota_block_reason() or "the Gemini image request did not return a picture (see logs)."
                )
        if not bg_asset_path:
            bg_asset_path = pick_thumbnail_background(idea)

        existing_count = len(idea.get("thumbnails") or [])
        created_ids: list[int] = []
        slug = _slugify(idea.get("title", "thumb"))
        fmt_tag = "16x9" if chosen_fmt == "16:9 Long-form" else "9x16"

        for idx, concept in enumerate(concepts):
            seq = existing_count + idx + 1
            out_path = config.thumbnails_dir / f"idea_{idea['id']}_v{seq}_{fmt_tag}_{slug}.png"
            width, height = compose_thumbnail_image(
                output_path=out_path,
                format_type=chosen_fmt,
                headline_text=concept["headline_text"],
                subtext=concept["subtext"],
                badge_label=concept["badge_label"],
                brand_name=brand.brand_name,
                palette_name=concept["theme_palette"],
                layout_style=concept["layout_style"],
                bg_asset_path=bg_asset_path,
                highlight_word=concept.get("highlight_word", ""),
            )
            comp_payload = {
                "badge_label": concept["badge_label"],
                "layout_style": concept["layout_style"],
                "bg_asset_path": bg_asset_path or "",
                "highlight_word": concept.get("highlight_word", ""),
            }
            thumb_id = db.create_thumbnail_variant(
                db_path=config.db_path,
                idea_id=int(idea["id"]),
                variant_label=concept["variant_label"],
                format_type=chosen_fmt,
                concept_notes=concept["concept_notes"],
                overlay_text=concept["headline_text"],
                subtitle_text=concept["subtext"],
                theme_palette=concept["theme_palette"],
                brand_name=brand.brand_name,
                image_path=str(out_path),
                width=width,
                height=height,
                is_selected=(existing_count == 0 and idx == 0),
                composition_json=json.dumps(comp_payload),
                status="Generated",
            )
            created_ids.append(thumb_id)

        db.log_activity(
            db_path=config.db_path,
            idea_id=int(idea["id"]),
            stage="Thumbnail",
            action="Thumbnails Generated",
            details=f"Created {len(created_ids)} {chosen_fmt} Pillow variations",
        )
        return True, f"Created {len(created_ids)} {chosen_fmt} thumbnail variations.{bg_note}", created_ids
    except StudioError as exc:
        return False, str(exc), []


def edit_and_recompose_thumbnail(
    config: AppConfig,
    thumbnail: dict[str, Any],
    variant_label: str,
    concept_notes: str,
    overlay_text: str,
    subtitle_text: str,
    badge_label: str,
    theme_palette: str,
    layout_style: str,
    brand_name: str,
    bg_asset_path: str | None = None,
    highlight_word: str | None = None,
) -> tuple[bool, str]:
    """Edit a saved thumbnail variation and re-render its PNG via Pillow."""
    try:
        if highlight_word is None:
            try:
                highlight_word = str(json.loads(thumbnail.get("composition_json") or "{}").get("highlight_word") or "")
            except (TypeError, ValueError):
                highlight_word = ""
        out_path = Path(thumbnail["image_path"]) if thumbnail.get("image_path") else (
            config.thumbnails_dir / f"idea_{thumbnail['idea_id']}_thumb_{thumbnail['id']}.png"
        )
        width, height = compose_thumbnail_image(
            output_path=out_path,
            format_type=thumbnail.get("format_type", "16:9 Long-form"),
            headline_text=overlay_text,
            subtext=subtitle_text,
            badge_label=badge_label,
            brand_name=brand_name,
            palette_name=theme_palette,
            layout_style=layout_style,
            bg_asset_path=bg_asset_path,
            highlight_word=highlight_word,
        )
        comp_payload = {
            "badge_label": badge_label,
            "layout_style": layout_style,
            "bg_asset_path": bg_asset_path or "",
            "highlight_word": highlight_word,
        }
        db.update_thumbnail_variant(
            db_path=config.db_path,
            thumbnail_id=int(thumbnail["id"]),
            variant_label=variant_label,
            concept_notes=concept_notes,
            overlay_text=overlay_text,
            subtitle_text=subtitle_text,
            theme_palette=theme_palette,
            brand_name=brand_name,
            image_path=str(out_path),
            width=width,
            height=height,
            composition_json=json.dumps(comp_payload),
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=int(thumbnail["idea_id"]),
            stage="Thumbnail",
            action="Thumbnail Edited",
            details=f"Re-rendered variation #{thumbnail['id']} ({width}x{height})",
        )
        return True, f"Updated and re-rendered '{variant_label}' ({width}x{height})."
    except StudioError as exc:
        return False, str(exc)
