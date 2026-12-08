"""Video Production page: authorized assets, sync, validation, preview, and gated FFmpeg render."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.validators import (
    ASPECT_RATIOS,
    AUTHORIZED_LICENSE_STATUSES,
    TRANSITION_STYLES,
)
from services.asset_service import save_uploaded_authorized_asset
from services.capability_service import get_ffmpeg_status, is_moviepy_installed
from services.project_service import move_project_stage
from services.video_production_service import (
    RESOLUTION_PRESETS,
    approve_production_preview,
    parse_srt_cues,
    render_video_artifact,
    save_production_plan,
)
from ui.layout import render_page_header, render_project_selector, render_table


def render(config: AppConfig) -> None:
    """Render faceless Video Production pipeline safely gated on FFmpeg policy."""
    ffmpeg_status = get_ffmpeg_status(config, probe_execution=False)
    render_page_header(
        title="Video Production",
        subtitle="Synchronize narration, licensed visuals, SRT subtitles, transitions & music; preview before saving to content/drafts/.",
        status_label=ffmpeg_status.status_label,
        status_kind="ok" if ffmpeg_status.available else "blocked",
    )

    if not ffmpeg_status.available:
        st.warning(
            f"**Live FFmpeg Rendering Disabled:** {ffmpeg_status.details}\n\n"
            "You can still register authorized assets, validate resolution/audio/SRT/duration, "
            "build synchronized scene timelines, and preview storyboard + audio. "
            "No video is ever published automatically."
        )
    else:
        st.info(
            f"FFmpeg approved (`{ffmpeg_status.details}`). "
            f"MoviePy installed: `{is_moviepy_installed()}`. "
            "Final drafts save to `content/drafts/` with zero automatic publishing."
        )

    projects = db.list_video_ideas(config.db_path)
    project = render_project_selector(projects, key_prefix="video")
    if not project:
        return

    # 1. Authorized Visual & Music Assets
    st.subheader("1. Original / Licensed / Authorized Media Assets")
    assets = project.get("media_assets") or []

    with st.expander("Add Authorized Visual or Music Asset", expanded=(len(assets) == 0)):
        with st.form(f"asset_upload_form_{project['id']}"):
            a1, a2, a3 = st.columns(3)
            with a1:
                asset_type = st.selectbox("Asset Type", options=["image", "video", "music"])
            with a2:
                license_status = st.selectbox("License Status *", options=list(AUTHORIZED_LICENSE_STATUSES))
            with a3:
                scene_num_val = st.number_input("Scene # (0 = shared/music)", min_value=0, max_value=50, value=0)

            license_source = st.text_input(
                "License / Attribution Source (required unless Original Creation)",
                placeholder="e.g., Own screen capture / Pexels License #12345 / Pixabay Audio",
            )
            rights_notes = st.text_input("Rights / Attribution Notes", placeholder="Optional verification notes")
            uploaded_file = st.file_uploader(
                "Upload Media File",
                type=["png", "jpg", "jpeg", "webp", "mp4", "mov", "mp3", "wav"],
                key=f"asset_file_{project['id']}",
            )
            if st.form_submit_button("Register Authorized Asset", type="primary"):
                if uploaded_file is None:
                    st.warning("Please select a file to upload.")
                else:
                    ok, msg, _ = save_uploaded_authorized_asset(
                        config=config,
                        idea_id=project["id"],
                        filename=uploaded_file.name,
                        raw_bytes=uploaded_file.getvalue(),
                        asset_type=asset_type,
                        license_status=license_status,
                        license_source=license_source,
                        rights_notes=rights_notes,
                        scene_number=int(scene_num_val) if scene_num_val > 0 else None,
                    )
                    if ok:
                        st.success(msg)
                        st.rerun()
                    else:
                        st.error(msg)

    if assets:
        asset_rows = [
            {
                "ID": a["id"],
                "Type": a["asset_type"],
                "File": Path(a["file_path"]).name,
                "Scene": a["scene_number"] or "Shared",
                "License": a["license_status"],
                "Source": a["license_source"] or "Original",
                "Dimensions": f"{a['width']}x{a['height']}" if a.get("width") else "—",
            }
            for a in assets
        ]
        render_table(asset_rows)
    else:
        st.caption("No authorized assets registered yet for this project.")

    # 2. Format, Sync, Transitions & Automatic Validation
    st.subheader("2. Format, Scene Sync & Automatic Validation")
    default_aspect = (
        "9:16"
        if project.get("script_format") == "Shorts (30-60s)"
        else project.get("video_aspect_ratio", "16:9")
    )
    aspect_idx = ASPECT_RATIOS.index(default_aspect) if default_aspect in ASPECT_RATIOS else 1

    c1, c2, c3 = st.columns(3)
    with c1:
        aspect_ratio = st.selectbox(
            "Aspect Ratio",
            options=list(ASPECT_RATIOS),
            index=aspect_idx,
            format_func=lambda x: "9:16 (Vertical Shorts)" if x == "9:16" else "16:9 (Horizontal)",
            key=f"vp_aspect_{project['id']}",
        )
    with c2:
        res_options = list(RESOLUTION_PRESETS[aspect_ratio])
        res_idx = (
            res_options.index(project.get("video_resolution"))
            if project.get("video_resolution") in res_options
            else len(res_options) - 1
        )
        resolution = st.selectbox("Resolution", options=res_options, index=res_idx, key=f"vp_res_{project['id']}")
    with c3:
        trans_idx = (
            TRANSITION_STYLES.index(project.get("video_transition", "fade"))
            if project.get("video_transition") in TRANSITION_STYLES
            else 0
        )
        transition_style = st.selectbox("Scene Transition", options=list(TRANSITION_STYLES), index=trans_idx, key=f"vp_trans_{project['id']}")

    music_assets = [a for a in assets if a["asset_type"] == "music"]
    music_options = ["None"] + [a["file_path"] for a in music_assets]
    m_col1, m_col2 = st.columns([2, 1])
    with m_col1:
        chosen_music = st.selectbox(
            "Background Music (Authorized)",
            options=music_options,
            format_func=lambda p: "None" if p == "None" else Path(p).name,
            key=f"vp_music_{project['id']}",
        )
        music_path = "" if chosen_music == "None" else chosen_music
    with m_col2:
        music_volume = st.slider(
            "Music Volume",
            min_value=0.0,
            max_value=0.5,
            value=float(project.get("video_music_volume", 0.15)),
            step=0.05,
            key=f"vp_mvol_{project['id']}",
        )

    video_notes = st.text_area(
        "Production Notes",
        value=project.get("video_notes", ""),
        height=90,
        key=f"video_notes_{project['id']}",
    )

    if st.button("Validate & Build Sync Timeline", type="primary", key=f"vp_validate_{project['id']}"):
        ok, msg, _, report = save_production_plan(
            config=config,
            idea=project,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            transition_style=transition_style,
            music_path=music_path,
            music_volume=music_volume,
            production_notes=video_notes,
        )
        if ok:
            st.success(msg) if report.passed else st.warning("Plan saved, but validation checks failed.")
            st.rerun()
        else:
            st.error(msg)

    report_dict = project.get("video_validation_report") or {}
    if report_dict.get("checks"):
        st.markdown("**Automatic Validation Report**")
        render_table(report_dict["checks"])
        for err in report_dict.get("errors", []):
            st.error(err)
        for warn in report_dict.get("warnings", []):
            st.warning(warn)

    timeline = project.get("video_timeline_plan") or {}
    if timeline.get("scenes"):
        with st.expander("Synchronized Scene Timeline & FFmpeg Command"):
            render_table(
                [
                    {
                        "Scene": s["scene_number"],
                        "Start (s)": s["start_sec"],
                        "End (s)": s["end_sec"],
                        "Duration (s)": s["duration_sec"],
                        "Asset": Path(s["asset_path"]).name if s.get("asset_path") else "Missing",
                        "License": s.get("license_status", "Missing"),
                    }
                    for s in timeline["scenes"]
                ]
            )
            if project.get("video_ffmpeg_command"):
                st.code(project["video_ffmpeg_command"], language="bash")

    # 3. Production Preview & Final Draft Output
    st.subheader("3. Production Preview & Draft Output (`content/drafts/`)")
    with st.expander("Interactive Pre-Render Preview (Audio + SRT + Visual Assets)", expanded=True):
        audio_path = project.get("voiceover_audio_path", "")
        if audio_path and Path(audio_path).exists():
            st.audio(audio_path, format="audio/mp3")
        srt_path = project.get("voiceover_subtitle_path", "")
        if srt_path and Path(srt_path).exists():
            cues = parse_srt_cues(Path(srt_path))
            st.caption(f"Synchronized subtitles loaded: {len(cues)} cues from `{Path(srt_path).name}`")
        preview_mp4 = project.get("video_preview_path", "")
        if preview_mp4 and Path(preview_mp4).exists():
            st.video(preview_mp4)
        st.caption(
            f"Preview Approved: **{'Yes' if project.get('video_preview_approved') else 'No'}** | "
            f"Target Final Path: `{project.get('video_output_path') or 'Not planned yet'}`"
        )

    r1, r2, r3, r4 = st.columns(4)
    with r1:
        if st.button(
            "Render Preview Clip (MP4)",
            disabled=not ffmpeg_status.available,
            key=f"vp_render_preview_{project['id']}",
        ):
            ok, msg, _ = render_video_artifact(
                config=config,
                idea=project,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                transition_style=transition_style,
                music_path=music_path,
                music_volume=music_volume,
                production_notes=video_notes,
                preview_only=True,
            )
            st.success(msg) if ok else st.error(msg)
            if ok:
                st.rerun()
    with r2:
        if st.button("Approve Production Preview", key=f"vp_approve_preview_{project['id']}"):
            ok, msg = approve_production_preview(config, project["id"])
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)
    with r3:
        can_render_final = ffmpeg_status.available and bool(project.get("video_preview_approved"))
        if st.button(
            "Render Final to content/drafts/",
            disabled=not can_render_final,
            key=f"vp_render_final_{project['id']}",
        ):
            ok, msg, _ = render_video_artifact(
                config=config,
                idea=project,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                transition_style=transition_style,
                music_path=music_path,
                music_volume=music_volume,
                production_notes=video_notes,
                preview_only=False,
            )
            st.success(msg) if ok else st.error(msg)
            if ok:
                st.rerun()
    with r4:
        if st.button(
            "Advance to Thumbnail",
            disabled=not ffmpeg_status.available,
            key=f"vp_next_thumb_{project['id']}",
        ):
            ok, msg = move_project_stage(
                config.db_path,
                project["id"],
                "Thumbnail",
                config.ffmpeg_enabled,
            )
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)
