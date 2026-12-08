"""APScheduler background job orchestration with strict approval enforcement."""

from __future__ import annotations

import threading
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.logger import get_logger
from services.orchestrator_service import (
    queue_weekly_plan_for_approval,
    run_automated_production_for_idea,
)
from services.youtube_analytics_service import fetch_channel_analytics_report
from services.youtube_auth import get_auth_status

logger = get_logger("scheduler")

_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_INSTANCE: BackgroundScheduler | None = None


def weekly_content_planner_job(config: AppConfig, trigger_source: str = "scheduler") -> str:
    """Queue 'Planned' weekly content items for human Topic Approval (never bypasses approval)."""
    plans = db.list_weekly_plans(config.db_path, limit=50)
    queued = 0
    for plan in plans:
        if plan["status"] == "Planned" and not plan.get("idea_id"):
            ok, _, _ = queue_weekly_plan_for_approval(config, plan["id"])
            if ok:
                queued += 1

    msg = f"Queued {queued} weekly plan item(s) for Topic Approval."
    db.log_automation_job(
        db_path=config.db_path,
        job_id="weekly_content_planner",
        job_name="Weekly Content Planner",
        trigger_source=trigger_source,
        status="Success",
        details=msg,
    )
    logger.info("Weekly planner job finished", extra={"context": {"queued": queued}})
    return msg


def approved_production_runner_job(config: AppConfig, trigger_source: str = "scheduler") -> str:
    """Produce ONLY content plans/ideas that have both Topic Approval and Script Approval."""
    plans = db.list_weekly_plans(config.db_path, limit=50)
    produced = 0
    skipped = 0
    failed = 0

    candidate_ids: set[int] = set()
    for plan in plans:
        if plan.get("auto_produce") and plan.get("idea_id") and plan["status"] not in {"Completed"}:
            candidate_ids.add(int(plan["idea_id"]))

    for idea in db.list_video_ideas(config.db_path):
        if idea["current_stage"] in {"Script", "Voiceover", "Visuals"} and idea["stage_status"] == "In Progress":
            candidate_ids.add(int(idea["id"]))

    for idea_id in sorted(candidate_ids):
        topic_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))
        script_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Script Approval",))
        if not (topic_ok and script_ok):
            skipped += 1
            continue
        try:
            ok, msg = run_automated_production_for_idea(config, idea_id)
            if ok:
                produced += 1
                for p in plans:
                    if p.get("idea_id") == idea_id:
                        db.update_weekly_plan(config.db_path, p["id"], status="Ready for Approval")
            else:
                failed += 1
                logger.warning("Automated production returned False", extra={"context": {"idea_id": idea_id, "msg": msg}})
        except StudioError as exc:
            failed += 1
            logger.warning("Automated production failed", extra={"context": {"idea_id": idea_id, "error": str(exc)}})

    summary = f"Produced: {produced}, Skipped (awaiting approval): {skipped}, Failed: {failed}"
    db.log_automation_job(
        db_path=config.db_path,
        job_id="approved_production_runner",
        job_name="Approved Content Production",
        trigger_source=trigger_source,
        status="Success" if failed == 0 else "Partial",
        details=summary,
    )
    return summary


def analytics_sync_job(config: AppConfig, trigger_source: str = "scheduler") -> str:
    """Sync authorized YouTube Analytics reports if OAuth is connected."""
    if not get_auth_status(config)["authenticated"]:
        msg = "Skipped: YouTube OAuth not connected."
        db.log_automation_job(
            db_path=config.db_path,
            job_id="analytics_sync",
            job_name="YouTube Analytics Sync",
            trigger_source=trigger_source,
            status="Skipped (Not Connected)",
            details=msg,
        )
        return msg

    try:
        rows = fetch_channel_analytics_report(config)
        msg = f"Synced {len(rows)} daily analytics row(s)."
        db.log_automation_job(
            db_path=config.db_path,
            job_id="analytics_sync",
            job_name="YouTube Analytics Sync",
            trigger_source=trigger_source,
            status="Success",
            details=msg,
        )
        return msg
    except StudioError as exc:
        db.log_automation_job(
            db_path=config.db_path,
            job_id="analytics_sync",
            job_name="YouTube Analytics Sync",
            trigger_source=trigger_source,
            status="Failed",
            details=str(exc),
        )
        return f"Analytics sync failed: {exc}"


def get_scheduler(config: AppConfig, start_if_enabled: bool = False) -> BackgroundScheduler:
    """Return process-wide singleton APScheduler instance."""
    global _SCHEDULER_INSTANCE
    with _SCHEDULER_LOCK:
        if _SCHEDULER_INSTANCE is None:
            _SCHEDULER_INSTANCE = BackgroundScheduler(timezone="UTC")
            _configure_default_jobs(_SCHEDULER_INSTANCE, config)
            if start_if_enabled and config.automation_enabled and not _SCHEDULER_INSTANCE.running:
                _SCHEDULER_INSTANCE.start()
                logger.info("APScheduler background scheduler started")
        return _SCHEDULER_INSTANCE


def _configure_default_jobs(scheduler: BackgroundScheduler, config: AppConfig) -> None:
    scheduler.add_job(
        weekly_content_planner_job,
        trigger=CronTrigger(day_of_week=config.weekly_plan_day, hour=9, minute=0),
        args=[config, "scheduler"],
        id="weekly_content_planner",
        name="Weekly Content Planner",
        replace_existing=True,
    )
    scheduler.add_job(
        approved_production_runner_job,
        trigger=IntervalTrigger(minutes=config.production_poll_minutes),
        args=[config, "scheduler"],
        id="approved_production_runner",
        name="Approved Content Production",
        replace_existing=True,
    )
    scheduler.add_job(
        analytics_sync_job,
        trigger=IntervalTrigger(hours=12),
        args=[config, "scheduler"],
        id="analytics_sync",
        name="YouTube Analytics Sync",
        replace_existing=True,
    )


def get_scheduler_status(config: AppConfig) -> dict[str, Any]:
    """Return APScheduler running state and configured jobs without side effects."""
    sched = get_scheduler(config, start_if_enabled=False)
    jobs = []
    for job in sched.get_jobs():
        next_run = getattr(job, "next_run_time", None)
        jobs.append(
            {
                "id": job.id,
                "name": job.name,
                "trigger": str(job.trigger),
                "next_run": next_run.strftime("%Y-%m-%d %H:%M UTC") if next_run else "Paused",
            }
        )
    return {
        "running": bool(sched.running),
        "jobs": jobs,
    }


def start_scheduler(config: AppConfig) -> None:
    sched = get_scheduler(config, start_if_enabled=False)
    with _SCHEDULER_LOCK:
        _configure_default_jobs(sched, config)
        if not sched.running:
            sched.start()
            logger.info("APScheduler started via UI control")


def stop_scheduler(config: AppConfig) -> None:
    sched = get_scheduler(config, start_if_enabled=False)
    with _SCHEDULER_LOCK:
        if sched.running:
            sched.shutdown(wait=False)
            global _SCHEDULER_INSTANCE
            _SCHEDULER_INSTANCE = None
            logger.info("APScheduler stopped via UI control")


def run_job_immediately(config: AppConfig, job_id: str) -> str:
    """Execute one of the configured APScheduler jobs immediately."""
    if job_id == "weekly_content_planner":
        return weekly_content_planner_job(config, trigger_source="manual")
    if job_id == "approved_production_runner":
        return approved_production_runner_job(config, trigger_source="manual")
    if job_id == "analytics_sync":
        return analytics_sync_job(config, trigger_source="manual")
    raise ValueError(f"Unknown automation job: {job_id}")
