"""Step 5: Thumbnail — generate multi-variant thumbnails, preview, pick winner, and advance."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from core.validators import safe_upload_name
from config.settings import AppConfig
from core import database as db
from core.workflow import get_stage_index
from core.workflow_view import is_short_video
from services.auto_visuals_service import cloudflare_image_configured
from services.content_checks_service import check_thumbnail_quality
from services.project_service import move_project_stage
from services.thumbnail_service import (
    BRAND_PALETTES,
    create_thumbnail_variations,
    edit_and_recompose_thumbnail,
    load_brand_profile,
    save_brand_profile,
)
from ui.pages.workspace._common import (
    advance_to_step,
    get_preferred_ai_provider_name,
    handle_step_error,
    invalidate_if_edited_after_approval,
    render_legacy_tool_shortcut,
    render_step_card_header,
    sync_step_draft,
)


def render(config: AppConfig, idea: dict[str, Any]) -> None:
    """Render compact Step 5: Thumbnail inside the right workspace panel."""
    idea_id = int(idea["id"])
    drafts = dict((idea.get("step_drafts") or {}).get("Thumbnail") or {})
    thumbs = db.list_thumbnails(config.db_path, idea_id)
    selected_thumb = next((t for t in thumbs if t.get("is_selected")), thumbs[0] if thumbs else None)
    brand = load_brand_profile(config.db_path)

    with st.container(border=True):
        gen_clicked = render_step_card_header(
            5,
            "Thumbnail",
            "Generate thumbnail options and select the best one.",
            cta_label="Generate thumbnails",
            cta_key=f"ws_thumb_gen_{idea_id}",
        )

        col_l, col_r = st.columns([1.15, 1.75])
        with col_l:
            fmt_default = "9:16 Shorts" if is_short_video(idea) else "16:9 Long-form"
            palette_keys = list(BRAND_PALETTES.keys())
            cur_pal = str(drafts.get("palette") or brand.default_palette or palette_keys[0])
            if cur_pal not in palette_keys:
                cur_pal = palette_keys[0]
            palette_val = st.selectbox("Color theme", options=palette_keys, index=palette_keys.index(cur_pal), key=f"ws_thumb_pal_{idea_id}")

            use_ai = st.checkbox("Use AI headline concepts", value=bool(drafts.get("use_ai", False)), key=f"ws_thumb_ai_{idea_id}")
            ai_image_ready = config.gemini_api_key_set or cloudflare_image_configured()
            ai_bg = st.checkbox(
                "AI background picture",
                value=bool(drafts.get("ai_bg", False)),
                disabled=not ai_image_ready,
                help="Makes one background image with Gemini (needs billing) or Cloudflare's free image service. "
                "Used only when you don't upload your own picture.",
                key=f"ws_thumb_aibg_{idea_id}",
            )

            with st.expander("Advanced options", expanded=False):
                brand_name = st.text_input("Channel badge", value=str(drafts.get("brand_name") or brand.brand_name), key=f"ws_thumb_brand_{idea_id}")
                fmt_val = st.selectbox(
                    "Thumbnail size",
                    options=["16:9 Long-form", "9:16 Shorts"],
                    index=0 if fmt_default == "16:9 Long-form" else 1,
                    key=f"ws_thumb_fmt_{idea_id}",
                )
                up_bg = st.file_uploader("Custom background image", type=["png", "jpg", "jpeg"], key=f"ws_thumb_bg_{idea_id}")
                bg_path = None
                if up_bg is not None:
                    bg_target = config.assets_dir / f"thumb_bg_{idea_id}_{safe_upload_name(up_bg.name)}"
                    bg_target.parent.mkdir(parents=True, exist_ok=True)
                    bg_target.write_bytes(bytes(up_bg.getbuffer()))
                    bg_path = str(bg_target)
                render_legacy_tool_shortcut("Thumbnail Studio", f"thumb_{idea_id}")

            if sync_step_draft(
                idea,
                config.db_path,
                "Thumbnail",
                {"palette": palette_val, "use_ai": use_ai, "ai_bg": ai_bg, "brand_name": brand_name},
            ):
                st.caption(":green[Draft saved]")

            if gen_clicked:
                with st.spinner("Creating thumbnail variations..."):
                    try:
                        save_brand_profile(config.db_path, brand_name=brand_name, brand_tagline=brand.brand_tagline, default_palette=palette_val)
                        ok_gen, msg_gen, _ = create_thumbnail_variations(
                            config=config,
                            idea=idea,
                            format_type=fmt_val,
                            use_ai_concepts=use_ai,
                            bg_asset_path=bg_path,
                            provider_override=get_preferred_ai_provider_name(config),
                            ai_background=ai_bg and ai_image_ready,
                        )
                        if not ok_gen:
                            st.error(msg_gen)
                            return
                        invalidate_if_edited_after_approval(
                            config.db_path, idea, "Thumbnail", "Generated new thumbnail options"
                        )
                        db.clear_redo_step(config.db_path, idea_id, "Thumbnail")
                        st.session_state["flash_message"] = ("warning" if "failed" in msg_gen else "success", msg_gen)
                        st.rerun()
                    except Exception as exc:  # noqa: BLE001
                        handle_step_error(exc, "Check assets directory or retry generation.", retry_key=f"ws_thumb_retry_{idea_id}")

            cont_clicked = st.button(
                "Approve and continue",
                type="primary",
                disabled=selected_thumb is None,
                use_container_width=True,
                key=f"ws_thumb_next_{idea_id}",
            )
            if cont_clicked and selected_thumb is not None:
                if get_stage_index(idea["current_stage"]) < get_stage_index("SEO"):
                    ok_m, msg_m = move_project_stage(config.db_path, idea_id, "SEO", config.ffmpeg_enabled)
                    if not ok_m:
                        st.error(msg_m)
                        return
                db.clear_redo_step(config.db_path, idea_id, "Thumbnail")
                advance_to_step("SEO", flash=("success", "Thumbnail saved — opening SEO."))

        with col_r:
            if not thumbs:
                with st.container(border=True):
                    st.caption("Click **Generate thumbnails** above to create thumbnail options.")
            else:
                shown = thumbs[:6]  # selected first, then newest
                t_cols = st.columns(3)
                for idx, th in enumerate(shown):
                    with t_cols[idx % 3]:
                        img_p = Path(th.get("image_path") or "")
                        if img_p.exists():
                            st.image(str(img_p), use_container_width=True)
                        is_sel = bool(th.get("is_selected"))
                        btn_lbl = "Selected ✓" if is_sel else f"Use {th.get('variant_label', f'Option {idx+1}')}"
                        if st.button(
                            btn_lbl,
                            type="primary" if is_sel else "secondary",
                            use_container_width=True,
                            key=f"ws_thumb_pick_{idea_id}_{th['id']}",
                        ):
                            db.select_thumbnail_variant(config.db_path, idea_id, int(th["id"]))
                            st.rerun()

                if selected_thumb is not None:
                    _render_selected_editor(config, idea, selected_thumb)


def _render_selected_editor(config: AppConfig, idea: dict[str, Any], thumb: dict[str, Any]) -> None:
    """Quality check of the chosen thumbnail plus a small editor to change its text and colours."""
    idea_id = int(idea["id"])
    comp = dict(thumb.get("composition") or {})
    quality = check_thumbnail_quality(
        str(thumb.get("image_path") or ""),
        str(thumb.get("overlay_text") or ""),
        is_short="9:16" in str(thumb.get("format_type") or ""),
    )
    colour = {"PASS": "green", "WARN": "orange", "FAIL": "red"}[quality.status]
    st.caption(f":{colour}[Selected thumbnail: {quality.details}]")
    with st.expander("Edit selected thumbnail", expanded=False):
        e1, e2 = st.columns(2)
        with e1:
            headline = st.text_input("Big text (2-4 words)", value=str(thumb.get("overlay_text") or ""),
                                     key=f"ws_thumb_ed_head_{thumb['id']}")
            highlight = st.text_input("Word to colour", value=str(comp.get("highlight_word") or ""),
                                      key=f"ws_thumb_ed_hl_{thumb['id']}")
        with e2:
            subtext = st.text_input("Small text (optional)", value=str(thumb.get("subtitle_text") or ""),
                                    key=f"ws_thumb_ed_sub_{thumb['id']}")
            pal_keys = list(BRAND_PALETTES.keys())
            cur = str(thumb.get("theme_palette") or pal_keys[0])
            palette = st.selectbox("Colours", options=pal_keys, index=pal_keys.index(cur) if cur in pal_keys else 0,
                                   key=f"ws_thumb_ed_pal_{thumb['id']}")
        if len(headline.split()) > 5:
            st.caption(":orange[More than 5 words is hard to read on a phone.]")
        if st.button("Re-render thumbnail", key=f"ws_thumb_ed_go_{thumb['id']}"):
            if highlight and highlight.lower() not in headline.lower():
                st.error("The coloured word must be one of the words in the big text.")
                return
            ok, msg = edit_and_recompose_thumbnail(
                config,
                thumb,
                variant_label=str(thumb.get("variant_label") or "Edited"),
                concept_notes=str(thumb.get("concept_notes") or ""),
                overlay_text=headline.strip(),
                subtitle_text=subtext.strip(),
                badge_label=str(comp.get("badge_label") or ""),
                theme_palette=palette,
                layout_style=str(comp.get("layout_style") or "Impact"),
                brand_name=str(thumb.get("brand_name") or ""),
                bg_asset_path=str(comp.get("bg_asset_path") or "") or None,
                highlight_word=highlight.strip(),
            )
            if ok:
                invalidate_if_edited_after_approval(config.db_path, idea, "Thumbnail", "Edited the selected thumbnail")
                st.session_state["flash_message"] = ("success", msg)
                st.rerun()
            st.error(msg)
