"""Step 1: Topic — edit title/format/notes, run research, and handle Topic Approval."""

from __future__ import annotations

import json
from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.validators import FOCUS_CATEGORIES, SCRIPT_FORMATS
from services.orchestrator_service import run_automated_production_for_idea
from services.project_service import move_project_stage
from services.research_agent import run_topic_research
from services.topic_similarity_service import duplicate_warning, find_similar_topics
from services.youtube_market_service import describe_signals
from ui.pages.workspace._common import (
    advance_to_step,
    approve_topic_and_unlock_script,
    get_preferred_ai_provider_name,
    handle_step_error,
    invalidate_if_edited_after_approval,
    render_legacy_tool_shortcut,
    render_step_card_header,
    sync_step_draft,
)


def render(config: AppConfig, idea: dict[str, Any]) -> None:
    """Render compact Step 1: Topic inside the right workspace panel."""
    idea_id = int(idea["id"])
    drafts = dict((idea.get("step_drafts") or {}).get("Topic") or {})
    topic_ok, topic_req = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))

    with st.container(border=True):
        run_research_clicked = render_step_card_header(
            1,
            "Topic",
            "Confirm your topic and run quick AI research before writing.",
            cta_label="Run research",
            cta_key=f"ws_topic_research_{idea_id}",
        )

        col_l, col_r = st.columns([1.25, 1.35])
        with col_l:
            title_val = st.text_input(
                "Title",
                value=str(drafts.get("title") or idea.get("title") or ""),
                key=f"ws_topic_title_{idea_id}",
            )
            c1, c2 = st.columns(2)
            with c1:
                cat_list = list(FOCUS_CATEGORIES)
                cur_cat = str(drafts.get("category") or idea.get("category") or cat_list[0])
                cat_idx = cat_list.index(cur_cat) if cur_cat in cat_list else 0
                category_val = st.selectbox("Category", options=cat_list, index=cat_idx, key=f"ws_topic_cat_{idea_id}")
            with c2:
                fmt_list = list(SCRIPT_FORMATS)
                cur_fmt = str(drafts.get("target_format") or idea.get("target_format") or fmt_list[0])
                fmt_idx = fmt_list.index(cur_fmt) if cur_fmt in fmt_list else 0
                format_val = st.selectbox("Format", options=fmt_list, index=fmt_idx, key=f"ws_topic_fmt_{idea_id}")

            notes_val = st.text_area(
                "Angle / notes",
                value=str(drafts.get("notes") or idea.get("notes") or ""),
                height=74,
                key=f"ws_topic_notes_{idea_id}",
            )

            with st.expander("Advanced options", expanded=False):
                audience_val = st.text_input(
                    "Target audience",
                    value=str(drafts.get("target_audience") or idea.get("target_audience") or ""),
                    key=f"ws_topic_aud_{idea_id}",
                )
                niche_val = st.text_input(
                    "Niche tag",
                    value=str(drafts.get("niche") or idea.get("niche") or ""),
                    key=f"ws_topic_niche_{idea_id}",
                )
                reviewer_notes = st.text_input(
                    "Approval note",
                    value="",
                    placeholder="Optional note for audit trail",
                    key=f"ws_topic_revnote_{idea_id}",
                )
                if st.button("Auto-build to next gate", key=f"ws_topic_autobuild_{idea_id}"):
                    with st.spinner("Running automation up to next approval gate..."):
                        ok_a, msg_a = run_automated_production_for_idea(config, idea_id)
                    if ok_a:
                        st.session_state["flash_message"] = ("success", msg_a)
                        st.rerun()
                    st.warning(msg_a)
                render_legacy_tool_shortcut("Topic Research", f"topic_{idea_id}")

            saved = sync_step_draft(
                idea,
                config.db_path,
                "Topic",
                {
                    "title": title_val,
                    "category": category_val,
                    "target_format": format_val,
                    "notes": notes_val,
                    "target_audience": audience_val,
                    "niche": niche_val,
                },
            )
            if saved:
                st.caption(":green[Draft saved]")

            if run_research_clicked:
                with st.spinner("Researching topic angles..."):
                    try:
                        res_ideas = run_topic_research(
                            config,
                            seed_topic=title_val or idea["title"],
                            category=category_val,
                            audience_hint=audience_val or "Students and creators",
                            num_ideas=1,
                            provider_override=get_preferred_ai_provider_name(config),
                            target_format=format_val,
                            language=str(idea.get("content_language") or ""),
                            exclude_idea_id=idea_id,
                        )
                        if res_ideas.candidates:
                            cand = res_ideas.candidates[0]
                            db.update_video_idea_fields(
                                config.db_path,
                                idea_id,
                                competing_videos_summary=cand.competing_videos_summary,
                                search_interest_summary=cand.search_interest_summary,
                                claim_warnings="\n".join(cand.claim_warnings),
                                composite_score=cand.composite_score,
                                relevance_score=cand.relevance_score,
                                audience_interest_score=cand.audience_interest_score,
                                originality_score=cand.originality_score,
                                scoring_rationale=cand.scoring_rationale,
                                market_signals_json=json.dumps(cand.market_signals or {}, ensure_ascii=False),
                            )
                            st.session_state["flash_message"] = ("success", "Research updated for this topic.")
                            st.rerun()
                    except Exception as exc:  # noqa: BLE001
                        handle_step_error(
                            exc,
                            "Check AI provider settings or try again.",
                            retry_key=f"ws_topic_retry_{idea_id}",
                        )

            changed_committed = (
                title_val.strip() != str(idea.get("title") or "").strip()
                or notes_val.strip() != str(idea.get("notes") or "").strip()
                or format_val != str(idea.get("target_format") or format_val)
            )

            b1, b2 = st.columns([1.2, 1.3])
            with b1:
                save_only = st.button("Save changes", use_container_width=True, key=f"ws_topic_save_{idea_id}")
            with b2:
                approve_label = "Re-approve and continue" if (topic_ok and changed_committed) else (
                    "Approve and continue" if not topic_ok else "Continue to Script ->"
                )
                approve_clicked = st.button(
                    approve_label,
                    type="primary",
                    use_container_width=True,
                    key=f"ws_topic_approve_{idea_id}",
                )

            if save_only or approve_clicked:
                if len(title_val.strip()) < 3:
                    st.error("Title must be at least 3 characters.")
                else:
                    if changed_committed:
                        invalidate_if_edited_after_approval(
                            config.db_path,
                            idea,
                            "Topic Approval",
                            "Approved topic details edited",
                        )
                    db.update_video_idea_fields(
                        config.db_path,
                        idea_id,
                        title=title_val.strip(),
                        category=category_val,
                        target_format=format_val,
                        notes=notes_val.strip(),
                        target_audience=audience_val.strip(),
                        niche=niche_val.strip(),
                    )
                    if save_only:
                        st.session_state["flash_message"] = (
                            "warning" if changed_committed and topic_ok else "success",
                            "Topic saved."
                            + (" Downstream steps marked Needs redo until re-approved." if changed_committed and topic_ok else ""),
                        )
                        st.rerun()

                    if approve_clicked:
                        if topic_ok and not changed_committed:
                            db.clear_redo_step(config.db_path, idea_id, "Topic")
                            advance_to_step("Script")
                        else:
                            if idea.get("current_stage") == "Research":
                                move_project_stage(config.db_path, idea_id, "Topic Approval", config.ffmpeg_enabled)
                            ok_app, msg_app = approve_topic_and_unlock_script(config, idea_id, notes=reviewer_notes)
                            if ok_app:
                                advance_to_step("Script", flash=("success", f"Topic approved. {msg_app}"))
                            else:
                                st.error(msg_app)

        with col_r:
            with st.container(border=True):
                if topic_ok:
                    st.markdown(":green[**Topic Approval: Approved**]")
                elif topic_req and topic_req.get("decision") == "Pending":
                    st.markdown(":orange[**Topic Approval: Waiting for approval**]")
                else:
                    st.markdown("**Topic Approval: Pending**")

                score = idea.get("composite_score")
                st.metric("Research Score", f"{score}/10" if score is not None else "Not scored")
                similar = find_similar_topics(config.db_path, str(idea.get("title") or ""), exclude_id=idea_id)
                if similar:
                    (st.error if similar[0]["duplicate"] else st.warning)(duplicate_warning(similar))
                signals = idea.get("market_signals") or {}
                if signals.get("available"):
                    st.caption(f"**YouTube data ({signals.get('fetched_at', '')[:10]}):** {describe_signals(signals)}")
                if idea.get("search_interest_summary"):
                    st.caption(f"**Search interest:** {idea['search_interest_summary'][:240]}")
                if idea.get("competing_videos_summary"):
                    st.caption(f"**Competition:** {idea['competing_videos_summary'][:240]}")
                if idea.get("claim_warnings"):
                    st.warning(idea["claim_warnings"][:260])
                if not idea.get("search_interest_summary"):
                    st.caption("Click **Run research** above to fetch topic angles and competition notes.")
