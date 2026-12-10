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
from services.job_queue_service import (
    claim_next_job,
    complete_job,
    enqueue_job,
    fail_job,
    reap_expired_jobs,
)
from services.orchestrator_service import (
    queue_weekly_plan_for_approval,
    run_automated_production_for_idea,
    run_automated_script_for_idea,
)
from services.project_service import _is_script_approval_required
from services.shorts_monitoring_service import run_post_publish_monitoring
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
    """Produce content plans/ideas that passed required upstream gates (never bypasses approval)."""
    plans = db.list_weekly_plans(config.db_path, limit=50)
    produced = 0
    scripted = 0
    skipped = 0
    failed = 0

    candidate_ids: set[int] = set()
    for plan in plans:
        if plan.get("auto_produce") and plan.get("idea_id") and plan["status"] not in {"Completed"}:
            candidate_ids.add(int(plan["idea_id"]))

    for idea in db.list_video_ideas(config.db_path):
        if idea["current_stage"] in {"Script", "Voiceover", "Visuals"} and idea["stage_status"] == "In Progress":
            candidate_ids.add(int(idea["id"]))

    need_script_gate = _is_script_approval_required(config.db_path)

    for idea_id in sorted(candidate_ids):
        topic_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))
        if not topic_ok:
            skipped += 1
            continue

        script_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Script Approval",))
        idea_obj = db.get_video_idea(config.db_path, idea_id)
        if need_script_gate and not script_ok:
            if idea_obj and not idea_obj.get("script_draft"):
                try:
                    ok_s, _ = run_automated_script_for_idea(config, idea_id, require_script_approval=True)
                    if ok_s:
                        scripted += 1
                        continue
                except StudioError as exc:
                    failed += 1
                    logger.warning("Automated script generation failed", extra={"context": {"idea_id": idea_id, "error": str(exc)}})
                    continue
            skipped += 1
            continue

        try:
            ok, msg = run_automated_production_for_idea(
                config, idea_id, require_script_approval=need_script_gate
            )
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

    summary = f"Produced: {produced}, Scripted (awaiting Script Approval): {scripted}, Skipped (awaiting approval): {skipped}, Failed: {failed}"
    db.log_automation_job(
        db_path=config.db_path,
        job_id="approved_production_runner",
        job_name="Approved Content Production",
        trigger_source=trigger_source,
        status="Success" if failed == 0 else "Partial",
        details=summary,
    )
    return summary


def enqueue_due_production_jobs(config: AppConfig) -> int:
    """Enqueue durable PipelineJob items for Topic-Approved projects ready for production."""
    need_script_gate = _is_script_approval_required(config.db_path)
    enqueued = 0
    for idea in db.list_video_ideas(config.db_path):
        idea_id = int(idea["id"])
        if idea["current_stage"] not in {"Script", "Voiceover", "Visuals"} or idea["stage_status"] != "In Progress":
            continue
        topic_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))
        if not topic_ok:
            continue
        script_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Script Approval",))
        if need_script_gate and not script_ok and idea.get("script_draft"):
            continue
        _, created = enqueue_job(
            db_path=config.db_path,
            job_type="production_pipeline",
            idea_id=idea_id,
            payload={"use_ai_for_seo": True},
            priority=40,
        )
        if created:
            enqueued += 1
    return enqueued


def execute_pipeline_job(config: AppConfig, job: dict[str, Any]) -> str:
    """Dispatch a claimed PipelineJob to the appropriate service handler."""
    jtype = job["job_type"]
    idea_id = job.get("idea_id")
    payload = job.get("payload") or {}

    if jtype == "production_pipeline":
        if idea_id is None:
            raise ValueError("production_pipeline job requires idea_id.")
        need_script_gate = _is_script_approval_required(config.db_path)
        topic_ok, _ = db.has_stage_approval(config.db_path, int(idea_id), ("Topic Approval",))
        if not topic_ok:
            return f"Skipped Project #{idea_id}: Topic Approval missing."
        script_ok, _ = db.has_stage_approval(config.db_path, int(idea_id), ("Script Approval",))
        idea = db.get_video_idea(config.db_path, int(idea_id))
        if need_script_gate and not script_ok:
            if idea and not idea.get("script_draft"):
                _, msg_s = run_automated_script_for_idea(config, int(idea_id), require_script_approval=True)
                return msg_s
            return f"Skipped Project #{idea_id}: Script Approval pending."
        ok, msg = run_automated_production_for_idea(
            config,
            int(idea_id),
            use_ai_for_seo=bool(payload.get("use_ai_for_seo", False)),
            require_script_approval=need_script_gate,
        )
        if not ok:
            raise StudioError(msg)
        return msg

    if jtype == "analytics_sync":
        return analytics_sync_job(config, trigger_source="worker")

    if jtype == "topic_discovery":
        from services.topic_discovery_agent import run_scheduled_topic_discovery

        return run_scheduled_topic_discovery(config, trigger_source="worker")

    if jtype == "publish_upload":
        from services.publishing_scheduler_service import process_single_scheduled_publish

        if idea_id is None:
            raise ValueError("publish_upload job requires idea_id.")
        return process_single_scheduled_publish(config, int(idea_id))

    raise ValueError(f"Unhandled job_type: {jtype}")


def process_queued_jobs(
    config: AppConfig,
    worker_id: str = "studio-worker",
    max_jobs: int = 5,
) -> dict[str, int]:
    """Reap expired leases, then claim and execute up to `max_jobs` queued jobs."""
    reap_expired_jobs(config.db_path)
    stats = {"completed": 0, "failed": 0}
    for _ in range(max(1, max_jobs)):
        job = claim_next_job(config.db_path, worker_id=worker_id)
        if job is None:
            break
        try:
            summary = execute_pipeline_job(config, job)
            complete_job(config.db_path, int(job["id"]), details=summary)
            stats["completed"] += 1
        except Exception as exc:  # noqa: BLE001
            fail_job(config.db_path, int(job["id"]), str(exc))
            stats["failed"] += 1
    return stats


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
        mon = run_post_publish_monitoring(config, trigger_source=trigger_source)
        msg = f"Synced {len(rows)} daily analytics row(s). {mon['message']}"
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


def shorts_monitoring_job(config: AppConfig, trigger_source: str = "scheduler") -> str:
    """Periodic 1h/3h/6h/24h/48h/7d Shorts snapshot collector (strictly read-only on YouTube videos)."""
    res = run_post_publish_monitoring(config, trigger_source=trigger_source)
    db.log_automation_job(
        db_path=config.db_path,
        job_id="shorts_monitoring",
        job_name="Shorts Performance Monitor (1h-7d)",
        trigger_source=trigger_source,
        status="Success" if res["ok"] else "Skipped / Partial",
        details=res["message"],
    )
    return res["message"]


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
    scheduler.add_job(
        shorts_monitoring_job,
        trigger=IntervalTrigger(minutes=30),
        args=[config, "scheduler"],
        id="shorts_monitoring",
        name="Shorts Performance Monitor (1h-7d)",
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
    if job_id == "shorts_monitoring":
        return shorts_monitoring_job(config, trigger_source="manual")
    raise ValueError(f"Unknown automation job: {job_id}")
