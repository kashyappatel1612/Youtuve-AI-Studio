"""One place that answers "is anything wrong with my studio right now?" for the Settings page."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from config.settings import AppConfig, validate_config
from core import database as db
from core.models import MediaAsset, PublishingHistory
from core.validators import ALL_AUTHORIZED_LICENSE_STATUSES
from services.api_health_service import API_FIX_HINTS, get_api_block
from services.job_queue_service import get_queue_summary
from services.scheduler_service import is_standalone_worker_alive
from services.youtube_auth import get_auth_status

OK, WARN, ERROR, INFO = "ok", "warning", "error", "info"


@dataclass(frozen=True)
class HealthCheck:
    area: str
    status: str
    detail: str
    fix: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"area": self.area, "status": self.status, "detail": self.detail, "fix": self.fix}


def _doubtful_license_assets(config: AppConfig) -> list[dict[str, Any]]:
    """Assets whose licence is unknown, or claimed as your own work with no source recorded."""
    out: list[dict[str, Any]] = []
    with db.session_scope(config.db_path) as session:
        for asset in session.scalars(select(MediaAsset)).all():
            status = (asset.license_status or "").strip()
            source = (asset.license_source or "").strip()
            provider = (getattr(asset, "provider", "") or "").strip()
            if status not in ALL_AUTHORIZED_LICENSE_STATUSES:
                out.append({"id": asset.id, "idea_id": asset.idea_id, "file": asset.file_path, "why": f"licence '{status or 'empty'}'"})
            elif status == "Original Creation" and not source and provider in {"", "manual", "manual_upload"}:
                out.append({"id": asset.id, "idea_id": asset.idea_id, "file": asset.file_path, "why": "marked 'Original Creation' with no source"})
    return out


def get_system_health(config: AppConfig) -> list[HealthCheck]:
    checks: list[HealthCheck] = []

    for warning in validate_config(config):
        checks.append(HealthCheck("Configuration", WARN, warning))

    if config.automation_enabled or config.automation_mode != "manual":
        if is_standalone_worker_alive(config):
            checks.append(HealthCheck("Background worker", OK, "Standalone worker is running; heavy jobs run outside the web app."))
        else:
            checks.append(
                HealthCheck(
                    "Background worker",
                    INFO,
                    "No standalone worker heartbeat. Automation jobs will run inside the web app, one at a time.",
                    "For smoother UI on low-RAM PCs run: .\\.venv\\Scripts\\python.exe -m worker.runner",
                )
            )
    checks.append(HealthCheck("Automation mode", INFO, f"AUTOMATION_MODE={config.automation_mode}, AUTOMATION_ENABLED={config.automation_enabled}"))

    auth = get_auth_status(config)
    if auth["authenticated"]:
        checks.append(HealthCheck("YouTube connection", OK, "YouTube OAuth connected."))
    elif auth["client_secrets_found"]:
        checks.append(HealthCheck("YouTube connection", WARN, "Client secrets found but YouTube is not connected.", "Connect YouTube in YouTube Publishing."))
    else:
        checks.append(HealthCheck("YouTube connection", WARN, "No Google OAuth client secrets in credentials/.", "See credentials/README.md."))

    block = get_api_block(config, "youtube_analytics")
    if block:
        checks.append(HealthCheck("YouTube Analytics API", ERROR, f"Paused until {block['until']}: {block['error'][:200]}", API_FIX_HINTS["youtube_analytics"]))

    queue = get_queue_summary(config.db_path)
    if queue.get("dead_letter"):
        checks.append(
            HealthCheck(
                "Job queue",
                WARN,
                f"{queue['dead_letter']} background job(s) failed all retries.",
                "Open Content Calendar -> Job queue to see the error and re-queue.",
            )
        )
    else:
        checks.append(HealthCheck("Job queue", OK, f"{queue.get('queued', 0)} queued, {queue.get('running', 0)} running."))

    doubtful = _doubtful_license_assets(config)
    if doubtful:
        sample = "; ".join(f"#{d['idea_id']}: {d['file']} ({d['why']})" for d in doubtful[:5])
        checks.append(
            HealthCheck(
                "Asset licences",
                WARN,
                f"{len(doubtful)} asset(s) need a licence check. {sample}",
                "Re-register these in Video Production with their real licence and source, or replace them.",
            )
        )
    else:
        checks.append(HealthCheck("Asset licences", OK, "Every asset has a recorded licence."))

    with db.session_scope(config.db_path) as session:
        private_uploads = len(
            session.scalars(
                select(PublishingHistory.id).where(
                    PublishingHistory.youtube_video_id != "", PublishingHistory.privacy_status == "private"
                )
            ).all()
        )
    if private_uploads:
        checks.append(
            HealthCheck(
                "Upload visibility",
                INFO,
                f"{private_uploads} upload(s) are private. Videos uploaded through an unverified Google API project stay private.",
                "Make them public in YouTube Studio, or request a YouTube API audit for your Google Cloud project.",
            )
        )
    return checks
