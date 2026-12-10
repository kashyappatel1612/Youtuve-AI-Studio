"""Professional Pillow thumbnail composer, concept generator, and branding manager."""

from __future__ import annotations

import json
import os
import re
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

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

LAYOUT_STYLES: tuple[str, ...] = (
    "Bold Split",
    "Framed Card",
    "Editorial Gradient",
)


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


def compose_thumbnail_image(
    output_path: Path,
    format_type: str,
    headline_text: str,
    subtext: str,
    badge_label: str,
    brand_name: str,
    palette_name: str = "Midnight Indigo & Amber",
    layout_style: str = "Bold Split",
    bg_asset_path: str | None = None,
) -> tuple[int, int]:
    """Compose a readable, high-contrast YouTube thumbnail PNG using Pillow."""
    width, height = THUMBNAIL_FORMATS.get(format_type, (1280, 720))
    palette = BRAND_PALETTES.get(palette_name, BRAND_PALETTES["Midnight Indigo & Amber"])
    is_vertical = height > width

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
    draw.text((margin_x + 18, margin_y + 8), clean_badge, font=badge_font, fill=palette.badge_text)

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
    draw.text((margin_x + 17, br_y + 8), clean_brand, font=brand_font, fill=palette.text_primary)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG", optimize=True)
    return width, height


def generate_local_thumbnail_concepts(idea: dict[str, Any], brand: ChannelBrandProfile) -> list[dict[str, str]]:
    """Create 3 original, non-clickbait thumbnail concepts grounded in the project."""
    title = idea.get("title", "Practical Guide").strip()
    category = idea.get("category", "AI").strip()
    words = [w for w in re.split(r"\s+", title) if w]
    short_hook = " ".join(words[:5]).upper() if words else "SMART GUIDE"
    alt_hook = " ".join(words[:4]) if words else title
    audience = idea.get("target_audience") or "Learners & Creators"

    palettes = list(BRAND_PALETTES.keys())
    default_pal = brand.default_palette if brand.default_palette in BRAND_PALETTES else palettes[0]
    alt_pal = next((p for p in palettes if p != default_pal), palettes[0])

    return [
        {
            "variant_label": "Variant A - Bold Split",
            "headline_text": short_hook,
            "subtext": f"Practical breakdown for {audience}",
            "badge_label": category,
            "concept_notes": f"High-contrast split layout focusing on '{title}' without clickbait.",
            "layout_style": "Bold Split",
            "theme_palette": default_pal,
        },
        {
            "variant_label": "Variant B - Framed Card",
            "headline_text": alt_hook,
            "subtext": brand.brand_tagline or "Step-by-Step Explained",
            "badge_label": f"{category} GUIDE",
            "concept_notes": f"Clean framed card highlighting key takeaway from '{title}'.",
            "layout_style": "Framed Card",
            "theme_palette": default_pal,
        },
        {
            "variant_label": "Variant C - Editorial Accent",
            "headline_text": f"{category}: { ' '.join(words[:3]) }",
            "subtext": "Clear facts, real examples & checklist",
            "badge_label": "EXPLAINED",
            "concept_notes": f"Editorial accent bar design aligned with '{title}'.",
            "layout_style": "Editorial Gradient",
            "theme_palette": alt_pal,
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
        "You are a YouTube Thumbnail Art Director. Create 3 original, honest thumbnail concepts "
        "with short readable overlay text (3-6 words). NEVER use misleading clickbait or fake claims. "
        "Return ONLY valid JSON."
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
      "headline_text": "3-6 punchy honest words",
      "subtext": "Short supporting phrase",
      "badge_label": "2-word badge",
      "concept_notes": "Why this visual hierarchy works for this exact video",
      "layout_style": "Bold Split"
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
        layout = str(item.get("layout_style") or LAYOUT_STYLES[idx % len(LAYOUT_STYLES)])
        if layout not in LAYOUT_STYLES:
            layout = LAYOUT_STYLES[idx % len(LAYOUT_STYLES)]
        concepts.append(
            {
                "variant_label": str(item.get("variant_label") or f"Variant {chr(65 + idx)}")[:80],
                "headline_text": str(item.get("headline_text") or idea.get("title", "Guide"))[:90],
                "subtext": str(item.get("subtext") or brand.brand_tagline)[:140],
                "badge_label": str(item.get("badge_label") or idea.get("category", "AI"))[:24],
                "concept_notes": str(item.get("concept_notes") or "").strip(),
                "layout_style": layout,
                "theme_palette": brand.default_palette if idx < 2 else palettes[(idx + 1) % len(palettes)],
            }
        )
    if not concepts:
        raise AIProviderError("No valid thumbnail concepts parsed from AI response.")
    return concepts


def create_thumbnail_variations(
    config: AppConfig,
    idea: dict[str, Any],
    format_type: str = "16:9 Long-form",
    use_ai_concepts: bool = False,
    bg_asset_path: str | None = None,
    provider_override: str | None = None,
    provider_instance: AIProvider | None = None,
) -> tuple[bool, str, list[int]]:
    """Generate, compose with Pillow, and save multiple thumbnail variations in SQLite."""
    try:
        brand = load_brand_profile(config.db_path)
        chosen_fmt = format_type if format_type in THUMBNAIL_FORMATS else "16:9 Long-form"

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

        if not bg_asset_path:
            img_assets = [a for a in (idea.get("media_assets") or []) if a.get("asset_type") == "image"]
            if img_assets:
                bg_asset_path = img_assets[0]["file_path"]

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
            )
            comp_payload = {
                "badge_label": concept["badge_label"],
                "layout_style": concept["layout_style"],
                "bg_asset_path": bg_asset_path or "",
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
        return True, f"Created {len(created_ids)} {chosen_fmt} thumbnail variations.", created_ids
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
) -> tuple[bool, str]:
    """Edit a saved thumbnail variation and re-render its PNG via Pillow."""
    try:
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
        )
        comp_payload = {
            "badge_label": badge_label,
            "layout_style": layout_style,
            "bg_asset_path": bg_asset_path or "",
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
