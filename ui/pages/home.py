"""Home dashboard: prioritized 'Needs your action' queue, status tabs (Idea/In production/Ready/Published), New video & Archive."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.validators import FOCUS_CATEGORIES, SCRIPT_FORMATS
from core.workflow_view import (
    HOME_BUCKETS,
    WORKSPACE_STEPS,
    get_action_item_for_video,
    get_four_approval_checks,
    get_home_bucket,
    get_workspace_step_states,
    is_short_video,
    stage_to_workspace_step,
)
from services.project_service import create_topic_project, submit_for_approval
from ui.layout import badge_html, render_empty_state, render_friendly_error


def _open_legacy_page(idea_id: int, page_name: str) -> None:
    st.session_state["selected_project_id"] = int(idea_id)
    st.session_state["active_tool_page"] = page_name
    st.session_state["pending_nav_page"] = page_name
    st.rerun()


def _format_step_dots(db_path: Path, idea: dict[str, Any]) -> str:
    states = get_workspace_step_states(db_path, idea)
    symbol = {"done": "●", "current": "◉", "redo": "↻", "issue": "!", "locked": "○"}
    parts = [f"{symbol.get(s.status, '○')} {s.key}" for s in states]
    return " · ".join(parts)


def _format_approval_summary(db_path: Path, idea: dict[str, Any]) -> str:
    checks = get_four_approval_checks(db_path, idea)
    def _mark(ok: bool) -> str:
        return "✓" if ok else "○"
    return (
        f"Topic {_mark(checks['topic']['approved'])} · "
        f"Script {_mark(checks['script']['approved'])} · "
        f"Preview {_mark(checks['preview']['approved'])} · "
        f"Publish {_mark(checks['publishing']['approved'])}"
    )


def _render_new_video_panel(config: AppConfig) -> None:
    with st.container(border=True):
        st.subheader("Create a new video")
        st.caption("Save a new idea right here, or jump to AI topic research to discover ideas.")
        with st.form("home_new_video_form", clear_on_submit=True):
            c1, c2 = st.columns([2, 1])
            with c1:
                title = st.text_input(
                    "Video title or working idea *",
                    placeholder="e.g., 3 AI coding shortcuts that save 2 hours a day",
                )
            with c2:
                fmt = st.selectbox("Video format", options=list(SCRIPT_FORMATS), index=0)

            c3, c4 = st.columns(2)
            with c3:
                category = st.selectbox("Category", options=list(FOCUS_CATEGORIES), index=0)
            with c4:
                audience = st.text_input(
                    "Audience (optional)",
                    value=db.get_preference(config.db_path, "default_target_audience", "Students and creators"),
                )

            notes = st.text_area(
                "Angle or quick notes (optional)",
                height=75,
                placeholder="Key points you want this video to cover...",
            )
            submit_for_topic_gate = st.checkbox(
                "Send straight to Topic Approval after saving",
                value=True,
            )

            b1, b2 = st.columns([2, 1])
            with b1:
                create_clicked = st.form_submit_button("Create video", type="primary")
            with b2:
                ai_research_clicked = st.form_submit_button("Or use AI Topic Finder ->")

        if ai_research_clicked:
            st.session_state["show_new_video_box"] = False
            st.session_state["active_tool_page"] = "Topic Research"
            st.session_state["pending_nav_page"] = "Topic Research"
            st.rerun()

        if create_clicked:
            ok, msg, idea_id = create_topic_project(
                db_path=config.db_path,
                title=title,
                category=category,
                niche="",
                target_audience=audience,
                notes=notes,
                target_format=fmt,
            )
            if ok and idea_id is not None:
                if submit_for_topic_gate:
                    submit_for_approval(config.db_path, idea_id, "Topic Approval", config.ffmpeg_enabled)
                st.session_state["selected_project_id"] = idea_id
                st.session_state["show_new_video_box"] = False
                st.session_state["flash_message"] = ("success", f"Created video #{idea_id}: {title}")
                st.rerun()
            else:
                render_friendly_error(
                    what_happened=msg or "Could not save your new video.",
                    how_to_fix="Enter a clear video title (at least 3 characters) and try again.",
                )


def _render_video_card(config: AppConfig, idea: dict[str, Any], key_prefix: str) -> None:
    idea_id = int(idea["id"])
    curr_step = stage_to_workspace_step(str(idea.get("current_stage") or "Research"))
    step_meta = next((s for s in WORKSPACE_STEPS if s["key"] == curr_step), WORKSPACE_STEPS[0])
    target_page = step_meta["legacy_page"]
    fmt_badge = "Short (9:16)" if is_short_video(idea) else "Long-form"
    redo_steps = list(idea.get("redo_steps") or [])

    with st.container(border=True):
        top_l, top_r = st.columns([4, 1])
        with top_l:
            st.markdown(f"**#{idea_id} · {idea['title']}**")
            st.caption(f"{fmt_badge} · {idea.get('category', 'AI')} · Current step: **{step_meta['label']}**")
        with top_r:
            if redo_steps:
                st.markdown(badge_html("Needs redo", "warn"), unsafe_allow_html=True)
            else:
                st.markdown(badge_html(idea.get("stage_status", "In Progress"), "neutral"), unsafe_allow_html=True)

        st.caption(_format_approval_summary(config.db_path, idea))
        if redo_steps:
            st.warning(f"Edited earlier step — needs redo: **{', '.join(redo_steps)}**")

        confirm_key = f"confirm_archive_{key_prefix}_{idea_id}"
        c_open, c_arch = st.columns([3, 1])
        with c_open:
            if st.button(f"Open {step_meta['key']} step", type="primary", key=f"open_{key_prefix}_{idea_id}"):
                _open_legacy_page(idea_id, target_page)
        with c_arch:
            if st.button("Archive", key=f"arch_btn_{key_prefix}_{idea_id}"):
                st.session_state[confirm_key] = True

        if st.session_state.get(confirm_key):
            st.warning(f"Archive **#{idea_id} {idea['title']}**? Nothing is deleted permanently; you can restore it later.")
            y_col, n_col = st.columns(2)
            with y_col:
                if st.button("Yes, archive video", type="primary", key=f"arch_yes_{key_prefix}_{idea_id}"):
                    db.archive_video_idea(config.db_path, idea_id)
                    st.session_state.pop(confirm_key, None)
                    st.session_state["flash_message"] = ("success", f"Archived video #{idea_id}. You can restore it anytime below.")
                    st.rerun()
            with n_col:
                if st.button("Cancel", key=f"arch_no_{key_prefix}_{idea_id}"):
                    st.session_state.pop(confirm_key, None)
                    st.rerun()


def render(config: AppConfig) -> None:
    """Render the video-first Home screen: Needs your action -> 4 status groups -> Archive."""
    h_left, h_right = st.columns([4, 1])
    with h_left:
        st.title("Home")
        st.caption("See what needs your decision right now and where every video stands.")
    with h_right:
        st.write("")
        if st.button("+ New video", type="primary", use_container_width=True, key="home_new_video_toggle"):
            st.session_state["show_new_video_box"] = not st.session_state.get("show_new_video_box", False)

    if st.session_state.get("show_new_video_box"):
        _render_new_video_panel(config)

    all_videos = db.list_video_ideas(config.db_path, include_archived=True)
    active_videos = [v for v in all_videos if not v.get("is_archived")]
    archived_videos = [v for v in all_videos if v.get("is_archived")]

    # 1. NEEDS YOUR ACTION
    action_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for vid in active_videos:
        act = get_action_item_for_video(config.db_path, vid)
        if act is not None:
            action_rows.append((vid, act))
    action_rows.sort(key=lambda pair: (pair[1]["priority"], -int(pair[0]["id"])))

    st.subheader(f"Needs your action ({len(action_rows)})")
    if not active_videos:
        render_empty_state(
            "No videos yet",
            "Click **+ New video** at the top right to add your first video idea.",
        )
    elif not action_rows:
        st.success("All caught up — no approvals or fixes are waiting on you right now.")
    else:
        for vid, act in action_rows:
            with st.container(border=True):
                a_left, a_right = st.columns([4, 1])
                with a_left:
                    fmt_lbl = "Short" if is_short_video(vid) else "Long-form"
                    st.markdown(f"**#{vid['id']} · {vid['title']}** `{fmt_lbl}`")
                    st.markdown(f"{badge_html(act['reason'], act['badge_kind'])}", unsafe_allow_html=True)
                    st.caption(f"Steps: {_format_step_dots(config.db_path, vid)}")
                    st.caption(f"Approvals: {_format_approval_summary(config.db_path, vid)}")
                with a_right:
                    st.write("")
                    if st.button(
                        act["cta_label"],
                        type="primary",
                        use_container_width=True,
                        key=f"act_cta_{vid['id']}_{act['step_key']}",
                    ):
                        _open_legacy_page(vid["id"], act["legacy_page"])

    st.divider()

    # 2. ALL VIDEOS GROUPED BY STATUS
    st.subheader("All videos")
    search_q = st.text_input(
        "Search videos",
        placeholder="Filter by title or category...",
        label_visibility="collapsed",
        key="home_video_search",
    ).strip().lower()

    filtered_active = [
        v
        for v in active_videos
        if not search_q
        or search_q in str(v.get("title", "")).lower()
        or search_q in str(v.get("category", "")).lower()
    ]

    buckets: dict[str, list[dict[str, Any]]] = {b: [] for b in HOME_BUCKETS}
    for vid in filtered_active:
        buckets[get_home_bucket(config.db_path, vid)].append(vid)

    tab_labels = [f"{b} ({len(buckets[b])})" for b in HOME_BUCKETS]
    tabs = st.tabs(tab_labels)
    empty_hints = {
        "Idea": "Click **+ New video** above to create a new idea or run AI Topic Finder.",
        "In production": "Approve a topic in **Idea** to start script, voiceover, video, thumbnail & SEO.",
        "Ready": "Approve a video in **Approval** so it is ready to upload to YouTube.",
        "Published": "Once you upload a ready video to YouTube, it appears here with performance tracking.",
    }
    for idx, bucket_name in enumerate(HOME_BUCKETS):
        with tabs[idx]:
            items = buckets[bucket_name]
            if not items:
                render_empty_state(f"No videos in {bucket_name}", empty_hints[bucket_name])
            else:
                cols = st.columns(2)
                for c_idx, vid in enumerate(items):
                    with cols[c_idx % 2]:
                        _render_video_card(config, vid, key_prefix=f"tab_{bucket_name}")

    # 3. ARCHIVED VIDEOS (SOFT ARCHIVE WITH RESTORE)
    if archived_videos:
        st.divider()
        with st.expander(f"Archived videos ({len(archived_videos)})", expanded=False):
            st.caption("Archived videos are hidden from your active lists. Restore any video whenever you want it back.")
            for vid in archived_videos:
                ar_l, ar_r = st.columns([4, 1])
                with ar_l:
                    st.write(f"**#{vid['id']} · {vid['title']}** ({vid.get('category', 'AI')})")
                with ar_r:
                    if st.button("Restore", key=f"restore_vid_{vid['id']}"):
                        db.restore_video_idea(config.db_path, vid["id"])
                        st.session_state["flash_message"] = ("success", f"Restored video #{vid['id']}.")
                        st.rerun()
