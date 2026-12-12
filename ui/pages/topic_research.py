"""Topic Research page with AI Research Agent, source references, scoring, and editing."""

from __future__ import annotations

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.validators import FOCUS_CATEGORIES
from services.ai_providers import SUPPORTED_PROVIDERS, get_ai_provider
from services.project_service import (
    create_topic_project,
    submit_for_approval,
    update_topic_research_details,
)
from services.research_agent import (
    ResearchedTopicCandidate,
    ResearchRunResult,
    run_topic_research,
    save_researched_topic,
)
from services.topic_discovery_agent import discover_and_queue_topics
from services.topic_similarity_service import duplicate_warning
from services.youtube_market_service import QUOTA_UNITS_PER_TOPIC, youtube_research_available
from ui.layout import render_page_header, render_table


def _render_candidate_card(config: AppConfig, idx: int, cand: ResearchedTopicCandidate) -> None:
    """Display a generated research candidate with scores, claims, references, and Save button."""
    with st.container(border=True):
        c_head, c_score = st.columns([3, 1])
        with c_head:
            st.markdown(f"**{idx + 1}. {cand.title}**")
            st.caption(f"Category: `{cand.category}` | Audience: {cand.target_audience}")
        with c_score:
            st.metric("Composite Score", f"{cand.composite_score}/10")
            st.caption(f"Basis: {cand.score_basis} · {cand.target_format}")

        if cand.similar_topics:
            msg_dup = duplicate_warning(cand.similar_topics)
            (st.error if cand.similar_topics[0]["duplicate"] else st.warning)(msg_dup)

        sig = cand.market_signals or {}
        if sig.get("available") and sig.get("sample_size"):
            m1, m2, m3 = st.columns(3)
            m1.metric("YouTube demand", f"{sig['demand_score']}/10", help="Median views per day of the videos YouTube ranks for this title")
            m2.metric("Competition", f"{sig['competition_score']}/10", help="Share of top results from 1M+ subscriber channels and 1M+ view videos")
            m3.metric("Opportunity", f"{sig['opportunity_score']}/10")
            with st.expander("Top competing videos (measured)"):
                render_table(
                    [
                        {"Video": v["title"], "Channel": v["channel"], "Views": f"{v['views']:,}", "Published": v["published_at"][:10]}
                        for v in sig.get("top_videos", [])
                    ]
                )

        s1, s2, s3 = st.columns(3)
        s1.caption(f"Relevance: **{cand.relevance_score}/10**")
        s2.caption(f"Audience Interest: **{cand.audience_interest_score}/10**")
        s3.caption(f"Originality: **{cand.originality_score}/10**")

        if cand.angle_notes:
            st.write(f"**Angle & Notes:** {cand.angle_notes}")
        if cand.scoring_rationale:
            st.caption(f"Scoring rationale: {cand.scoring_rationale}")

        col_comp, col_search = st.columns(2)
        with col_comp:
            st.markdown("**Competing Videos Analysis**")
            st.caption(cand.competing_videos_summary or "No competing data fetched.")
        with col_search:
            st.markdown("**Search Interest Assessment**")
            st.caption(cand.search_interest_summary or "Qualitative check needed.")

        if cand.claim_warnings:
            st.warning(
                "**Potentially Misleading / Unsupported Claims to Verify:**\n"
                + "\n".join(f"- {w}" for w in cand.claim_warnings)
            )

        if cand.references:
            with st.expander(f"Saved References ({len(cand.references)})"):
                ref_rows = [
                    {
                        "Source": r["source_name"],
                        "Title": r["title"],
                        "URL": r["url"],
                        "Reliability": r["reliability_note"],
                    }
                    for r in cand.references
                ]
                render_table(ref_rows)

        if st.button("Save Topic & References to SQLite", type="primary", key=f"save_ai_cand_{idx}"):
            ok, msg, idea_id = save_researched_topic(config.db_path, cand)
            if ok:
                st.session_state["selected_project_id"] = idea_id
                st.session_state["flash_message"] = ("success", msg)
                st.rerun()
            else:
                st.error(msg)


def render(config: AppConfig) -> None:
    """Render AI Topic Research Agent, manual input, editing, and approval submission."""
    render_page_header(
        title="Topic Research",
        subtitle="AI-assisted topic discovery (Ollama default), reliable sources, claim checks, and scoring.",
        status_label=f"AI: {config.ai_provider.title()}",
        status_kind="ok",
    )

    default_niche = db.get_preference(config.db_path, "default_niche", "")
    default_audience = db.get_preference(
        config.db_path,
        "default_target_audience",
        "Indian tech-curious students, professionals, and creators",
    )

    tab_ai, tab_manual = st.tabs(["🤖 AI Research Agent", "✍️ Manual Topic Entry"])

    with tab_ai:
        st.caption(
            "Focuses on AI, Technology, Interesting Facts, Business, and Digital Skills. "
            "Uses real external source lookups (Wikipedia, Hacker News, DuckDuckGo, and optional YouTube API) "
            "and never invents statistics."
        )

        p_col1, p_col2, p_col3 = st.columns([1, 2, 1])
        with p_col1:
            default_idx = (
                SUPPORTED_PROVIDERS.index(config.ai_provider)
                if config.ai_provider in SUPPORTED_PROVIDERS
                else 0
            )
            selected_provider = st.selectbox(
                "AI Provider",
                options=list(SUPPORTED_PROVIDERS),
                index=default_idx,
                key="research_provider_select",
            )
        with p_col2:
            default_model = {
                "ollama": config.ollama_model,
                "openai": config.openai_model,
                "gemini": config.gemini_model,
            }.get(selected_provider, config.ollama_model)
            selected_model = st.text_input(
                "Model Name",
                value=default_model,
                key="research_model_input",
            )
        with p_col3:
            st.write("")
            st.write("")
            if st.button("Check Provider", key="research_check_provider"):
                provider = get_ai_provider(config, selected_provider, selected_model)
                ok_hc, msg_hc = provider.health_check()
                if ok_hc:
                    st.success(msg_hc)
                else:
                    st.warning(msg_hc)

        with st.form("ai_research_form"):
            r1, r2, r3 = st.columns([2, 1, 1])
            with r1:
                seed_topic = st.text_input(
                    "Topic / Keyword / Trend to Research *",
                    placeholder="e.g., AI Agents in Small Business, Local LLMs, UPI Digital Skills",
                )
            with r2:
                category = st.selectbox("Focus Category", options=list(FOCUS_CATEGORIES))
            with r3:
                num_ideas = st.number_input("Ideas to Generate", min_value=1, max_value=5, value=3, step=1)

            audience_hint = st.text_input("Target Audience Context", value=default_audience)
            f1, f2 = st.columns(2)
            with f1:
                research_format = st.selectbox(
                    "Target Format", options=["Long-form (5-10m)", "Shorts (30-60s)"], key="research_format"
                )
            with f2:
                yt_ok, yt_reason = youtube_research_available(config)
                use_yt = st.checkbox(
                    f"Score with real YouTube data (~{QUOTA_UNITS_PER_TOPIC} API quota units per topic)",
                    value=yt_ok,
                    disabled=not yt_ok,
                    help=yt_reason or "Measures views and competition of the videos YouTube ranks for each idea.",
                )
                if not yt_ok:
                    st.caption(yt_reason)
            run_clicked = st.form_submit_button("Run Research Agent", type="primary")

        if run_clicked:
            with st.spinner("Gathering verified sources and running AI Topic Research..."):
                try:
                    result = run_topic_research(
                        config=config,
                        seed_topic=seed_topic,
                        category=category,
                        audience_hint=audience_hint,
                        num_ideas=int(num_ideas),
                        provider_override=selected_provider,
                        model_override=selected_model,
                        target_format=research_format,
                        use_youtube_data=bool(use_yt),
                    )
                    st.session_state["last_research_result"] = result
                except StudioError as exc:
                    st.error(str(exc))

        last_result = st.session_state.get("last_research_result")
        if isinstance(last_result, ResearchRunResult):
            st.caption(
                f"Last run via `{last_result.provider_name}:{last_result.model_name}` "
                f"for **{last_result.query}** ({last_result.category}) — "
                f"{len(last_result.evidence.references)} external references fetched."
            )
            if last_result.evidence.warnings:
                with st.expander("Source Fetch Notes / Warnings"):
                    for warn in last_result.evidence.warnings:
                        st.caption(f"• {warn}")

            for idx, cand in enumerate(last_result.candidates):
                _render_candidate_card(config, idx, cand)

        with st.expander("⚡ Auto-Discover & Queue Topics for Approval (Hybrid Mode)", expanded=False):
            st.caption("Automatically discovers non-duplicate topics and sends them to Gate 1 (Topic Approval).")
            ad1, ad2, ad3 = st.columns(3)
            with ad1:
                ad_cat = st.selectbox("Category", options=list(FOCUS_CATEGORIES), key="ad_cat")
            with ad2:
                ad_fmt = st.selectbox("Target Format", options=["Shorts (30-60s)", "Long-form (5-10m)"], index=1, key="ad_fmt")
            with ad3:
                ad_cnt = st.number_input("Topics to Queue", min_value=1, max_value=5, value=2, step=1, key="ad_cnt")
            ad_seed = st.text_input("Optional Seed Keyword", value=default_niche, key="ad_seed")
            if st.button("Discover & Queue for Topic Approval", key="ad_run_btn"):
                with st.spinner("Discovering non-duplicate topics..."):
                    try:
                        created_ids = discover_and_queue_topics(
                            config=config,
                            seed_queries=[ad_seed] if ad_seed.strip() else None,
                            category=ad_cat,
                            target_format=ad_fmt,
                            max_topics=int(ad_cnt),
                        )
                        if created_ids:
                            st.success(f"Queued {len(created_ids)} topic(s) for Topic Approval: {created_ids}")
                            st.rerun()
                        else:
                            st.info("No new non-duplicate topics found for that query.")
                    except StudioError as exc:
                        st.error(str(exc))

    with tab_manual:
        st.subheader("Add Topic Manually")
        with st.form("create_topic_form", clear_on_submit=True):
            title = st.text_input(
                "Working Video Title *",
                placeholder="e.g., How Small Businesses Can Use AI Safely",
            )
            c1, c2, c3 = st.columns(3)
            with c1:
                manual_category = st.selectbox("Focus Category", options=list(FOCUS_CATEGORIES), key="manual_cat")
            with c2:
                niche = st.text_input("Sub-Niche / Tag", value=default_niche)
            with c3:
                target_audience = st.text_input("Target Audience", value=default_audience)

            use_schedule = st.checkbox("Set tentative publish date")
            scheduled_date_val = st.date_input("Tentative Publish Date") if use_schedule else None
            notes = st.text_area("Research Notes / Angle", height=110)

            submitted = st.form_submit_button("Save Topic to SQLite", type="primary")
            if submitted:
                scheduled_str = scheduled_date_val.isoformat() if scheduled_date_val else None
                ok, msg, project_id = create_topic_project(
                    db_path=config.db_path,
                    title=title,
                    category=manual_category,
                    niche=niche,
                    target_audience=target_audience,
                    notes=notes,
                    scheduled_date=scheduled_str,
                )
                if ok:
                    st.session_state["selected_project_id"] = project_id
                    st.session_state["flash_message"] = ("success", msg)
                    st.rerun()
                else:
                    st.warning(msg)

    st.divider()
    st.subheader("Saved Topics in Research Stage (Edit & Submit for Approval)")
    all_projects = db.list_video_ideas(config.db_path)
    research_projects = [p for p in all_projects if p["current_stage"] == "Research"]
    if not research_projects:
        st.info("No projects currently in **Topic Research**. Run the AI Research Agent or add a topic above.")

    for proj in research_projects:
        score_text = (
            f"Score: {proj['composite_score']}/10"
            if proj.get("composite_score") is not None
            else "Unscored"
        )
        with st.container(border=True):
            c_info, c_action = st.columns([3, 1])
            with c_info:
                st.markdown(f"**#{proj['id']} — {proj['title']}**")
                st.caption(
                    f"Category: `{proj.get('category', 'AI')}` | {score_text} | "
                    f"Audience: {proj['target_audience'] or 'Unset'} | Status: {proj['stage_status']}"
                )
            with c_action:
                if st.button("Submit for Topic Approval", type="primary", key=f"send_topic_approval_{proj['id']}"):
                    ok, msg = submit_for_approval(
                        config.db_path,
                        proj["id"],
                        "Topic Approval",
                        config.ffmpeg_enabled,
                    )
                    if ok:
                        st.session_state["selected_project_id"] = proj["id"]
                        st.session_state["flash_message"] = (
                            "success",
                            f"Project #{proj['id']} ('{proj['title']}') submitted for Topic Approval. Review it in Approval Center.",
                        )
                        st.rerun()
                    else:
                        st.error(msg)

            with st.expander("Edit Topic Research, Scores, Claims & References"):
                with st.form(f"edit_topic_form_{proj['id']}"):
                    e_title = st.text_input("Title", value=proj["title"], key=f"et_title_{proj['id']}")
                    ec1, ec2 = st.columns(2)
                    cat_options = list(FOCUS_CATEGORIES)
                    cat_idx = cat_options.index(proj["category"]) if proj.get("category") in cat_options else 0
                    with ec1:
                        e_cat = st.selectbox("Category", options=cat_options, index=cat_idx, key=f"et_cat_{proj['id']}")
                    with ec2:
                        e_aud = st.text_input("Target Audience", value=proj["target_audience"], key=f"et_aud_{proj['id']}")

                    e_notes = st.text_area("Research Notes / Angle", value=proj["notes"], height=90, key=f"et_notes_{proj['id']}")
                    e_comp = st.text_area(
                        "Competing Videos Summary",
                        value=proj.get("competing_videos_summary", ""),
                        height=70,
                        key=f"et_comp_{proj['id']}",
                    )
                    e_search = st.text_area(
                        "Search Interest Summary",
                        value=proj.get("search_interest_summary", ""),
                        height=70,
                        key=f"et_search_{proj['id']}",
                    )
                    e_claims = st.text_area(
                        "Potentially Misleading / Unsupported Claims",
                        value=proj.get("claim_warnings", ""),
                        height=70,
                        key=f"et_claims_{proj['id']}",
                    )

                    sc1, sc2, sc3 = st.columns(3)
                    with sc1:
                        e_rel = st.number_input(
                            "Relevance (0-10)",
                            min_value=0.0,
                            max_value=10.0,
                            value=float(proj["relevance_score"]) if proj.get("relevance_score") is not None else 7.0,
                            step=0.5,
                            key=f"et_rel_{proj['id']}",
                        )
                    with sc2:
                        e_int = st.number_input(
                            "Audience Interest (0-10)",
                            min_value=0.0,
                            max_value=10.0,
                            value=float(proj["audience_interest_score"]) if proj.get("audience_interest_score") is not None else 7.0,
                            step=0.5,
                            key=f"et_int_{proj['id']}",
                        )
                    with sc3:
                        e_orig = st.number_input(
                            "Originality (0-10)",
                            min_value=0.0,
                            max_value=10.0,
                            value=float(proj["originality_score"]) if proj.get("originality_score") is not None else 7.0,
                            step=0.5,
                            key=f"et_orig_{proj['id']}",
                        )

                    if st.form_submit_button("Save Topic Edits"):
                        ok_upd, msg_upd = update_topic_research_details(
                            db_path=config.db_path,
                            idea_id=proj["id"],
                            title=e_title,
                            category=e_cat,
                            target_audience=e_aud,
                            notes=e_notes,
                            competing_videos_summary=e_comp,
                            search_interest_summary=e_search,
                            claim_warnings=e_claims,
                            relevance_score=e_rel,
                            audience_interest_score=e_int,
                            originality_score=e_orig,
                        )
                        if ok_upd:
                            st.session_state["flash_message"] = ("success", msg_upd)
                            st.rerun()
                        else:
                            st.warning(msg_upd)

                refs = proj.get("research_references") or []
                if refs:
                    st.markdown("**Saved Research References**")
                    render_table(
                        [
                            {
                                "Source": r["source_name"],
                                "Title": r["title"],
                                "URL": r["url"],
                                "Reliability": r["reliability_note"],
                            }
                            for r in refs
                        ]
                    )

    # Surface existing projects in later stages that still need Topic Approval.
    unapproved_other: list[tuple[dict[str, object], str]] = []
    for proj in all_projects:
        if proj["current_stage"] == "Research":
            continue
        topic_ok, latest_topic = db.has_stage_approval(config.db_path, proj["id"], ("Topic Approval",))
        if not topic_ok:
            latest_dec = latest_topic["decision"] if latest_topic else "Not Submitted"
            unapproved_other.append((proj, latest_dec))

    if unapproved_other:
        st.divider()
        st.subheader("Existing Projects Needing Topic Approval")
        for proj, latest_dec in unapproved_other:
            with st.container(border=True):
                c1, c2 = st.columns([3, 1])
                with c1:
                    st.markdown(f"**#{proj['id']} — {proj['title']}**")
                    st.caption(
                        f"Current Stage: `{proj['current_stage']}` (`{proj['stage_status']}`) | "
                        f"Topic Approval Status: `{latest_dec}`"
                    )
                with c2:
                    if latest_dec == "Pending" or proj["current_stage"] == "Topic Approval":
                        if st.button("Open Approval Center", key=f"tr_open_ac_{proj['id']}"):
                            st.session_state["selected_project_id"] = proj["id"]
                            st.session_state["pending_nav_page"] = "Approval Center"
                            st.rerun()
                    else:
                        if st.button("Submit for Topic Approval", type="primary", key=f"send_topic_approval_{proj['id']}"):
                            ok, msg = submit_for_approval(
                                config.db_path,
                                proj["id"],
                                "Topic Approval",
                                config.ffmpeg_enabled,
                            )
                            if ok:
                                st.session_state["selected_project_id"] = proj["id"]
                                st.session_state["flash_message"] = (
                                    "success",
                                    f"Project #{proj['id']} ('{proj['title']}') submitted for Topic Approval. Review it in Approval Center.",
                                )
                                st.rerun()
                            else:
                                st.error(msg)
