"""Housekeeping: keep SQLite log tables from growing forever."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete

from config.settings import AppConfig
from core import database as db
from core.logger import get_logger
from core.models import ActivityLog, AutomationJobLog, Notification, PipelineJob

logger = get_logger("maintenance")

LAST_RUN_PREF = "maintenance_last_run_utc"


def prune_old_records(config: AppConfig, now_utc: datetime | None = None) -> dict[str, int]:
    """Delete log rows older than LOG_RETENTION_DAYS. Videos, approvals and publish history are never touched."""
    now = now_utc or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=config.log_retention_days)
    removed: dict[str, int] = {}
    with db.session_scope(config.db_path) as session:
        removed["activity_logs"] = session.execute(
            delete(ActivityLog).where(ActivityLog.created_at < cutoff)
        ).rowcount or 0
        removed["automation_job_logs"] = session.execute(
            delete(AutomationJobLog).where(AutomationJobLog.ran_at < cutoff)
        ).rowcount or 0
        removed["notifications"] = session.execute(
            delete(Notification).where(Notification.created_at < cutoff, Notification.is_read == 1)
        ).rowcount or 0
        removed["pipeline_jobs"] = session.execute(
            delete(PipelineJob).where(
                PipelineJob.status.in_(["completed", "cancelled"]),
                PipelineJob.finished_at.is_not(None),
                PipelineJob.finished_at < cutoff,
            )
        ).rowcount or 0
    if any(removed.values()):
        logger.info("Pruned old log records", extra={"context": removed})
    return removed


def run_daily_maintenance(config: AppConfig, now_utc: datetime | None = None) -> dict[str, Any]:
    """Run pruning at most once every 24 hours (safe to call on every worker tick)."""
    now = now_utc or datetime.now(timezone.utc)
    last = db.get_preference(config.db_path, LAST_RUN_PREF, "")
    if last:
        try:
            last_dt = datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            if now - last_dt < timedelta(hours=24):
                return {"ran": False}
        except ValueError:
            pass
    removed = prune_old_records(config, now_utc=now)
    db.set_preference(config.db_path, LAST_RUN_PREF, now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return {"ran": True, **removed}
