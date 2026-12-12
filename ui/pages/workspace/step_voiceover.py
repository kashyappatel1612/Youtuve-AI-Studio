"""Step 3: Voiceover — Edge TTS MP3 + SRT generation, audio preview, and step advance."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from core.validators import safe_upload_name
from config.settings import AppConfig
from core import database as db
from services.project_service import move_project_stage
from core.languages import language_for_idea, recommended_voice
from services.tts_providers import CURATED_VOICES

TTS_RATES: tuple[str, ...] = ("-15%", "-10%", "-5%", "+0%", "+5%", "+10%", "+15%", "+20%")
from services.voiceover_service import generate_project_voiceover, import_and_transcribe_voiceover
from ui.pages.workspace._common import (
    render_production_busy_notice,
    advance_to_step,
    handle_step_error,
    invalidate_if_edited_after_approval,
    render_legacy_tool_shortcut,
    render_step_card_header,
    sync_step_draft,
)


def render(config: AppConfig, idea: dict[str, Any]) -> None:
    """Render compact Step 3: Voiceover inside the right workspace panel."""
    idea_id = int(idea["id"])
    drafts = dict((idea.get("step_drafts") or {}).get("Voiceover") or {})
    audio_path = Path(idea.get("voiceover_audio_path") or "") if idea.get("voiceover_audio_path") else None
    srt_path = Path(idea.get("voiceover_subtitle_path") or "") if idea.get("voiceover_subtitle_path") else None
    has_audio = bool(audio_path and audio_path.exists())

    busy = render_production_busy_notice(config, idea_id)

    with st.container(border=True):
        gen_clicked = render_step_card_header(
            3,
            "Voiceover",
            "Pick a voice and generate audio + subtitles.",
            cta_label="Generate voiceover",
            cta_key=f"ws_vo_gen_{idea_id}",
            cta_disabled=busy,
        )

        col_l, col_r = st.columns([1.2, 1.4])
        with col_l:
            voice_ids = [v.voice_id for v in CURATED_VOICES]
            voice_labels = {v.voice_id: v.display_name for v in CURATED_VOICES}
            video_lang = language_for_idea(idea)
            # Default to a voice that suits the video's language; a voice you picked yourself is kept.
            # idea["voiceover_voice"] is only real once a voiceover exists (otherwise it's a placeholder).
            used_voice = idea.get("voiceover_voice") if idea.get("voiceover_audio_path") else ""
            cur_voice = str(
                drafts.get("voice") or used_voice or recommended_voice(video_lang.key, config.tts_default_voice)
            )
            if cur_voice not in voice_ids:
                cur_voice = voice_ids[0]
            voice_val = st.selectbox(
                "Voice",
                options=voice_ids,
                index=voice_ids.index(cur_voice),
                format_func=lambda vid: voice_labels.get(vid, vid),
                key=f"ws_vo_voice_{idea_id}",
            )
            if voice_val not in video_lang.voices:
                st.caption(
                    f":orange[This video is in {video_lang.key}; "
                    f"{voice_labels.get(video_lang.voices[0], video_lang.voices[0])} usually sounds better.]"
                )

            rate_list = list(TTS_RATES)
            cur_rate = str(drafts.get("rate") or idea.get("voiceover_rate") or config.tts_default_rate)
            rate_idx = rate_list.index(cur_rate) if cur_rate in rate_list else rate_list.index("+0%") if "+0%" in rate_list else 0
            rate_val = st.selectbox("Speed", options=rate_list, index=rate_idx, key=f"ws_vo_rate_{idea_id}")

            with st.expander("Advanced options", expanded=False):
                pron_map = st.text_area(
                    "Pronunciation overrides (word=spoken)",
                    value=str(drafts.get("pronunciation") or ""),
                    height=60,
                    key=f"ws_vo_pron_{idea_id}",
                )
                uploaded_mp3 = st.file_uploader("Or import custom MP3", type=["mp3"], key=f"ws_vo_up_{idea_id}")
                if uploaded_mp3 is not None and st.button("Import MP3 & transcribe", key=f"ws_vo_imp_{idea_id}"):
                    tmp_mp3 = config.audio_dir / f"upload_{idea_id}_{safe_upload_name(uploaded_mp3.name)}"
                    tmp_mp3.parent.mkdir(parents=True, exist_ok=True)
                    tmp_mp3.write_bytes(uploaded_mp3.getbuffer())
                    ok_i, msg_i, _ = import_and_transcribe_voiceover(config, idea, tmp_mp3)
                    if ok_i:
                        invalidate_if_edited_after_approval(
                            config.db_path, idea, "Video Rendering", "Imported new voiceover audio"
                        )
                        db.clear_redo_step(config.db_path, idea_id, "Voiceover")
                        st.session_state["flash_message"] = ("success", msg_i)
                        st.rerun()
                    st.error(msg_i)
                render_legacy_tool_shortcut("Voiceover Studio", f"vo_{idea_id}")

            if sync_step_draft(idea, config.db_path, "Voiceover", {"voice": voice_val, "rate": rate_val, "pronunciation": pron_map}):
                st.caption(":green[Draft saved]")

            if gen_clicked and not busy:
                with st.spinner("Generating voiceover MP3 + SRT..."):
                    try:
                        ok_v, msg_v, _ = generate_project_voiceover(
                            config=config,
                            idea=idea,
                            voice_name=voice_val,
                            speech_rate=rate_val,
                            pronunciation_raw=pron_map,
                        )
                        if ok_v:
                            invalidate_if_edited_after_approval(
                                config.db_path, idea, "Video Rendering", "Regenerated voiceover audio"
                            )
                            db.clear_redo_step(config.db_path, idea_id, "Voiceover")
                            st.session_state["flash_message"] = ("success", msg_v)
                            st.rerun()
                        else:
                            st.error(msg_v)
                    except Exception as exc:  # noqa: BLE001
                        handle_step_error(exc, "Verify Edge TTS connectivity and script text.", retry_key=f"ws_vo_retry_{idea_id}")

            cont_clicked = st.button(
                "Continue to Video ->",
                type="primary",
                disabled=not has_audio,
                use_container_width=True,
                key=f"ws_vo_continue_{idea_id}",
            )
            if not has_audio:
                st.caption("Generate or import audio first.")
            if cont_clicked and has_audio:
                ok_m, msg_m = move_project_stage(config.db_path, idea_id, "Visuals", config.ffmpeg_enabled)
                if ok_m:
                    db.clear_redo_step(config.db_path, idea_id, "Voiceover")
                    advance_to_step("Video", flash=("success", "Voiceover ready — opening Video."))
                else:
                    st.error(msg_m)

        with col_r:
            with st.container(border=True):
                if has_audio and audio_path is not None:
                    st.caption(f"Duration: **{idea.get('voiceover_duration', 0):.1f}s** · `{audio_path.name}`")
                    st.audio(str(audio_path))
                    if srt_path and srt_path.exists():
                        st.code(srt_path.read_text(encoding="utf-8", errors="replace")[:700], language="text")
                else:
                    st.caption("Voiceover preview and captions appear here after generation.")
