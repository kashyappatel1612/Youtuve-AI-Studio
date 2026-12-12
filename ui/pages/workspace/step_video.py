"""Step 4: Video — Auto Visuals + assembly matching the reference workspace layout."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.validators import AUTHORIZED_LICENSE_STATUSES
from core.workflow_view import is_short_video
from services.asset_service import save_uploaded_authorized_asset
from services.auto_visuals_service import (
    load_scenes_manifest,
    regenerate_single_scene_visual,
    run_auto_visuals_for_idea,
)
from services.project_service import move_project_stage
from services.music_library_service import usable_tracks
from services.video_production_service import assemble_auto_visuals_video, attach_external_render
from ui.pages.workspace._common import (
    render_production_busy_notice,
    advance_to_step,
    handle_step_error,
    invalidate_if_edited_after_approval,
    render_legacy_tool_shortcut,
    render_step_card_header,
    sync_step_draft,
)

VISUAL_STYLE_MAP: dict[str, str] = {
    "Clean motion graphics": "clean modern editorial illustration, dramatic studio lighting, crisp depth",
    "Modern tech documentary": "modern tech documentary, sleek dark workstation, moody rim lighting",
    "Minimalist dark studio": "minimalist dark studio design, subtle geometric depth, studio lighting",
    "Vibrant creator explainer": "vibrant digital explainer art, high contrast accent glow, clean background",
}

VISUAL_MODE_LABELS: dict[str, str] = {
    "hybrid": "Hybrid",
    "ai_image": "AI images",
    "stock": "Stock media",
    "manual": "Manual assets",
}


def render(config: AppConfig, idea: dict[str, Any]) -> None:
    """Render Step 4: Video closely matching the provided reference mockup."""
    idea_id = int(idea["id"])
    drafts = dict((idea.get("step_drafts") or {}).get("Video") or {})
    output_path = Path(idea.get("video_output_path") or "") if idea.get("video_output_path") else None
    has_video = bool(output_path and output_path.is_file() and output_path.suffix.lower() == ".mp4")
    export_dir = config.drafts_dir / f"video_{idea_id}"
    has_export_pkg = (export_dir / "manifest.json").exists()

    busy = render_production_busy_notice(config, idea_id)

    with st.container(border=True):
        create_clicked = render_step_card_header(
            4,
            "Video",
            "Check the settings, then create the video.",
            cta_label="Create video",
            cta_key=f"ws_video_create_{idea_id}",
            cta_disabled=busy,
        )

        col_l, col_r = st.columns([1.1, 1.85])
        with col_l:
            style_options = list(VISUAL_STYLE_MAP.keys())
            default_label = style_options[0]
            env_style = (config.visual_style or "").strip()
            if env_style and env_style not in VISUAL_STYLE_MAP.values():
                style_options.insert(0, "Studio default")
                default_label = "Studio default"
            cur_style = str(drafts.get("style_label") or default_label)
            if cur_style not in style_options:
                cur_style = default_label
            style_choice = st.selectbox(
                "Style",
                options=style_options,
                index=style_options.index(cur_style),
                key=f"ws_video_style_{idea_id}",
            )
            style_val = env_style if style_choice == "Studio default" else VISUAL_STYLE_MAP.get(style_choice, style_choice)

            mode_keys = list(VISUAL_MODE_LABELS.keys())
            cur_mode = str(drafts.get("visual_mode") or config.visual_mode or "hybrid").lower()
            if cur_mode not in mode_keys:
                cur_mode = "hybrid"
            mode_val = st.selectbox(
                "Visuals",
                options=mode_keys,
                index=mode_keys.index(cur_mode),
                format_func=lambda k: VISUAL_MODE_LABELS.get(k, k),
                key=f"ws_video_mode_{idea_id}",
            )

            music_tracks = usable_tracks(config.db_path)
            music_opts = ["auto", "none"] + [t["file_path"] for t in music_tracks]
            music_labels = {"auto": "Automatic (from music library)", "none": "No music"}
            music_labels.update({t["file_path"]: f"{t['title']} ({t['mood'] or 'any mood'})" for t in music_tracks})
            cur_music = str(drafts.get("music") or "auto")
            if cur_music not in music_opts:
                cur_music = "auto"
            music_choice = st.selectbox(
                "Background music",
                options=music_opts,
                index=music_opts.index(cur_music),
                format_func=lambda k: music_labels.get(k, Path(k).name),
                key=f"ws_video_music_{idea_id}",
                help="Only tracks with a checked licence are offered. Add tracks in Settings > Music library.",
            )
            if not music_tracks:
                st.caption("No licensed tracks yet: add some in Settings > Music library.")

            default_ratio = "9:16" if is_short_video(idea) else "16:9"
            with st.expander("Advanced options", expanded=False):
                aspect_val = st.selectbox(
                    "Aspect ratio",
                    options=["16:9", "9:16"],
                    index=0 if default_ratio == "16:9" else 1,
                    key=f"ws_video_aspect_{idea_id}",
                )
                force_regen = st.checkbox("Regenerate cached scenes", value=False, key=f"ws_video_force_{idea_id}")
                up_asset = st.file_uploader(
                    "Upload manual visual",
                    type=["png", "jpg", "jpeg", "webp", "mp4"],
                    key=f"ws_video_manual_up_{idea_id}",
                )
                up_license = "Original Creation"
                up_source = ""
                if up_asset is not None:
                    up_license = st.selectbox(
                        "Who owns this file?",
                        options=list(AUTHORIZED_LICENSE_STATUSES),
                        index=None,
                        placeholder="Choose the licence before attaching",
                        help="Pick 'Original Creation' only if you made it yourself. Downloaded, stock, "
                        "screenshot or forwarded images need their real licence and source.",
                        key=f"ws_video_up_license_{idea_id}",
                    )
                    up_source = st.text_input(
                        "Licence source / attribution",
                        placeholder="e.g. Pexels URL, CC-BY author, purchase receipt, written permission",
                        key=f"ws_video_up_source_{idea_id}",
                    ).strip()
                if up_asset is not None and st.button("Attach uploaded visual", key=f"ws_video_attach_{idea_id}"):
                    if not up_license:
                        st.error("Choose the file's licence first.")
                    elif up_license != "Original Creation" and not up_source:
                        st.error("Add the licence source or attribution for files you didn't create yourself.")
                    else:
                        ok_u, msg_u, _ = save_uploaded_authorized_asset(
                            config=config,
                            idea_id=idea_id,
                            filename=up_asset.name,
                            raw_bytes=bytes(up_asset.getbuffer()),
                            asset_type="Video Clip" if up_asset.name.lower().endswith(".mp4") else "Image",
                            license_status=up_license,
                            license_source=up_source or "Created by me (uploaded in workspace)",
                            usage_location="Intro / Title Card",
                        )
                        if ok_u:
                            st.success(f"Attached {up_asset.name}.")
                            st.rerun()
                        st.error(msg_u)

                manifest = load_scenes_manifest(config, idea_id)
                scenes = list((manifest or {}).get("scenes") or [])
                if scenes:
                    scene_nums = [int(s["scene_number"]) for s in scenes if isinstance(s, dict) and s.get("scene_number") is not None]
                    if scene_nums:
                        pick_scene = st.selectbox("Redo one scene", options=scene_nums, key=f"ws_video_scene_num_{idea_id}")
                        custom_prompt = st.text_input("Scene prompt override", value="", key=f"ws_video_scene_p_{idea_id}")
                        if st.button("Regenerate selected scene", key=f"ws_video_regen_scene_{idea_id}", disabled=busy):
                            regenerate_single_scene_visual(
                                config,
                                idea_id,
                                int(pick_scene),
                                prompt_override=custom_prompt or None,
                            )
                            st.success(f"Scene {pick_scene} updated.")
                            st.rerun()

                render_legacy_tool_shortcut("Video Production", f"video_{idea_id}")

            saved = sync_step_draft(
                idea,
                config.db_path,
                "Video",
                {"style_label": style_choice, "style": style_val, "visual_mode": mode_val, "aspect_ratio": aspect_val,
                 "music": music_choice},
            )
            if saved:
                st.caption(":green[Draft saved]")

        with col_r:
            with st.container(border=True):
                if has_video and output_path is not None:
                    st.video(str(output_path))
                    st.caption(f"Rendered: `{output_path.name}`")
                elif has_export_pkg:
                    st.warning(
                        "No video yet: every renderer on this PC was blocked, so an export package was saved instead. "
                        "Render it elsewhere (for example with render_colab.py), then attach the MP4 here."
                    )
                    st.caption(f"Export folder: `{export_dir}`")
                    up = st.file_uploader("Attach rendered MP4", type=["mp4"], key=f"ws_video_attach_{idea_id}")
                    if up is not None and st.button("Use this MP4", key=f"ws_video_attach_btn_{idea_id}"):
                        tmp_path = export_dir / "uploaded_render.mp4"
                        tmp_path.write_bytes(up.getvalue())
                        ok_att, msg_att, _ = attach_external_render(config, idea_id, tmp_path)
                        tmp_path.unlink(missing_ok=True)
                        if ok_att:
                            st.session_state["flash_message"] = ("success", msg_att)
                            st.rerun()
                        else:
                            st.error(msg_att)
                else:
                    st.markdown(
                        "<div style='min-height: 225px; display:flex; align-items:center; justify-content:center; color:#94A3B8;'>"
                        "Video preview appears here"
                        "</div>",
                        unsafe_allow_html=True,
                    )

            # Only a real MP4 counts: an export package means the video still has to be rendered.
            ready_for_next = has_video
            b_next, b_note = st.columns([1.2, 1.8], vertical_alignment="center")
            with b_next:
                approve_next = st.button(
                    "Approve and continue",
                    type="primary" if ready_for_next else "secondary",
                    disabled=not ready_for_next,
                    use_container_width=True,
                    key=f"ws_video_continue_{idea_id}",
                )
            with b_note:
                if not ready_for_next:
                    st.caption("Available once a finished MP4 exists")

            if approve_next and ready_for_next:
                ok_m, msg_m = move_project_stage(config.db_path, idea_id, "Thumbnail", config.ffmpeg_enabled)
                if ok_m:
                    db.clear_redo_step(config.db_path, idea_id, "Video")
                    advance_to_step("Thumbnail", flash=("success", "Video ready — opening Thumbnail."))
                else:
                    st.error(msg_m)

        if create_clicked and not busy:
            with st.spinner("Creating scene visuals and rendering video..."):
                try:
                    res = run_auto_visuals_for_idea(
                        config=config,
                        idea=idea,
                        visual_mode_override=mode_val,
                        visual_style_override=style_val,
                        aspect_ratio_override=aspect_val,
                        force_regenerate=force_regen,
                    )
                    # Visuals alone are not a video: assemble final.mp4 from them (or an export package
                    # when every local renderer is blocked).
                    music_arg: str | None = None if music_choice == "auto" else ("" if music_choice == "none" else music_choice)
                    ok_asm, msg_asm, _path_asm = assemble_auto_visuals_video(
                        config, idea_id, aspect_ratio=aspect_val, music_path=music_arg,
                        music_volume=float(db.get_preference(config.db_path, "background_music_volume", "0.15") or 0.15),
                    )
                    invalidate_if_edited_after_approval(
                        config.db_path, idea, "Video Rendering", "Video created or re-rendered"
                    )
                    db.clear_redo_step(config.db_path, idea_id, "Video")
                    flash_lvl = "success" if ok_asm else "warning"
                    st.session_state["flash_message"] = (
                        flash_lvl,
                        f"{res.get('message', 'Visuals ready.')} {msg_asm}".strip(),
                    )
                    st.rerun()
                except Exception as exc:  # noqa: BLE001
                    handle_step_error(
                        exc,
                        "Ensure Step 3 (Voiceover) is generated, or expand Advanced options to check scenes.",
                        retry_key=f"ws_video_retry_{idea_id}",
                    )
