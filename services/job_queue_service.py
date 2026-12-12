"""Durable SQLite-backed job queue with lease locking, retries, and dead-letter handling."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from core import database as db
from core.logger import get_logger
from core.models import PipelineJob, utc_now

logger = get_logger("job_queue")

JOB_TYPES: frozenset[str] = frozenset(
    {
        "topic_discovery",
        "production_pipeline",
        "render_video",
        "publish_upload",
        "analytics_sync",
    }
)


def _serialize_job(job: PipelineJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "idea_id": job.idea_id,
        "job_type": job.job_type,
        "payload": db._parse_json_obj(job.payload_json, {}),
        "status": job.status,
        "priority": job.priority,
        "run_after": db._format_dt(job.run_after),
        "attempt": job.attempt,
        "max_attempts": job.max_attempts,
        "locked_by": job.locked_by,
        "locked_at": db._format_dt(job.locked_at),
        "lease_expires_at": db._format_dt(job.lease_expires_at),
        "last_error": job.last_error,
        "created_at": db._format_dt(job.created_at),
        "started_at": db._format_dt(job.started_at),
        "finished_at": db._format_dt(job.finished_at),
    }


def enqueue_job(
    db_path: Path,
    job_type: str,
    idea_id: int | None = None,
    payload: dict[str, Any] | None = None,
    priority: int = 50,
    run_after: datetime | None = None,
    max_attempts: int = 3,
    dedupe_open: bool = True,
) -> tuple[int, bool]:
    """Insert a PipelineJob into the SQLite queue, optionally deduplicating open jobs.

    Returns (job_id, created_new).
    """
    if job_type not in JOB_TYPES:
        raise ValueError(f"Unsupported job_type '{job_type}'.")

    scheduled_at = run_after or utc_now()
    if scheduled_at.tzinfo is None:
        scheduled_at = scheduled_at.replace(tzinfo=timezone.utc)

    with db.session_scope(db_path) as session:
        if dedupe_open:
            stmt = select(PipelineJob).where(
                PipelineJob.job_type == job_type,
                PipelineJob.status.in_(["queued", "running"]),
            )
            if idea_id is not None:
                stmt = stmt.where(PipelineJob.idea_id == idea_id)
            else:
                stmt = stmt.where(PipelineJob.idea_id.is_(None))
            existing = session.execute(stmt.order_by(PipelineJob.id.desc()).limit(1)).scalar_one_or_none()
            if existing is not None:
                return int(existing.id), False

        job = PipelineJob(
            idea_id=idea_id,
            job_type=job_type,
            payload_json=json.dumps(payload or {}, ensure_ascii=False),
            status="queued",
            priority=int(priority),
            run_after=scheduled_at,
            attempt=0,
            max_attempts=max(1, int(max_attempts)),
        )
        session.add(job)
        session.flush()
        job_id = int(job.id)

    logger.info(
        "Enqueued pipeline job",
        extra={"context": {"job_id": job_id, "job_type": job_type, "idea_id": idea_id}},
    )
    return job_id, True


def get_running_job_for_idea(
    db_path: Path,
    idea_id: int,
    job_types: tuple[str, ...] = ("production_pipeline",),
) -> dict[str, Any] | None:
    """The job currently running for a video (e.g. automatic production), or None."""
    with db.session_scope(db_path) as session:
        job = session.execute(
            select(PipelineJob)
            .where(
                PipelineJob.idea_id == int(idea_id),
                PipelineJob.job_type.in_(list(job_types)),
                PipelineJob.status == "running",
            )
            .order_by(PipelineJob.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if job is None:
            return None
        return {
            "id": int(job.id),
            "job_type": job.job_type,
            "started_at": job.started_at,
            "lease_expires_at": job.lease_expires_at,
        }


def claim_next_job(
    db_path: Path,
    worker_id: str | None = None,
    lease_seconds: int = 600,
) -> dict[str, Any] | None:
    """Atomically claim the next ready job using an immediate SQLite write lock."""
    w_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    engine = db.get_engine(db_path)
    now = utc_now()
    lease_until = now + timedelta(seconds=max(30, lease_seconds))
    now_str = now.strftime("%Y-%m-%d %H:%M:%S.%f")
    lease_str = lease_until.strftime("%Y-%m-%d %H:%M:%S.%f")

    claimed_id: int | None = None
    with engine.connect() as conn:
        conn.execute(text("BEGIN IMMEDIATE"))
        try:
            row = conn.execute(
                text(
                    "SELECT id FROM pipeline_jobs "
                    "WHERE status = 'queued' AND run_after <= :now "
                    "ORDER BY priority ASC, id ASC LIMIT 1"
                ),
                {"now": now_str},
            ).fetchone()
            if row is not None:
                candidate_id = int(row[0])
                res = conn.execute(
                    text(
                        "UPDATE pipeline_jobs "
                        "SET status = 'running', locked_by = :wid, locked_at = :now, "
                        "lease_expires_at = :lease, attempt = attempt + 1, "
                        "started_at = COALESCE(started_at, :now) "
                        "WHERE id = :jid AND status = 'queued'"
                    ),
                    {"wid": w_id, "now": now_str, "lease": lease_str, "jid": candidate_id},
                )
                if res.rowcount == 1:
                    claimed_id = candidate_id
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    if claimed_id is None:
        return None

    with db.session_scope(db_path) as session:
        job = session.get(PipelineJob, claimed_id)
        return _serialize_job(job) if job is not None else None


def renew_job_lease(
    db_path: Path,
    job_id: int,
    worker_id: str,
    lease_seconds: int = 600,
) -> bool:
    """Extend lease expiration while a long-running job is executing."""
    lease_until = utc_now() + timedelta(seconds=max(30, lease_seconds))
    with db.session_scope(db_path) as session:
        job = session.get(PipelineJob, job_id)
        if job is None or job.status != "running" or job.locked_by != worker_id:
            return False
        job.lease_expires_at = lease_until
        return True


def complete_job(db_path: Path, job_id: int, details: str = "", worker_id: str | None = None) -> bool:
    """Mark a running job as completed.

    When `worker_id` is given, only the worker that still holds the lease may complete the job.
    """
    with db.session_scope(db_path) as session:
        job = session.get(PipelineJob, job_id)
        if job is None:
            return False
        if worker_id is not None and job.locked_by and job.locked_by != worker_id:
            logger.warning(
                "Ignoring completion from a worker that no longer holds the lease",
                extra={"context": {"job_id": job_id, "worker_id": worker_id, "locked_by": job.locked_by}},
            )
            return False
        job.status = "completed"
        job.finished_at = utc_now()
        job.lease_expires_at = None
        if details:
            job.last_error = ""
        return True


def fail_job(
    db_path: Path,
    job_id: int,
    error_message: str,
    backoff_seconds: int = 30,
    worker_id: str | None = None,
) -> str:
    """Re-queue a failed job with backoff or move to dead_letter when max_attempts exhausted."""
    now = utc_now()
    with db.session_scope(db_path) as session:
        job = session.get(PipelineJob, job_id)
        if job is None:
            return "missing"
        if worker_id is not None and job.locked_by and job.locked_by != worker_id:
            return "not_owner"
        job.last_error = (error_message or "")[:2000]
        job.locked_by = ""
        job.locked_at = None
        job.lease_expires_at = None
        if int(job.attempt) < int(job.max_attempts):
            delay = backoff_seconds * max(1, int(job.attempt))
            job.status = "queued"
            job.run_after = now + timedelta(seconds=delay)
            return "requeued"

        job.status = "dead_letter"
        job.finished_at = now
        idea_id = job.idea_id
        job_type = job.job_type

    db.create_notification(
        db_path=db_path,
        idea_id=idea_id,
        level="warning",
        title=f"Background Job Dead-Lettered ({job_type})",
        message=f"Job #{job_id} exhausted retries: {error_message[:300]}",
    )
    return "dead_letter"


def reap_expired_jobs(db_path: Path) -> dict[str, int]:
    """Recover crashed running jobs whose lease has expired."""
    now = utc_now()
    requeued = 0
    dead = 0
    with db.session_scope(db_path) as session:
        expired = list(
            session.scalars(
                select(PipelineJob).where(
                    PipelineJob.status == "running",
                    PipelineJob.lease_expires_at.is_not(None),
                    PipelineJob.lease_expires_at < now,
                )
            ).all()
        )
        for job in expired:
            job.locked_by = ""
            job.locked_at = None
            job.lease_expires_at = None
            job.last_error = "Worker lease expired (crash or timeout recovery)."
            if int(job.attempt) < int(job.max_attempts):
                job.status = "queued"
                job.run_after = now + timedelta(seconds=15)
                requeued += 1
            else:
                job.status = "dead_letter"
                job.finished_at = now
                dead += 1
    return {"requeued": requeued, "dead_letter": dead}


def cancel_job(db_path: Path, job_id: int) -> bool:
    """Cancel a queued job."""
    with db.session_scope(db_path) as session:
        job = session.get(PipelineJob, job_id)
        if job is None or job.status not in {"queued"}:
            return False
        job.status = "cancelled"
        job.finished_at = utc_now()
        return True


def list_pipeline_jobs(
    db_path: Path,
    status_filter: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return recent PipelineJob rows ordered by most recent."""
    with db.session_scope(db_path) as session:
        stmt = select(PipelineJob).order_by(PipelineJob.id.desc()).limit(limit)
        if status_filter:
            stmt = stmt.where(PipelineJob.status == status_filter)
        rows = list(session.scalars(stmt).all())
        return [_serialize_job(j) for j in rows]


def get_queue_summary(db_path: Path) -> dict[str, int]:
    """Return counts of PipelineJob rows grouped by status."""
    counts = {"queued": 0, "running": 0, "completed": 0, "dead_letter": 0, "cancelled": 0}
    with db.session_scope(db_path) as session:
        rows = list(session.scalars(select(PipelineJob)).all())
        for j in rows:
            counts[j.status] = counts.get(j.status, 0) + 1
    return counts
