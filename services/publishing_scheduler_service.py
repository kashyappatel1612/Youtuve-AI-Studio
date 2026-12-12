"""Customizable publishing cadence rules, slot projection, and post-approval release scheduler."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select

from config.settings import AppConfig
from core import database as db
from core.exceptions import ValidationError, WorkflowPolicyError
from core.logger import get_logger
from core.models import ChannelScheduleRule, PublishScheduleQueue, VideoIdea, utc_now
from services.job_queue_service import enqueue_job
from services.youtube_data_service import upload_approved_video

logger = get_logger("publishing_scheduler")

WEEKDAY_CODES: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
CADENCE_TYPES: tuple[str, ...] = ("weekly", "daily", "custom_interval")
UPLOAD_MODES: tuple[str, ...] = ("youtube_schedule_publishAt", "upload_at_time")


def _parse_hh_mm(value: str) -> time:
    cleaned = (value or "18:00").strip()
    try:
        parts = cleaned.split(":")
        return time(hour=int(parts[0]), minute=int(parts[1]))
    except (ValueError, IndexError) as exc:
        raise ValidationError(f"Invalid publish time '{value}'. Expected HH:MM (24-hour).") from exc


def _resolve_tz(tz_name: str) -> ZoneInfo:
    cleaned = (tz_name or "UTC").strip()
    try:
        return ZoneInfo(cleaned)
    except ZoneInfoNotFoundError as exc:
        raise ValidationError(f"Unknown timezone '{cleaned}'.") from exc


def _serialize_rule(rule: ChannelScheduleRule) -> dict[str, Any]:
    return {
        "id": rule.id,
        "name": rule.name,
        "is_active": bool(rule.is_active),
        "cadence_type": rule.cadence_type,
        "interval_days": rule.interval_days,
        "days_of_week": db._parse_json_obj(rule.days_of_week_json, ["mon", "thu"]),
        "publish_time_local": rule.publish_time_local,
        "timezone": rule.timezone,
        "format_mix": db._parse_json_obj(rule.format_mix_json, {"Long-form (5-10m)": 1}),
        "categories": db._parse_json_obj(rule.categories_json, ["AI"]),
        "default_privacy": rule.default_privacy,
        "upload_mode": rule.upload_mode,
        "lead_time_days": rule.lead_time_days,
        "created_at": db._format_dt(rule.created_at),
    }


def create_schedule_rule(
    db_path: Path,
    name: str,
    cadence_type: str = "weekly",
    days_of_week: list[str] | None = None,
    interval_days: int | None = None,
    publish_time_local: str = "18:00",
    timezone_name: str = "Asia/Kolkata",
    format_mix: dict[str, int] | None = None,
    categories: list[str] | None = None,
    default_privacy: str = "private",
    upload_mode: str = "youtube_schedule_publishAt",
    lead_time_days: int = 3,
    is_active: bool = True,
) -> int:
    """Validate and persist a customizable publishing cadence rule."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValidationError("Schedule rule name is required.")
    if cadence_type not in CADENCE_TYPES:
        raise ValidationError(f"Unsupported cadence_type '{cadence_type}'.")
    _parse_hh_mm(publish_time_local)
    _resolve_tz(timezone_name)

    clean_days = [d.lower() for d in (days_of_week or ["mon", "thu"]) if d.lower() in WEEKDAY_CODES]
    if cadence_type == "weekly" and not clean_days:
        raise ValidationError("Weekly cadence requires at least one day of week.")
    if cadence_type == "custom_interval" and (interval_days is None or int(interval_days) < 1):
        raise ValidationError("Custom interval cadence requires interval_days >= 1.")

    clean_mix = format_mix or {"Long-form (5-10m)": 1}
    clean_cats = [c.strip() for c in (categories or ["AI"]) if c.strip()] or ["AI"]
    privacy = default_privacy if default_privacy in {"private", "unlisted", "public"} else "private"
    mode = upload_mode if upload_mode in UPLOAD_MODES else "youtube_schedule_publishAt"

    with db.session_scope(db_path) as session:
        rule = ChannelScheduleRule(
            name=clean_name[:120],
            is_active=1 if is_active else 0,
            cadence_type=cadence_type,
            interval_days=int(interval_days) if interval_days else None,
            days_of_week_json=json.dumps(clean_days),
            publish_time_local=publish_time_local.strip()[:10],
            timezone=timezone_name.strip()[:64],
            format_mix_json=json.dumps(clean_mix),
            categories_json=json.dumps(clean_cats),
            default_privacy=privacy,
            upload_mode=mode,
            lead_time_days=max(0, int(lead_time_days)),
        )
        session.add(rule)
        session.flush()
        rule_id = int(rule.id)

    db.log_activity(db_path, "Content Calendar", "Schedule Rule Created", f"{clean_name} ({cadence_type})")
    return rule_id


def list_schedule_rules(db_path: Path, active_only: bool = False) -> list[dict[str, Any]]:
    """Return configured ChannelScheduleRule rows."""
    with db.session_scope(db_path) as session:
        stmt = select(ChannelScheduleRule).order_by(ChannelScheduleRule.id.asc())
        if active_only:
            stmt = stmt.where(ChannelScheduleRule.is_active == 1)
        return [_serialize_rule(r) for r in session.scalars(stmt).all()]


def toggle_schedule_rule(db_path: Path, rule_id: int, is_active: bool) -> bool:
    """Enable or pause a ChannelScheduleRule."""
    with db.session_scope(db_path) as session:
        rule = session.get(ChannelScheduleRule, rule_id)
        if rule is None:
            return False
        rule.is_active = 1 if is_active else 0
        rule.updated_at = utc_now()
        return True


def delete_schedule_rule(db_path: Path, rule_id: int) -> bool:
    """Delete a ChannelScheduleRule."""
    with db.session_scope(db_path) as session:
        rule = session.get(ChannelScheduleRule, rule_id)
        if rule is None:
            return False
        session.delete(rule)
        return True


def _expand_format_rotation(format_mix: dict[str, int]) -> list[str]:
    expanded: list[str] = []
    for fmt, count in format_mix.items():
        n = max(0, int(count))
        expanded.extend([fmt] * n)
    return expanded or ["Long-form (5-10m)"]


def project_upcoming_slots(
    db_path: Path,
    horizon_days: int = 14,
    now_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    """Compute open upcoming publishing slots across all active schedule rules."""
    base_now = now_utc or datetime.now(timezone.utc)
    if base_now.tzinfo is None:
        base_now = base_now.replace(tzinfo=timezone.utc)

    rules = list_schedule_rules(db_path, active_only=True)
    if not rules:
        return []

    # Collect already booked timestamps (rounded to minute) to prevent double-booking
    booked_keys: set[str] = set()
    with db.session_scope(db_path) as session:
        for idea in session.scalars(select(VideoIdea).where(VideoIdea.target_publish_at_utc.is_not(None))).all():
            dt = idea.target_publish_at_utc
            if dt:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                booked_keys.add(dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M"))

    slots: list[dict[str, Any]] = []
    for rule in rules:
        tz = _resolve_tz(rule["timezone"])
        pub_t = _parse_hh_mm(rule["publish_time_local"])
        local_today = base_now.astimezone(tz).date()
        rotation = _expand_format_rotation(rule.get("format_mix") or {})
        cats = rule.get("categories") or ["AI"]
        rot_idx = 0

        for offset in range(max(1, horizon_days)):
            cand_date: date = local_today + timedelta(days=offset)
            day_code = WEEKDAY_CODES[cand_date.weekday()]
            matches = False
            if rule["cadence_type"] == "daily":
                matches = True
            elif rule["cadence_type"] == "weekly":
                matches = day_code in (rule.get("days_of_week") or [])
            elif rule["cadence_type"] == "custom_interval":
                step = max(1, int(rule.get("interval_days") or 3))
                matches = (offset % step) == 0

            if not matches:
                continue

            local_dt = datetime.combine(cand_date, pub_t, tzinfo=tz)
            utc_dt = local_dt.astimezone(timezone.utc)
            if utc_dt <= base_now:
                continue

            key = utc_dt.strftime("%Y-%m-%dT%H:%M")
            if key in booked_keys:
                continue

            fmt = rotation[rot_idx % len(rotation)]
            cat = cats[rot_idx % len(cats)]
            rot_idx += 1

            slots.append(
                {
                    "rule_id": rule["id"],
                    "rule_name": rule["name"],
                    "local_time": local_dt.strftime("%Y-%m-%d %H:%M %Z"),
                    "target_publish_at_utc": utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "target_format": fmt,
                    "category": cat,
                    "default_privacy": rule["default_privacy"],
                    "upload_mode": rule["upload_mode"],
                }
            )

    slots.sort(key=lambda s: s["target_publish_at_utc"])
    return slots


def schedule_approved_publish(
    db_path: Path,
    idea_id: int,
    target_publish_at_utc: datetime | str,
    approved_privacy: str = "private",
    upload_mode: str = "youtube_schedule_publishAt",
    youtube_category_id: str = "28",
) -> tuple[bool, str, int | None]:
    """Queue a post-approval scheduled publish entry (strictly requires Publishing Approval)."""
    approved, approval_info = db.has_final_approval(db_path, idea_id)
    if not approved or not approval_info:
        raise WorkflowPolicyError(
            f"Scheduled publishing blocked: Project #{idea_id} lacks active Publishing Approval."
        )

    if isinstance(target_publish_at_utc, str):
        dt = datetime.fromisoformat(target_publish_at_utc.strip().replace("Z", "+00:00"))
    else:
        dt = target_publish_at_utc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt_utc = dt.astimezone(timezone.utc)

    mode = upload_mode if upload_mode in UPLOAD_MODES else "youtube_schedule_publishAt"
    if mode == "youtube_schedule_publishAt" and dt_utc <= datetime.now(timezone.utc):
        raise ValidationError("target_publish_at_utc must be in the future for YouTube scheduled publishing.")

    privacy = approved_privacy if approved_privacy in {"private", "unlisted", "public"} else "private"
    snapshot = approval_info.get("approved_snapshot") or {}
    snap_priv = snapshot.get("intended_privacy")
    if snap_priv in {"private", "unlisted"} and privacy == "public" and mode != "youtube_schedule_publishAt":
        raise WorkflowPolicyError("Cannot escalate privacy to 'public' after Publishing Approval.")

    with db.session_scope(db_path) as session:
        existing = session.execute(
            select(PublishScheduleQueue)
            .where(
                PublishScheduleQueue.idea_id == idea_id,
                PublishScheduleQueue.status.in_(["scheduled", "uploading"]),
            )
            .order_by(PublishScheduleQueue.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if existing is not None:
            existing.approval_request_id = int(approval_info["id"])
            existing.approved_privacy = privacy
            existing.target_publish_at_utc = dt_utc
            existing.upload_mode = mode
            existing.youtube_category_id = youtube_category_id[:20]
            existing.updated_at = utc_now()
            qid = int(existing.id)
        else:
            row = PublishScheduleQueue(
                idea_id=idea_id,
                approval_request_id=int(approval_info["id"]),
                approved_privacy=privacy,
                target_publish_at_utc=dt_utc,
                upload_mode=mode,
                youtube_category_id=youtube_category_id[:20],
                status="scheduled",
            )
            session.add(row)
            session.flush()
            qid = int(row.id)

        idea = session.get(VideoIdea, idea_id)
        if idea is not None:
            idea.target_publish_at_utc = dt_utc
            idea.scheduled_date = dt_utc.date().isoformat()
            idea.updated_at = utc_now()

    db.log_activity(
        db_path,
        stage="YouTube Upload",
        action="Publish Scheduled",
        details=f"Queued #{qid} for {dt_utc.strftime('%Y-%m-%dT%H:%M:%SZ')} ({mode})",
        idea_id=idea_id,
    )
    return True, f"Scheduled publish #{qid} for {dt_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}.", qid


def list_scheduled_publishes(db_path: Path, limit: int = 50) -> list[dict[str, Any]]:
    """Return scheduled publish queue rows joined with VideoIdea titles."""
    with db.session_scope(db_path) as session:
        rows = session.execute(
            select(PublishScheduleQueue, VideoIdea.title)
            .join(VideoIdea, VideoIdea.id == PublishScheduleQueue.idea_id)
            .order_by(PublishScheduleQueue.target_publish_at_utc.asc())
            .limit(limit)
        ).all()
        return [
            {
                "id": q.id,
                "idea_id": q.idea_id,
                "project_title": title,
                "approved_privacy": q.approved_privacy,
                "target_publish_at_utc": db._format_dt(q.target_publish_at_utc),
                "upload_mode": q.upload_mode,
                "status": q.status,
                "retry_count": q.retry_count,
                "last_error": q.last_error,
            }
            for q, title in rows
        ]


def cancel_scheduled_publish(db_path: Path, queue_id: int) -> bool:
    """Cancel a scheduled publish queue item before upload."""
    with db.session_scope(db_path) as session:
        row = session.get(PublishScheduleQueue, queue_id)
        if row is None or row.status != "scheduled":
            return False
        row.status = "cancelled"
        row.updated_at = utc_now()
        return True


def enqueue_due_scheduled_publishes(config: AppConfig, now_utc: datetime | None = None) -> int:
    """Enqueue durable publish_upload jobs for approved scheduled releases that are ready."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    from services.youtube_client import quota_blocked_until

    if quota_blocked_until(config, now) is not None:
        return 0  # nothing can upload until YouTube's daily quota resets

    enqueued = 0
    with db.session_scope(config.db_path) as session:
        rows = list(
            session.scalars(
                select(PublishScheduleQueue).where(PublishScheduleQueue.status == "scheduled")
            ).all()
        )
        for q in rows:
            target = q.target_publish_at_utc
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            is_ready = (q.upload_mode == "youtube_schedule_publishAt") or (now >= target)
            if not is_ready:
                continue
            _, created = enqueue_job(
                db_path=config.db_path,
                job_type="publish_upload",
                idea_id=int(q.idea_id),
                priority=20,
            )
            if created:
                enqueued += 1
    return enqueued


MAX_SCHEDULED_RETRIES = 3


def process_single_scheduled_publish(
    config: AppConfig,
    idea_id: int,
    upload_fn: Callable[..., dict[str, Any]] | None = None,
) -> str:
    """Execute one approved scheduled YouTube upload safely."""
    approved, _ = db.has_final_approval(config.db_path, idea_id)
    if not approved:
        raise WorkflowPolicyError(f"Scheduled upload blocked: Project #{idea_id} lacks active Publishing Approval.")
    idea = db.get_video_idea(config.db_path, idea_id)
    if idea and idea.get("redo_steps"):
        raise WorkflowPolicyError(
            f"Scheduled upload blocked: Project #{idea_id} has steps marked Needs redo ({', '.join(idea['redo_steps'])})."
        )

    with db.session_scope(config.db_path) as session:
        q = session.execute(
            select(PublishScheduleQueue)
            .where(
                PublishScheduleQueue.idea_id == idea_id,
                PublishScheduleQueue.status == "scheduled",
            )
            .order_by(PublishScheduleQueue.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if q is None:
            return f"No scheduled publish entry pending for Project #{idea_id}."
        q.status = "uploading"
        q.updated_at = utc_now()
        qid = int(q.id)
        mode = q.upload_mode
        privacy = q.approved_privacy
        cat_id = q.youtube_category_id
        target_dt = q.target_publish_at_utc
        if target_dt.tzinfo is None:
            target_dt = target_dt.replace(tzinfo=timezone.utc)
        target_iso = target_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    uploader = upload_fn or upload_approved_video
    try:
        res = uploader(
            config=config,
            idea_id=idea_id,
            privacy_status="private" if mode == "youtube_schedule_publishAt" else privacy,
            youtube_category_id=cat_id,
            scheduled_publish_at=target_iso if mode == "youtube_schedule_publishAt" else "",
            upload_thumbnail=True,
            allow_public_override=(privacy == "public" and mode == "upload_at_time"),
        )
        final_status = "uploaded_scheduled" if mode == "youtube_schedule_publishAt" else "published"
        with db.session_scope(config.db_path) as session:
            row = session.get(PublishScheduleQueue, qid)
            if row is not None:
                row.status = final_status
                row.last_error = ""
                row.updated_at = utc_now()
        db.create_notification(
            db_path=config.db_path,
            idea_id=idea_id,
            level="success",
            title=f"Scheduled YouTube Upload Complete (#{idea_id})",
            message=f"Video ID {res.get('video_id')} uploaded ({final_status}, target={target_iso}).",
        )
        return f"Uploaded Project #{idea_id} as {res.get('video_id')} ({final_status})."
    except Exception as exc:
        from core.exceptions import YouTubeAPIError, YouTubeQuotaError

        # Quota: wait for the daily reset (no retry counted). Temporary YouTube errors: retry up to
        # MAX_SCHEDULED_RETRIES times. Anything else (policy, missing files) needs you, so it fails.
        quota = isinstance(exc, YouTubeQuotaError)
        transient = isinstance(exc, YouTubeAPIError) and not quota
        with db.session_scope(config.db_path) as session:
            row = session.get(PublishScheduleQueue, qid)
            if row is not None:
                if not quota:
                    row.retry_count += 1
                retry = quota or (transient and row.retry_count < MAX_SCHEDULED_RETRIES)
                row.status = "scheduled" if retry else "failed"
                row.last_error = (("Will retry: " if retry else "") + str(exc))[:1000]
                row.updated_at = utc_now()
        raise
