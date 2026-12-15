"""SQLAlchemy SQLite engine, session management, and repository helpers."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import Engine, create_engine, event, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from core.exceptions import DatabaseError
from core.logger import get_logger
from core.models import (
    ActivityLog,
    Analytics,
    ApprovalRequest,
    AutomationJobLog,
    Base,
    GeneratedVideo,
    MediaAsset,
    Notification,
    PublishingHistory,
    PublishScheduleQueue,
    QualityReport,
    ResearchReference,
    Script,
    StudioPreference,
    Thumbnail,
    VideoIdea,
    Voiceover,
    WeeklyContentPlan,
    heal_moved_project_path,
    utc_now,
)
from core.workflow import normalize_stage_name

logger = get_logger("database")

CURRENT_SCHEMA_VERSION = "009_library_media"
_ENGINE_CACHE: dict[str, Engine] = {}
_SESSION_CACHE: dict[str, sessionmaker[Session]] = {}
_VERIFIED_SCHEMAS: set[tuple[str, str]] = set()

_MIGRATION_COLUMNS: dict[str, dict[str, str]] = {
    "library_assets": {
        "thumb_path": "VARCHAR(350) NOT NULL DEFAULT ''",
        "phash": "VARCHAR(16) NOT NULL DEFAULT ''",
        "duplicate_of": "INTEGER",
    },
    "video_ideas": {
        "category": "VARCHAR(80) NOT NULL DEFAULT 'AI'",
        "competing_videos_summary": "TEXT NOT NULL DEFAULT ''",
        "search_interest_summary": "TEXT NOT NULL DEFAULT ''",
        "claim_warnings": "TEXT NOT NULL DEFAULT ''",
        "relevance_score": "FLOAT",
        "audience_interest_score": "FLOAT",
        "originality_score": "FLOAT",
        "composite_score": "FLOAT",
        "scoring_rationale": "TEXT NOT NULL DEFAULT ''",
        "seo_title_options_json": "TEXT NOT NULL DEFAULT '[]'",
        "seo_hashtags": "VARCHAR(300) NOT NULL DEFAULT ''",
        "seo_chapters": "TEXT NOT NULL DEFAULT ''",
        "seo_keywords": "VARCHAR(300) NOT NULL DEFAULT ''",
        "seo_pinned_comment": "TEXT NOT NULL DEFAULT ''",
        "seo_thumbnail_text": "VARCHAR(80) NOT NULL DEFAULT ''",
        "metadata_preview_approved": "INTEGER NOT NULL DEFAULT 0",
        "made_for_kids": "INTEGER NOT NULL DEFAULT 0",
        "selected_hook": "TEXT NOT NULL DEFAULT ''",
        "is_archived": "INTEGER NOT NULL DEFAULT 0",
        "archived_at": "DATETIME",
        "redo_steps_json": "TEXT NOT NULL DEFAULT '[]'",
        "step_drafts_json": "TEXT NOT NULL DEFAULT '{}'",
        "intended_privacy": "VARCHAR(30) NOT NULL DEFAULT 'private'",
        "source_type": "VARCHAR(30) NOT NULL DEFAULT 'manual'",
        "target_format": "VARCHAR(40) NOT NULL DEFAULT 'Long-form (5-10m)'",
        "schedule_rule_id": "INTEGER",
        "target_publish_at_utc": "DATETIME",
        "content_hash": "VARCHAR(64) NOT NULL DEFAULT ''",
        "dedupe_key": "VARCHAR(160) NOT NULL DEFAULT ''",
        "retry_count": "INTEGER NOT NULL DEFAULT 0",
        "last_error": "TEXT NOT NULL DEFAULT ''",
        "content_language": "VARCHAR(20) NOT NULL DEFAULT 'Hinglish'",
        "market_signals_json": "TEXT NOT NULL DEFAULT '{}'",
    },
    "scripts": {
        "format_type": "VARCHAR(40) NOT NULL DEFAULT 'Long-form (5-10m)'",
        "language_style": "VARCHAR(60) NOT NULL DEFAULT 'Hinglish (Hindi + English)'",
        "duration_target": "VARCHAR(40) NOT NULL DEFAULT '6-8 minutes'",
        "opening_hook": "TEXT NOT NULL DEFAULT ''",
        "scenes_json": "TEXT NOT NULL DEFAULT '[]'",
        "conclusion": "TEXT NOT NULL DEFAULT ''",
        "cta": "TEXT NOT NULL DEFAULT ''",
        "provider_name": "VARCHAR(40) NOT NULL DEFAULT 'manual'",
        "model_name": "VARCHAR(100) NOT NULL DEFAULT ''",
        "is_active": "INTEGER NOT NULL DEFAULT 1",
    },
    "voiceovers": {
        "language": "VARCHAR(40) NOT NULL DEFAULT 'en-IN'",
        "speech_rate": "VARCHAR(20) NOT NULL DEFAULT '+0%'",
        "pitch": "VARCHAR(20) NOT NULL DEFAULT '+0Hz'",
        "pronunciation_map_json": "TEXT NOT NULL DEFAULT '{}'",
        "subtitle_path": "VARCHAR(300) NOT NULL DEFAULT ''",
        "duration_seconds": "FLOAT",
    },
    "generated_videos": {
        "aspect_ratio": "VARCHAR(20) NOT NULL DEFAULT '16:9'",
        "resolution": "VARCHAR(30) NOT NULL DEFAULT '1280x720'",
        "transition_style": "VARCHAR(40) NOT NULL DEFAULT 'fade'",
        "background_music_path": "VARCHAR(300) NOT NULL DEFAULT ''",
        "music_volume": "FLOAT NOT NULL DEFAULT 0.15",
        "subtitle_path": "VARCHAR(300) NOT NULL DEFAULT ''",
        "preview_path": "VARCHAR(300) NOT NULL DEFAULT ''",
        "preview_approved": "INTEGER NOT NULL DEFAULT 0",
        "duration_seconds": "FLOAT",
        "validation_report_json": "TEXT NOT NULL DEFAULT '{}'",
        "timeline_plan_json": "TEXT NOT NULL DEFAULT '{}'",
        "ffmpeg_command": "TEXT NOT NULL DEFAULT ''",
    },
    "thumbnails": {
        "variant_label": "VARCHAR(80) NOT NULL DEFAULT 'Variant A'",
        "format_type": "VARCHAR(30) NOT NULL DEFAULT '16:9 Long-form'",
        "subtitle_text": "VARCHAR(160) NOT NULL DEFAULT ''",
        "theme_palette": "VARCHAR(60) NOT NULL DEFAULT 'Midnight Indigo & Amber'",
        "brand_name": "VARCHAR(80) NOT NULL DEFAULT 'YouTube AI Studio'",
        "is_selected": "INTEGER NOT NULL DEFAULT 0",
        "composition_json": "TEXT NOT NULL DEFAULT '{}'",
    },
    "publishing_history": {
        "youtube_category_id": "VARCHAR(20) NOT NULL DEFAULT '28'",
        "scheduled_publish_at": "VARCHAR(40) NOT NULL DEFAULT ''",
        "thumbnail_uploaded": "INTEGER NOT NULL DEFAULT 0",
    },
    "analytics": {
        "youtube_video_id": "VARCHAR(64) NOT NULL DEFAULT ''",
        "avg_view_duration_seconds": "FLOAT",
        "subscribers_lost": "INTEGER",
        "likes": "INTEGER",
        "comments": "INTEGER",
        "snapshot_window": "VARCHAR(20) NOT NULL DEFAULT 'daily'",
        "engaged_views": "INTEGER",
        "viewed_vs_swiped_percent": "FLOAT",
        "avg_percentage_viewed": "FLOAT",
        "shares": "INTEGER",
    },
    "quality_reports": {
        "audit_kind": "VARCHAR(30) NOT NULL DEFAULT 'standard'",
        "readiness_breakdown_json": "TEXT NOT NULL DEFAULT '{}'",
        "optimization_payload_json": "TEXT NOT NULL DEFAULT '{}'",
        "eligibility_status": "VARCHAR(40) NOT NULL DEFAULT 'pending'",
    },
    "media_assets": {
        "sha256": "VARCHAR(64) NOT NULL DEFAULT ''",
        "provider": "VARCHAR(40) NOT NULL DEFAULT 'manual_upload'",
        "external_id": "VARCHAR(120) NOT NULL DEFAULT ''",
        "attribution_text": "TEXT NOT NULL DEFAULT ''",
    },
    "approval_requests": {
        "approved_snapshot_json": "TEXT NOT NULL DEFAULT ''",
        "is_superseded": "INTEGER NOT NULL DEFAULT 0",
    },
}


def _format_dt(value: datetime | None) -> str:
    """Format a datetime as compact UTC ISO string."""
    if value is None:
        return ""
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def get_database_url(db_path: Path) -> str:
    """Build a normalized SQLite SQLAlchemy URL."""
    return f"sqlite:///{db_path.resolve().as_posix()}"


def get_engine(db_path: Path) -> Engine:
    """Return a cached SQLAlchemy Engine for the given SQLite path."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    url = get_database_url(db_path)
    if url not in _ENGINE_CACHE:
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 10},
            future=True,
        )

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_conn: Any, _record: Any) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA busy_timeout=10000;")
            cursor.close()

        _ENGINE_CACHE[url] = engine
        _SESSION_CACHE[url] = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return _ENGINE_CACHE[url]


def _ensure_sqlite_columns(engine: Engine) -> None:
    """Idempotently add any new columns to existing SQLite tables."""
    with engine.begin() as conn:
        for table_name, columns in _MIGRATION_COLUMNS.items():
            rows = conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
            existing = {row[1] for row in rows}
            for col_name, col_def in columns.items():
                if col_name not in existing:
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"))
                    logger.info(
                        "Added SQLite migration column",
                        extra={"context": {"table": table_name, "column": col_name}},
                    )


@contextmanager
def session_scope(db_path: Path) -> Iterator[Session]:
    """Provide a transactional SQLAlchemy session scope."""
    get_engine(db_path)
    url = get_database_url(db_path)
    session = _SESSION_CACHE[url]()
    try:
        yield session
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        logger.exception("SQLAlchemy error", extra={"context": {"db_path": str(db_path)}})
        raise DatabaseError(str(exc)) from exc
    finally:
        session.close()


def _record_schema_migrations(engine: Engine) -> None:
    """Record applied schema migration milestones and ensure indexes."""
    migrations = (
        ("001_foundation_columns", "Ensure legacy foundation columns exist"),
        ("002_hybrid_automation_schema", "Add WAL mode, queue, schedule rules, QA, approval snapshots, and analytics index"),
        ("003_shorts_optimization_and_monitoring", "Add Shorts optimization breakdown, audience/hook metadata, and Shorts analytics snapshot fields"),
        ("004_ui_redesign_state", "Add soft archive, persistent Needs-redo tracking, and SQLite step drafts"),
        ("005_relative_file_paths", "Store media/voiceover/video/thumbnail file paths relative to the project folder"),
        ("006_language_and_market_signals", "Per-video spoken language and real YouTube demand/competition data"),
        ("007_seo_keywords_pinned_comment", "SEO keywords, pinned-comment suggestion and thumbnail text recommendation"),
        ("008_library_assets", "Channel-wide asset library (music first) with licence proof, tags and usage history"),
        ("009_library_media", "Pictures and stock clips in the asset library: thumbnails and near-duplicate hashes"),
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_analytics_dedupe "
                "ON analytics (metric_date, youtube_video_id, source)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_video_ideas_dedupe_key "
                "ON video_ideas (dedupe_key)"
            )
        )
        existing = {
            row[0]
            for row in conn.execute(text("SELECT version FROM schema_migrations")).fetchall()
        }
        now_iso = utc_now().strftime("%Y-%m-%d %H:%M:%S")
        for ver, desc in migrations:
            if ver not in existing:
                conn.execute(
                    text(
                        "INSERT INTO schema_migrations (version, description, applied_at) "
                        "VALUES (:v, :d, :ts)"
                    ),
                    {"v": ver, "d": desc, "ts": now_iso},
                )


_PATH_COLUMNS: dict[str, tuple[str, ...]] = {
    "media_assets": ("file_path",),
    "voiceovers": ("audio_path", "subtitle_path"),
    "generated_videos": ("background_music_path", "subtitle_path", "preview_path", "output_path"),
    "thumbnails": ("image_path",),
    "library_assets": ("file_path", "license_proof_path", "thumb_path"),
}


def _move_music_into_library(engine: Engine) -> int:
    """Move channel-wide music rows (media_assets with no video) into library_assets (idempotent).

    The file stays where it is; only the record moves, keeping its licence fields.
    """
    moved = 0
    with engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT id, file_path, license_status, license_source, rights_notes, duration_seconds, sha256, "
                "attribution_text, created_at FROM media_assets WHERE idea_id IS NULL AND asset_type = 'music'"
            )
        ).fetchall()
        for row in rows:
            asset_id, file_path, status, source, notes, duration, digest, credit, created = row
            try:
                meta = json.loads(notes or "{}")
                meta = meta if isinstance(meta, dict) else {}
            except (TypeError, ValueError):
                meta = {}
            digest = digest or f"legacy-media-asset-{asset_id}"
            exists = conn.execute(text("SELECT 1 FROM library_assets WHERE sha256 = :h"), {"h": digest}).fetchone()
            if exists is None:
                conn.execute(
                    text(
                        "INSERT INTO library_assets (kind, category, title, creator, mood, file_path, sha256, "
                        "duration_seconds, provider, external_id, source_url, license_status, license_variant, "
                        "license_url, license_source, attribution_text, license_proof_path, favourite, downloaded_at, "
                        "thumb_path, phash) "
                        "VALUES ('music', '', :title, '', :mood, :fp, :h, :dur, 'manual_upload', '', '', :st, :var, "
                        "'', :src, :credit, '', 0, :at, '', '')"
                    ),
                    {
                        "title": str(meta.get("title") or Path(str(file_path)).stem)[:200],
                        "mood": str(meta.get("mood") or "")[:60],
                        "fp": file_path,
                        "h": digest,
                        "dur": duration,
                        "st": status or "",
                        "var": str(meta.get("cc_variant") or "")[:30],
                        "src": source or "",
                        "credit": credit or "",
                        "at": created or utc_now().strftime("%Y-%m-%d %H:%M:%S"),
                    },
                )
            conn.execute(text("DELETE FROM media_assets WHERE id = :i"), {"i": asset_id})
            moved += 1
    if moved:
        logger.info("Moved music tracks into the asset library", extra={"context": {"rows": moved}})
    return moved


def _relativize_stored_paths(engine: Engine) -> int:
    """Rewrite absolute file paths inside the project folder as project-relative paths (idempotent)."""
    changed = 0
    with engine.begin() as conn:
        for table_name, columns in _PATH_COLUMNS.items():
            existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()}
            for col in columns:
                if col not in existing:
                    continue
                rows = conn.execute(
                    text(f"SELECT id, {col} FROM {table_name} WHERE {col} IS NOT NULL AND {col} != ''")
                ).fetchall()
                for row_id, raw in rows:
                    new_val = heal_moved_project_path(raw)
                    if new_val != raw:
                        conn.execute(
                            text(f"UPDATE {table_name} SET {col} = :v WHERE id = :i"),
                            {"v": new_val, "i": row_id},
                        )
                        changed += 1
    if changed:
        logger.info("Converted stored file paths to project-relative", extra={"context": {"rows": changed}})
    return changed


def init_db(db_path: Path) -> None:
    """Create all SQLAlchemy tables and apply lightweight versioned migrations."""
    try:
        engine = get_engine(db_path)
        Base.metadata.create_all(bind=engine)
        _ensure_sqlite_columns(engine)
        _relativize_stored_paths(engine)
        _move_music_into_library(engine)
        _record_schema_migrations(engine)
        _VERIFIED_SCHEMAS.add((str(db_path.resolve()), CURRENT_SCHEMA_VERSION))
        logger.info(
            "SQLAlchemy SQLite database initialized",
            extra={"context": {"db_path": str(db_path)}},
        )
    except SQLAlchemyError as exc:
        logger.exception("Failed to initialize SQLite database")
        raise DatabaseError(f"Failed to initialize SQLite database: {exc}") from exc


def ensure_schema_current(db_path: Path) -> None:
    """Fast idempotent guard ensuring hot-reloaded or swapped SQLite DBs have the latest columns."""
    cache_key = (str(db_path.resolve()), CURRENT_SCHEMA_VERSION)
    if cache_key in _VERIFIED_SCHEMAS:
        return
    try:
        engine = get_engine(db_path)
        with engine.connect() as conn:
            cols = {row[1] for row in conn.execute(text("PRAGMA table_info(video_ideas)")).fetchall()}
            mig_exists = conn.execute(
                text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'")
            ).fetchone()
            applied: set[str] = set()
            if mig_exists is not None:
                applied = {row[0] for row in conn.execute(text("SELECT version FROM schema_migrations")).fetchall()}
        required_cols = set(_MIGRATION_COLUMNS.get("video_ideas", {}).keys())
        if required_cols.issubset(cols) and CURRENT_SCHEMA_VERSION in applied:
            _VERIFIED_SCHEMAS.add(cache_key)
            return
    except SQLAlchemyError:
        pass
    init_db(db_path)


def _parse_json_obj(raw_json: str | None, fallback: Any) -> Any:
    if not raw_json:
        return fallback
    try:
        return json.loads(raw_json)
    except json.JSONDecodeError:
        return fallback


def _serialize_reference(ref: ResearchReference) -> dict[str, Any]:
    return {
        "id": ref.id,
        "idea_id": ref.idea_id,
        "source_name": ref.source_name,
        "title": ref.title,
        "url": ref.url,
        "snippet": ref.snippet,
        "reliability_note": ref.reliability_note,
        "created_at": _format_dt(ref.created_at),
    }


def _serialize_asset(asset: MediaAsset) -> dict[str, Any]:
    return {
        "id": asset.id,
        "idea_id": asset.idea_id,
        "asset_type": asset.asset_type,
        "file_path": asset.file_path,
        "scene_number": asset.scene_number,
        "license_status": asset.license_status,
        "license_source": asset.license_source,
        "rights_notes": asset.rights_notes,
        "width": asset.width,
        "height": asset.height,
        "duration_seconds": asset.duration_seconds,
        "sha256": asset.sha256,
        "provider": asset.provider,
        "external_id": asset.external_id,
        "attribution_text": asset.attribution_text,
        "created_at": _format_dt(asset.created_at),
    }


def _serialize_thumbnail(thumb: Thumbnail) -> dict[str, Any]:
    return {
        "id": thumb.id,
        "idea_id": thumb.idea_id,
        "variant_label": thumb.variant_label,
        "format_type": thumb.format_type,
        "concept_notes": thumb.concept_notes,
        "overlay_text": thumb.overlay_text,
        "subtitle_text": thumb.subtitle_text,
        "theme_palette": thumb.theme_palette,
        "brand_name": thumb.brand_name,
        "image_path": thumb.image_path,
        "width": thumb.width,
        "height": thumb.height,
        "is_selected": bool(thumb.is_selected),
        "composition": _parse_json_obj(thumb.composition_json, {}),
        "status": thumb.status,
        "created_at": _format_dt(thumb.created_at),
        "updated_at": _format_dt(thumb.updated_at),
    }


def _serialize_idea(
    idea: VideoIdea,
    latest_script: Script | None = None,
    latest_voiceover: Voiceover | None = None,
    latest_video: GeneratedVideo | None = None,
    latest_thumbnail: Thumbnail | None = None,
    references: list[ResearchReference] | None = None,
    assets: list[MediaAsset] | None = None,
    thumbnails: list[Thumbnail] | None = None,
) -> dict[str, Any]:
    """Convert VideoIdea and latest child stage records into a UI-friendly dict."""
    serialized_thumbs = [_serialize_thumbnail(t) for t in (thumbnails or [])]
    selected_thumb = next((t for t in serialized_thumbs if t["is_selected"]), None)
    if selected_thumb is None and serialized_thumbs:
        selected_thumb = serialized_thumbs[0]

    return {
        "id": idea.id,
        "title": idea.title,
        "category": idea.category,
        "niche": idea.niche,
        "target_audience": idea.target_audience,
        "notes": idea.notes,
        "competing_videos_summary": idea.competing_videos_summary,
        "search_interest_summary": idea.search_interest_summary,
        "claim_warnings": idea.claim_warnings,
        "relevance_score": idea.relevance_score,
        "audience_interest_score": idea.audience_interest_score,
        "originality_score": idea.originality_score,
        "composite_score": idea.composite_score,
        "scoring_rationale": idea.scoring_rationale,
        "research_references": [_serialize_reference(r) for r in (references or [])],
        "media_assets": [_serialize_asset(a) for a in (assets or [])],
        "current_stage": normalize_stage_name(idea.current_stage),
        "stage_status": idea.stage_status,
        "scheduled_date": idea.scheduled_date,
        "intended_privacy": idea.intended_privacy,
        "source_type": idea.source_type,
        "target_format": idea.target_format,
        "schedule_rule_id": idea.schedule_rule_id,
        "target_publish_at_utc": _format_dt(idea.target_publish_at_utc),
        "content_hash": idea.content_hash,
        "dedupe_key": idea.dedupe_key,
        "retry_count": idea.retry_count,
        "last_error": idea.last_error,
        "seo_title": idea.seo_title,
        "seo_title_options": _parse_json_obj(idea.seo_title_options_json, []),
        "seo_description": idea.seo_description,
        "seo_tags": idea.seo_tags,
        "seo_hashtags": idea.seo_hashtags,
        "seo_chapters": idea.seo_chapters,
        "seo_keywords": getattr(idea, "seo_keywords", "") or "",
        "seo_pinned_comment": getattr(idea, "seo_pinned_comment", "") or "",
        "seo_thumbnail_text": getattr(idea, "seo_thumbnail_text", "") or "",
        "metadata_preview_approved": bool(idea.metadata_preview_approved),
        "made_for_kids": bool(idea.made_for_kids),
        "selected_hook": idea.selected_hook,
        "is_archived": bool(getattr(idea, "is_archived", 0)),
        "archived_at": _format_dt(getattr(idea, "archived_at", None)),
        "redo_steps": _parse_json_obj(getattr(idea, "redo_steps_json", "[]"), []),
        "step_drafts": _parse_json_obj(getattr(idea, "step_drafts_json", "{}"), {}),
        "content_language": getattr(idea, "content_language", "") or "Hinglish",
        "market_signals": _parse_json_obj(getattr(idea, "market_signals_json", "{}"), {}),
        "script_id": latest_script.id if latest_script else None,
        "script_version": latest_script.version if latest_script else 0,
        "script_draft": latest_script.content if latest_script else "",
        "script_word_count": latest_script.word_count if latest_script else 0,
        # Before a script exists, the format chosen for the video is the one to report (a new Short
        # used to read as long-form until its script was written).
        "script_format": latest_script.format_type if latest_script else (idea.target_format or "Long-form (5-10m)"),
        "script_language": latest_script.language_style if latest_script else "Hinglish (Hindi + English)",
        "script_duration_target": latest_script.duration_target if latest_script else "6-8 minutes",
        "script_hook": latest_script.opening_hook if latest_script else "",
        "script_scenes": _parse_json_obj(latest_script.scenes_json, []) if latest_script else [],
        "script_conclusion": latest_script.conclusion if latest_script else "",
        "script_cta": latest_script.cta if latest_script else "",
        "script_provider": latest_script.provider_name if latest_script else "manual",
        "script_model": latest_script.model_name if latest_script else "",
        "script_status": latest_script.status if latest_script else "Not Started",
        "voiceover_id": latest_voiceover.id if latest_voiceover else None,
        "voiceover_provider": latest_voiceover.provider if latest_voiceover else "edge_tts",
        "voiceover_voice": latest_voiceover.voice_name if latest_voiceover else "en-IN-NeerjaNeural",
        "voiceover_language": latest_voiceover.language if latest_voiceover else "en-IN",
        "voiceover_rate": latest_voiceover.speech_rate if latest_voiceover else "+0%",
        "voiceover_pitch": latest_voiceover.pitch if latest_voiceover else "+0Hz",
        "voiceover_pronunciation_map": (
            _parse_json_obj(latest_voiceover.pronunciation_map_json, {}) if latest_voiceover else {}
        ),
        "voiceover_notes": latest_voiceover.direction_notes if latest_voiceover else "",
        "voiceover_audio_path": latest_voiceover.audio_path if latest_voiceover else "",
        "voiceover_subtitle_path": latest_voiceover.subtitle_path if latest_voiceover else "",
        "voiceover_duration": latest_voiceover.duration_seconds if latest_voiceover else None,
        "voiceover_status": latest_voiceover.status if latest_voiceover else "Pending",
        "video_id": latest_video.id if latest_video else None,
        "video_notes": latest_video.production_notes if latest_video else "",
        "video_aspect_ratio": latest_video.aspect_ratio if latest_video else "16:9",
        "video_resolution": latest_video.resolution if latest_video else "1280x720",
        "video_transition": latest_video.transition_style if latest_video else "fade",
        "video_music_path": latest_video.background_music_path if latest_video else "",
        "video_music_volume": latest_video.music_volume if latest_video else 0.15,
        "video_subtitle_path": latest_video.subtitle_path if latest_video else "",
        "video_preview_path": latest_video.preview_path if latest_video else "",
        "video_preview_approved": bool(latest_video.preview_approved) if latest_video else False,
        "video_output_path": latest_video.output_path if latest_video else "",
        "video_duration": latest_video.duration_seconds if latest_video else None,
        "video_status": latest_video.status if latest_video else "Not Started",
        "video_validation_report": (
            _parse_json_obj(latest_video.validation_report_json, {}) if latest_video else {}
        ),
        "video_timeline_plan": (
            _parse_json_obj(latest_video.timeline_plan_json, {}) if latest_video else {}
        ),
        "video_ffmpeg_command": latest_video.ffmpeg_command if latest_video else "",
        "thumbnail_notes": (
            selected_thumb["concept_notes"]
            if selected_thumb
            else (latest_thumbnail.concept_notes if latest_thumbnail else "")
        ),
        "thumbnail_overlay_text": (
            selected_thumb["overlay_text"]
            if selected_thumb
            else (latest_thumbnail.overlay_text if latest_thumbnail else "")
        ),
        "selected_thumbnail": selected_thumb,
        "thumbnails": serialized_thumbs,
        "created_at": _format_dt(idea.created_at),
        "updated_at": _format_dt(idea.updated_at),
    }


def _latest_for_idea(session: Session, model: type[Any], idea_id: int) -> Any:
    """Fetch the most recent active child record for a given VideoIdea."""
    if model is Script:
        active = session.execute(
            select(Script)
            .where(Script.idea_id == idea_id, Script.is_active == 1)
            .order_by(Script.version.desc(), Script.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if active is not None:
            return active
    return session.execute(
        select(model).where(model.idea_id == idea_id).order_by(model.id.desc()).limit(1)
    ).scalar_one_or_none()


def _rows_by_idea(session: Session, model: type[Any], idea_ids: list[int]) -> dict[int, list[Any]]:
    """Load every `model` row for the given ideas in a few queries, grouped by idea_id."""
    grouped: dict[int, list[Any]] = {}
    for start in range(0, len(idea_ids), 500):
        chunk = idea_ids[start : start + 500]
        for row in session.scalars(select(model).where(model.idea_id.in_(chunk))).all():
            grouped.setdefault(int(row.idea_id), []).append(row)
    return grouped


def _bulk_children(session: Session, idea_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Same result as the per-idea helpers below, but with ~7 queries total instead of ~7 per idea."""
    scripts = _rows_by_idea(session, Script, idea_ids)
    voiceovers = _rows_by_idea(session, Voiceover, idea_ids)
    videos = _rows_by_idea(session, GeneratedVideo, idea_ids)
    thumbs = _rows_by_idea(session, Thumbnail, idea_ids)
    refs = _rows_by_idea(session, ResearchReference, idea_ids)
    assets = _rows_by_idea(session, MediaAsset, idea_ids)

    def _latest(rows: list[Any]) -> Any:
        return max(rows, key=lambda r: r.id) if rows else None

    out: dict[int, dict[str, Any]] = {}
    for idea_id in idea_ids:
        idea_scripts = scripts.get(idea_id, [])
        active = [s for s in idea_scripts if s.is_active == 1]
        latest_script = (
            max(active, key=lambda s: (s.version, s.id)) if active else _latest(idea_scripts)
        )
        idea_thumbs = thumbs.get(idea_id, [])
        out[idea_id] = {
            "latest_script": latest_script,
            "latest_voiceover": _latest(voiceovers.get(idea_id, [])),
            "latest_video": _latest(videos.get(idea_id, [])),
            "latest_thumbnail": _latest(idea_thumbs),
            "references": sorted(refs.get(idea_id, []), key=lambda r: r.id),
            "assets": sorted(
                assets.get(idea_id, []),
                key=lambda a: (a.scene_number is None, a.scene_number or 0, a.id),
            ),
            "thumbnails": sorted(idea_thumbs, key=lambda t: (-int(t.is_selected or 0), -t.id)),
        }
    return out


def _references_for_idea(session: Session, idea_id: int) -> list[ResearchReference]:
    return list(
        session.scalars(
            select(ResearchReference)
            .where(ResearchReference.idea_id == idea_id)
            .order_by(ResearchReference.id.asc())
        ).all()
    )


def _assets_for_idea(session: Session, idea_id: int) -> list[MediaAsset]:
    return list(
        session.scalars(
            select(MediaAsset)
            .where(MediaAsset.idea_id == idea_id)
            .order_by(MediaAsset.scene_number.asc().nulls_last(), MediaAsset.id.asc())
        ).all()
    )


def _thumbnails_for_idea(session: Session, idea_id: int) -> list[Thumbnail]:
    return list(
        session.scalars(
            select(Thumbnail)
            .where(Thumbnail.idea_id == idea_id)
            .order_by(Thumbnail.is_selected.desc(), Thumbnail.id.desc())
        ).all()
    )


def compute_dedupe_key(title: str) -> str:
    """Normalize a topic title for duplicate topic detection."""
    tokens = re.findall(r"[a-z0-9]+", (title or "").lower())
    return " ".join(tokens)[:160]


def create_video_idea(
    db_path: Path,
    title: str,
    category: str = "AI",
    niche: str = "",
    target_audience: str = "",
    notes: str = "",
    scheduled_date: str | None = None,
    competing_videos_summary: str = "",
    search_interest_summary: str = "",
    claim_warnings: str = "",
    relevance_score: float | None = None,
    audience_interest_score: float | None = None,
    originality_score: float | None = None,
    composite_score: float | None = None,
    scoring_rationale: str = "",
    references: list[dict[str, str]] | None = None,
    source_type: str = "manual",
    target_format: str = "Long-form (5-10m)",
    schedule_rule_id: int | None = None,
    target_publish_at_utc: datetime | None = None,
    content_language: str | None = None,
    market_signals: dict[str, Any] | None = None,
) -> int:
    """Create a VideoIdea with optional AI research metadata and references.

    ``content_language`` defaults to the channel default from Settings (Hinglish when never set).
    """
    if not content_language:
        from core.languages import normalize_content_language

        content_language = normalize_content_language(get_preference(db_path, "default_content_language", "Hinglish"))
    with session_scope(db_path) as session:
        idea = VideoIdea(
            title=title,
            category=category,
            niche=niche or category,
            target_audience=target_audience,
            notes=notes,
            competing_videos_summary=competing_videos_summary,
            search_interest_summary=search_interest_summary,
            claim_warnings=claim_warnings,
            relevance_score=relevance_score,
            audience_interest_score=audience_interest_score,
            originality_score=originality_score,
            composite_score=composite_score,
            scoring_rationale=scoring_rationale,
            current_stage="Research",
            stage_status="In Progress",
            scheduled_date=scheduled_date,
            source_type=source_type[:30],
            target_format=target_format[:40],
            schedule_rule_id=schedule_rule_id,
            target_publish_at_utc=target_publish_at_utc,
            dedupe_key=compute_dedupe_key(title),
            content_language=content_language[:20],
            market_signals_json=json.dumps(market_signals or {}, ensure_ascii=False),
        )
        session.add(idea)
        session.flush()

        for ref in references or []:
            session.add(
                ResearchReference(
                    idea_id=idea.id,
                    source_name=str(ref.get("source_name", "Web Source"))[:80],
                    title=str(ref.get("title", "Reference"))[:250],
                    url=str(ref.get("url", ""))[:500],
                    snippet=str(ref.get("snippet", "")),
                    reliability_note=str(ref.get("reliability_note", "Verified Reference"))[:120],
                )
            )

        session.add(
            ActivityLog(
                idea_id=idea.id,
                stage="Research",
                action="Idea Created",
                details=f"Created video idea '{idea.title}' (category={category})",
            )
        )
        idea_id = int(idea.id)

    logger.info("Created VideoIdea", extra={"context": {"idea_id": idea_id, "title": title}})
    return idea_id


def list_video_ideas(
    db_path: Path,
    stage_filter: str | None = None,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    """Return video ideas with their latest stage summaries, references, and assets."""
    with session_scope(db_path) as session:
        stmt = select(VideoIdea).order_by(VideoIdea.updated_at.desc(), VideoIdea.id.desc())
        if not include_archived:
            stmt = stmt.where(VideoIdea.is_archived == 0)
        if stage_filter:
            normalized_filter = normalize_stage_name(stage_filter)
            legacy_matches = [k for k, v in {"Topic Research": "Research", "Script Generation": "Script", "Video Production": "Video Rendering", "Final Approval": "Publishing Approval", "YouTube Publishing": "YouTube Upload"}.items() if v == normalized_filter]
            allowed_stages = [normalized_filter, *legacy_matches]
            stmt = stmt.where(VideoIdea.current_stage.in_(allowed_stages))
        ideas = list(session.scalars(stmt).all())
        children = _bulk_children(session, [int(idea.id) for idea in ideas])
        return [_serialize_idea(idea, **children[int(idea.id)]) for idea in ideas]


def get_video_idea(db_path: Path, idea_id: int) -> dict[str, Any] | None:
    """Fetch a single VideoIdea by ID."""
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            return None
        return _serialize_idea(
            idea,
            latest_script=_latest_for_idea(session, Script, idea.id),
            latest_voiceover=_latest_for_idea(session, Voiceover, idea.id),
            latest_video=_latest_for_idea(session, GeneratedVideo, idea.id),
            latest_thumbnail=_latest_for_idea(session, Thumbnail, idea.id),
            references=_references_for_idea(session, idea.id),
            assets=_assets_for_idea(session, idea.id),
            thumbnails=_thumbnails_for_idea(session, idea.id),
        )


def update_video_idea_fields(db_path: Path, idea_id: int, **fields: Any) -> bool:
    """Update allowed fields on VideoIdea."""
    allowed = {
        "title",
        "category",
        "content_language",
        "market_signals_json",
        "niche",
        "target_audience",
        "notes",
        "competing_videos_summary",
        "search_interest_summary",
        "claim_warnings",
        "relevance_score",
        "audience_interest_score",
        "originality_score",
        "composite_score",
        "scoring_rationale",
        "current_stage",
        "stage_status",
        "scheduled_date",
        "intended_privacy",
        "source_type",
        "target_format",
        "schedule_rule_id",
        "target_publish_at_utc",
        "content_hash",
        "dedupe_key",
        "retry_count",
        "last_error",
        "seo_title",
        "seo_title_options_json",
        "seo_description",
        "seo_tags",
        "seo_hashtags",
        "seo_chapters",
        "seo_keywords",
        "seo_pinned_comment",
        "seo_thumbnail_text",
        "metadata_preview_approved",
        "made_for_kids",
        "selected_hook",
        "is_archived",
        "archived_at",
        "redo_steps_json",
        "step_drafts_json",
    }
    unknown = sorted(set(fields) - allowed)
    if unknown:
        # Surface typos instead of silently dropping them.
        logger.warning(
            "update_video_idea_fields ignored unknown field(s)",
            extra={"context": {"idea_id": idea_id, "fields": unknown}},
        )
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False

    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            return False
        for key, value in updates.items():
            setattr(idea, key, value)
        if "title" in updates and "dedupe_key" not in updates:
            idea.dedupe_key = compute_dedupe_key(str(updates["title"]))
        idea.updated_at = utc_now()
        return True


def upsert_script(
    db_path: Path,
    idea_id: int,
    title: str,
    content: str,
    word_count: int,
    format_type: str = "Long-form (5-10m)",
    language_style: str = "Hinglish (Hindi + English)",
    duration_target: str = "6-8 minutes",
    opening_hook: str = "",
    scenes_json: str = "[]",
    conclusion: str = "",
    cta: str = "",
    provider_name: str = "manual",
    model_name: str = "",
    status: str = "Draft",
    create_new_version: bool = False,
) -> int:
    """Create or update the active structured Script record (versioning when requested)."""
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            raise DatabaseError(f"VideoIdea #{idea_id} not found.")
        script = _latest_for_idea(session, Script, idea_id)
        if script is None or create_new_version:
            next_version = (int(script.version) + 1) if script is not None else 1
            if script is not None:
                prev_scripts = list(
                    session.scalars(select(Script).where(Script.idea_id == idea_id)).all()
                )
                for prev in prev_scripts:
                    prev.is_active = 0
            script = Script(
                idea_id=idea_id,
                version=next_version,
                title=title or (script.title if script else idea.title),
                format_type=format_type,
                language_style=language_style,
                duration_target=duration_target,
                opening_hook=opening_hook or (script.opening_hook if script else ""),
                scenes_json=scenes_json if (scenes_json and scenes_json != "[]") else (script.scenes_json if script else "[]"),
                conclusion=conclusion or (script.conclusion if script else ""),
                cta=cta or (script.cta if script else ""),
                provider_name=provider_name,
                model_name=model_name,
                content=content,
                word_count=word_count,
                status=status,
                is_active=1,
            )
            session.add(script)
            session.flush()
        else:
            script.title = title or script.title or idea.title
            script.format_type = format_type
            script.language_style = language_style
            script.duration_target = duration_target
            if opening_hook:
                script.opening_hook = opening_hook
            if scenes_json and scenes_json != "[]":
                script.scenes_json = scenes_json
            if conclusion:
                script.conclusion = conclusion
            if cta:
                script.cta = cta
            script.provider_name = provider_name
            script.model_name = model_name
            script.content = content
            script.word_count = word_count
            script.status = status
            script.updated_at = utc_now()
        idea.updated_at = utc_now()
        return int(script.id)


def upsert_voiceover(
    db_path: Path,
    idea_id: int,
    direction_notes: str = "",
    voice_name: str = "en-IN-NeerjaNeural",
    provider: str = "edge_tts",
    language: str = "en-IN",
    speech_rate: str = "+0%",
    pitch: str = "+0Hz",
    pronunciation_map_json: str = "{}",
    audio_path: str | None = None,
    subtitle_path: str | None = None,
    duration_seconds: float | None = None,
    status: str | None = None,
) -> int:
    """Create or update Voiceover settings and generated MP3/SRT paths."""
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            raise DatabaseError(f"VideoIdea #{idea_id} not found.")
        vo = _latest_for_idea(session, Voiceover, idea_id)
        latest_script = _latest_for_idea(session, Script, idea_id)
        if vo is None:
            vo = Voiceover(
                idea_id=idea_id,
                script_id=latest_script.id if latest_script else None,
                provider=provider,
                voice_name=voice_name,
                language=language,
                speech_rate=speech_rate,
                pitch=pitch,
                pronunciation_map_json=pronunciation_map_json,
                direction_notes=direction_notes,
                audio_path=audio_path or "",
                subtitle_path=subtitle_path or "",
                duration_seconds=duration_seconds,
                status=status or "Draft",
            )
            session.add(vo)
            session.flush()
        else:
            vo.provider = provider
            vo.voice_name = voice_name
            vo.language = language
            vo.speech_rate = speech_rate
            vo.pitch = pitch
            vo.pronunciation_map_json = pronunciation_map_json
            vo.direction_notes = direction_notes
            if audio_path is not None:
                vo.audio_path = audio_path
            if subtitle_path is not None:
                vo.subtitle_path = subtitle_path
            if duration_seconds is not None:
                vo.duration_seconds = duration_seconds
            if status is not None:
                vo.status = status
            vo.updated_at = utc_now()
        idea.updated_at = utc_now()
        return int(vo.id)


def add_media_asset(
    db_path: Path,
    idea_id: int | None,
    asset_type: str,
    file_path: str,
    license_status: str,
    license_source: str = "",
    rights_notes: str = "",
    scene_number: int | None = None,
    width: int | None = None,
    height: int | None = None,
    duration_seconds: float | None = None,
    sha256: str = "",
    provider: str = "manual_upload",
    external_id: str = "",
    attribution_text: str = "",
) -> int:
    """Register a visual or audio MediaAsset with licensing metadata in SQLite."""
    with session_scope(db_path) as session:
        asset = MediaAsset(
            idea_id=idea_id,
            asset_type=asset_type[:30],
            file_path=file_path[:350],
            scene_number=scene_number,
            license_status=license_status[:60],
            license_source=license_source[:250],
            rights_notes=rights_notes,
            width=width,
            height=height,
            duration_seconds=duration_seconds,
            sha256=sha256[:64],
            provider=provider[:40],
            external_id=external_id[:120],
            attribution_text=attribution_text,
        )
        session.add(asset)
        session.flush()
        return int(asset.id)


def list_media_assets(db_path: Path, idea_id: int) -> list[dict[str, Any]]:
    """Return registered MediaAsset rows for a VideoIdea."""
    with session_scope(db_path) as session:
        return [_serialize_asset(a) for a in _assets_for_idea(session, idea_id)]


def delete_media_asset(db_path: Path, asset_id: int) -> bool:
    """Delete a MediaAsset registration by ID."""
    with session_scope(db_path) as session:
        asset = session.get(MediaAsset, asset_id)
        if asset is None:
            return False
        session.delete(asset)
        return True


def upsert_generated_video_notes(
    db_path: Path,
    idea_id: int,
    production_notes: str | None = None,
    aspect_ratio: str | None = None,
    resolution: str | None = None,
    transition_style: str | None = None,
    background_music_path: str | None = None,
    music_volume: float | None = None,
    subtitle_path: str | None = None,
    preview_path: str | None = None,
    preview_approved: bool | None = None,
    output_path: str | None = None,
    duration_seconds: float | None = None,
    engine: str | None = None,
    status: str | None = None,
    policy_blocked_reason: str | None = None,
    validation_report_json: str | None = None,
    timeline_plan_json: str | None = None,
    ffmpeg_command: str | None = None,
) -> int:
    """Create or update GeneratedVideo plan, preview, validation, and output metadata.

    On update, any argument left as None keeps the stored value. (Before, omitted arguments reset
    the aspect ratio to 16:9, the resolution to 1280x720 and cleared music/subtitles, which made
    vertical Shorts look horizontal to later checks.)
    """
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            raise DatabaseError(f"VideoIdea #{idea_id} not found.")
        gv = _latest_for_idea(session, GeneratedVideo, idea_id)
        latest_vo = _latest_for_idea(session, Voiceover, idea_id)
        if gv is None:
            gv = GeneratedVideo(
                idea_id=idea_id,
                voiceover_id=latest_vo.id if latest_vo else None,
                aspect_ratio=aspect_ratio or "16:9",
                resolution=resolution or "1280x720",
                transition_style=transition_style or "fade",
                background_music_path=background_music_path or "",
                music_volume=0.15 if music_volume is None else music_volume,
                subtitle_path=subtitle_path or "",
                preview_path=preview_path or "",
                preview_approved=1 if preview_approved else 0,
                duration_seconds=duration_seconds,
                production_notes=production_notes or "",
                output_path=output_path or "",
                engine=engine or "FFmpeg",
                status=status or "Draft Plan",
                policy_blocked_reason=policy_blocked_reason or "",
                validation_report_json=validation_report_json or "{}",
                timeline_plan_json=timeline_plan_json or "{}",
                ffmpeg_command=ffmpeg_command or "",
            )
            session.add(gv)
            session.flush()
        else:
            gv.voiceover_id = latest_vo.id if latest_vo else gv.voiceover_id
            for attr, value in (
                ("aspect_ratio", aspect_ratio),
                ("resolution", resolution),
                ("transition_style", transition_style),
                ("background_music_path", background_music_path),
                ("music_volume", music_volume),
                ("subtitle_path", subtitle_path),
                ("production_notes", production_notes),
                ("engine", engine),
            ):
                if value is not None:
                    setattr(gv, attr, value)
            if preview_path is not None:
                gv.preview_path = preview_path
            if preview_approved is not None:
                gv.preview_approved = 1 if preview_approved else 0
            if output_path is not None:
                gv.output_path = output_path
            if duration_seconds is not None:
                gv.duration_seconds = duration_seconds
            if status is not None:
                gv.status = status
            if policy_blocked_reason is not None:
                gv.policy_blocked_reason = policy_blocked_reason
            if validation_report_json is not None:
                gv.validation_report_json = validation_report_json
            if timeline_plan_json is not None:
                gv.timeline_plan_json = timeline_plan_json
            if ffmpeg_command is not None:
                gv.ffmpeg_command = ffmpeg_command
            gv.updated_at = utc_now()
        idea.updated_at = utc_now()
        return int(gv.id)


def upsert_thumbnail(
    db_path: Path,
    idea_id: int,
    concept_notes: str,
    overlay_text: str = "",
    width: int | None = None,
    height: int | None = None,
) -> int:
    """Create or update Thumbnail metadata for a VideoIdea."""
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            raise DatabaseError(f"VideoIdea #{idea_id} not found.")
        thumb = _latest_for_idea(session, Thumbnail, idea_id)
        if thumb is None:
            thumb = Thumbnail(
                idea_id=idea_id,
                concept_notes=concept_notes,
                overlay_text=overlay_text,
                width=width,
                height=height,
                status="Draft",
            )
            session.add(thumb)
            session.flush()
        else:
            thumb.concept_notes = concept_notes
            thumb.overlay_text = overlay_text
            if width is not None and height is not None:
                thumb.width = width
                thumb.height = height
            thumb.updated_at = utc_now()
        idea.updated_at = utc_now()
        return int(thumb.id)


def create_thumbnail_variant(
    db_path: Path,
    idea_id: int,
    variant_label: str,
    format_type: str,
    concept_notes: str,
    overlay_text: str,
    subtitle_text: str,
    theme_palette: str,
    brand_name: str,
    image_path: str,
    width: int,
    height: int,
    is_selected: bool = False,
    composition_json: str = "{}",
    status: str = "Generated",
) -> int:
    """Save a composed Thumbnail variation in SQLite."""
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            raise DatabaseError(f"VideoIdea #{idea_id} not found.")
        if is_selected:
            existing = _thumbnails_for_idea(session, idea_id)
            for item in existing:
                item.is_selected = 0
        thumb = Thumbnail(
            idea_id=idea_id,
            variant_label=variant_label[:80],
            format_type=format_type[:30],
            concept_notes=concept_notes,
            overlay_text=overlay_text[:120],
            subtitle_text=subtitle_text[:160],
            theme_palette=theme_palette[:60],
            brand_name=brand_name[:80],
            image_path=image_path[:300],
            width=width,
            height=height,
            is_selected=1 if is_selected else 0,
            composition_json=composition_json,
            status=status,
        )
        session.add(thumb)
        session.flush()
        idea.updated_at = utc_now()
        return int(thumb.id)


def list_thumbnails(db_path: Path, idea_id: int) -> list[dict[str, Any]]:
    """Return all Thumbnail variations for a VideoIdea."""
    with session_scope(db_path) as session:
        return [_serialize_thumbnail(t) for t in _thumbnails_for_idea(session, idea_id)]


def select_thumbnail_variant(db_path: Path, idea_id: int, thumbnail_id: int) -> bool:
    """Mark one Thumbnail variation as selected for the given VideoIdea."""
    with session_scope(db_path) as session:
        thumbs = _thumbnails_for_idea(session, idea_id)
        found = False
        for t in thumbs:
            if t.id == thumbnail_id:
                t.is_selected = 1
                t.updated_at = utc_now()
                found = True
            else:
                t.is_selected = 0
        if found:
            idea = session.get(VideoIdea, idea_id)
            if idea is not None:
                idea.updated_at = utc_now()
        return found


def update_thumbnail_variant(
    db_path: Path,
    thumbnail_id: int,
    variant_label: str,
    concept_notes: str,
    overlay_text: str,
    subtitle_text: str,
    theme_palette: str,
    brand_name: str,
    image_path: str,
    width: int,
    height: int,
    composition_json: str,
) -> bool:
    """Update and re-save an existing Thumbnail variation."""
    with session_scope(db_path) as session:
        thumb = session.get(Thumbnail, thumbnail_id)
        if thumb is None:
            return False
        thumb.variant_label = variant_label[:80]
        thumb.concept_notes = concept_notes
        thumb.overlay_text = overlay_text[:120]
        thumb.subtitle_text = subtitle_text[:160]
        thumb.theme_palette = theme_palette[:60]
        thumb.brand_name = brand_name[:80]
        thumb.image_path = image_path[:300]
        thumb.width = width
        thumb.height = height
        thumb.composition_json = composition_json
        thumb.status = "Edited"
        thumb.updated_at = utc_now()
        idea = session.get(VideoIdea, thumb.idea_id)
        if idea is not None:
            idea.updated_at = utc_now()
        return True


def supersede_approval_requests(
    db_path: Path,
    idea_id: int,
    gate_stages: tuple[str, ...] | None = None,
    reason: str = "Superseded by upstream edit or workflow rewind",
) -> int:
    """Mark active/pending approval requests as superseded without deleting audit history."""
    with session_scope(db_path) as session:
        stmt = select(ApprovalRequest).where(
            ApprovalRequest.idea_id == idea_id,
            ApprovalRequest.is_superseded == 0,
        )
        if gate_stages:
            stmt = stmt.where(ApprovalRequest.gate_stage.in_(list(gate_stages)))
        rows = list(session.scalars(stmt).all())
        for req in rows:
            req.is_superseded = 1
        if rows:
            session.add(
                ActivityLog(
                    idea_id=idea_id,
                    stage=gate_stages[0] if gate_stages else "Approval",
                    action="Approvals Superseded",
                    details=f"{reason} (count={len(rows)})",
                )
            )
        return len(rows)


def create_pending_approval_request(
    db_path: Path,
    idea_id: int,
    gate_stage: str,
    reviewer_notes: str = "",
) -> int:
    """Create a Pending ApprovalRequest in SQLite if none is already open for this gate."""
    now = utc_now()
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            raise DatabaseError(f"VideoIdea #{idea_id} not found.")
        latest = session.execute(
            select(ApprovalRequest)
            .where(
                ApprovalRequest.idea_id == idea_id,
                ApprovalRequest.gate_stage == gate_stage,
                ApprovalRequest.is_superseded == 0,
            )
            .order_by(ApprovalRequest.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if latest is not None and latest.decision == "Pending":
            return int(latest.id)

        req = ApprovalRequest(
            idea_id=idea_id,
            gate_stage=gate_stage,
            decision="Pending",
            reviewer_notes=reviewer_notes,
            is_superseded=0,
            requested_at=now,
            decided_at=None,
        )
        session.add(req)
        session.flush()
        session.add(
            ActivityLog(
                idea_id=idea_id,
                stage=gate_stage,
                action="Approval Requested",
                details=reviewer_notes or f"Submitted for {gate_stage}",
            )
        )
        req_id = int(req.id)

    logger.info(
        "Created Pending ApprovalRequest",
        extra={"context": {"approval_id": req_id, "idea_id": idea_id, "gate": gate_stage}},
    )
    return req_id


def record_approval_decision(
    db_path: Path,
    idea_id: int,
    gate_stage: str,
    decision: str,
    reviewer_notes: str = "",
    approved_snapshot_json: str = "",
) -> int:
    """Persist an ApprovalRequest decision (updating an open Pending request if present) and log the action."""
    now = utc_now()
    with session_scope(db_path) as session:
        pending = None
        if decision != "Pending":
            latest = session.execute(
                select(ApprovalRequest)
                .where(
                    ApprovalRequest.idea_id == idea_id,
                    ApprovalRequest.gate_stage == gate_stage,
                    ApprovalRequest.is_superseded == 0,
                )
                .order_by(ApprovalRequest.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            if latest is not None and latest.decision == "Pending":
                pending = latest

        if pending is not None:
            pending.decision = decision
            pending.reviewer_notes = reviewer_notes
            if approved_snapshot_json:
                pending.approved_snapshot_json = approved_snapshot_json
            pending.decided_at = now
            req_id = int(pending.id)
        else:
            req = ApprovalRequest(
                idea_id=idea_id,
                gate_stage=gate_stage,
                decision=decision,
                reviewer_notes=reviewer_notes,
                approved_snapshot_json=approved_snapshot_json,
                is_superseded=0,
                requested_at=now,
                decided_at=None if decision == "Pending" else now,
            )
            session.add(req)
            session.flush()
            req_id = int(req.id)

        session.add(
            ActivityLog(
                idea_id=idea_id,
                stage=gate_stage,
                action=f"Approval: {decision}",
                details=reviewer_notes,
            )
        )

    logger.info(
        "Recorded ApprovalRequest",
        extra={"context": {"approval_id": req_id, "idea_id": idea_id, "gate": gate_stage, "decision": decision}},
    )
    return req_id


def list_pending_approval_requests(
    db_path: Path,
    gate_stage: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return active pending ApprovalRequest records joined with VideoIdea metadata."""
    with session_scope(db_path) as session:
        stmt = (
            select(ApprovalRequest, VideoIdea.title, VideoIdea.current_stage, VideoIdea.stage_status)
            .join(VideoIdea, VideoIdea.id == ApprovalRequest.idea_id)
            .where(
                ApprovalRequest.decision == "Pending",
                ApprovalRequest.is_superseded == 0,
            )
            .order_by(ApprovalRequest.id.desc())
            .limit(limit)
        )
        if gate_stage:
            stmt = stmt.where(ApprovalRequest.gate_stage == gate_stage)
        rows = session.execute(stmt).all()
        return [
            {
                "id": req.id,
                "idea_id": req.idea_id,
                "project_title": title,
                "current_stage": cur_stage,
                "stage_status": cur_status,
                "gate_stage": req.gate_stage,
                "decision": req.decision,
                "reviewer_notes": req.reviewer_notes,
                "requested_at": _format_dt(req.requested_at),
            }
            for req, title, cur_stage, cur_status in rows
        ]


def list_approval_requests(db_path: Path, limit: int = 50) -> list[dict[str, Any]]:
    """Return recent approval decisions joined with VideoIdea titles."""
    with session_scope(db_path) as session:
        rows = session.execute(
            select(ApprovalRequest, VideoIdea.title)
            .join(VideoIdea, VideoIdea.id == ApprovalRequest.idea_id)
            .order_by(ApprovalRequest.id.desc())
            .limit(limit)
        ).all()
        return [
            {
                "id": req.id,
                "idea_id": req.idea_id,
                "project_title": title,
                "gate_stage": req.gate_stage,
                "decision": req.decision,
                "reviewer_notes": req.reviewer_notes,
                "decided_at": _format_dt(req.decided_at or req.requested_at),
            }
            for req, title in rows
        ]


def has_stage_approval(db_path: Path, idea_id: int, gate_stages: tuple[str, ...]) -> tuple[bool, dict[str, Any] | None]:
    """Return True if the latest active ApprovalRequest for any matching gate_stage is 'Approved'."""
    with session_scope(db_path) as session:
        latest = session.execute(
            select(ApprovalRequest)
            .where(
                ApprovalRequest.idea_id == idea_id,
                ApprovalRequest.gate_stage.in_(list(gate_stages)),
                ApprovalRequest.is_superseded == 0,
            )
            .order_by(ApprovalRequest.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if latest is None:
            return False, None
        info = {
            "id": latest.id,
            "gate_stage": latest.gate_stage,
            "decision": latest.decision,
            "reviewer_notes": latest.reviewer_notes,
            "approved_snapshot": _parse_json_obj(latest.approved_snapshot_json, {}),
            "decided_at": _format_dt(latest.decided_at or latest.requested_at),
        }
        return latest.decision == "Approved", info


def has_final_approval(db_path: Path, idea_id: int) -> tuple[bool, dict[str, Any] | None]:
    """Return True if the latest Publishing Approval (or Final Approval) record is 'Approved'."""
    return has_stage_approval(db_path, idea_id, ("Publishing Approval", "Final Approval"))


def record_publishing_attempt(
    db_path: Path,
    idea_id: int,
    youtube_video_id: str = "",
    privacy_status: str = "private",
    youtube_category_id: str = "28",
    scheduled_publish_at: str = "",
    thumbnail_uploaded: bool = False,
    status: str = "Uploaded",
    error_message: str = "",
    published: bool = False,
) -> int:
    """Persist a YouTube publishing record in SQLite."""
    now = utc_now()
    with session_scope(db_path) as session:
        rec = PublishingHistory(
            idea_id=idea_id,
            platform="YouTube",
            youtube_video_id=youtube_video_id[:64],
            privacy_status=privacy_status[:30],
            youtube_category_id=youtube_category_id[:20],
            scheduled_publish_at=scheduled_publish_at[:40],
            thumbnail_uploaded=1 if thumbnail_uploaded else 0,
            status=status[:50],
            error_message=error_message,
            attempted_at=now,
            published_at=now if published else None,
        )
        session.add(rec)
        session.flush()
        session.add(
            ActivityLog(
                idea_id=idea_id,
                stage="YouTube Publishing",
                action=f"YouTube Upload: {status}",
                details=f"video_id={youtube_video_id or 'none'}, privacy={privacy_status}",
            )
        )
        return int(rec.id)


def update_publishing_record(db_path: Path, record_id: int, **fields: Any) -> bool:
    """Update status / thumbnail_uploaded / error_message of a publishing record after the fact."""
    allowed = {"status", "thumbnail_uploaded", "error_message"}
    with session_scope(db_path) as session:
        rec = session.get(PublishingHistory, int(record_id))
        if rec is None:
            return False
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError(f"Field '{key}' cannot be updated on a publishing record.")
            if key == "thumbnail_uploaded":
                value = 1 if value else 0
            elif key == "status":
                value = str(value)[:50]
            setattr(rec, key, value)
        return True


def list_publishing_history(db_path: Path, limit: int = 50) -> list[dict[str, Any]]:
    """Return publishing history records."""
    with session_scope(db_path) as session:
        rows = session.execute(
            select(PublishingHistory, VideoIdea.title)
            .join(VideoIdea, VideoIdea.id == PublishingHistory.idea_id)
            .order_by(PublishingHistory.id.desc())
            .limit(limit)
        ).all()
        return [
            {
                "id": row.id,
                "idea_id": row.idea_id,
                "project_title": title,
                "platform": row.platform,
                "youtube_video_id": row.youtube_video_id,
                "privacy_status": row.privacy_status,
                "scheduled_publish_at": row.scheduled_publish_at,
                "thumbnail_uploaded": bool(row.thumbnail_uploaded),
                "status": row.status,
                "error_message": row.error_message,
                "attempted_at": _format_dt(row.attempted_at),
            }
            for row, title in rows
        ]


def save_analytics_reports(db_path: Path, rows: list[dict[str, Any]]) -> int:
    """Persist real YouTube Analytics API report rows with idea_id linking and idempotent upsert."""
    saved = 0
    with session_scope(db_path) as session:
        for item in rows:
            metric_date = str(item.get("metric_date", ""))[:20]
            yt_vid = str(item.get("youtube_video_id", ""))[:64]
            source = str(item.get("source", "YouTube Analytics API"))[:50]
            snap_win = str(item.get("snapshot_window", "daily"))[:20]
            resolved_idea_id = item.get("idea_id")
            if resolved_idea_id is None and yt_vid:
                resolved_idea_id = session.execute(
                    select(PublishingHistory.idea_id)
                    .where(PublishingHistory.youtube_video_id == yt_vid)
                    .order_by(PublishingHistory.id.desc())
                    .limit(1)
                ).scalar_one_or_none()

            existing = session.execute(
                select(Analytics)
                .where(
                    Analytics.metric_date == metric_date,
                    Analytics.youtube_video_id == yt_vid,
                    Analytics.source == source,
                    Analytics.snapshot_window == snap_win,
                )
                .order_by(Analytics.id.desc())
                .limit(1)
            ).scalar_one_or_none()

            if existing is not None:
                existing.idea_id = resolved_idea_id if resolved_idea_id is not None else existing.idea_id
                existing.views = item.get("views")
                existing.watch_time_minutes = item.get("watch_time_minutes")
                existing.avg_view_duration_seconds = item.get("avg_view_duration_seconds")
                existing.subscribers_gained = item.get("subscribers_gained")
                existing.subscribers_lost = item.get("subscribers_lost")
                existing.likes = item.get("likes")
                existing.comments = item.get("comments")
                existing.ctr_percent = item.get("ctr_percent")
                existing.engaged_views = item.get("engaged_views")
                existing.viewed_vs_swiped_percent = item.get("viewed_vs_swiped_percent")
                existing.avg_percentage_viewed = item.get("avg_percentage_viewed")
                existing.shares = item.get("shares")
                existing.status_note = str(item.get("status_note", "Authorized API Report"))[:120]
                existing.recorded_at = utc_now()
            else:
                session.add(
                    Analytics(
                        idea_id=resolved_idea_id,
                        metric_date=metric_date,
                        youtube_video_id=yt_vid,
                        source=source,
                        snapshot_window=snap_win,
                        views=item.get("views"),
                        watch_time_minutes=item.get("watch_time_minutes"),
                        avg_view_duration_seconds=item.get("avg_view_duration_seconds"),
                        subscribers_gained=item.get("subscribers_gained"),
                        subscribers_lost=item.get("subscribers_lost"),
                        likes=item.get("likes"),
                        comments=item.get("comments"),
                        ctr_percent=item.get("ctr_percent"),
                        engaged_views=item.get("engaged_views"),
                        viewed_vs_swiped_percent=item.get("viewed_vs_swiped_percent"),
                        avg_percentage_viewed=item.get("avg_percentage_viewed"),
                        shares=item.get("shares"),
                        status_note=str(item.get("status_note", "Authorized API Report"))[:120],
                    )
                )
            saved += 1
    return saved


def list_analytics_records(db_path: Path, limit: int = 50) -> list[dict[str, Any]]:
    """Return real Analytics records if any exist (never seeded with dummy data)."""
    with session_scope(db_path) as session:
        rows = list(
            session.scalars(select(Analytics).order_by(Analytics.id.desc()).limit(limit)).all()
        )
        return [
            {
                "id": row.id,
                "idea_id": row.idea_id,
                "metric_date": row.metric_date,
                "youtube_video_id": row.youtube_video_id,
                "source": row.source,
                "views": row.views,
                "watch_time_minutes": row.watch_time_minutes,
                "avg_view_duration_seconds": row.avg_view_duration_seconds,
                "subscribers_gained": row.subscribers_gained,
                "subscribers_lost": row.subscribers_lost,
                "likes": row.likes,
                "comments": row.comments,
                "snapshot_window": row.snapshot_window,
                "engaged_views": row.engaged_views,
                "viewed_vs_swiped_percent": row.viewed_vs_swiped_percent,
                "avg_percentage_viewed": row.avg_percentage_viewed,
                "shares": row.shares,
                "status_note": row.status_note,
                "recorded_at": _format_dt(row.recorded_at),
            }
            for row in rows
        ]


def get_model_row_counts(db_path: Path) -> dict[str, int]:
    """Return real row counts across all core SQLAlchemy tables."""
    models: tuple[tuple[str, type[Any]], ...] = (
        ("Video Ideas", VideoIdea),
        ("Research References", ResearchReference),
        ("Scripts", Script),
        ("Voiceovers", Voiceover),
        ("Media Assets", MediaAsset),
        ("Generated Videos", GeneratedVideo),
        ("Thumbnails", Thumbnail),
        ("Approval Requests", ApprovalRequest),
        ("Publishing History", PublishingHistory),
        ("Analytics", Analytics),
    )
    counts: dict[str, int] = {}
    with session_scope(db_path) as session:
        for label, model in models:
            counts[label] = int(session.scalar(select(func.count()).select_from(model)) or 0)
    return counts


def get_pipeline_counts(db_path: Path) -> dict[str, int]:
    """Return VideoIdea counts grouped by normalized workflow stage."""
    counts: dict[str, int] = {}
    with session_scope(db_path) as session:
        rows = session.execute(
            select(VideoIdea.current_stage, func.count(VideoIdea.id)).group_by(VideoIdea.current_stage)
        ).all()
        for stage, count in rows:
            norm = normalize_stage_name(str(stage))
            counts[norm] = counts.get(norm, 0) + int(count)
    return counts


def create_weekly_plan(
    db_path: Path,
    week_start_date: str,
    category: str,
    topic_seed: str,
    target_format: str = "Long-form (5-10m)",
    intended_privacy: str = "private",
    auto_produce: bool = True,
    notes: str = "",
) -> int:
    """Create a WeeklyContentPlan entry in SQLite."""
    with session_scope(db_path) as session:
        plan = WeeklyContentPlan(
            week_start_date=week_start_date,
            category=category[:80],
            topic_seed=topic_seed[:200],
            target_format=target_format[:40],
            intended_privacy=intended_privacy[:30],
            auto_produce=1 if auto_produce else 0,
            notes=notes,
            status="Planned",
        )
        session.add(plan)
        session.flush()
        plan_id = int(plan.id)
    return plan_id


def list_weekly_plans(db_path: Path, limit: int = 50) -> list[dict[str, Any]]:
    """List WeeklyContentPlan entries ordered by most recent."""
    with session_scope(db_path) as session:
        rows = list(
            session.scalars(
                select(WeeklyContentPlan).order_by(WeeklyContentPlan.id.desc()).limit(limit)
            ).all()
        )
        return [
            {
                "id": p.id,
                "week_start_date": p.week_start_date,
                "category": p.category,
                "topic_seed": p.topic_seed,
                "target_format": p.target_format,
                "intended_privacy": p.intended_privacy,
                "auto_produce": bool(p.auto_produce),
                "idea_id": p.idea_id,
                "status": p.status,
                "notes": p.notes,
                "created_at": _format_dt(p.created_at),
            }
            for p in rows
        ]


def update_weekly_plan(db_path: Path, plan_id: int, **fields: Any) -> bool:
    """Update allowed fields on a WeeklyContentPlan."""
    allowed = {"idea_id", "status", "auto_produce", "notes", "intended_privacy"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    with session_scope(db_path) as session:
        plan = session.get(WeeklyContentPlan, plan_id)
        if plan is None:
            return False
        for key, value in updates.items():
            setattr(plan, key, value)
        plan.updated_at = utc_now()
        return True


def create_notification(
    db_path: Path,
    title: str,
    message: str,
    level: str = "info",
    idea_id: int | None = None,
) -> int:
    """Persist an in-app Notification."""
    with session_scope(db_path) as session:
        notif = Notification(
            idea_id=idea_id,
            level=level[:20],
            title=title[:150],
            message=message,
            is_read=0,
        )
        session.add(notif)
        session.flush()
        return int(notif.id)


def list_notifications(db_path: Path, unread_only: bool = False, limit: int = 30) -> list[dict[str, Any]]:
    """Return recent notifications."""
    with session_scope(db_path) as session:
        stmt = select(Notification).order_by(Notification.id.desc()).limit(limit)
        if unread_only:
            stmt = stmt.where(Notification.is_read == 0)
        rows = list(session.scalars(stmt).all())
        return [
            {
                "id": n.id,
                "idea_id": n.idea_id,
                "level": n.level,
                "title": n.title,
                "message": n.message,
                "is_read": bool(n.is_read),
                "created_at": _format_dt(n.created_at),
            }
            for n in rows
        ]


def mark_all_notifications_read(db_path: Path) -> int:
    """Mark all unread notifications as read."""
    with session_scope(db_path) as session:
        rows = list(session.scalars(select(Notification).where(Notification.is_read == 0)).all())
        for n in rows:
            n.is_read = 1
        return len(rows)


def log_automation_job(
    db_path: Path,
    job_id: str,
    job_name: str,
    status: str,
    details: str = "",
    trigger_source: str = "scheduler",
    attempt: int = 1,
) -> int:
    """Record an APScheduler background job execution in SQLite."""
    with session_scope(db_path) as session:
        entry = AutomationJobLog(
            job_id=job_id[:80],
            job_name=job_name[:120],
            trigger_source=trigger_source[:40],
            status=status[:50],
            details=details,
            attempt=attempt,
        )
        session.add(entry)
        session.flush()
        return int(entry.id)


def list_automation_job_logs(db_path: Path, limit: int = 30) -> list[dict[str, Any]]:
    """Return recent APScheduler job audit records."""
    with session_scope(db_path) as session:
        rows = list(
            session.scalars(select(AutomationJobLog).order_by(AutomationJobLog.id.desc()).limit(limit)).all()
        )
        return [
            {
                "id": r.id,
                "job_id": r.job_id,
                "job_name": r.job_name,
                "trigger_source": r.trigger_source,
                "status": r.status,
                "details": r.details,
                "attempt": r.attempt,
                "ran_at": _format_dt(r.ran_at),
            }
            for r in rows
        ]


def log_activity(
    db_path: Path,
    stage: str,
    action: str,
    details: str = "",
    idea_id: int | None = None,
) -> None:
    """Append an ActivityLog entry."""
    with session_scope(db_path) as session:
        session.add(
            ActivityLog(
                idea_id=idea_id,
                stage=stage,
                action=action,
                details=details,
            )
        )


def list_recent_activity(db_path: Path, limit: int = 25) -> list[dict[str, Any]]:
    """Return recent activity log entries joined with VideoIdea titles."""
    with session_scope(db_path) as session:
        rows = session.execute(
            select(ActivityLog, VideoIdea.title)
            .outerjoin(VideoIdea, VideoIdea.id == ActivityLog.idea_id)
            .order_by(ActivityLog.id.desc())
            .limit(limit)
        ).all()
        return [
            {
                "id": entry.id,
                "idea_id": entry.idea_id,
                "project_title": title or "—",
                "stage": entry.stage,
                "action": entry.action,
                "details": entry.details,
                "created_at": _format_dt(entry.created_at),
            }
            for entry, title in rows
        ]


def get_preference(db_path: Path, key: str, default: str = "") -> str:
    """Read a non-secret workspace preference from SQLite."""
    with session_scope(db_path) as session:
        pref = session.get(StudioPreference, key)
        return pref.value if pref else default


def set_preference(db_path: Path, key: str, value: str) -> None:
    """Upsert a non-secret workspace preference in SQLite."""
    with session_scope(db_path) as session:
        pref = session.get(StudioPreference, key)
        cleaned = value.strip()
        if pref is None:
            session.add(StudioPreference(key=key, value=cleaned))
        else:
            pref.value = cleaned
            pref.updated_at = utc_now()


def has_completed_youtube_upload(db_path: Path, idea_id: int) -> dict[str, Any] | None:
    """Return the latest successful YouTube upload record for an idea if one exists."""
    with session_scope(db_path) as session:
        row = session.execute(
            select(PublishingHistory)
            .where(
                PublishingHistory.idea_id == idea_id,
                PublishingHistory.youtube_video_id != "",
            )
            .order_by(PublishingHistory.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if row is None:
            return None
        return {
            "id": row.id,
            "youtube_video_id": row.youtube_video_id,
            "privacy_status": row.privacy_status,
            "status": row.status,
            "scheduled_publish_at": row.scheduled_publish_at,
        }


def save_quality_report(
    db_path: Path,
    idea_id: int,
    overall_status: str,
    score: float,
    checks: list[dict[str, Any]],
    blocking_issues: list[str],
    audit_kind: str = "standard",
    readiness_breakdown: dict[str, Any] | None = None,
    optimization_payload: dict[str, Any] | None = None,
    eligibility_status: str = "pending",
) -> int:
    """Persist a QualityReport audit or Shorts readiness snapshot for a VideoIdea."""
    with session_scope(db_path) as session:
        rep = QualityReport(
            idea_id=idea_id,
            overall_status=overall_status[:30],
            score=float(score),
            checks_json=json.dumps(checks, ensure_ascii=False),
            blocking_issues_json=json.dumps(blocking_issues, ensure_ascii=False),
            audit_kind=audit_kind[:30],
            readiness_breakdown_json=json.dumps(readiness_breakdown or {}, ensure_ascii=False),
            optimization_payload_json=json.dumps(optimization_payload or {}, ensure_ascii=False),
            eligibility_status=eligibility_status[:40],
        )
        session.add(rep)
        session.flush()
        return int(rep.id)


def get_latest_quality_report(
    db_path: Path,
    idea_id: int,
    audit_kind: str | None = None,
) -> dict[str, Any] | None:
    """Return the most recent QualityReport (optionally filtered by audit_kind) for a VideoIdea."""
    with session_scope(db_path) as session:
        stmt = select(QualityReport).where(QualityReport.idea_id == idea_id)
        if audit_kind:
            stmt = stmt.where(QualityReport.audit_kind == audit_kind)
        rep = session.execute(stmt.order_by(QualityReport.id.desc()).limit(1)).scalar_one_or_none()
        if rep is None:
            return None
        return {
            "id": rep.id,
            "idea_id": rep.idea_id,
            "overall_status": rep.overall_status,
            "score": rep.score,
            "checks": _parse_json_obj(rep.checks_json, []),
            "blocking_issues": _parse_json_obj(rep.blocking_issues_json, []),
            "audit_kind": rep.audit_kind,
            "readiness_breakdown": _parse_json_obj(rep.readiness_breakdown_json, {}),
            "optimization_payload": _parse_json_obj(rep.optimization_payload_json, {}),
            "eligibility_status": rep.eligibility_status,
            "created_at": _format_dt(rep.created_at),
        }


def archive_video_idea(db_path: Path, idea_id: int) -> bool:
    """Soft-archive a VideoIdea without permanently deleting any user data."""
    now = utc_now()
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            return False
        idea.is_archived = 1
        idea.archived_at = now
        idea.updated_at = now
        session.add(
            ActivityLog(
                idea_id=idea_id,
                stage=idea.current_stage,
                action="Video Archived",
                details=f"Archived '{idea.title}' (recoverable via Restore)",
            )
        )
        return True


def restore_video_idea(db_path: Path, idea_id: int) -> bool:
    """Restore a soft-archived VideoIdea back into active studio views."""
    now = utc_now()
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            return False
        idea.is_archived = 0
        idea.archived_at = None
        idea.updated_at = now
        session.add(
            ActivityLog(
                idea_id=idea_id,
                stage=idea.current_stage,
                action="Video Restored",
                details=f"Restored '{idea.title}' from archive",
            )
        )
        return True


def set_redo_steps(db_path: Path, idea_id: int, steps: list[str]) -> list[str]:
    """Persist ordered list of workspace step keys marked 'Needs redo' in SQLite."""
    clean_steps = list(dict.fromkeys(str(s).strip() for s in steps if str(s).strip()))
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            return []
        idea.redo_steps_json = json.dumps(clean_steps, ensure_ascii=False)
        idea.updated_at = utc_now()
        return clean_steps


def mark_redo_steps(db_path: Path, idea_id: int, steps_to_add: list[str]) -> list[str]:
    """Merge step keys into VideoIdea.redo_steps_json in SQLite."""
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            return []
        current = _parse_json_obj(idea.redo_steps_json, [])
        if not isinstance(current, list):
            current = []
        merged = list(dict.fromkeys([*current, *(str(s).strip() for s in steps_to_add if str(s).strip())]))
        idea.redo_steps_json = json.dumps(merged, ensure_ascii=False)
        idea.updated_at = utc_now()
        return merged


def clear_redo_step(db_path: Path, idea_id: int, step_key: str) -> list[str]:
    """Clear a completed/re-verified step from VideoIdea.redo_steps_json in SQLite."""
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            return []
        current = _parse_json_obj(idea.redo_steps_json, [])
        if not isinstance(current, list):
            current = []
        remaining = [s for s in current if str(s).lower() != step_key.strip().lower()]
        idea.redo_steps_json = json.dumps(remaining, ensure_ascii=False)
        idea.updated_at = utc_now()
        return remaining


def save_step_draft(db_path: Path, idea_id: int, step_key: str, draft_data: dict[str, Any]) -> bool:
    """Persist per-step unsaved/in-progress form drafts in SQLite across restarts."""
    with session_scope(db_path) as session:
        idea = session.get(VideoIdea, idea_id)
        if idea is None:
            return False
        drafts = _parse_json_obj(idea.step_drafts_json, {})
        if not isinstance(drafts, dict):
            drafts = {}
        drafts[str(step_key).strip()] = draft_data
        idea.step_drafts_json = json.dumps(drafts, ensure_ascii=False)
        idea.updated_at = utc_now()
        return True


def cancel_scheduled_publishes_for_idea(
    db_path: Path,
    idea_id: int,
    reason: str = "Upstream edit requires re-approval",
) -> int:
    """Cancel any active/pending scheduled publishes for this VideoIdea until re-approved."""
    now = utc_now()
    cancelled = 0
    with session_scope(db_path) as session:
        rows = list(
            session.scalars(
                select(PublishScheduleQueue).where(
                    PublishScheduleQueue.idea_id == idea_id,
                    PublishScheduleQueue.status.in_(["scheduled", "uploading"]),
                )
            ).all()
        )
        for row in rows:
            row.status = "cancelled"
            row.last_error = f"Blocked: {reason}"[:1000]
            row.updated_at = now
            cancelled += 1
        idea = session.get(VideoIdea, idea_id)
        if idea is not None and idea.target_publish_at_utc is not None:
            idea.target_publish_at_utc = None
            idea.updated_at = now
    return cancelled

