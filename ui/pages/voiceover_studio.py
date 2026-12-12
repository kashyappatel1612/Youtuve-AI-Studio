"""Voiceover Studio page with configurable TTS (Edge TTS default), MP3 + SRT generation."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from core.validators import safe_upload_name
from config.settings import AppConfig
from core import database as db
from services.project_service import move_project_stage, save_voiceover_notes
from services.tts_providers import (
    CURATED_VOICES,
    SUPPORTED_TTS_PROVIDERS,
    extract_spoken_narration,
)
from services.voiceover_service import generate_project_voiceover, import_and_transcribe_voiceover
from ui.layout import render_page_header, render_project_selector


def _format_pronunciation_lines(pron_map: dict[str, str]) -> str:
    if not pron_map:
        return "SQLite = Sequel Lite\nAPI = A P I"
    return "\n".join(f"{k} = {v}" for k, v in pron_map.items())


def render(config: AppConfig) -> None:
    """Render Voiceover Studio with Hindi/English Edge TTS, speed, pronunciation, MP3 & SRT."""
    render_page_header(
        title="Voiceover Studio",
        subtitle="Configurable TTS interface (Edge TTS default) generating MP3 audio and SRT subtitles.",
        status_label=f"TTS: {config.tts_provider}",
        status_kind="ok",
    )

    projects = db.list_video_ideas(config.db_path)
    project = render_project_selector(projects, key_prefix="voiceover")
    if not project:
        return

    audio_path_str = (project.get("voiceover_audio_path") or "").strip()
    srt_path_str = (project.get("voiceover_subtitle_path") or "").strip()
    audio_ready = bool(
        audio_path_str and Path(audio_path_str).exists() and Path(audio_path_str).stat().st_size > 0
    )
    srt_ready = bool(
        srt_path_str and Path(srt_path_str).exists() and Path(srt_path_str).stat().st_size > 0
    )
    topic_ok, _ = db.has_stage_approval(config.db_path, project["id"], ("Topic Approval",))
    script_ok, _ = db.has_stage_approval(config.db_path, project["id"], ("Script Approval",))

    st.caption(
        f"Stage: `{project['current_stage']}` (`{project['stage_status']}`) | "
        f"Topic Approval: `{'Approved' if topic_ok else 'Pending'}` | "
        f"Script Approval: `{'Approved' if script_ok else 'Pending'}` | "
        f"MP3: `{Path(audio_path_str).name if audio_ready else 'Missing'}` | "
        f"SRT: `{Path(srt_path_str).name if srt_ready else 'Missing'}`"
    )
    if not (topic_ok and script_ok):
        missing_gate = "Topic Approval" if not topic_ok else "Script Approval"
        st.warning(
            f"`{missing_gate}` is required in **Approval Center** before advancing to **Visuals**."
        )
        if st.button(f"Submit for {missing_gate}", key=f"vo_send_gate_{project['id']}"):
            ok_g, msg_g = move_project_stage(
                config.db_path, project["id"], missing_gate, config.ffmpeg_enabled
            )
            if ok_g:
                st.session_state["selected_project_id"] = project["id"]
                st.session_state["flash_message"] = (
                    "success",
                    f"{msg_g} Approve '{missing_gate}' in Approval Center to continue.",
                )
                st.session_state["pending_nav_page"] = "Approval Center"
                st.rerun()
            else:
                st.error(msg_g)

    st.caption(
        "Supports Hindi and English neural voices via Edge TTS, speech speed adjustments, "
        "custom pronunciation mappings, MP3 export (`content/audio/`), and SRT subtitles (`content/subtitles/`)."
    )

    st.subheader("Import MP3 & Create Timed Subtitles")
    st.caption("Upload an existing narration MP3. The app transcribes it into SRT timestamps for the visual-video pipeline.")
    import_col, language_col, action_col = st.columns([2, 1, 1])
    with import_col:
        imported_mp3 = st.file_uploader(
            "Narration MP3", type=["mp3"], key=f"vo_import_mp3_{project['id']}"
        )
    with language_col:
        transcript_language = st.selectbox(
            "Spoken Language", options=["Auto detect", "English", "Hindi"], key=f"vo_import_lang_{project['id']}"
        )
    with action_col:
        st.write("")
        st.write("")
        if st.button("Import & Transcribe", type="primary", key=f"vo_import_transcribe_{project['id']}"):
            if imported_mp3 is None:
                st.error("Choose an MP3 file first.")
            else:
                temp_path = config.audio_dir / f".upload_{project['id']}_{safe_upload_name(imported_mp3.name)}"
                temp_path.parent.mkdir(parents=True, exist_ok=True)
                temp_path.write_bytes(imported_mp3.getvalue())
                language_code = {"Auto detect": "", "English": "en", "Hindi": "hi"}[transcript_language]
                with st.spinner("Transcribing MP3 and creating timed SRT subtitles..."):
                    ok, msg, _ = import_and_transcribe_voiceover(
                        config, project, temp_path, language=language_code
                    )
                temp_path.unlink(missing_ok=True)
                if ok:
                    st.session_state["flash_message"] = ("success", msg)
                    st.rerun()
                else:
                    st.error(msg)

    c1, c2, c3 = st.columns(3)
    with c1:
        prov_idx = (
            SUPPORTED_TTS_PROVIDERS.index(config.tts_provider)
            if config.tts_provider in SUPPORTED_TTS_PROVIDERS
            else 0
        )
        selected_provider = st.selectbox(
            "TTS Provider",
            options=list(SUPPORTED_TTS_PROVIDERS),
            index=prov_idx,
            key=f"vo_provider_{project['id']}",
        )
    with c2:
        lang_filter = st.selectbox(
            "Language Filter",
            options=["All", "en-IN", "hi-IN", "en-US"],
            key=f"vo_lang_{project['id']}",
        )
    with c3:
        voices = [
            v
            for v in CURATED_VOICES
            if lang_filter == "All" or v.language == lang_filter
        ]
        voice_labels = [f"{v.voice_id} — {v.display_name}" for v in voices]
        saved_voice = project.get("voiceover_voice", config.tts_default_voice)
        default_v_idx = 0
        for idx, v in enumerate(voices):
            if v.voice_id == saved_voice:
                default_v_idx = idx
                break
        chosen_voice_label = st.selectbox(
            "Voice Selection",
            options=voice_labels,
            index=default_v_idx,
            key=f"vo_voice_{project['id']}",
        )
        chosen_voice = chosen_voice_label.split(" — ", 1)[0]

    s1, s2 = st.columns(2)
    with s1:
        saved_rate_str = project.get("voiceover_rate", "+0%").replace("%", "").replace("+", "")
        try:
            saved_rate_int = int(saved_rate_str)
        except ValueError:
            saved_rate_int = 0
        rate_pct = st.slider(
            "Speech Speed Adjustment (%)",
            min_value=-40,
            max_value=40,
            value=max(-40, min(40, saved_rate_int)),
            step=5,
            key=f"vo_rate_{project['id']}",
        )
        rate_str = f"{rate_pct:+d}%"
    with s2:
        pitch_hz = st.slider(
            "Pitch Adjustment (Hz)",
            min_value=-10,
            max_value=10,
            value=0,
            step=2,
            key=f"vo_pitch_{project['id']}",
        )
        pitch_str = f"{pitch_hz:+d}Hz"

    default_spoken = extract_spoken_narration(
        project.get("script_draft", ""),
        scenes=project.get("script_scenes"),
    )
    narration_text = st.text_area(
        "Spoken Narration Text (extracted from script — editable before TTS)",
        value=default_spoken,
        height=180,
        placeholder="Draft or generate a script in Script Studio, or paste Hinglish/Hindi/English narration here...",
        key=f"vo_narration_{project['id']}",
    )

    pronunciation_raw = st.text_area(
        "Pronunciation Adjustments (one per line: Term = Spoken Form)",
        value=_format_pronunciation_lines(project.get("voiceover_pronunciation_map") or {}),
        height=95,
        key=f"vo_pron_{project['id']}",
    )

    voiceover_notes = st.text_area(
        "Voiceover Direction Notes",
        value=project.get("voiceover_notes", ""),
        height=85,
        placeholder="Pacing, emphasis, or pause reminders...",
        key=f"vo_notes_{project['id']}",
    )

    b1, b2, b3 = st.columns(3)
    with b1:
        if st.button("Generate MP3 + SRT Voiceover", type="primary", key=f"tts_gen_{project['id']}"):
            with st.spinner(f"Synthesizing audio and SRT via {selected_provider} ({chosen_voice})..."):
                ok, msg, _ = generate_project_voiceover(
                    config=config,
                    idea=project,
                    voice_name=chosen_voice,
                    speech_rate=rate_str,
                    pitch=pitch_str,
                    pronunciation_raw=pronunciation_raw,
                    direction_notes=voiceover_notes,
                    narration_override=narration_text,
                    provider_override=selected_provider,
                )
            if ok:
                st.session_state["flash_message"] = ("success", msg)
                st.rerun()
            else:
                st.error(msg)
    with b2:
        if st.button("Save Direction Notes Only", key=f"save_vo_{project['id']}"):
            ok, msg = save_voiceover_notes(
                db_path=config.db_path,
                idea_id=project["id"],
                direction_notes=voiceover_notes,
            )
            if ok:
                st.success(msg)
            else:
                st.warning(msg)
    with b3:
        if st.button("Advance to Visuals", key=f"next_video_{project['id']}"):
            ok, msg = move_project_stage(
                config.db_path,
                project["id"],
                "Visuals",
                config.ffmpeg_enabled,
            )
            if ok:
                st.session_state["selected_project_id"] = project["id"]
                st.session_state.pop("video_project_select", None)
                st.session_state["flash_message"] = (
                    "success",
                    f"{msg} Loaded Project #{project['id']} in Video Production with MP3 and SRT.",
                )
                st.session_state["pending_nav_page"] = "Video Production"
                st.rerun()
            else:
                st.error(msg)

    if project["current_stage"] == "Visuals" and audio_ready and srt_ready and topic_ok and script_ok:
        if st.button("Open Video Production", key=f"vo_open_vp_{project['id']}"):
            st.session_state["selected_project_id"] = project["id"]
            st.session_state.pop("video_project_select", None)
            st.session_state["pending_nav_page"] = "Video Production"
            st.rerun()

    if audio_path_str or srt_path_str:
        st.divider()
        st.subheader("Generated Voiceover Artifacts")
        st.caption(
            f"Status: `{project.get('voiceover_status', 'Pending')}` | "
            f"Voice: `{project.get('voiceover_voice', '')}` | "
            f"Rate: `{project.get('voiceover_rate', '+0%')}` | "
            f"Est. Duration: `{project.get('voiceover_duration') or 0}s`"
        )
        if audio_path_str and Path(audio_path_str).exists():
            st.audio(audio_path_str, format="audio/mp3")
            st.caption(f"MP3 saved: `{audio_path_str}`")
        if srt_path_str and Path(srt_path_str).exists():
            with st.expander(f"Preview SRT Subtitles ({Path(srt_path_str).name})"):
                st.code(Path(srt_path_str).read_text(encoding="utf-8", errors="replace"), language="text")
            st.caption(f"SRT saved: `{srt_path_str}`")
