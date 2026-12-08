"""Script Studio page with AI Hinglish Script Agent (Shorts & Long-form) and editing."""

from __future__ import annotations

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.validators import SCRIPT_FORMATS
from services.ai_providers import SUPPORTED_PROVIDERS
from services.project_service import move_project_stage, save_script
from services.script_agent import generate_hinglish_script, save_generated_script
from ui.layout import render_page_header, render_project_selector, render_table


def render(config: AppConfig) -> None:
    """Render Script Studio with Hinglish AI script generation, structured scenes, and editing."""
    render_page_header(
        title="Script Studio",
        subtitle="Generate original Hinglish scripts (Shorts 30-60s or Long-form 5-10m), edit, and submit for approval.",
        status_label=f"AI: {config.ai_provider.title()}",
        status_kind="ok",
    )

    projects = db.list_video_ideas(config.db_path)
    project = render_project_selector(projects, key_prefix="script")
    if not project:
        return

    with st.expander("Topic Research Context & Claim Guardrails", expanded=False):
        st.write(f"**Category:** {project.get('category', 'AI')} | **Stage:** {project['current_stage']}")
        if project.get("notes"):
            st.write(f"**Research Notes:** {project['notes']}")
        if project.get("claim_warnings"):
            st.warning(f"**Claims to Verify / Avoid:**\n{project['claim_warnings']}")
        refs = project.get("research_references") or []
        st.caption(f"Saved references attached to this topic: {len(refs)}")

    with st.expander("🤖 Generate Original Hinglish Script (AI Script Agent)", expanded=True):
        st.caption(
            "Writes original Hindi + English (Hinglish) scripts with engaging openings, "
            "scene-by-scene narration, suggested visuals, editing instructions, conclusion, and natural CTA."
        )
        with st.form(f"ai_script_form_{project['id']}"):
            c1, c2, c3 = st.columns(3)
            with c1:
                current_fmt = project.get("script_format", "Long-form (5-10m)")
                fmt_idx = SCRIPT_FORMATS.index(current_fmt) if current_fmt in SCRIPT_FORMATS else 1
                format_type = st.selectbox("Script Format", options=list(SCRIPT_FORMATS), index=fmt_idx)
            with c2:
                prov_idx = (
                    SUPPORTED_PROVIDERS.index(config.ai_provider)
                    if config.ai_provider in SUPPORTED_PROVIDERS
                    else 0
                )
                selected_provider = st.selectbox("AI Provider", options=list(SUPPORTED_PROVIDERS), index=prov_idx)
            with c3:
                default_model = {
                    "ollama": config.ollama_model,
                    "openai": config.openai_model,
                    "gemini": config.gemini_model,
                }.get(selected_provider, config.ollama_model)
                selected_model = st.text_input("Model Name", value=default_model)

            tone = st.text_input(
                "Tone & Style",
                value="Conversational Hinglish, clear explanations, energetic, zero clickbait",
            )
            extra_instructions = st.text_area(
                "Extra Creator Instructions (optional)",
                height=70,
                placeholder="e.g., Include a relatable Indian college/startup example in Scene 2...",
            )
            gen_clicked = st.form_submit_button("Generate Hinglish Script", type="primary")

        if gen_clicked:
            with st.spinner(f"Generating {format_type} Hinglish script via {selected_provider}..."):
                try:
                    result = generate_hinglish_script(
                        config=config,
                        idea=project,
                        format_type=format_type,
                        tone=tone,
                        extra_instructions=extra_instructions,
                        provider_override=selected_provider,
                        model_override=selected_model,
                    )
                    ok_save, msg_save = save_generated_script(config.db_path, project["id"], result)
                    if ok_save:
                        st.success(msg_save)
                        st.rerun()
                    else:
                        st.error(msg_save)
                except StudioError as exc:
                    st.error(str(exc))

    scenes = project.get("script_scenes") or []
    if scenes:
        with st.expander(f"Structured Scene Breakdown ({len(scenes)} scenes)", expanded=False):
            if project.get("script_hook"):
                st.markdown(f"**Engaging Opening / Hook:** {project['script_hook']}")
            render_table(
                [
                    {
                        "Scene": s.get("scene_number", idx + 1),
                        "Time": s.get("time_range", "—"),
                        "Narration (Hinglish)": s.get("narration", ""),
                        "Suggested Visuals": s.get("visuals", ""),
                        "Editing Instructions": s.get("editing_instructions", ""),
                    }
                    for idx, s in enumerate(scenes)
                ]
            )
            if project.get("script_conclusion"):
                st.markdown(f"**Conclusion:** {project['script_conclusion']}")
            if project.get("script_cta"):
                st.markdown(f"**Natural CTA:** {project['script_cta']}")

    st.subheader("Editable Master Script")
    edit_fmt_idx = (
        SCRIPT_FORMATS.index(project.get("script_format", "Long-form (5-10m)"))
        if project.get("script_format") in SCRIPT_FORMATS
        else 1
    )
    chosen_edit_format = st.selectbox(
        "Format Label",
        options=list(SCRIPT_FORMATS),
        index=edit_fmt_idx,
        key=f"edit_fmt_{project['id']}",
    )

    draft_text = st.text_area(
        "Master Hinglish Script (fully editable before approval)",
        value=project.get("script_draft", ""),
        height=340,
        placeholder="Generate a script above or write your Hinglish hook, scene-by-scene narration, visuals, editing notes, conclusion, and CTA here...",
        key=f"script_draft_input_{project['id']}",
    )

    words = len(draft_text.split()) if draft_text.strip() else 0
    est_minutes = round(words / 140.0, 1) if words else 0.0
    st.caption(
        f"Word count: **{words}** | Estimated spoken duration (~140 wpm): **{est_minutes} min** | "
        f"Last generator: `{project.get('script_provider', 'manual')}`"
    )

    col_save, col_submit = st.columns(2)
    with col_save:
        if st.button("Save Script Edits", type="primary", key=f"save_script_{project['id']}"):
            ok, msg = save_script(
                db_path=config.db_path,
                idea_id=project["id"],
                content=draft_text,
                title=project["title"],
                format_type=chosen_edit_format,
            )
            if ok:
                st.success(msg)
            else:
                st.warning(msg)

    with col_submit:
        if st.button("Save & Send to Script Approval", key=f"submit_script_{project['id']}"):
            ok_save, msg_save = save_script(
                db_path=config.db_path,
                idea_id=project["id"],
                content=draft_text,
                title=project["title"],
                format_type=chosen_edit_format,
            )
            if not ok_save:
                st.warning(msg_save)
                return
            ok, msg = move_project_stage(
                config.db_path,
                project["id"],
                "Script Approval",
                config.ffmpeg_enabled,
            )
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)
