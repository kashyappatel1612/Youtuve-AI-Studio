"""APScheduler background job orchestration with strict approval enforcement."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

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
    renew_job_lease,
)
from services.api_health_service import (
    API_FIX_HINTS,
    clear_api_block,
    get_api_block,
    is_permanent_api_error,
    mark_api_blocked,
)
from services.maintenance_service import run_daily_maintenance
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

# A standalone worker that wrote a heartbeat within this window is treated as alive, and the
# in-app scheduler leaves job processing to it so two processes never render at the same time.
WORKER_ALIVE_WINDOW_SECONDS = 180
JOB_LEASE_SECONDS = 600
LEASE_RENEW_INTERVAL_SECONDS = 120
IN_APP_WORKER_ID = "in-app-scheduler"

_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_INSTANCE: BackgroundScheduler | None = None
_SCHEDULER_CONFIG: AppConfig | None = None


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
    if queued == 0 and trigger_source == "worker":
        # The standalone worker calls this every tick (default 10s); logging an empty run each
        # time floods automation_job_logs, so only record worker runs that actually queued work.
        return msg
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


def is_standalone_worker_alive(config: AppConfig, window_seconds: int = WORKER_ALIVE_WINDOW_SECONDS) -> bool:
    """Return True when `python -m worker.runner` recorded a heartbeat recently."""
    raw = db.get_preference(config.db_path, "worker_last_heartbeat_utc", "")
    if not raw:
        return False
    try:
        beat = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return (datetime.now(timezone.utc) - beat).total_seconds() <= window_seconds


def approved_production_runner_job(config: AppConfig, trigger_source: str = "scheduler") -> str:
    """Queue approved production work, then process it through the same leased job queue.

    Production never runs outside the queue, so the in-app scheduler and the standalone worker
    can't produce the same video twice. When a standalone worker is alive, this job only queues
    work and leaves processing to the worker (keeps heavy rendering out of the Streamlit process).
    """
    if config.automation_mode == "paused":
        msg = "Skipped: automation is paused (AUTOMATION_MODE=paused)."
        db.log_automation_job(
            db_path=config.db_path,
            job_id="approved_production_runner",
            job_name="Approved Content Production",
            trigger_source=trigger_source,
            status="Skipped (Paused)",
            details=msg,
        )
        return msg

    run_daily_maintenance(config)
    enqueued = enqueue_due_production_jobs(config)
    if is_standalone_worker_alive(config):
        summary = f"Queued {enqueued} production job(s); the standalone worker will process them."
        status = "Success"
    else:
        stats = process_queued_jobs(config, worker_id=IN_APP_WORKER_ID, max_jobs=1)
        summary = (
            f"Queued {enqueued} production job(s); processed in-app: "
            f"{stats['completed']} completed, {stats['failed']} failed."
        )
        status = "Success" if stats["failed"] == 0 else "Partial"

    db.log_automation_job(
        db_path=config.db_path,
        job_id="approved_production_runner",
        job_name="Approved Content Production",
        trigger_source=trigger_source,
        status=status,
        details=summary,
    )
    return summary


def enqueue_due_production_jobs(config: AppConfig) -> int:
    """Enqueue durable PipelineJob items for Topic-Approved projects ready for production.

    AUTOMATION_MODE=manual only produces weekly-plan items you marked "auto produce";
    AUTOMATION_MODE=paused enqueues nothing.
    """
    if config.automation_mode == "paused":
        return 0
    need_script_gate = _is_script_approval_required(config.db_path)
    auto_plan_ids = {
        int(plan["idea_id"])
        for plan in db.list_weekly_plans(config.db_path, limit=50)
        if plan.get("auto_produce") and plan.get("idea_id") and plan.get("status") not in {"Completed"}
    }
    enqueued = 0
    for idea in db.list_video_ideas(config.db_path):
        idea_id = int(idea["id"])
        if idea["current_stage"] not in {"Script", "Voiceover", "Visuals"} or idea["stage_status"] != "In Progress":
            continue
        if config.automation_mode == "manual" and idea_id not in auto_plan_ids:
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


def queue_production_after_topic_approval(config: AppConfig, idea_id: int) -> tuple[bool, str]:
    """Queue the automatic production pipeline right after Topic Approval and start it promptly.

    AUTOMATION_MODE=paused/manual: nothing is queued (manual means you produce videos step by step).
    The job runs in the standalone worker if one is alive, else in the in-app scheduler; production
    always stops at Final Video Approval and never publishes on its own.
    """
    if config.automation_mode in {"paused", "manual"}:
        return False, (
            f"Automation is '{config.automation_mode}', so production was not started automatically. "
            "Continue step by step in the Videos workspace, or set AUTOMATION_MODE=hybrid."
        )
    job_id, created = enqueue_job(
        db_path=config.db_path,
        job_type="production_pipeline",
        idea_id=int(idea_id),
        payload={"use_ai_for_seo": True},
        priority=30,
    )
    if not created:
        return True, f"Production for Project #{idea_id} is already queued or running (job #{job_id})."
    if is_standalone_worker_alive(config):
        return True, f"Production queued (job #{job_id}); the background worker will start it within seconds."
    sched = _SCHEDULER_INSTANCE
    if sched is not None and sched.running:
        job = sched.get_job("approved_production_runner")
        if job is not None:
            job.modify(next_run_time=datetime.now(timezone.utc))
            return True, f"Production queued (job #{job_id}) and starting now in the app."
    return True, (
        f"Production queued (job #{job_id}), but no worker is running. Start it with "
        "`python -m worker.runner`, or set AUTOMATION_ENABLED=true and restart the app."
    )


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
        for plan in db.list_weekly_plans(config.db_path, limit=50):
            if plan.get("idea_id") == int(idea_id) and plan.get("status") != "Completed":
                db.update_weekly_plan(config.db_path, plan["id"], status="Ready for Approval")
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
        job = claim_next_job(config.db_path, worker_id=worker_id, lease_seconds=JOB_LEASE_SECONDS)
        if job is None:
            break
        job_id = int(job["id"])
        try:
            with _keep_lease_alive(config, job_id, worker_id):
                summary = execute_pipeline_job(config, job)
            complete_job(config.db_path, job_id, details=summary, worker_id=worker_id)
            stats["completed"] += 1
        except Exception as exc:  # noqa: BLE001
            logger.exception("Pipeline job failed", extra={"context": {"job_id": job_id, "job_type": job.get("job_type")}})
            fail_job(config.db_path, job_id, str(exc), worker_id=worker_id)
            stats["failed"] += 1
    return stats


@contextmanager
def _keep_lease_alive(config: AppConfig, job_id: int, worker_id: str) -> Iterator[None]:
    """Renew a running job's lease in the background so long renders/uploads are never reaped mid-run."""
    stop = threading.Event()

    def _renew_loop() -> None:
        while not stop.wait(LEASE_RENEW_INTERVAL_SECONDS):
            try:
                if not renew_job_lease(config.db_path, job_id, worker_id, lease_seconds=JOB_LEASE_SECONDS):
                    logger.warning("Lost lease on running job", extra={"context": {"job_id": job_id}})
                    return
            except Exception:  # noqa: BLE001
                logger.exception("Lease renewal failed", extra={"context": {"job_id": job_id}})

    thread = threading.Thread(target=_renew_loop, name=f"lease-{job_id}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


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

    block = get_api_block(config, "youtube_analytics")
    if block is not None:
        msg = f"Skipped until {block['until']}: {API_FIX_HINTS['youtube_analytics']}"
        db.log_automation_job(
            db_path=config.db_path,
            job_id="analytics_sync",
            job_name="YouTube Analytics Sync",
            trigger_source=trigger_source,
            status="Skipped (API not set up)",
            details=msg,
        )
        return msg

    try:
        rows = fetch_channel_analytics_report(config)
        clear_api_block(config, "youtube_analytics")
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
        if is_permanent_api_error(exc):
            mark_api_blocked(config, "youtube_analytics", exc)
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
    global _SCHEDULER_INSTANCE, _SCHEDULER_CONFIG
    with _SCHEDULER_LOCK:
        if _SCHEDULER_INSTANCE is None:
            _SCHEDULER_INSTANCE = BackgroundScheduler(timezone="UTC")
            _configure_default_jobs(_SCHEDULER_INSTANCE, config)
            _SCHEDULER_CONFIG = config
        elif _SCHEDULER_CONFIG != config:
            # Settings changed (e.g. after a hot reload): re-register jobs so they use the new config.
            _configure_default_jobs(_SCHEDULER_INSTANCE, config)
            _SCHEDULER_CONFIG = config
        if start_if_enabled and config.automation_enabled and not _SCHEDULER_INSTANCE.running:
            _SCHEDULER_INSTANCE.start()
            logger.info("APScheduler background scheduler started")
        return _SCHEDULER_INSTANCE


def _configure_default_jobs(scheduler: BackgroundScheduler, config: AppConfig) -> None:
    # replace_existing only dedupes jobs on a started scheduler; before start() APScheduler keeps
    # every add_job call in a pending list, so clear first to avoid piling up duplicate jobs.
    scheduler.remove_all_jobs()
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
