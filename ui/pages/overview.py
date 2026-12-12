"""Overview dashboard: real production progress, what's waiting for you, background jobs, errors and logs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.logger import redact_sensitive_text
from core.workflow import APPROVAL_GATES, WORKFLOW_STAGES, get_stage_index
from services.capability_service import get_ffmpeg_status, get_integration_statuses
from services.job_queue_service import get_queue_summary, list_pipeline_jobs
from services.youtube_auth import get_auth_status
from services.youtube_client import quota_blocked_until
from services.log_reader_service import read_recent_log_problems  # noqa: F401 (re-exported)
from ui.layout import render_page_header, render_table


def _progress(stage: str) -> float:
    try:
        return (get_stage_index(stage) + 1) / len(WORKFLOW_STAGES)
    except (ValueError, KeyError):
        return 0.0


def render(config: AppConfig) -> None:
    projects = db.list_video_ideas(config.db_path)
    waiting = [p for p in projects if p["current_stage"] in APPROVAL_GATES and p["stage_status"] == "Pending Approval"]
    problems = [p for p in projects if p["stage_status"] in {"Blocked", "Failed"} or p.get("last_error")]
    jobs = get_queue_summary(config.db_path)
    ffmpeg_status = get_ffmpeg_status(config)
    yt_auth = get_auth_status(config)

    render_page_header(
        title="Overview Dashboard",
        subtitle="Where every video is, what's waiting for you, background jobs, and recent errors. Everything here is read from the studio's own records.",
        status_label=f"{len(waiting)} waiting for you" if waiting else "Nothing waiting",
        status_kind="warn" if waiting else "ok",
    )

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Videos", len(projects))
    m2.metric("Waiting for your approval", len(waiting))
    m3.metric("Need attention", len(problems))
    m4.metric("Jobs running / queued", f"{jobs.get('running', 0)} / {jobs.get('queued', 0)}")
    m5.metric("Failed jobs", jobs.get("dead_letter", 0))

    s1, s2, s3 = st.columns(3)
    s1.caption(f"**Video engine:** {ffmpeg_status.status_label}")
    s2.caption(f"**YouTube:** {'connected' if yt_auth['authenticated'] else 'not connected'}")
    blocked_until = quota_blocked_until(config)
    s3.caption(
        f"**YouTube quota:** used up until {blocked_until.astimezone().strftime('%d %b %H:%M')}"
        if blocked_until else "**YouTube quota:** available"
    )

    unread = db.list_notifications(config.db_path, unread_only=True, limit=10)
    if unread:
        with st.expander(f"Notifications ({len(unread)} unread)", expanded=True):
            for n in unread:
                line = f"**{n['title']}** - {n['message']} ({n['created_at']})"
                {"success": st.success, "warning": st.warning}.get(n["level"], st.info)(line)
            if st.button("Mark all read", key="ov_mark_read"):
                db.mark_all_notifications_read(config.db_path)
                st.rerun()

    st.subheader("Production progress")
    if not projects:
        st.info("No videos yet. Open **Topic Research** or **Videos** to start one.")
    else:
        active = [p for p in projects if p["current_stage"] != WORKFLOW_STAGES[-1]] or projects
        for p in sorted(active, key=lambda x: str(x.get("updated_at") or ""), reverse=True)[:12]:
            c1, c2 = st.columns([3, 2])
            with c1:
                st.progress(_progress(p["current_stage"]),
                            text=f"#{p['id']} {str(p.get('seo_title') or p['title'])[:70]}")
            with c2:
                status = str(p["stage_status"])
                colour = "red" if status in {"Blocked", "Failed"} else "orange" if status == "Pending Approval" else "gray"
                st.caption(f"{p['current_stage']} · :{colour}[{status}]")
                if p.get("last_error"):
                    st.caption(f":red[{redact_sensitive_text(str(p['last_error']))[:160]}]")

    st.subheader("Background jobs")
    recent_jobs = list_pipeline_jobs(config.db_path, limit=12)
    if not recent_jobs:
        st.caption("No background jobs yet. They appear when production runs after a topic approval.")
    else:
        titles = {p["id"]: p["title"] for p in projects}
        render_table([
            {
                "Job": f"#{j['id']} {j['job_type']}",
                "Video": f"#{j['idea_id']} {str(titles.get(j['idea_id'], ''))[:40]}" if j.get("idea_id") else "-",
                "Status": j["status"],
                "Attempt": f"{j['attempt']}/{j['max_attempts']}",
                "Started (UTC)": j.get("started_at") or "-",
                "Error": redact_sensitive_text(str(j.get("last_error") or ""))[:160],
            }
            for j in recent_jobs
        ])

    st.subheader("Recent warnings and errors")
    log_rows = read_recent_log_problems(config.logs_dir)
    if not log_rows:
        st.caption("No warnings or errors in the studio log.")
    else:
        render_table(log_rows)

    c_left, c_right = st.columns(2)
    with c_left:
        with st.expander("Integrations", expanded=False):
            render_table([
                {"Component": i.name, "Status": i.status_label, "Notes": i.details}
                for i in get_integration_statuses(config)
            ])
    with c_right:
        with st.expander("Activity log", expanded=False):
            recent = db.list_recent_activity(config.db_path, limit=20)
            if not recent:
                st.caption("No activity yet.")
            else:
                render_table([
                    {"Time (UTC)": r["created_at"], "Video": r["project_title"], "Stage": r["stage"],
                     "Action": r["action"], "Details": redact_sensitive_text(str(r["details"] or ""))[:160]}
                    for r in recent
                ])
