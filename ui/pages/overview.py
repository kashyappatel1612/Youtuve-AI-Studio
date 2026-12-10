"""Overview dashboard page: notifications, 13-stage workflow, readiness & audit trail."""

from __future__ import annotations

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.workflow import APPROVAL_GATES, WORKFLOW_STAGES
from services.capability_service import get_ffmpeg_status, get_integration_statuses
from services.youtube_auth import get_auth_status
from ui.layout import render_page_header, render_table, render_workflow_strip


def render(config: AppConfig) -> None:
    """Render the Overview page with notifications, 13-stage tracker, and audit trail."""
    render_page_header(
        title="Overview",
        subtitle="Studio status, notifications, 13-stage workflow tracking, and complete audit trail.",
        status_label="Studio Active",
        status_kind="ok",
    )

    projects = db.list_video_ideas(config.db_path)
    pipeline_counts = db.get_pipeline_counts(config.db_path)
    pending_approvals = sum(
        1
        for p in projects
        if p["current_stage"] in APPROVAL_GATES and p["stage_status"] == "Pending Approval"
    )
    ffmpeg_status = get_ffmpeg_status(config)
    yt_auth = get_auth_status(config)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Video Ideas (SQLite)", len(projects))
    m2.metric("Pending Approvals", pending_approvals)
    m3.metric("Video Engine", ffmpeg_status.status_label)
    m4.metric("YouTube OAuth", "Connected" if yt_auth["authenticated"] else "Not Connected")

    if not ffmpeg_status.available and ffmpeg_status.probe_summary and ffmpeg_status.probe_summary.policy_blocked:
        st.warning(f"**Video Rendering Status:** {ffmpeg_status.details}")

    # Notifications panel
    unread_notifs = db.list_notifications(config.db_path, unread_only=True, limit=10)
    if unread_notifs:
        st.subheader(f"Notifications ({len(unread_notifs)} unread)")
        for notif in unread_notifs:
            msg_line = f"**{notif['title']}** — {notif['message']} ({notif['created_at']})"
            if notif["level"] == "success":
                st.success(msg_line)
            elif notif["level"] == "warning":
                st.warning(msg_line)
            else:
                st.info(msg_line)
        if st.button("Mark All Notifications Read", key="ov_mark_read"):
            db.mark_all_notifications_read(config.db_path)
            st.rerun()

    st.subheader("13-Stage Workflow Pipeline")
    active_stage = None
    active_id = st.session_state.get("selected_project_id")
    if active_id is not None:
        selected = next((p for p in projects if p["id"] == active_id), None)
        if selected:
            active_stage = selected["current_stage"]
            st.caption(
                f"Active project: **#{selected['id']} — {selected['title']}** | "
                f"Status: `{selected['stage_status']}` | Retries: `{selected.get('retry_count', 0)}`"
            )

    render_workflow_strip(active_stage, config.ffmpeg_enabled)

    col_left, col_right = st.columns(2)
    with col_left:
        st.subheader("Projects by Workflow Stage")
        stage_rows = [
            {"Stage": stage, "Projects": pipeline_counts.get(stage, 0)}
            for stage in WORKFLOW_STAGES
        ]
        render_table(stage_rows)

    with col_right:
        st.subheader("Integration & Policy Readiness")
        integrations = [
            {
                "Component": item.name,
                "Status": item.status_label,
                "Notes": item.details,
            }
            for item in get_integration_statuses(config)
        ]
        render_table(integrations)

    st.subheader("Audit Trail (Recent Activity)")
    recent = db.list_recent_activity(config.db_path, limit=15)
    if not recent:
        st.caption("No activity recorded yet. Start by creating a topic in **Topic Research** or **Content Calendar**.")
    else:
        activity_rows = [
            {
                "Time (UTC)": row["created_at"],
                "Project": row["project_title"],
                "Stage": row["stage"],
                "Action": row["action"],
                "Details": row["details"],
            }
            for row in recent
        ]
        render_table(activity_rows)
