"""Standalone durable background worker for YouTube AI Studio.

Run via:
    python -m worker.runner [--once]
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import time
from datetime import datetime, timezone

from config.settings import AppConfig, ensure_runtime_dirs, load_config
from core import database as db
from core.logger import get_logger, setup_logging
from services.maintenance_service import run_daily_maintenance
from services.publishing_scheduler_service import enqueue_due_scheduled_publishes
from services.scheduler_service import (
    enqueue_due_production_jobs,
    process_queued_jobs,
    weekly_content_planner_job,
)
from services.topic_discovery_agent import maybe_enqueue_topic_discovery

logger = get_logger("worker")


def record_worker_heartbeat(config: AppConfig, worker_id: str) -> None:
    """Persist worker heartbeat timestamp in SQLite studio_preferences."""
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.set_preference(config.db_path, "worker_last_heartbeat_utc", now_iso)
    db.set_preference(config.db_path, "worker_last_id", worker_id)


def run_worker_tick(config: AppConfig, worker_id: str) -> dict[str, int]:
    """Execute one full maintenance, enqueue, and job-processing cycle.

    AUTOMATION_MODE=paused keeps the heartbeat alive but enqueues and processes nothing.
    AUTOMATION_MODE=manual still runs jobs you queued yourself (for example a scheduled publish)
    but does not discover topics or auto-produce videos on its own.
    """
    record_worker_heartbeat(config, worker_id)
    if config.automation_mode == "paused":
        return {"enqueued_prod": 0, "completed": 0, "failed": 0}

    run_daily_maintenance(config)
    weekly_content_planner_job(config, trigger_source="worker")
    enqueued_prod = enqueue_due_production_jobs(config)
    enqueue_due_scheduled_publishes(config)
    if config.automation_mode != "manual":
        maybe_enqueue_topic_discovery(config)

    stats = process_queued_jobs(config, worker_id=worker_id, max_jobs=5)
    return {"enqueued_prod": enqueued_prod, **stats}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="YouTube AI Studio Background Worker")
    parser.add_argument("--once", action="store_true", help="Run a single worker tick and exit.")
    args = parser.parse_args(argv)

    config = load_config()
    ensure_runtime_dirs(config)
    setup_logging(config.logs_dir, config.log_level)
    db.init_db(config.db_path)

    worker_id = f"{socket.gethostname()}-worker-{os.getpid()}"
    stop_requested = False

    def _handle_sig(_signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    logger.info("Worker started", extra={"context": {"worker_id": worker_id, "once": args.once}})
    if args.once:
        summary = run_worker_tick(config, worker_id)
        logger.info("Worker single tick completed", extra={"context": summary})
        return 0

    while not stop_requested:
        try:
            run_worker_tick(config, worker_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Worker tick error: %s", exc)
        for _ in range(config.worker_poll_seconds):
            if stop_requested:
                break
            time.sleep(1)

    logger.info("Worker stopped cleanly", extra={"context": {"worker_id": worker_id}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
