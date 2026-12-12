"""Step 2: Script — AI draft generation, SQLite auto-save, edit-redo handling, and Script Approval."""

from __future__ import annotations

from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.languages import CONTENT_LANGUAGES, LANGUAGE_KEYS, language_for_idea
from core.validators import SCRIPT_FORMATS
from services.project_service import move_project_stage, save_script, submit_approval_decision, submit_for_approval
from services.script_agent import generate_hinglish_script, save_generated_script
from ui.pages.workspace._common import (
    render_production_busy_notice,
    advance_to_step,
    get_preferred_ai_provider_name,
    handle_step_error,
    invalidate_if_edited_after_approval,
    render_legacy_tool_shortcut,
    render_step_card_header,
    sync_step_draft,
)


def render(config: AppConfig, idea: dict[str, Any]) -> None:
    """Render compact Step 2: Script inside the right workspace panel."""
    idea_id = int(idea["id"])
    drafts = dict((idea.get("step_drafts") or {}).get("Script") or {})
    script_ok, script_req = db.has_stage_approval(config.db_path, idea_id, ("Script Approval",))
    topic_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))
    req_script_gate = db.get_preference(
        config.db_path,
        "hybrid_require_script_approval",
        "true" if config.hybrid_require_script_approval else "false",
    ).lower() in {"1", "true", "yes", "on"}

    busy = render_production_busy_notice(config, idea_id)

    with st.container(border=True):
        gen_clicked = render_step_card_header(
            2,
            "Script",
            "Write or generate the script, then continue to Voiceover.",
            cta_label="Generate script",
            cta_key=f"ws_script_gen_{idea_id}",
            cta_disabled=busy,
        )

        col_l, col_r = st.columns([1.5, 1.1])
        with col_l:
            fmt_list = list(SCRIPT_FORMATS)
            cur_fmt = str(drafts.get("format_type") or idea.get("script_format") or idea.get("target_format") or fmt_list[0])
            fmt_idx = fmt_list.index(cur_fmt) if cur_fmt in fmt_list else 0
            format_val = st.selectbox("Format", options=fmt_list, index=fmt_idx, key=f"ws_script_fmt_{idea_id}")
            lang_keys = list(LANGUAGE_KEYS)
            cur_lang = language_for_idea(idea).key
            lang_val = st.selectbox(
                "Language",
                options=lang_keys,
                index=lang_keys.index(cur_lang),
                format_func=lambda k: CONTENT_LANGUAGES[k].label,
                key=f"ws_script_lang_{idea_id}",
                help="Sets the script language, the suggested voice and the language YouTube is told.",
            )
            if lang_val != (idea.get("content_language") or ""):
                db.update_video_idea_fields(config.db_path, idea_id, content_language=lang_val)

            script_text = st.text_area(
                "Script text",
                value=str(drafts.get("content") if drafts.get("content") is not None else (idea.get("script_draft") or "")),
                height=210,
                placeholder="Write your opening hook and narration...",
                key=f"ws_script_body_{idea_id}",
            )

            with st.expander("Advanced options", expanded=False):
                script_title = st.text_input(
                    "Script heading",
                    value=str(drafts.get("title") or idea.get("script_title") or idea.get("title") or ""),
                    key=f"ws_script_title_{idea_id}",
                )
                tone_val = st.text_input(
                    "Tone / style",
                    value=str(drafts.get("tone") or "Simple, clear explanation, energetic, zero clickbait"),
                    key=f"ws_script_tone_{idea_id}",
                )
                extra_instr = st.text_input(
                    "Extra instructions for AI",
                    value="",
                    placeholder="Optional constraints or CTA notes",
                    key=f"ws_script_extra_{idea_id}",
                )
                render_legacy_tool_shortcut("Script Studio", f"script_{idea_id}")

            saved = sync_step_draft(
                idea,
                config.db_path,
                "Script",
                {
                    "format_type": format_val,
                    "content": script_text,
                    "title": script_title,
                    "tone": tone_val,
                },
            )
            if saved:
                st.caption(":green[Draft saved]")

            if gen_clicked and not busy:
                with st.spinner(f"Generating {lang_val} script..."):
                    try:
                        gen_res = generate_hinglish_script(
                            config=config,
                            idea=idea,
                            format_type=format_val,
                            tone=tone_val,
                            extra_instructions=extra_instr,
                            provider_override=get_preferred_ai_provider_name(config),
                            language=lang_val,
                        )
                        ok_g, msg_g = save_generated_script(config.db_path, idea_id, gen_res)
                        if ok_g:
                            invalidate_if_edited_after_approval(
                                config.db_path, idea, "Script Approval", "Generated new script"
                            )
                            db.save_step_draft(
                                config.db_path,
                                idea_id,
                                "Script",
                                {
                                    "format_type": gen_res.format_type,
                                    "content": gen_res.rendered_content,
                                    "title": gen_res.title,
                                    "tone": tone_val,
                                },
                            )
                            db.clear_redo_step(config.db_path, idea_id, "Script")
                            advance_to_step("Script", flash=("success", "Script generated and saved."))
                        else:
                            st.error(msg_g)
                    except Exception as exc:  # noqa: BLE001
                        handle_step_error(exc, "Check AI settings and try again.", retry_key=f"ws_script_retry_{idea_id}")

            b1, b2 = st.columns([1.05, 1.45])
            with b1:
                save_btn = st.button("Save script", use_container_width=True, key=f"ws_script_save_{idea_id}")
            with b2:
                app_lbl = "Approve script & continue" if (req_script_gate or not script_ok) else "Continue to Voiceover ->"
                app_btn = st.button(
                    app_lbl,
                    type="primary",
                    disabled=not bool(script_text.strip()),
                    use_container_width=True,
                    key=f"ws_script_approve_{idea_id}",
                )

            committed_changed = script_text.strip() != str(idea.get("script_draft") or "").strip()
            if save_btn:
                ok_s, msg_s = save_script(
                    config.db_path,
                    idea_id,
                    content=script_text,
                    title=script_title,
                    format_type=format_val,
                )
                if ok_s:
                    db.clear_redo_step(config.db_path, idea_id, "Script")
                    st.session_state["flash_message"] = ("success", msg_s)
                    st.rerun()
                else:
                    st.error(msg_s)

            if app_btn:
                if not topic_ok:
                    st.error("Approve Step 1 (Topic) first before approving the script.")
                else:
                    if committed_changed or not idea.get("script_draft"):
                        ok_s, msg_s = save_script(
                            config.db_path,
                            idea_id,
                            content=script_text,
                            title=script_title,
                            format_type=format_val,
                        )
                        if not ok_s:
                            st.error(msg_s)
                            return
                    ok_m, msg_m = move_project_stage(
                        config.db_path,
                        idea_id,
                        "Script Approval",
                        config.ffmpeg_enabled,
                        require_script_approval=True,
                    )
                    if not ok_m:
                        st.error(msg_m)
                        return
                    if not script_ok or committed_changed:
                        submit_for_approval(config.db_path, idea_id, "Script Approval", config.ffmpeg_enabled)
                        ok_a, msg_a = submit_approval_decision(
                            config.db_path,
                            idea_id,
                            "Script Approval",
                            "Approved",
                            "Approved in Video Workspace",
                            ffmpeg_enabled=config.ffmpeg_enabled,
                        )
                        if not ok_a:
                            st.error(msg_a)
                            return
                    db.clear_redo_step(config.db_path, idea_id, "Script")
                    advance_to_step("Voiceover", flash=("success", "Script approved — opening Voiceover."))

        with col_r:
            with st.container(border=True):
                if script_ok:
                    st.markdown(":green[**Script Approval: Approved**]")
                elif script_req and script_req.get("decision") == "Pending":
                    st.markdown(":orange[**Script Approval: Pending**]")
                else:
                    note = "Required before Voiceover" if req_script_gate else "Optional gate (recommended review)"
                    st.markdown(f"**Script Approval:** {note}")

                words = len(script_text.split())
                est_min = round(words / 135.0, 1) if words else 0.0
                m1, m2 = st.columns(2)
                m1.metric("Word count", words)
                m2.metric("Est. runtime", f"~{est_min} min")
                if idea.get("script_hook"):
                    st.caption(f"**Opening hook:** {idea['script_hook'][:220]}")
