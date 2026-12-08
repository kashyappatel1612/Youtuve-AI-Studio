"""Thumbnail Studio page: consistent branding, AI/local concepts, Pillow variations & editing."""

from __future__ import annotations

from pathlib import Path

import streamlit as st
from PIL import Image, UnidentifiedImageError

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from services.ai_providers import SUPPORTED_PROVIDERS
from services.project_service import move_project_stage
from services.thumbnail_service import (
    BRAND_PALETTES,
    LAYOUT_STYLES,
    THUMBNAIL_FORMATS,
    create_thumbnail_variations,
    edit_and_recompose_thumbnail,
    load_brand_profile,
    save_brand_profile,
)
from ui.layout import render_page_header, render_project_selector


def render(config: AppConfig) -> None:
    """Render Thumbnail Studio with Pillow multi-variant composition and editing."""
    render_page_header(
        title="Thumbnail Studio",
        subtitle="Compose 1280x720 Long-form thumbnails & 1080x1920 Shorts covers with Pillow and consistent branding.",
        status_label="Pillow Composer Ready",
        status_kind="ok",
    )

    brand = load_brand_profile(config.db_path)
    with st.expander("Channel Branding Settings (Consistent Across Videos)", expanded=False):
        with st.form("channel_branding_form"):
            b1, b2, b3 = st.columns(3)
            with b1:
                new_brand_name = st.text_input("Channel Brand Name", value=brand.brand_name)
            with b2:
                new_brand_tagline = st.text_input("Brand Tagline", value=brand.brand_tagline)
            with b3:
                pal_names = list(BRAND_PALETTES.keys())
                pal_idx = pal_names.index(brand.default_palette) if brand.default_palette in pal_names else 0
                new_palette = st.selectbox("Default Brand Palette", options=pal_names, index=pal_idx)
            if st.form_submit_button("Save Channel Branding"):
                save_brand_profile(config.db_path, new_brand_name, new_brand_tagline, new_palette)
                st.success("Channel branding saved to SQLite.")
                st.rerun()

    projects = db.list_video_ideas(config.db_path)
    project = render_project_selector(projects, key_prefix="thumbnail")
    if not project:
        return

    st.subheader("1. Generate Original Thumbnail Variations")
    default_fmt = (
        "9:16 Shorts"
        if project.get("script_format") == "Shorts (30-60s)"
        else "16:9 Long-form"
    )
    fmt_options = list(THUMBNAIL_FORMATS.keys())
    fmt_idx = fmt_options.index(default_fmt)

    img_assets = [a for a in (project.get("media_assets") or []) if a.get("asset_type") == "image"]
    bg_options = ["None (Clean Brand Gradient)"] + [a["file_path"] for a in img_assets]

    g1, g2, g3 = st.columns(3)
    with g1:
        chosen_fmt = st.selectbox(
            "Thumbnail Format",
            options=fmt_options,
            index=fmt_idx,
            format_func=lambda f: f"{f} ({THUMBNAIL_FORMATS[f][0]}x{THUMBNAIL_FORMATS[f][1]})",
            key=f"thumb_fmt_{project['id']}",
        )
    with g2:
        chosen_bg = st.selectbox(
            "Background Image Asset (optional)",
            options=bg_options,
            format_func=lambda p: p if p.startswith("None") else Path(p).name,
            key=f"thumb_bg_{project['id']}",
        )
        bg_path = None if chosen_bg.startswith("None") else chosen_bg
    with g3:
        prov_idx = (
            SUPPORTED_PROVIDERS.index(config.ai_provider)
            if config.ai_provider in SUPPORTED_PROVIDERS
            else 0
        )
        ai_provider = st.selectbox(
            "Concept AI Provider",
            options=list(SUPPORTED_PROVIDERS),
            index=prov_idx,
            key=f"thumb_prov_{project['id']}",
        )

    btn1, btn2, btn3 = st.columns(3)
    with btn1:
        if st.button("Generate 3 Variations (Local + Pillow)", type="primary", key=f"gen_local_thumb_{project['id']}"):
            ok, msg, _ = create_thumbnail_variations(
                config=config,
                idea=project,
                format_type=chosen_fmt,
                use_ai_concepts=False,
                bg_asset_path=bg_path,
            )
            st.success(msg) if ok else st.error(msg)
            if ok:
                st.rerun()
    with btn2:
        if st.button("Generate 3 Variations (AI Concepts + Pillow)", key=f"gen_ai_thumb_{project['id']}"):
            with st.spinner(f"Generating thumbnail concepts via {ai_provider} and composing with Pillow..."):
                try:
                    ok, msg, _ = create_thumbnail_variations(
                        config=config,
                        idea=project,
                        format_type=chosen_fmt,
                        use_ai_concepts=True,
                        bg_asset_path=bg_path,
                        provider_override=ai_provider,
                    )
                    st.success(msg) if ok else st.error(msg)
                    if ok:
                        st.rerun()
                except StudioError as exc:
                    st.error(str(exc))
    with btn3:
        if st.button("Advance to SEO", key=f"next_seo_{project['id']}"):
            ok, msg = move_project_stage(
                config.db_path,
                project["id"],
                "SEO",
                config.ffmpeg_enabled,
            )
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)

    # 2. Gallery of Saved Variations + Selection
    thumbs = project.get("thumbnails") or []
    st.subheader(f"2. Saved Variations ({len(thumbs)})")
    if not thumbs:
        st.info("No thumbnail variations generated yet. Click one of the Generate buttons above.")
    else:
        cols = st.columns(min(3, len(thumbs)))
        for idx, thumb in enumerate(thumbs):
            col = cols[idx % len(cols)]
            with col:
                with st.container(border=True):
                    badge = " ⭐ SELECTED" if thumb["is_selected"] else ""
                    st.markdown(f"**{thumb['variant_label']}**{badge}")
                    st.caption(
                        f"{thumb['format_type']} ({thumb['width']}x{thumb['height']}) | {thumb['theme_palette']}"
                    )
                    if thumb.get("image_path") and Path(thumb["image_path"]).exists():
                        st.image(thumb["image_path"], width=280 if (thumb.get("width", 0) > thumb.get("height", 0)) else 180)
                    if not thumb["is_selected"]:
                        if st.button("Select This Variation", key=f"sel_thumb_{thumb['id']}"):
                            db.select_thumbnail_variant(config.db_path, project["id"], thumb["id"])
                            db.log_activity(
                                config.db_path,
                                stage="Thumbnail",
                                action="Thumbnail Selected",
                                details=f"Selected variation #{thumb['id']} ({thumb['variant_label']})",
                                idea_id=project["id"],
                            )
                            st.success(f"Selected '{thumb['variant_label']}'.")
                            st.rerun()

        # 3. Manual Edit & Re-Render Selected Variation
        st.subheader("3. Manual Edit & Re-Render Variation")
        thumb_map = {f"#{t['id']} — {t['variant_label']} ({t['format_type']})": t for t in thumbs}
        edit_label = st.selectbox("Choose Variation to Edit", options=list(thumb_map.keys()), key=f"edit_pick_{project['id']}")
        target = thumb_map[edit_label]
        comp = target.get("composition") or {}

        with st.form(f"edit_thumb_form_{target['id']}"):
            e1, e2 = st.columns(2)
            with e1:
                e_var = st.text_input("Variant Label", value=target["variant_label"])
                e_headline = st.text_input("Headline Text (3-6 punchy words)", value=target["overlay_text"])
                e_subtext = st.text_input("Subtext", value=target["subtitle_text"])
            with e2:
                e_badge = st.text_input("Top Badge Label", value=comp.get("badge_label", project.get("category", "AI")))
                pal_names = list(BRAND_PALETTES.keys())
                p_idx = pal_names.index(target["theme_palette"]) if target["theme_palette"] in pal_names else 0
                e_palette = st.selectbox("Color Palette", options=pal_names, index=p_idx)
                lay_idx = LAYOUT_STYLES.index(comp.get("layout_style")) if comp.get("layout_style") in LAYOUT_STYLES else 0
                e_layout = st.selectbox("Layout Style", options=list(LAYOUT_STYLES), index=lay_idx)

            e_brand = st.text_input("Brand Name Watermark", value=target["brand_name"])
            e_notes = st.text_area("Concept Notes", value=target["concept_notes"], height=80)

            if st.form_submit_button("Save Edits & Re-Render PNG", type="primary"):
                ok, msg = edit_and_recompose_thumbnail(
                    config=config,
                    thumbnail=target,
                    variant_label=e_var,
                    concept_notes=e_notes,
                    overlay_text=e_headline,
                    subtitle_text=e_subtext,
                    badge_label=e_badge,
                    theme_palette=e_palette,
                    layout_style=e_layout,
                    brand_name=e_brand,
                    bg_asset_path=comp.get("bg_asset_path") or None,
                )
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.error(msg)

    with st.expander("Optional: Inspect External Thumbnail File Dimensions (Pillow)"):
        uploaded = st.file_uploader(
            "Check local PNG/JPG/WEBP resolution",
            type=["png", "jpg", "jpeg", "webp"],
            key=f"thumb_upload_check_{project['id']}",
        )
        if uploaded is not None:
            try:
                with Image.open(uploaded) as img:
                    w, h = img.size
                    st.image(img, caption=f"{uploaded.name} ({w}x{h})", width=360)
                    st.caption(f"Dimensions: {w}x{h}")
            except UnidentifiedImageError:
                st.error("Unable to read the uploaded file as a valid image.")
