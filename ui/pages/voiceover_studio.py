"""Voiceover Studio page with configurable TTS (Edge TTS default), MP3 + SRT generation."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from config.settings import AppConfig
from core import database as db
from services.project_service import move_project_stage, save_voiceover_notes
from services.tts_providers import (
    CURATED_VOICES,
    SUPPORTED_TTS_PROVIDERS,
    extract_spoken_narration,
)
from services.voiceover_service import generate_project_voiceover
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

    st.caption(
        "Supports Hindi and English neural voices via Edge TTS, speech speed adjustments, "
        "custom pronunciation mappings, MP3 export (`content/audio/`), and SRT subtitles (`content/subtitles/`)."
    )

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
                st.success(msg)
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
                st.info(msg)
                st.rerun()
            else:
                st.error(msg)

    audio_path_str = project.get("voiceover_audio_path", "")
    srt_path_str = project.get("voiceover_subtitle_path", "")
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
