"""Home screen: prioritized 'Needs your action' rows + 4-column board (Idea, In production, Ready, Published)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.validators import FOCUS_CATEGORIES, SCRIPT_FORMATS
from core.workflow_view import (
    HOME_BUCKETS,
    get_action_item_for_video,
    get_home_bucket,
    is_short_video,
    stage_to_workspace_step,
)
from services.project_service import create_topic_project, submit_for_approval
from ui.layout import render_empty_state, render_friendly_error


def _open_workspace(idea_id: int, step_key: str) -> None:
    """Jump straight into the 8-step Video Workspace at `step_key`."""
    st.session_state["selected_project_id"] = int(idea_id)
    st.session_state["workspace_step"] = step_key
    st.session_state["pending_nav_page"] = "Videos"
    st.session_state.pop("active_tool_page", None)
    st.rerun()


def _render_new_video_panel(config: AppConfig) -> None:
    with st.container(border=True):
        st.subheader("New video")
        with st.form("home_new_video_form", clear_on_submit=True):
            c1, c2, c3 = st.columns([2.2, 1.1, 1.1])
            with c1:
                title = st.text_input(
                    "Title or working idea *",
                    placeholder="e.g., 3 AI coding shortcuts that save 2 hours a day",
                )
            with c2:
                fmt = st.selectbox("Format", options=list(SCRIPT_FORMATS), index=0)
            with c3:
                category = st.selectbox("Category", options=list(FOCUS_CATEGORIES), index=0)

            with st.expander("Advanced options", expanded=False):
                audience = st.text_input(
                    "Audience",
                    value=db.get_preference(config.db_path, "default_target_audience", "Students and creators"),
                )
                notes = st.text_area(
                    "Notes / angle",
                    height=65,
                    placeholder="Key points you want covered...",
                )
                submit_for_topic_gate = st.checkbox(
                    "Send straight to Topic Approval",
                    value=False,
                )

            b1, b2, b3 = st.columns([1.4, 1.6, 2.5])
            with b1:
                create_clicked = st.form_submit_button("Create video", type="primary", use_container_width=True)
            with b2:
                ai_clicked = st.form_submit_button("AI Topic Finder", use_container_width=True)
            with b3:
                cancel_clicked = st.form_submit_button("Close", use_container_width=False)

        if cancel_clicked:
            st.session_state["show_new_video_box"] = False
            st.rerun()

        if ai_clicked:
            st.session_state["show_new_video_box"] = False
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
                st.session_state["show_new_video_box"] = False
                _open_workspace(idea_id, "Topic")
            else:
                render_friendly_error(
                    what_happened=msg or "Could not create the video.",
                    how_to_fix="Enter a clear video title (at least 3 characters) and click Create video again.",
                )


def _format_plain_action_text(act: dict[str, Any]) -> str:
    """Render concise plain-language colored status text matching Home mockup."""
    reason = str(act.get("reason") or "Needs your review")
    badge_kind = act.get("badge_kind", "warn")
    if badge_kind == "blocked":
        return f":red[{reason}]"
    return f":orange[{reason}]"


def _clean_cta_label(act: dict[str, Any]) -> str:
    label = str(act.get("cta_label") or "Open")
    if "approve" in label.lower() or "review" in label.lower():
        return "Review now"
    return label


def render(config: AppConfig) -> None:
    """Render the clean Home layout matching the video-first reference design."""
    h_left, h_right = st.columns([4.5, 1.1])
    with h_left:
        st.title("Home")
    with h_right:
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

    st.subheader("Needs your action")
    if not active_videos:
        render_empty_state(
            "No videos yet",
            "Click **+ New video** at the top right to create your first video.",
        )
    elif not action_rows:
        st.caption("Nothing waiting on you right now.")
    else:
        for vid, act in action_rows:
            with st.container(border=True):
                c_title, c_status, c_btn = st.columns([2.2, 3.0, 1.3], vertical_alignment="center")
                with c_title:
                    st.markdown(f"**{vid['title']}**")
                with c_status:
                    st.markdown(_format_plain_action_text(act))
                with c_btn:
                    if st.button(
                        _clean_cta_label(act),
                        type="primary",
                        use_container_width=True,
                        key=f"act_cta_{vid['id']}_{act['step_key']}",
                    ):
                        _open_workspace(int(vid["id"]), act["step_key"])

    # 2. ALL VIDEOS IN 4 STATUS COLUMNS
    av_left, av_right = st.columns([3.8, 1.7], vertical_alignment="bottom")
    with av_left:
        st.subheader("All videos")
    with av_right:
        search_q = st.text_input(
            "Filter videos",
            placeholder="Search title...",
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

    board_cols = st.columns(4)
    for col_idx, bucket_name in enumerate(HOME_BUCKETS):
        items = buckets[bucket_name]
        with board_cols[col_idx]:
            st.caption(f"{bucket_name} ({len(items)})")
            if not items:
                with st.container(border=True):
                    st.caption("Empty")
                continue
            for vid in items:
                idea_id = int(vid["id"])
                redo_steps = list(vid.get("redo_steps") or [])
                curr_step = redo_steps[0] if redo_steps else stage_to_workspace_step(str(vid.get("current_stage") or "Research"))
                with st.container(border=True):
                    st.markdown(f"**{vid['title']}**")
                    if redo_steps:
                        st.caption(f":orange[Needs redo: {redo_steps[0]}]")
                    elif is_short_video(vid):
                        st.caption("Short")
                    if st.button(
                        "Open video",
                        use_container_width=True,
                        key=f"board_open_{bucket_name}_{idea_id}",
                    ):
                        _open_workspace(idea_id, curr_step)

    if archived_videos:
        with st.expander(f"Archived ({len(archived_videos)})", expanded=False):
            for av in archived_videos:
                aid = int(av["id"])
                a1, a2 = st.columns([4, 1], vertical_alignment="center")
                with a1:
                    st.markdown(f"**#{aid} · {av['title']}** · `{av.get('current_stage', 'Research')}`")
                with a2:
                    if st.button("Restore", key=f"restore_{aid}", use_container_width=True):
                        db.restore_video_idea(config.db_path, aid)
                        st.session_state["flash_message"] = ("success", f"Restored video #{aid}: {av['title']}.")
                        st.rerun()
