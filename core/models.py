"""SQLAlchemy ORM models for YouTube AI Studio."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import os
from pathlib import Path

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from config.settings import BASE_DIR


def utc_now() -> datetime:
    """Return current UTC datetime."""
    return datetime.now(timezone.utc)


def to_project_relative(value: str | None) -> str | None:
    """Return `value` relative to the project folder when it lives inside it, else unchanged."""
    if not value:
        return value
    path = Path(value)
    if not path.is_absolute():
        return Path(value).as_posix()
    for base in (BASE_DIR, BASE_DIR.resolve()):
        try:
            return path.relative_to(base).as_posix()
        except ValueError:
            pass
    # Windows paths are case-insensitive: compare normalized forms as a last resort.
    norm_path = os.path.normcase(os.path.normpath(str(path)))
    norm_base = os.path.normcase(os.path.normpath(str(BASE_DIR))).rstrip("\\/") + os.sep
    if norm_path.startswith(norm_base):
        tail = os.path.normpath(str(path))[len(norm_base):]
        return tail.replace("\\", "/")
    return value


def heal_moved_project_path(value: str | None) -> str | None:
    """Map an absolute path saved under an older project location to a project-relative one.

    Example: `C:\\old\\YouTube-AI-Studio\\content\\x.png` becomes `content/x.png` when that file
    exists in the current project folder.
    """
    if not value:
        return value
    rel = to_project_relative(value)
    if rel != value:
        return rel
    unified = value.replace("\\", "/")
    for marker in ("/content/", "/data/"):
        idx = unified.rfind(marker)
        if idx >= 0:
            tail = unified[idx + 1 :]
            if (BASE_DIR / tail).exists():
                return tail
    return value


def to_project_absolute(value: str | None) -> str | None:
    """Turn a stored project-relative path back into an absolute path for the current folder."""
    if not value:
        return value
    path = Path(value)
    if path.is_absolute():
        return value
    return str(BASE_DIR / path)


class ProjectPath(TypeDecorator):
    """File path column stored relative to the project folder, so moving the folder keeps links working."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):  # type: ignore[override]
        return to_project_relative(value)

    def process_result_value(self, value, dialect):  # type: ignore[override]
        return to_project_absolute(value)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


class VideoIdea(Base):
    """Represents a video concept, research scores, and workflow state."""

    __tablename__ = "video_ideas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False, default="AI")
    niche: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    target_audience: Mapped[str] = mapped_column(String(150), nullable=False, default="")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    competing_videos_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    search_interest_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    claim_warnings: Mapped[str] = mapped_column(Text, nullable=False, default="")
    relevance_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=None)
    audience_interest_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=None)
    originality_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=None)
    composite_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=None)
    scoring_rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    current_stage: Mapped[str] = mapped_column(String(50), nullable=False, default="Research")
    stage_status: Mapped[str] = mapped_column(String(50), nullable=False, default="In Progress")
    scheduled_date: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, default=None)
    intended_privacy: Mapped[str] = mapped_column(String(30), nullable=False, default="private")
    source_type: Mapped[str] = mapped_column(String(30), nullable=False, default="manual")
    target_format: Mapped[str] = mapped_column(String(40), nullable=False, default="Long-form (5-10m)")
    schedule_rule_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("channel_schedule_rules.id", ondelete="SET NULL"), nullable=True
    )
    target_publish_at_utc: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    dedupe_key: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    seo_title: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    seo_title_options_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    seo_description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    seo_tags: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    seo_hashtags: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    seo_chapters: Mapped[str] = mapped_column(Text, nullable=False, default="")
    seo_keywords: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    seo_pinned_comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    seo_thumbnail_text: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    metadata_preview_approved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    made_for_kids: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    selected_hook: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_archived: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    archived_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    redo_steps_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    step_drafts_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # Spoken language of the video: "Hinglish", "Hindi" or "English" (drives script, voice and upload language).
    content_language: Mapped[str] = mapped_column(String(20), nullable=False, default="Hinglish")
    # Real YouTube search data captured during research (demand / competition); "{}" when not fetched.
    market_signals_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    research_references: Mapped[list["ResearchReference"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )
    scripts: Mapped[list["Script"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )
    voiceovers: Mapped[list["Voiceover"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )
    media_assets: Mapped[list["MediaAsset"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )
    generated_videos: Mapped[list["GeneratedVideo"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )
    thumbnails: Mapped[list["Thumbnail"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )
    approval_requests: Mapped[list["ApprovalRequest"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )
    publishing_history: Mapped[list["PublishingHistory"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )
    analytics_records: Mapped[list["Analytics"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )


class ResearchReference(Base):
    """Stores verifiable external source references gathered by the Research Agent."""

    __tablename__ = "research_references"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_name: Mapped[str] = mapped_column(String(80), nullable=False, default="Web Source")
    title: Mapped[str] = mapped_column(String(250), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    snippet: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reliability_note: Mapped[str] = mapped_column(String(120), nullable=False, default="Verified Reference")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    idea: Mapped["VideoIdea"] = relationship(back_populates="research_references")


class Script(Base):
    """Represents a structured Hinglish script draft associated with a VideoIdea."""

    __tablename__ = "scripts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    title: Mapped[str] = mapped_column(String(150), nullable=False, default="")
    format_type: Mapped[str] = mapped_column(String(40), nullable=False, default="Long-form (5-10m)")
    language_style: Mapped[str] = mapped_column(String(60), nullable=False, default="Hinglish (Hindi + English)")
    duration_target: Mapped[str] = mapped_column(String(40), nullable=False, default="6-8 minutes")
    opening_hook: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scenes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    conclusion: Mapped[str] = mapped_column(Text, nullable=False, default="")
    cta: Mapped[str] = mapped_column(Text, nullable=False, default="")
    provider_name: Mapped[str] = mapped_column(String(40), nullable=False, default="manual")
    model_name: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="Draft")
    is_active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    idea: Mapped["VideoIdea"] = relationship(back_populates="scripts")


class Voiceover(Base):
    """Represents TTS voiceover settings, MP3 audio path, and SRT subtitle output."""

    __tablename__ = "voiceovers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    script_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("scripts.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(50), nullable=False, default="edge_tts")
    voice_name: Mapped[str] = mapped_column(String(100), nullable=False, default="en-IN-NeerjaNeural")
    language: Mapped[str] = mapped_column(String(40), nullable=False, default="en-IN")
    speech_rate: Mapped[str] = mapped_column(String(20), nullable=False, default="+0%")
    pitch: Mapped[str] = mapped_column(String(20), nullable=False, default="+0Hz")
    pronunciation_map_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    direction_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    audio_path: Mapped[str] = mapped_column(ProjectPath(300), nullable=False, default="")
    subtitle_path: Mapped[str] = mapped_column(ProjectPath(300), nullable=False, default="")
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=None)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="Pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    idea: Mapped["VideoIdea"] = relationship(back_populates="voiceovers")


class MediaAsset(Base):
    """Represents original, licensed, or authorized visual/music assets for video production."""

    __tablename__ = "media_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=True, index=True
    )
    asset_type: Mapped[str] = mapped_column(String(30), nullable=False, default="image")
    file_path: Mapped[str] = mapped_column(ProjectPath(350), nullable=False)
    scene_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=None)
    license_status: Mapped[str] = mapped_column(String(60), nullable=False, default="Original Creation")
    license_source: Mapped[str] = mapped_column(String(250), nullable=False, default="")
    rights_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    width: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    provider: Mapped[str] = mapped_column(String(40), nullable=False, default="manual_upload")
    external_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    attribution_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    idea: Mapped[Optional["VideoIdea"]] = relationship(back_populates="media_assets")


class GeneratedVideo(Base):
    """Represents video timeline plans, previews, validation results, and final drafts."""

    __tablename__ = "generated_videos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    voiceover_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("voiceovers.id", ondelete="SET NULL"), nullable=True
    )
    aspect_ratio: Mapped[str] = mapped_column(String(20), nullable=False, default="16:9")
    resolution: Mapped[str] = mapped_column(String(30), nullable=False, default="1280x720")
    transition_style: Mapped[str] = mapped_column(String(40), nullable=False, default="fade")
    background_music_path: Mapped[str] = mapped_column(ProjectPath(300), nullable=False, default="")
    music_volume: Mapped[float] = mapped_column(Float, nullable=False, default=0.15)
    subtitle_path: Mapped[str] = mapped_column(ProjectPath(300), nullable=False, default="")
    preview_path: Mapped[str] = mapped_column(ProjectPath(300), nullable=False, default="")
    preview_approved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=None)
    production_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    output_path: Mapped[str] = mapped_column(ProjectPath(300), nullable=False, default="")
    engine: Mapped[str] = mapped_column(String(50), nullable=False, default="FFmpeg")
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="Disabled (Policy)")
    policy_blocked_reason: Mapped[str] = mapped_column(
        String(250),
        nullable=False,
        default="Disabled until FFmpeg is approved under Device Guard policy.",
    )
    validation_report_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    timeline_plan_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    ffmpeg_command: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    idea: Mapped["VideoIdea"] = relationship(back_populates="generated_videos")


class Thumbnail(Base):
    """Represents thumbnail concepts, Pillow compositions, and saved variations."""

    __tablename__ = "thumbnails"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    variant_label: Mapped[str] = mapped_column(String(80), nullable=False, default="Variant A")
    format_type: Mapped[str] = mapped_column(String(30), nullable=False, default="16:9 Long-form")
    concept_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    overlay_text: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    subtitle_text: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    theme_palette: Mapped[str] = mapped_column(String(60), nullable=False, default="Midnight Indigo & Amber")
    brand_name: Mapped[str] = mapped_column(String(80), nullable=False, default="YouTube AI Studio")
    image_path: Mapped[str] = mapped_column(ProjectPath(300), nullable=False, default="")
    width: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_selected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    composition_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="Draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    idea: Mapped["VideoIdea"] = relationship(back_populates="thumbnails")


class ApprovalRequest(Base):
    """Represents a human-in-the-loop approval record at Topic, Script, or Final gates."""

    __tablename__ = "approval_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    gate_stage: Mapped[str] = mapped_column(String(50), nullable=False)
    decision: Mapped[str] = mapped_column(String(40), nullable=False, default="Pending")
    reviewer_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    approved_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_superseded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    idea: Mapped["VideoIdea"] = relationship(back_populates="approval_requests")


class PublishingHistory(Base):
    """Represents publishing queue / attempt history (auto-publishing disabled)."""

    __tablename__ = "publishing_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    platform: Mapped[str] = mapped_column(String(30), nullable=False, default="YouTube")
    youtube_video_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    privacy_status: Mapped[str] = mapped_column(String(30), nullable=False, default="private")
    youtube_category_id: Mapped[str] = mapped_column(String(20), nullable=False, default="28")
    scheduled_publish_at: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    thumbnail_uploaded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="Draft")
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    idea: Mapped["VideoIdea"] = relationship(back_populates="publishing_history")


class Analytics(Base):
    """Schema placeholder for future real YouTube Analytics snapshots (no fake rows)."""

    __tablename__ = "analytics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=True, index=True
    )
    metric_date: Mapped[str] = mapped_column(String(20), nullable=False)
    youtube_video_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(50), nullable=False, default="YouTube Analytics API")
    views: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    watch_time_minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    avg_view_duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    subscribers_gained: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    subscribers_lost: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    likes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    comments: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    ctr_percent: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    snapshot_window: Mapped[str] = mapped_column(String(20), nullable=False, default="daily")
    engaged_views: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    viewed_vs_swiped_percent: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    avg_percentage_viewed: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    shares: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status_note: Mapped[str] = mapped_column(String(120), nullable=False, default="Not Connected")
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    idea: Mapped[Optional["VideoIdea"]] = relationship(back_populates="analytics_records")


class ActivityLog(Base):
    """Audit trail of local studio actions."""

    __tablename__ = "activity_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    stage: Mapped[str] = mapped_column(String(50), nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    details: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class StudioPreference(Base):
    """Non-secret workspace preferences stored in SQLite."""

    __tablename__ = "studio_preferences"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class WeeklyContentPlan(Base):
    """Weekly content planning slots managed manually or by APScheduler."""

    __tablename__ = "weekly_content_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    week_start_date: Mapped[str] = mapped_column(String(20), nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False, default="AI")
    topic_seed: Mapped[str] = mapped_column(String(200), nullable=False)
    target_format: Mapped[str] = mapped_column(String(40), nullable=False, default="Long-form (5-10m)")
    intended_privacy: Mapped[str] = mapped_column(String(30), nullable=False, default="private")
    auto_produce: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    idea_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="Planned")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class Notification(Base):
    """In-app notifications emitted when videos are ready or jobs encounter issues."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=True, index=True
    )
    level: Mapped[str] = mapped_column(String(20), nullable=False, default="info")
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_read: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class AutomationJobLog(Base):
    """Audit trail for APScheduler background job runs and retries."""

    __tablename__ = "automation_job_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(80), nullable=False)
    job_name: Mapped[str] = mapped_column(String(120), nullable=False)
    trigger_source: Mapped[str] = mapped_column(String(40), nullable=False, default="scheduler")
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    details: Mapped[str] = mapped_column(Text, nullable=False, default="")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class SchemaMigration(Base):
    """Tracks applied SQLite schema migrations by version."""

    __tablename__ = "schema_migrations"

    version: Mapped[str] = mapped_column(String(60), primary_key=True)
    description: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ChannelScheduleRule(Base):
    """Customizable publishing frequency and format mix rules."""

    __tablename__ = "channel_schedule_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    cadence_type: Mapped[str] = mapped_column(String(30), nullable=False, default="weekly")
    interval_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=None)
    days_of_week_json: Mapped[str] = mapped_column(Text, nullable=False, default='["mon","thu"]')
    publish_time_local: Mapped[str] = mapped_column(String(10), nullable=False, default="18:00")
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Kolkata")
    format_mix_json: Mapped[str] = mapped_column(Text, nullable=False, default='{"Long-form (5-10m)": 1}')
    categories_json: Mapped[str] = mapped_column(Text, nullable=False, default='["AI","Technology"]')
    default_privacy: Mapped[str] = mapped_column(String(30), nullable=False, default="private")
    upload_mode: Mapped[str] = mapped_column(String(40), nullable=False, default="youtube_schedule_publishAt")
    lead_time_days: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class PipelineJob(Base):
    """Durable SQLite-backed job queue for out-of-process hybrid automation workers."""

    __tablename__ = "pipeline_jobs"
    __table_args__ = (
        Index("ix_pipeline_jobs_claim", "status", "run_after", "priority"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=True, index=True
    )
    job_type: Mapped[str] = mapped_column(String(60), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=50)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    locked_by: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    locked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class QualityReport(Base):
    """Automated QA, claim safety, duration, SEO, and copyright audit report."""

    __tablename__ = "quality_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    overall_status: Mapped[str] = mapped_column(String(30), nullable=False, default="failed")
    score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    checks_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    blocking_issues_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    audit_kind: Mapped[str] = mapped_column(String(30), nullable=False, default="standard")
    readiness_breakdown_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    optimization_payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    eligibility_status: Mapped[str] = mapped_column(String(40), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class PublishScheduleQueue(Base):
    """Post-approval scheduled publishing queue bound to a signed Publishing Approval."""

    __tablename__ = "publish_schedule_queue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    approval_request_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("approval_requests.id", ondelete="SET NULL"), nullable=True
    )
    approved_privacy: Mapped[str] = mapped_column(String(30), nullable=False, default="private")
    target_publish_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    upload_mode: Mapped[str] = mapped_column(String(40), nullable=False, default="youtube_schedule_publishAt")
    youtube_category_id: Mapped[str] = mapped_column(String(20), nullable=False, default="28")
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="scheduled")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class LibraryAsset(Base):
    """A reusable, channel-wide asset (music now; images and clips later) with its licence proof.

    One row per file: ``sha256`` and (``provider``, ``external_id``) are unique, so the same track or picture
    is never stored twice.
    """

    __tablename__ = "library_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="music", index=True)
    category: Mapped[str] = mapped_column(String(40), nullable=False, default="", index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    creator: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    mood: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    file_path: Mapped[str] = mapped_column(ProjectPath(350), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    file_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    width: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    provider: Mapped[str] = mapped_column(String(40), nullable=False, default="manual_upload")
    external_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    source_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    license_status: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    license_variant: Mapped[str] = mapped_column(String(30), nullable=False, default="")
    license_url: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    license_source: Mapped[str] = mapped_column(String(250), nullable=False, default="")
    attribution_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    license_proof_path: Mapped[str] = mapped_column(ProjectPath(350), nullable=False, default="")
    favourite: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    thumb_path: Mapped[str] = mapped_column(ProjectPath(350), nullable=False, default="")
    # 64-bit difference hash (hex) of the picture or a clip's frame, for spotting near-duplicates.
    phash: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    duplicate_of: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    downloaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (Index("ix_library_assets_provider_external", "provider", "external_id"),)


class AssetTag(Base):
    """A search tag on a library asset."""

    __tablename__ = "asset_tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_id: Mapped[int] = mapped_column(
        ForeignKey("library_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tag: Mapped[str] = mapped_column(String(60), nullable=False, index=True)


class AssetUsage(Base):
    """Each time a library asset is used in a video (for rotation, 'delete unused' and licence audits)."""

    __tablename__ = "asset_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_id: Mapped[int] = mapped_column(
        ForeignKey("library_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    idea_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("video_ideas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    scene_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    role: Mapped[str] = mapped_column(String(30), nullable=False, default="music")
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
