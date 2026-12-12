"""Shared UI helpers for the 8-step Video Workspace."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.workflow import get_stage_index, normalize_stage_name
from services.project_service import (  # noqa: F401 - re-exported for the workspace steps
    invalidate_downstream_approvals,
    invalidate_if_edited_after_approval,
    submit_approval_decision,
)
from ui.layout import render_friendly_error


def get_preferred_ai_provider_name(config: AppConfig) -> str:
    """Return the workspace AI provider set in Settings, defaulting to config.ai_provider."""
    pref = db.get_preference(config.db_path, "preferred_ai_provider", "").strip().lower()
    return pref or config.ai_provider


def sync_step_draft(idea: dict[str, Any], db_path: Path, step_key: str, draft_data: dict[str, Any]) -> bool:
    """Auto-save draft to SQLite when fields change; returns True if persisted/non-empty."""
    existing = dict((idea.get("step_drafts") or {}).get(step_key) or {})
    if existing != draft_data:
        db.save_step_draft(db_path, int(idea["id"]), step_key, draft_data)
        return True
    return bool(existing)


def advance_to_step(next_step_key: str, flash: tuple[str, str] | None = None) -> None:
    """Open the next step automatically after an approval or completion action."""
    st.session_state["workspace_step"] = next_step_key
    if flash is not None:
        st.session_state["flash_message"] = flash
    st.rerun()


def render_step_card_header(
    step_num: int,
    step_title: str,
    subtitle: str,
    cta_label: str | None = None,
    cta_key: str | None = None,
    cta_disabled: bool = False,
) -> bool:
    """Render compact card header on left with primary action button at the top-right."""
    h_l, h_r = st.columns([3.8, 1.5], vertical_alignment="top")
    with h_l:
        st.subheader(f"Step {step_num}: {step_title}")
        if subtitle:
            st.caption(subtitle)
    clicked = False
    with h_r:
        if cta_label and cta_key:
            clicked = st.button(
                cta_label,
                type="primary",
                disabled=cta_disabled,
                use_container_width=True,
                key=cta_key,
            )
    return clicked


def render_production_busy_notice(config: AppConfig, idea_id: int) -> bool:
    """Show a notice and return True while this video is being produced or rendered in the background.

    The step buttons that change the script, voiceover or video are disabled meanwhile, so a second
    run can't start on top of the first (that used to double the render time and mix up the audio).
    """
    from datetime import datetime, timezone

    from services.job_queue_service import get_running_job_for_idea
    from services.video_production_service import read_render_lock

    job = get_running_job_for_idea(config.db_path, idea_id)
    lock = read_render_lock(config, idea_id)
    if job is None and lock is None:
        return False
    mins = None
    started = job.get("started_at") if job else None
    if isinstance(started, datetime):
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        mins = max(0, int((datetime.now(timezone.utc) - started).total_seconds() // 60))
    elif lock is not None:
        import time as _time

        mins = max(0, int((_time.time() - float(lock.get("started") or _time.time())) // 60))
    when = f" (started {mins} min ago)" if mins is not None else ""
    what = (
        "Automatic production is running for this video"
        if job is not None
        else "This video is being rendered"
    )
    st.info(
        f"{what}{when}: script, voiceover, pictures, video, thumbnail and SEO are made one after another. "
        "Buttons that would start them again are paused until it finishes. "
        "A Short usually takes a few minutes; the finished video then appears in Approval."
    )
    if st.button("Check progress", key=f"ws_busy_refresh_{idea_id}"):
        st.rerun()
    return True


def render_legacy_tool_shortcut(legacy_page: str, key_suffix: str) -> None:
    """Optional shortcut inside Advanced options for any legacy power-user controls."""
    if st.button(f"Open full {legacy_page} view", key=f"ws_legacy_{key_suffix}"):
        st.session_state["active_tool_page"] = legacy_page
        st.session_state["pending_nav_page"] = legacy_page
        st.rerun()


def handle_step_error(exc: Exception, how_to_fix: str, retry_key: str) -> None:
    """Render concise plain-language error with Try again button."""
    if isinstance(exc, StudioError):
        render_friendly_error(str(exc), how_to_fix, retry_key=retry_key)
    else:
        render_friendly_error(f"Unexpected error: {exc}", how_to_fix, retry_key=retry_key)


def approve_topic_and_unlock_script(config: AppConfig, idea_id: int, notes: str = "Topic approved in workspace") -> tuple[bool, str]:
    """Explicit Topic Approval check; clears redo flag and advances stage if needed."""
    ok, msg = submit_approval_decision(
        config.db_path,
        idea_id,
        "Topic Approval",
        "Approved",
        reviewer_notes=notes or "Topic approved in workspace",
        ffmpeg_enabled=config.ffmpeg_enabled,
    )
    if ok:
        db.clear_redo_step(config.db_path, idea_id, "Topic")
        # Gate 1 passed: the rest of production runs automatically up to Final Video Approval.
        from services.scheduler_service import queue_production_after_topic_approval

        _, prod_msg = queue_production_after_topic_approval(config, idea_id)
        msg = f"{msg} {prod_msg}"
    return ok, msg
