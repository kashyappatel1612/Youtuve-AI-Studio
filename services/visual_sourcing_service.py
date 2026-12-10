"""Automated multi-scene visual asset sourcing (original Pillow scene cards + optional stock APIs)."""

from __future__ import annotations

import hashlib
import os
import re
import textwrap
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw

from config.settings import AppConfig
from core import database as db
from core.logger import get_logger
from services.asset_service import save_uploaded_authorized_asset
from services.thumbnail_service import BRAND_PALETTES, _load_font, load_brand_profile

logger = get_logger("visual_sourcing")


def _clean_scene_keywords(visual_hint: str, fallback: str) -> str:
    raw = (visual_hint or fallback or "technology").strip()
    words = re.findall(r"[A-Za-z0-9]+", raw)
    return " ".join(words[:5]) or "technology"


def _render_scene_card_bytes(
    scene_num: int,
    total_scenes: int,
    category: str,
    headline: str,
    visual_cue: str,
    width: int,
    height: int,
    palette_name: str,
    brand_name: str,
) -> bytes:
    """Render an original, high-contrast scene graphic card via Pillow."""
    palette = BRAND_PALETTES.get(palette_name, BRAND_PALETTES["Midnight Indigo & Amber"])
    img = Image.new("RGB", (width, height), palette.bg_primary)
    draw = ImageDraw.Draw(img)

    # Subtle background gradient bands
    r1, g1, b1 = palette.bg_primary
    r2, g2, b2 = palette.bg_secondary
    steps = max(1, height // 8)
    for step in range(steps):
        t = step / steps
        col = (int(r1 + (r2 - r1) * t), int(g1 + (g2 - g1) * t), int(b1 + (b2 - b1) * t))
        y0 = int((step / steps) * height)
        y1 = int(((step + 1) / steps) * height) + 1
        draw.rectangle([0, y0, width, y1], fill=col)

    is_vertical = height > width
    mx = int(width * 0.08)
    my = int(height * 0.08)

    # Outer accent frame
    draw.rounded_rectangle(
        [mx // 2, my // 2, width - mx // 2, height - my // 2],
        radius=20,
        outline=palette.accent,
        width=4,
    )

    badge_font = _load_font(28 if not is_vertical else 36, bold=True)
    title_font = _load_font(56 if not is_vertical else 68, bold=True)
    body_font = _load_font(32 if not is_vertical else 40, bold=False)
    footer_font = _load_font(24 if not is_vertical else 30, bold=True)

    badge_text = f"SCENE {scene_num}/{total_scenes} · {category.upper()[:16]}"
    bbox = draw.textbbox((0, 0), badge_text, font=badge_font)
    bw = (bbox[2] - bbox[0]) + 32
    bh = (bbox[3] - bbox[1]) + 20
    draw.rounded_rectangle([mx, my, mx + bw, my + bh], radius=10, fill=palette.accent)
    draw.text((mx + 16, my + 8), badge_text, font=badge_font, fill=palette.badge_text)

    y = my + bh + (48 if not is_vertical else 80)
    wrap_w = 24 if not is_vertical else 18
    for line in textwrap.wrap((headline or "Key Insight").strip(), width=wrap_w)[:4]:
        lb = draw.textbbox((0, 0), line, font=title_font)
        draw.text((mx + 3, y + 3), line, font=title_font, fill=(0, 0, 0))
        draw.text((mx, y), line, font=title_font, fill=palette.text_primary)
        y += (lb[3] - lb[1]) + 18

    y += 18
    draw.rectangle([mx, y, mx + int(width * 0.16), y + 6], fill=palette.accent)
    y += 30

    if visual_cue.strip():
        cue_wrap = 38 if not is_vertical else 28
        for line in textwrap.wrap(visual_cue.strip()[:180], width=cue_wrap)[:4]:
            cb = draw.textbbox((0, 0), line, font=body_font)
            draw.text((mx, y), line, font=body_font, fill=palette.text_muted)
            y += (cb[3] - cb[1]) + 12

    draw.text(
        (mx, height - my - 36),
        (brand_name or "YouTube AI Studio")[:40],
        font=footer_font,
        fill=palette.text_muted,
    )

    import io

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _try_fetch_pexels_image(
    query: str,
    orientation: str,
    timeout: int = 10,
) -> tuple[bytes, str, str, str] | None:
    """Optionally fetch a royalty-free image from Pexels if PEXELS_API_KEY is set."""
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        resp = requests.get(
            "https://api.pexels.com/v1/search",
            params={"query": query, "per_page": 1, "orientation": orientation},
            headers={"Authorization": api_key},
            timeout=timeout,
        )
        resp.raise_for_status()
        photos = resp.json().get("photos") or []
        if not photos:
            return None
        photo = photos[0]
        src_url = (photo.get("src") or {}).get("large2x") or (photo.get("src") or {}).get("large") or ""
        if not src_url:
            return None
        img_resp = requests.get(src_url, timeout=timeout)
        img_resp.raise_for_status()
        photographer = str(photo.get("photographer") or "Pexels Contributor").strip()
        page_url = str(photo.get("url") or src_url).strip()
        ext_id = str(photo.get("id") or "")
        return img_resp.content, page_url, ext_id, f"Photo by {photographer} on Pexels ({page_url})"
    except requests.RequestException as exc:
        logger.warning("Pexels lookup skipped", extra={"context": {"query": query, "error": str(exc)}})
        return None


def source_visual_assets_for_idea(
    config: AppConfig,
    idea: dict[str, Any],
    prefer_stock_api: bool = True,
) -> list[int]:
    """Ensure every script scene has an authorized, licensed visual asset registered in SQLite."""
    idea_id = int(idea["id"])
    existing_visuals = [
        a for a in (idea.get("media_assets") or []) if a.get("asset_type") in {"image", "video"}
    ]
    scenes = idea.get("script_scenes") or []
    is_shorts = (
        idea.get("script_format") == "Shorts (30-60s)"
        or idea.get("target_format") == "Shorts (30-60s)"
    )
    width, height = (1080, 1920) if is_shorts else (1280, 720)
    orientation = "portrait" if is_shorts else "landscape"

    if not scenes:
        scenes = [
            {
                "scene_number": 1,
                "narration": idea.get("title", "Overview"),
                "visuals": idea.get("notes") or idea.get("title", ""),
            }
        ]

    covered_scenes = {int(a["scene_number"]) for a in existing_visuals if a.get("scene_number")}
    if existing_visuals and len(existing_visuals) >= len(scenes):
        return []

    brand = load_brand_profile(config.db_path)
    palette_names = list(BRAND_PALETTES.keys())
    created_ids: list[int] = []
    total_scenes = len(scenes)

    for idx, scene in enumerate(scenes):
        scene_num = int(scene.get("scene_number", idx + 1))
        if scene_num in covered_scenes:
            continue

        narration = str(scene.get("narration") or "").strip()
        visual_cue = str(scene.get("visuals") or "").strip()
        headline = " ".join(narration.split()[:7]).rstrip(".,!?:;") or idea.get("title", f"Scene {scene_num}")

        stock_hit = None
        if prefer_stock_api and config.pexels_api_key_set:
            q = _clean_scene_keywords(visual_cue, idea.get("title", "technology"))
            stock_hit = _try_fetch_pexels_image(q, orientation=orientation)

        if stock_hit is not None:
            raw_bytes, page_url, ext_id, attribution = stock_hit
            target_dir = config.assets_dir / f"idea_{idea_id}"
            target_dir.mkdir(parents=True, exist_ok=True)
            fname = f"pexels_scene_{scene_num}_{ext_id or idx}.jpg"
            fpath = target_dir / fname
            fpath.write_bytes(raw_bytes)
            sha = hashlib.sha256(raw_bytes).hexdigest()
            asset_id = db.add_media_asset(
                db_path=config.db_path,
                idea_id=idea_id,
                asset_type="image",
                file_path=str(fpath),
                scene_number=scene_num,
                license_status="Royalty-Free",
                license_source=page_url,
                rights_notes=attribution,
                width=width,
                height=height,
                sha256=sha,
                provider="pexels",
                external_id=ext_id,
                attribution_text=attribution,
            )
            created_ids.append(asset_id)
            continue

        palette_name = palette_names[(idx + (0 if brand.default_palette not in palette_names else palette_names.index(brand.default_palette))) % len(palette_names)]
        raw_png = _render_scene_card_bytes(
            scene_num=scene_num,
            total_scenes=total_scenes,
            category=idea.get("category", "AI"),
            headline=headline,
            visual_cue=visual_cue,
            width=width,
            height=height,
            palette_name=palette_name,
            brand_name=brand.brand_name,
        )
        ok, _, aid = save_uploaded_authorized_asset(
            config=config,
            idea_id=idea_id,
            filename=f"scene_{scene_num}_card.png",
            raw_bytes=raw_png,
            asset_type="image",
            license_status="Original Creation",
            rights_notes=f"Studio-generated Pillow scene card for scene {scene_num}",
            scene_number=scene_num,
            usage_location="Specific Scene",
        )
        if ok and aid is not None:
            created_ids.append(aid)

    if created_ids:
        db.log_activity(
            db_path=config.db_path,
            idea_id=idea_id,
            stage="Visuals",
            action="Visual Assets Sourced",
            details=f"Registered {len(created_ids)} visual asset(s) across {total_scenes} scene(s)",
        )
    return created_ids


def collect_asset_attributions(idea: dict[str, Any]) -> list[str]:
    """Return unique attribution lines for non-original licensed MediaAssets."""
    lines: list[str] = []
    for asset in idea.get("media_assets") or []:
        attr = (asset.get("attribution_text") or asset.get("rights_notes") or "").strip()
        lic = (asset.get("license_status") or "").strip()
        src = (asset.get("license_source") or "").strip()
        if lic != "Original Creation" and (attr or src):
            text = attr or f"{lic}: {src}"
            if text not in lines:
                lines.append(text)
    return lines
