"""Content Calendar page: target publish dates, weekly planning, and APScheduler jobs."""

from __future__ import annotations

from datetime import date

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.validators import FOCUS_CATEGORIES, SCRIPT_FORMATS
from services.job_queue_service import cancel_job, get_queue_summary, list_pipeline_jobs
from services.orchestrator_service import (
    create_weekly_plan_slot,
    queue_weekly_plan_for_approval,
    run_automated_production_for_idea,
)
from services.project_service import update_schedule_date
from services.publishing_scheduler_service import (
    CADENCE_TYPES,
    UPLOAD_MODES,
    WEEKDAY_CODES,
    cancel_scheduled_publish,
    create_schedule_rule,
    delete_schedule_rule,
    list_schedule_rules,
    list_scheduled_publishes,
    project_upcoming_slots,
    toggle_schedule_rule,
)
from services.scheduler_service import (
    get_scheduler_status,
    run_job_immediately,
    start_scheduler,
    stop_scheduler,
)
from ui.layout import render_page_header, render_project_selector, render_table
from worker.runner import run_worker_tick


def render(config: AppConfig) -> None:
    """Render Content Calendar, Weekly Content Planning, and APScheduler Automation."""
    render_page_header(
        title="Content Calendar",
        subtitle="Schedule target dates, plan weekly content, and manage APScheduler automation jobs.",
        status_label="Calendar & Automation",
        status_kind="ok",
    )

    tab_cal, tab_rules, tab_weekly, tab_pubq, tab_sched = st.tabs(
        [
            "🗓️ Target Schedule",
            "🔁 Custom Cadence Rules",
            "📋 Weekly Content Planning",
            "🚀 Scheduled Publish Queue",
            "⏱️ Worker & Job Queue",
        ]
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

    with tab_rules:
        st.caption(
            "Define fully customizable publishing frequencies, format mixes, timezones, and release modes."
        )
        with st.form("create_cadence_rule_form", clear_on_submit=True):
            r1, r2, r3 = st.columns(3)
            with r1:
                rule_name = st.text_input("Rule Name *", placeholder="e.g., Mon/Thu Tech & Daily Shorts")
            with r2:
                cadence_type = st.selectbox("Cadence Type", options=list(CADENCE_TYPES))
            with r3:
                pub_time = st.text_input("Publish Time (HH:MM 24h)", value="18:30")

            r4, r5, r6 = st.columns(3)
            with r4:
                days_sel = st.multiselect("Days of Week (for weekly)", options=list(WEEKDAY_CODES), default=["mon", "thu"])
            with r5:
                interval_days = st.number_input("Interval Days (for custom_interval)", min_value=1, max_value=30, value=3)
            with r6:
                tz_name = st.text_input("Timezone", value=config.default_timezone)

            r7, r8, r9 = st.columns(3)
            with r7:
                shorts_w = st.number_input("Shorts per Cycle", min_value=0, max_value=14, value=2)
                long_w = st.number_input("Long-form per Cycle", min_value=0, max_value=7, value=1)
            with r8:
                cats_sel = st.multiselect("Categories", options=list(FOCUS_CATEGORIES), default=["AI", "Technology"])
                lead_days = st.number_input("Lead Time (days)", min_value=0, max_value=30, value=3)
            with r9:
                def_priv = st.selectbox("Default Privacy", options=["private", "unlisted", "public"], index=0)
                up_mode = st.selectbox("Upload Mode", options=list(UPLOAD_MODES), index=0)

            if st.form_submit_button("Create Schedule Rule", type="primary"):
                try:
                    rid = create_schedule_rule(
                        db_path=config.db_path,
                        name=rule_name,
                        cadence_type=cadence_type,
                        days_of_week=days_sel,
                        interval_days=int(interval_days),
                        publish_time_local=pub_time,
                        timezone_name=tz_name,
                        format_mix={"Shorts (30-60s)": int(shorts_w), "Long-form (5-10m)": int(long_w)},
                        categories=cats_sel or ["AI"],
                        default_privacy=def_priv,
                        upload_mode=up_mode,
                        lead_time_days=int(lead_days),
                    )
                    st.success(f"Created schedule rule #{rid}.")
                    st.rerun()
                except StudioError as exc:
                    st.error(str(exc))

        rules = list_schedule_rules(config.db_path)
        if rules:
            for rule in rules:
                with st.container(border=True):
                    rc1, rc2, rc3 = st.columns([3, 1, 1])
                    with rc1:
                        st.markdown(f"**#{rule['id']} — {rule['name']}** (`{'Active' if rule['is_active'] else 'Paused'}`)")
                        st.caption(
                            f"Cadence: `{rule['cadence_type']}` | Time: `{rule['publish_time_local']} {rule['timezone']}` | "
                            f"Format Mix: `{rule['format_mix']}` | Mode: `{rule['upload_mode']}`"
                        )
                    with rc2:
                        lbl = "Pause" if rule["is_active"] else "Resume"
                        if st.button(lbl, key=f"rule_tog_{rule['id']}"):
                            toggle_schedule_rule(config.db_path, rule["id"], not rule["is_active"])
                            st.rerun()
                    with rc3:
                        if st.button("Delete", key=f"rule_del_{rule['id']}"):
                            delete_schedule_rule(config.db_path, rule["id"])
                            st.rerun()

            st.subheader("Projected Open Publishing Slots (Next 14 Days)")
            slots = project_upcoming_slots(config.db_path, horizon_days=14)
            render_table(
                [
                    {
                        "Rule": s["rule_name"],
                        "Local Time": s["local_time"],
                        "UTC Publish": s["target_publish_at_utc"],
                        "Format": s["target_format"],
                        "Category": s["category"],
                    }
                    for s in slots[:20]
                ],
                empty_message="No open slots projected.",
            )
        else:
            st.info("No custom cadence rules configured yet.")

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

    with tab_pubq:
        st.subheader("Post-Approval Scheduled Publishing Queue")
        st.caption("Only videos with an active approved Publishing Approval enter this release queue.")
        pub_q = list_scheduled_publishes(config.db_path, limit=30)
        render_table(
            [
                {
                    "ID": q["id"],
                    "Project": f"#{q['idea_id']} {q['project_title']}",
                    "Target (UTC)": q["target_publish_at_utc"],
                    "Mode": q["upload_mode"],
                    "Privacy": q["approved_privacy"],
                    "Status": q["status"],
                    "Retries": q["retry_count"],
                    "Error": q["last_error"][:80] if q["last_error"] else "—",
                }
                for q in pub_q
            ],
            empty_message="No scheduled publishes queued yet. Schedule one in Approval Center or YouTube Publishing.",
        )
        sched_items = [q for q in pub_q if q["status"] == "scheduled"]
        if sched_items:
            cancel_pick = st.selectbox(
                "Cancel Scheduled Release",
                options=[f"#{q['id']} — {q['project_title']} ({q['target_publish_at_utc']})" for q in sched_items],
                key="pubq_cancel_pick",
            )
            if st.button("Cancel Selected Release", key="pubq_cancel_btn"):
                qid = int(cancel_pick.split(" ", 1)[0].lstrip("#"))
                if cancel_scheduled_publish(config.db_path, qid):
                    st.success(f"Cancelled scheduled publish #{qid}.")
                    st.rerun()

    with tab_sched:
        hb = db.get_preference(config.db_path, "worker_last_heartbeat_utc", "Never")
        q_sum = get_queue_summary(config.db_path)
        w1, w2, w3, w4 = st.columns(4)
        w1.metric("Worker Heartbeat (UTC)", hb)
        w2.metric("Queued Jobs", q_sum.get("queued", 0))
        w3.metric("Running Jobs", q_sum.get("running", 0))
        w4.metric("Dead-Letter Jobs", q_sum.get("dead_letter", 0))

        if st.button("Run Worker Tick Now (Enqueue & Process)", type="primary", key="run_worker_tick_btn"):
            res_tick = run_worker_tick(config, "ui-manual-worker")
            st.success(f"Worker tick complete: {res_tick}")
            st.rerun()

        st.markdown("**Durable Pipeline Job Queue**")
        jobs_list = list_pipeline_jobs(config.db_path, limit=25)
        render_table(
            [
                {
                    "ID": j["id"],
                    "Type": j["job_type"],
                    "Idea": j["idea_id"] or "—",
                    "Status": j["status"],
                    "Attempt": f"{j['attempt']}/{j['max_attempts']}",
                    "Worker": j["locked_by"] or "—",
                    "Error": j["last_error"][:60] if j["last_error"] else "—",
                }
                for j in jobs_list
            ],
            empty_message="No background jobs enqueued yet.",
        )

        st.divider()
        sched_status = get_scheduler_status(config)
        st.metric("In-Process APScheduler Status", "Running" if sched_status["running"] else "Stopped")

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
