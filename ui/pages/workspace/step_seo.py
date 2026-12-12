"""Step 6: SEO — generate grounded title/description/tags, confirm metadata preview, and advance."""

from __future__ import annotations

from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.workflow import get_stage_index
from core.workflow_view import is_short_video
from services.project_service import move_project_stage
from services.seo_service import (
    confirm_metadata_preview,
    generate_ai_seo_package,
    generate_local_seo_package,
    main_keyword_for_titles,
    rank_titles,
    save_seo_package,
    score_title,
    seo_extras,
)
from services.content_checks_service import check_hashtag_relevance
from services.shorts_optimizer_service import optimize_shorts_project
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
    """Render compact Step 6: SEO inside the right workspace panel."""
    idea_id = int(idea["id"])
    drafts = dict((idea.get("step_drafts") or {}).get("SEO") or {})

    with st.container(border=True):
        gen_clicked = render_step_card_header(
            6,
            "SEO",
            "Generate a clear title, description, tags, and confirm before review.",
            cta_label="Generate SEO",
            cta_key=f"ws_seo_gen_{idea_id}",
        )

        col_l, col_r = st.columns([1.45, 1.15])
        with col_l:
            seo_title = st.text_input(
                "YouTube title",
                value=str(drafts.get("seo_title") or idea.get("seo_title") or idea.get("title") or ""),
                key=f"ws_seo_title_{idea_id}",
            )
            title_options = list(idea.get("seo_title_options") or [])
            title_kw = main_keyword_for_titles([seo_title, *title_options], fallback=str(idea.get("category") or ""))
            t_score = score_title(seo_title, title_kw, is_short=is_short_video(idea))
            st.caption(f"Title score: **{t_score.score}/100** - " + "; ".join(t_score.reasons[:3]))
            seo_desc = st.text_area(
                "Description",
                value=str(drafts.get("seo_description") if drafts.get("seo_description") is not None else (idea.get("seo_description") or "")),
                height=140,
                key=f"ws_seo_desc_{idea_id}",
            )
            seo_tags = st.text_input(
                "Tags (comma-separated)",
                value=str(drafts.get("seo_tags") or idea.get("seo_tags") or ""),
                key=f"ws_seo_tags_{idea_id}",
            )
            seo_hashtags = st.text_input(
                "Hashtags (3-5, most important first; added to the description on upload)",
                value=str(drafts.get("seo_hashtags") or idea.get("seo_hashtags") or ""),
                key=f"ws_seo_hash_{idea_id}",
            )
            relevance = check_hashtag_relevance(
                seo_hashtags,
                " ".join([seo_title, str(idea.get("title") or ""), str(idea.get("category") or ""), seo_tags,
                          str(idea.get("script_draft") or "")[:6000]]),
            )
            if relevance.status != "PASS":
                st.caption(f":orange[{relevance.details}]")
            seo_keywords = st.text_input(
                "Keywords (main search phrase first)",
                value=str(drafts.get("seo_keywords") or idea.get("seo_keywords") or ""),
                key=f"ws_seo_kw_{idea_id}",
            )
            seo_pinned = st.text_area(
                "Pinned comment (post and pin it right after publishing)",
                value=str(drafts.get("seo_pinned_comment") or idea.get("seo_pinned_comment") or ""),
                height=70,
                key=f"ws_seo_pin_{idea_id}",
                help="A question that invites replies. Early comments and replies help a new video get shown.",
            )

            with st.expander("Advanced options", expanded=False):
                seo_chapters = st.text_area(
                    "Chapters",
                    value=str(drafts.get("seo_chapters") or idea.get("seo_chapters") or ""),
                    height=65,
                    key=f"ws_seo_chap_{idea_id}",
                )
                use_ai_seo = st.checkbox("Use AI provider for SEO generation", value=True, key=f"ws_seo_ai_{idea_id}")
                if is_short_video(idea) and st.button("Run Shorts SEO optimizer", key=f"ws_seo_shortopt_{idea_id}"):
                    opt = optimize_shorts_project(config, idea_id, allow_ai=use_ai_seo, save_to_db=True)
                    st.session_state["flash_message"] = ("success", f"Shorts readiness updated: {opt['total_score']}/100")
                    st.rerun()
                render_legacy_tool_shortcut("SEO Studio", f"seo_{idea_id}")

            if sync_step_draft(
                idea,
                config.db_path,
                "SEO",
                {
                    "seo_title": seo_title,
                    "seo_description": seo_desc,
                    "seo_tags": seo_tags,
                    "seo_hashtags": seo_hashtags,
                    "seo_chapters": seo_chapters,
                    "seo_keywords": seo_keywords,
                    "seo_pinned_comment": seo_pinned,
                },
            ):
                st.caption(":green[Draft saved]")

            if gen_clicked:
                with st.spinner("Building SEO metadata..."):
                    try:
                        if use_ai_seo:
                            pkg = generate_ai_seo_package(
                                config, idea, provider_override=get_preferred_ai_provider_name(config)
                            )
                        else:
                            pkg = generate_local_seo_package(idea)
                        save_seo_package(
                            config.db_path,
                            idea_id=idea_id,
                            seo_title=pkg.selected_title,
                            seo_description=pkg.description,
                            seo_tags=pkg.tags,
                            seo_hashtags=pkg.hashtags,
                            seo_chapters=pkg.chapters,
                            title_suggestions=pkg.title_suggestions,
                            **seo_extras(pkg),
                        )
                        db.save_step_draft(
                            config.db_path,
                            idea_id,
                            "SEO",
                            {
                                "seo_title": pkg.selected_title,
                                "seo_description": pkg.description,
                                "seo_tags": pkg.tags,
                                "seo_hashtags": pkg.hashtags,
                                "seo_chapters": pkg.chapters,
                                "seo_keywords": pkg.keywords,
                                "seo_pinned_comment": pkg.pinned_comment,
                            },
                        )
                        invalidate_if_edited_after_approval(
                            config.db_path, idea, "SEO", "Generated new SEO package"
                        )
                        db.clear_redo_step(config.db_path, idea_id, "SEO")
                        st.session_state["flash_message"] = ("success", "SEO package generated.")
                        st.rerun()
                    except Exception as exc:  # noqa: BLE001
                        handle_step_error(exc, "Check AI provider settings or turn off AI in Advanced options.", retry_key=f"ws_seo_retry_{idea_id}")

            b1, b2 = st.columns([1.0, 1.5])
            with b1:
                save_btn = st.button("Save SEO", use_container_width=True, key=f"ws_seo_save_{idea_id}")
            with b2:
                app_btn = st.button(
                    "Approve and continue",
                    type="primary",
                    use_container_width=True,
                    key=f"ws_seo_approve_{idea_id}",
                )

            if save_btn or app_btn:
                save_seo_package(
                    config.db_path,
                    idea_id=idea_id,
                    seo_title=seo_title,
                    seo_description=seo_desc,
                    seo_tags=seo_tags,
                    seo_hashtags=seo_hashtags,
                    seo_chapters=seo_chapters,
                    seo_keywords=seo_keywords,
                    seo_pinned_comment=seo_pinned,
                )
                invalidate_if_edited_after_approval(config.db_path, idea, "SEO", "SEO metadata updated")
                if save_btn:
                    st.session_state["flash_message"] = ("success", "SEO saved.")
                    st.rerun()
                ok_c, msg_c = confirm_metadata_preview(config.db_path, idea_id)
                if not ok_c:
                    st.error(msg_c)
                else:
                    if get_stage_index(idea["current_stage"]) < get_stage_index("Final Preview"):
                        ok_m, msg_m = move_project_stage(config.db_path, idea_id, "Final Preview", config.ffmpeg_enabled)
                        if not ok_m:
                            st.error(msg_m)
                            return
                    db.clear_redo_step(config.db_path, idea_id, "SEO")
                    advance_to_step("Approval", flash=("success", "SEO confirmed — opening Final Video Approval."))

        with col_r:
            with st.container(border=True):
                meta_ok = bool(idea.get("metadata_preview_approved"))
                st.markdown(":green[**Metadata preview: Confirmed**]" if meta_ok else "**Metadata preview: Pending**")
                thumb_txt = str(idea.get("seo_thumbnail_text") or "").strip()
                if thumb_txt:
                    st.caption(f"Thumbnail text idea: **{thumb_txt}** (used by default in the Thumbnail step)")
                ranked = rank_titles(title_options, keyword=title_kw, is_short=is_short_video(idea))
                suggestions = [ts.title for ts in ranked]
                if suggestions:
                    st.caption("Alternative title ideas (best score first):")
                    for idx, ts in enumerate(ranked[:3]):
                        alt = ts.title
                        if st.button(f"Use ({ts.score}): {alt[:55]}", key=f"ws_seo_alt_{idea_id}_{idx}", use_container_width=True):
                            db.update_video_idea_fields(config.db_path, idea_id, seo_title=alt)
                            db.save_step_draft(config.db_path, idea_id, "SEO", {**drafts, "seo_title": alt})
                            st.rerun()
                else:
                    st.caption("Click **Generate SEO** to get alternative title options, tags, and chapters.")
