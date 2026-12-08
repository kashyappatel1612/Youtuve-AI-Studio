"""Content Calendar page: target publish dates, weekly planning, and APScheduler jobs."""

from __future__ import annotations

from datetime import date

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.validators import FOCUS_CATEGORIES, SCRIPT_FORMATS
from services.orchestrator_service import (
    create_weekly_plan_slot,
    queue_weekly_plan_for_approval,
    run_automated_production_for_idea,
)
from services.project_service import update_schedule_date
from services.scheduler_service import (
    get_scheduler_status,
    run_job_immediately,
    start_scheduler,
    stop_scheduler,
)
from ui.layout import render_page_header, render_project_selector, render_table


def render(config: AppConfig) -> None:
    """Render Content Calendar, Weekly Content Planning, and APScheduler Automation."""
    render_page_header(
        title="Content Calendar",
        subtitle="Schedule target dates, plan weekly content, and manage APScheduler automation jobs.",
        status_label="Calendar & Automation",
        status_kind="ok",
    )

    tab_cal, tab_weekly, tab_sched = st.tabs(
        ["🗓️ Target Schedule", "📋 Weekly Content Planning", "⏱️ APScheduler Jobs"]
    )

    with tab_cal:
        projects = db.list_video_ideas(config.db_path)
        scheduled = [p for p in projects if p.get("scheduled_date")]
        scheduled.sort(key=lambda item: item["scheduled_date"])

        st.subheader("Scheduled Projects")
        if not scheduled:
            st.info("No scheduled dates assigned yet. Select a project below to set a target date.")
        else:
            render_table(
                [
                    {
                        "Target Date": p["scheduled_date"],
                        "ID": p["id"],
                        "Title": p["title"],
                        "Stage": p["current_stage"],
                        "Status": p["stage_status"],
                        "Privacy": p.get("intended_privacy", "private"),
                    }
                    for p in scheduled
                ]
            )

        st.subheader("Assign or Update Target Date")
        project = render_project_selector(projects, key_prefix="calendar")
        if project:
            current_date = date.today()
            if project.get("scheduled_date"):
                try:
                    current_date = date.fromisoformat(project["scheduled_date"])
                except ValueError:
                    current_date = date.today()

            with st.form("calendar_update_form"):
                new_date = st.date_input("Target Publish Date", value=current_date)
                clear_date = st.checkbox("Clear scheduled date")
                if st.form_submit_button("Save Schedule"):
                    value = None if clear_date else new_date.isoformat()
                    ok, msg = update_schedule_date(
                        db_path=config.db_path,
                        idea_id=project["id"],
                        scheduled_date=value,
                        stage_label=project["current_stage"],
                    )
                    if ok:
                        st.success(msg)
                        st.rerun()
                    else:
                        st.warning(msg)

    with tab_weekly:
        st.caption(
            "Plan weekly topics. Automated jobs queue items into **Topic Approval** and only produce "
            "items after human **Topic Approval** and **Script Approval**—never bypassing approval."
        )
        with st.form("weekly_plan_form", clear_on_submit=True):
            w1, w2, w3 = st.columns(3)
            with w1:
                week_date = st.date_input("Week Starting", value=date.today())
            with w2:
                w_cat = st.selectbox("Category", options=list(FOCUS_CATEGORIES))
            with w3:
                w_fmt = st.selectbox("Format", options=list(SCRIPT_FORMATS), index=1)

            w_seed = st.text_input("Topic Seed / Title *", placeholder="e.g., 5 Practical AI Tools for Students")
            w4, w5 = st.columns(2)
            with w4:
                w_priv = st.selectbox("Default Upload Privacy", options=["private", "unlisted", "public"], index=0)
            with w5:
                w_auto = st.checkbox("Auto-produce after Topic & Script approvals", value=True)
            w_notes = st.text_area("Planning Notes", height=70)

            if st.form_submit_button("Add to Weekly Plan", type="primary"):
                ok, msg, _ = create_weekly_plan_slot(
                    config=config,
                    week_start_date=week_date.isoformat(),
                    category=w_cat,
                    topic_seed=w_seed,
                    target_format=w_fmt,
                    intended_privacy=w_priv,
                    auto_produce=w_auto,
                    notes=w_notes,
                )
                st.success(msg) if ok else st.warning(msg)
                if ok:
                    st.rerun()

        plans = db.list_weekly_plans(config.db_path, limit=30)
        if not plans:
            st.info("No weekly content plans created yet.")
        else:
            for plan in plans:
                with st.container(border=True):
                    c_p1, c_p2, c_p3 = st.columns([3, 1, 1])
                    with c_p1:
                        st.markdown(f"**Plan #{plan['id']} — {plan['topic_seed']}**")
                        st.caption(
                            f"Week: {plan['week_start_date']} | {plan['category']} | {plan['target_format']} | "
                            f"Status: `{plan['status']}` | Linked Idea: `{plan['idea_id'] or 'None'}`"
                        )
                    with c_p2:
                        if not plan.get("idea_id"):
                            if st.button("Queue for Topic Approval", key=f"q_plan_{plan['id']}"):
                                ok, msg, _ = queue_weekly_plan_for_approval(config, plan["id"])
                                st.success(msg) if ok else st.error(msg)
                                if ok:
                                    st.rerun()
                    with c_p3:
                        if plan.get("idea_id"):
                            if st.button("Run Auto-Production", key=f"run_plan_{plan['id']}"):
                                try:
                                    ok, msg = run_automated_production_for_idea(config, plan["idea_id"])
                                    st.success(msg) if ok else st.warning(msg)
                                    if ok:
                                        st.rerun()
                                except StudioError as exc:
                                    st.error(str(exc))

    with tab_sched:
        sched_status = get_scheduler_status(config)
        st.metric("APScheduler Status", "Running" if sched_status["running"] else "Stopped")

        sc1, sc2 = st.columns(2)
        with sc1:
            if st.button("Start Background Scheduler", type="primary", disabled=sched_status["running"]):
                start_scheduler(config)
                st.success("APScheduler background scheduler started.")
                st.rerun()
        with sc2:
            if st.button("Stop Background Scheduler", disabled=not sched_status["running"]):
                stop_scheduler(config)
                st.info("APScheduler stopped.")
                st.rerun()

        st.markdown("**Configured Background Jobs**")
        render_table(
            [
                {
                    "Job ID": j["id"],
                    "Name": j["name"],
                    "Trigger": j["trigger"],
                    "Next Run": j["next_run"],
                }
                for j in sched_status["jobs"]
            ]
        )

        j1, j2, j3 = st.columns(3)
        with j1:
            if st.button("Run Weekly Planner Now", key="run_now_weekly"):
                st.info(run_job_immediately(config, "weekly_content_planner"))
        with j2:
            if st.button("Run Approved Production Now", key="run_now_prod"):
                st.info(run_job_immediately(config, "approved_production_runner"))
        with j3:
            if st.button("Run Analytics Sync Now", key="run_now_an"):
                st.info(run_job_immediately(config, "analytics_sync"))

        st.markdown("**Automation Job Audit Log**")
        job_logs = db.list_automation_job_logs(config.db_path, limit=20)
        render_table(
            [
                {
                    "Time (UTC)": jl["ran_at"],
                    "Job": jl["job_name"],
                    "Trigger": jl["trigger_source"],
                    "Status": jl["status"],
                    "Details": jl["details"],
                }
                for jl in job_logs
            ],
            empty_message="No automation jobs have run yet.",
        )
