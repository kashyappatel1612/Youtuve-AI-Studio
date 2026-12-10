"""Video Production page: authorized assets, sync, validation, preview, and gated FFmpeg render."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from config.settings import AppConfig, load_config
from core import database as db
from core.validators import (
    ASPECT_RATIOS,
    AUTHORIZED_LICENSE_STATUSES,
    TRANSITION_STYLES,
)
from services.asset_service import (
    ASSET_EXTENSIONS_BY_TYPE,
    ASSET_TYPE_LABELS,
    USAGE_LOCATION_OPTIONS,
    save_uploaded_authorized_asset,
    validate_asset_submission,
)
from services.auto_visuals_service import (
    load_scenes_manifest,
    regenerate_single_scene_visual,
    replace_single_scene_visual,
    run_auto_visuals_for_idea,
)
from services.capability_service import get_ffmpeg_status, is_moviepy_installed
from services.project_service import move_project_stage
from services.renderer_backends import (
    get_cached_probe_summary,
    probe_all_renderer_backends,
    probe_renderer_backends,
)
from services.video_production_service import (
    RESOLUTION_PRESETS,
    approve_production_preview,
    assemble_auto_visuals_video,
    build_timeline_plan,
    create_render_export_package,
    parse_srt_cues,
    render_video_artifact,
    run_test_render,
    save_production_plan,
)
from ui.layout import render_page_header, render_project_selector, render_table


def render(config: AppConfig) -> None:
    """Render faceless Video Production pipeline safely gated on FFmpeg policy."""
    if not hasattr(config, "visual_mode") or not hasattr(config, "render_backend"):
        config = load_config()
    diag_cache_key = (bool(config.ffmpeg_enabled), config.ffmpeg_path, config.render_backend)
    if (
        "vp_renderer_diag" not in st.session_state
        or st.session_state.get("vp_renderer_diag_key") != diag_cache_key
    ):
        # Normal navigation must not execute blocked native binaries or WSL.
        # Use a cached active probe when available; otherwise provide an
        # import/path-only snapshot until the user explicitly re-checks.
        st.session_state["vp_renderer_diag"] = get_cached_probe_summary(config) or probe_renderer_backends(
            config, probe_execution=False
        )
        st.session_state["vp_renderer_diag_key"] = diag_cache_key

    diag_summary = st.session_state["vp_renderer_diag"]
    ffmpeg_status = get_ffmpeg_status(config, probe_execution=False)
    render_page_header(
        title="Video Production",
        subtitle="Synchronize narration, licensed visuals, SRT subtitles, transitions & music; preview before saving to content/drafts/.",
        status_label=ffmpeg_status.status_label,
        status_kind="ok" if ffmpeg_status.available else "blocked",
    )

    if not ffmpeg_status.available:
        st.warning(
            f"**Video Rendering Blocked / Unavailable:** {diag_summary.plain_reason}\n\n"
            "You can still register authorized assets, validate resolution/audio/SRT/duration, "
            "build synchronized scene timelines, preview storyboard + audio, or export a portable "
            "render package (`content/drafts/<id>/`) with `render.sh`, `render.bat`, and Google Colab script."
        )
    else:
        st.info(
            f"Active backend: `{diag_summary.selected_backend}` (`{diag_summary.plain_reason}`). "
            f"Configured mode: `RENDER_BACKEND={config.render_backend}` | MoviePy installed: `{is_moviepy_installed()}`. "
            "Final drafts save to `content/drafts/` with zero automatic publishing."
        )

    with st.expander("Renderer Backend Diagnostics & 3-Second Test Render", expanded=(not ffmpeg_status.available)):
        if diag_summary.attempts:
            render_table(
                [
                    {
                        "Backend": item.backend,
                        "Engine": item.display_name,
                        "Status": item.status_label,
                        "Audio Muxing": "Yes" if item.supports_audio_muxing else "Silent Only",
                        "Details": item.reason,
                    }
                    for item in diag_summary.attempts
                ]
            )
        else:
            st.caption("FFMPEG_ENABLED=false in `.env`. Enable it to probe native FFmpeg, imageio-ffmpeg, WSL2, PyAV, and OpenCV.")

        d1, d2 = st.columns(2)
        with d1:
            if st.button("Re-check All Renderer Backends", key="vp_recheck_backends"):
                st.session_state["vp_renderer_diag"] = probe_all_renderer_backends(config)
                st.session_state["vp_renderer_diag_key"] = diag_cache_key
                st.rerun()
        with d2:
            if st.button("Run Test Render (3s Sample)", key="vp_run_test_render"):
                test_res = run_test_render(config)
                st.session_state["vp_last_test_render"] = test_res
                st.session_state["vp_renderer_diag"] = test_res["probe_summary"]
                st.session_state["vp_renderer_diag_key"] = diag_cache_key

        last_test = st.session_state.get("vp_last_test_render")
        if last_test:
            if last_test["ok"]:
                st.success(f"Test Render succeeded ({last_test['backend']}): {last_test['output_path']}")
                if last_test.get("output_path") and Path(last_test["output_path"]).exists():
                    st.video(last_test["output_path"])
            else:
                st.error(last_test["message"])
                if last_test.get("export_package_path"):
                    st.caption(f"Test Export Package created at: `{last_test['export_package_path']}`")

    projects = db.list_video_ideas(config.db_path)
    project = render_project_selector(projects, key_prefix="video")
    if not project:
        return

    vo_audio_str = (project.get("voiceover_audio_path") or "").strip()
    vo_srt_str = (project.get("voiceover_subtitle_path") or "").strip()
    vo_audio_ok = bool(vo_audio_str and Path(vo_audio_str).exists())
    vo_srt_ok = bool(vo_srt_str and Path(vo_srt_str).exists())
    topic_ok, _ = db.has_stage_approval(config.db_path, project["id"], ("Topic Approval",))
    script_ok, _ = db.has_stage_approval(config.db_path, project["id"], ("Script Approval",))

    st.caption(
        f"Stage: `{project['current_stage']}` (`{project['stage_status']}`) | "
        f"Audio MP3: `{Path(vo_audio_str).name if vo_audio_ok else 'Missing'}` | "
        f"SRT Subtitles: `{Path(vo_srt_str).name if vo_srt_ok else 'Missing'}`"
    )
    if not (topic_ok and script_ok):
        st.warning(
            "Upstream Topic Approval / Script Approval is not yet recorded in **Approval Center**. "
            "Complete required approvals before advancing downstream."
        )

    # 0. Auto Visuals & Scene-by-Scene Storyboard (4-8s SRT Split)
    st.subheader("0. Auto Visuals (Voice + Script -> Scenes -> final.mp4)")
    st.caption(
        f"Mode: `VISUAL_MODE={config.visual_mode}` | Global Style: `{config.visual_style}` | "
        f"Intro: `{Path(config.intro_clip_path).name if config.intro_clip_path else 'None'}` | "
        f"Outro: `{Path(config.outro_clip_path).name if config.outro_clip_path else 'None'}`"
    )
    av_c1, av_c2, av_c3 = st.columns(3)
    with av_c1:
        av_mode = st.selectbox(
            "Visual Provider Mode",
            options=["hybrid", "stock", "ai_image", "manual"],
            index=["hybrid", "stock", "ai_image", "manual"].index(
                config.visual_mode if config.visual_mode in {"hybrid", "stock", "ai_image", "manual"} else "hybrid"
            ),
            key=f"av_mode_{project['id']}",
        )
    with av_c2:
        av_style = st.text_input(
            "Consistent Global Style",
            value=config.visual_style,
            key=f"av_style_{project['id']}",
        )
    with av_c3:
        av_force = st.checkbox(
            "Force Regenerate Cached Assets",
            value=False,
            key=f"av_force_{project['id']}",
        )

    ab1, ab2, ab3 = st.columns(3)
    with ab1:
        if st.button("1. Generate Scenes & Auto Visuals", key=f"av_gen_btn_{project['id']}"):
            with st.spinner("Splitting SRT (4-8s), prompting Gemini & fetching cached/new visuals..."):
                res_av = run_auto_visuals_for_idea(
                    config,
                    project,
                    visual_mode_override=av_mode,
                    visual_style_override=av_style,
                    force_regenerate=av_force,
                )
                st.success(res_av["message"])
                st.rerun()
    with ab2:
        if st.button(
            "2. Assemble final.mp4 (Ken Burns + SRT)",
            disabled=not config.ffmpeg_enabled,
            key=f"av_asm_btn_{project['id']}",
        ):
            with st.spinner("Assembling scene clips, Ken Burns zoom/pan, MP3 & SRT into final.mp4..."):
                ok_asm, msg_asm, path_asm = assemble_auto_visuals_video(config, project["id"])
                if ok_asm:
                    st.success(msg_asm)
                    st.rerun()
                else:
                    st.warning(msg_asm)
                    if path_asm:
                        st.info(f"Export package ready: `{path_asm}`")
    with ab3:
        if st.button(
            "Full Auto Pipeline (Visuals -> final.mp4)",
            type="primary",
            disabled=not config.ffmpeg_enabled,
            key=f"av_full_btn_{project['id']}",
        ):
            with st.spinner("Running full Auto Visuals + video assembly..."):
                res_av = run_auto_visuals_for_idea(
                    config,
                    project,
                    visual_mode_override=av_mode,
                    visual_style_override=av_style,
                    force_regenerate=av_force,
                )
                ok_asm, msg_asm, path_asm = assemble_auto_visuals_video(config, project["id"])
                if ok_asm:
                    st.success(f"{res_av['message']} | {msg_asm}")
                    st.rerun()
                else:
                    st.warning(msg_asm)
                    if path_asm:
                        st.info(f"Export package ready: `{path_asm}`")

    scenes_manifest = load_scenes_manifest(config, project["id"])
    if scenes_manifest and scenes_manifest.get("scenes"):
        if scenes_manifest.get("any_safety_flagged"):
            st.warning(
                "One or more scenes triggered copyright / real-person prompt safety screening. "
                "Review in **Approval Center** before uploading to YouTube."
            )
        with st.expander(
            f"Scene Storyboard & Per-Scene Override ({len(scenes_manifest['scenes'])} scenes from scenes.json)",
            expanded=True,
        ):
            for sc in scenes_manifest["scenes"]:
                s_num = int(sc["scene_number"])
                with st.container(border=True):
                    sc_left, sc_right = st.columns([1, 2])
                    with sc_left:
                        asset_p = sc.get("asset_path") or ""
                        if asset_p and Path(asset_p).exists():
                            if sc.get("asset_type") == "video":
                                st.video(asset_p)
                            else:
                                st.image(asset_p, use_container_width=True)
                        else:
                            st.caption("No visual asset cached for this scene.")
                        st.caption(
                            f"**Scene {s_num}** (`{sc['start_sec']}s – {sc['end_sec']}s`, {sc['duration_sec']}s) | "
                            f"`{sc.get('provider', '—')}`{' (cached)' if sc.get('cached') else ''}"
                        )
                    with sc_right:
                        st.write(f"**Narration:** {sc.get('narration', '')}")
                        st.caption(
                            f"Mood: `{sc.get('mood', '')}` | Stock Keywords: `{', '.join(sc.get('stock_keywords') or [])}`"
                        )
                        if sc.get("safety_flagged"):
                            st.warning("Safety Flag: " + "; ".join(sc.get("safety_notes") or []))
                        edited_prompt = st.text_input(
                            f"Visual Prompt (Scene {s_num})",
                            value=sc.get("visual_prompt", ""),
                            key=f"av_prompt_{project['id']}_{s_num}",
                        )
                        rc1, rc2 = st.columns(2)
                        with rc1:
                            if st.button(f"Regenerate Scene {s_num}", key=f"av_regen_{project['id']}_{s_num}"):
                                ok_r, msg_r, _ = regenerate_single_scene_visual(
                                    config,
                                    project["id"],
                                    s_num,
                                    prompt_override=edited_prompt,
                                    visual_mode_override=av_mode,
                                )
                                st.success(msg_r) if ok_r else st.error(msg_r)
                                if ok_r:
                                    st.rerun()
                        with rc2:
                            rep_file = st.file_uploader(
                                f"Replace Scene {s_num} Asset",
                                type=["png", "jpg", "jpeg", "webp", "mp4", "mov"],
                                key=f"av_rep_{project['id']}_{s_num}",
                            )
                            if rep_file is not None and st.button(
                                f"Save Replacement #{s_num}",
                                key=f"av_rep_btn_{project['id']}_{s_num}",
                            ):
                                ok_rep, msg_rep, _ = replace_single_scene_visual(
                                    config,
                                    project["id"],
                                    s_num,
                                    rep_file.name,
                                    rep_file.getvalue(),
                                )
                                st.success(msg_rep) if ok_rep else st.error(msg_rep)
                                if ok_rep:
                                    st.rerun()

    # 1. Authorized Visual & Music Assets (Manual Override)
    st.subheader("1. Original / Licensed / Authorized Media Assets (Manual Override)")
    assets = project.get("media_assets") or []

    with st.expander("Add Authorized Visual or Music Asset", expanded=(len(assets) == 0)):
        with st.container(border=True):
            a1, a2, a3 = st.columns(3)
            with a1:
                asset_type_label = st.selectbox(
                    "Asset Type *",
                    options=list(ASSET_TYPE_LABELS.keys()),
                    key=f"vp_asset_type_{project['id']}",
                )
            with a2:
                license_status = st.selectbox(
                    "License Status *",
                    options=list(AUTHORIZED_LICENSE_STATUSES),
                    key=f"vp_license_status_{project['id']}",
                )
            with a3:
                usage_location = st.selectbox(
                    "Usage Location *",
                    options=list(USAGE_LOCATION_OPTIONS),
                    key=f"vp_usage_loc_{project['id']}",
                )

            internal_type = ASSET_TYPE_LABELS[asset_type_label]
            show_scene = usage_location == "Specific Scene"
            show_source = license_status != "Original Creation"

            scene_num_val: int | None = None
            license_source = ""
            if show_scene and show_source:
                c_scene, c_src = st.columns([1, 2])
                with c_scene:
                    scene_num_val = int(
                        st.number_input(
                            "Scene Number *",
                            min_value=1,
                            max_value=50,
                            value=1,
                            step=1,
                            key=f"vp_scene_num_{project['id']}",
                        )
                    )
                with c_src:
                    license_source = st.text_input(
                        "License / Attribution Source *",
                        placeholder="e.g., Pexels URL, Pixabay ID, CC-BY author, license receipt, or written permission",
                        key=f"vp_license_src_{project['id']}",
                    )
            elif show_scene:
                scene_num_val = int(
                    st.number_input(
                        "Scene Number *",
                        min_value=1,
                        max_value=50,
                        value=1,
                        step=1,
                        key=f"vp_scene_num_{project['id']}",
                    )
                )
            elif show_source:
                license_source = st.text_input(
                    "License / Attribution Source *",
                    placeholder="e.g., Pexels URL, Pixabay ID, CC-BY author, license receipt, or written permission",
                    key=f"vp_license_src_{project['id']}",
                )

            allowed_exts = list(ASSET_EXTENSIONS_BY_TYPE[internal_type])
            fmt_display = {
                "image": "PNG, JPG, WEBP",
                "video": "MP4, MOV",
                "music": "MP3, WAV",
            }[internal_type]
            upload_gen_key = f"vp_asset_upload_gen_{project['id']}"
            upload_gen = int(st.session_state.get(upload_gen_key, 0))
            st.caption(f"Accepted {asset_type_label} formats: `{fmt_display}` | Max upload size: `200 MB`")
            uploaded_file = st.file_uploader(
                "Upload Media File *",
                type=allowed_exts,
                key=f"asset_file_{project['id']}_{upload_gen}",
            )

            with st.expander("Advanced Details (Optional)", expanded=False):
                rights_notes = st.text_input(
                    "Rights / Attribution Notes",
                    placeholder="Optional copyright notes, license expiry, or attribution text",
                    key=f"vp_rights_notes_{project['id']}",
                )

            if st.button("Register Authorized Asset", type="primary", key=f"register_asset_btn_{project['id']}"):
                if uploaded_file is None:
                    st.toast("Please upload a media file before registering.", icon="⚠️")
                else:
                    raw_bytes = uploaded_file.getvalue()
                    try:
                        validate_asset_submission(
                            asset_type=internal_type,
                            license_status=license_status,
                            license_source=license_source,
                            usage_location=usage_location,
                            scene_number=scene_num_val,
                            filename=uploaded_file.name,
                            file_size_bytes=len(raw_bytes),
                        )
                    except Exception as exc:  # noqa: BLE001
                        st.toast(str(exc), icon="❌")
                    else:
                        ok, msg, _ = save_uploaded_authorized_asset(
                            config=config,
                            idea_id=project["id"],
                            filename=uploaded_file.name,
                            raw_bytes=raw_bytes,
                            asset_type=internal_type,
                            license_status=license_status,
                            license_source=license_source,
                            rights_notes=rights_notes,
                            scene_number=scene_num_val,
                            usage_location=usage_location,
                        )
                        if ok:
                            st.session_state[upload_gen_key] = upload_gen + 1
                            st.session_state["flash_toast"] = ("success", msg)
                            st.rerun()
                        else:
                            st.toast(msg, icon="❌")

    if assets:
        asset_rows = [
            {
                "ID": a["id"],
                "Type": a["asset_type"],
                "File": Path(a["file_path"]).name,
                "Usage": f"Scene {a['scene_number']}" if a["scene_number"] else "Shared / Background Music",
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
            st.caption(
                f"Linked MP3 audio: `{Path(audio_path).name}` "
                f"({project.get('voiceover_duration') or 0}s, {project.get('voiceover_voice') or 'default voice'})"
            )
        elif audio_path:
            st.warning(f"Linked MP3 path not found on disk: `{audio_path}`")
        else:
            st.caption("No voiceover MP3 generated yet. Create one in **Voiceover Studio**.")

        srt_path = project.get("voiceover_subtitle_path", "")
        if srt_path and Path(srt_path).exists():
            cues = parse_srt_cues(Path(srt_path))
            st.caption(f"Synchronized subtitles loaded: {len(cues)} cues from `{Path(srt_path).name}`")
        elif srt_path:
            st.warning(f"Linked SRT path not found on disk: `{srt_path}`")
        preview_mp4 = project.get("video_preview_path", "")
        if preview_mp4 and Path(preview_mp4).exists():
            st.video(preview_mp4)
        st.caption(
            f"Preview Approved: **{'Yes' if project.get('video_preview_approved') else 'No'}** | "
            f"Target Final Path: `{project.get('video_output_path') or 'Not planned yet'}`"
        )

    r1, r2, r3, r4, r5 = st.columns(5)
    with r1:
        if st.button(
            "Render Preview Clip (MP4)",
            disabled=not config.ffmpeg_enabled,
            key=f"vp_render_preview_{project['id']}",
        ):
            ok, msg, artifact_path = render_video_artifact(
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
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)
                if artifact_path:
                    st.info(f"Portable export package saved at: `{artifact_path}`")
    with r2:
        if st.button("Approve Production Preview", key=f"vp_approve_preview_{project['id']}"):
            ok, msg = approve_production_preview(config, project["id"])
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)
    with r3:
        can_render_final = config.ffmpeg_enabled and (
            not ffmpeg_status.available or bool(project.get("video_preview_approved"))
        )
        if st.button(
            "Render Final to content/drafts/",
            disabled=not can_render_final,
            key=f"vp_render_final_{project['id']}",
        ):
            ok, msg, artifact_path = render_video_artifact(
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
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)
                if artifact_path:
                    st.info(f"Portable export package saved at: `{artifact_path}`")
    with r4:
        if st.button(
            "Export Render Package",
            key=f"vp_export_pkg_{project['id']}",
        ):
            timeline_for_export = build_timeline_plan(
                idea=project,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                transition_style=transition_style,
                music_path=music_path,
                music_volume=music_volume,
            )
            _, export_msg, export_dir = create_render_export_package(
                config=config,
                idea=project,
                timeline_plan=timeline_for_export,
                blocked_reason=diag_summary.plain_reason,
                probe_summary=diag_summary,
            )
            st.warning(export_msg)
            st.info(f"Export package ready in `{export_dir}` (`manifest.json`, `render.sh`, `render.bat`, `render_colab.py`).")
    with r5:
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

    export_folder = config.drafts_dir / f"idea_{project['id']}"
    if export_folder.exists() and (export_folder / "manifest.json").exists():
        with st.expander(f"Export Package Contents (`{export_folder}`)", expanded=False):
            st.caption(
                "Run `render.bat` (unrestricted Windows PC), `bash render.sh` (Linux/macOS/WSL2), "
                "or upload the folder to Google Colab and run `render_colab.py`."
            )
            st.code((export_folder / "manifest.json").read_text(encoding="utf-8"), language="json")
