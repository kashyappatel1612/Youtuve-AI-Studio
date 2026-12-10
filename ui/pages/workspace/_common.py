"""Shared UI helpers for the 8-step Video Workspace."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.workflow import get_stage_index, normalize_stage_name
from services.project_service import invalidate_downstream_approvals, submit_approval_decision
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


def invalidate_if_edited_after_approval(
    db_path: Path,
    idea: dict[str, Any],
    edited_stage: str,
    reason: str,
) -> bool:
    """If an already-approved gate covers `edited_stage`, invalidate downstream approvals & mark redo."""
    norm = normalize_stage_name(edited_stage)
    idea_id = int(idea["id"])
    topic_ok, _ = db.has_stage_approval(db_path, idea_id, ("Topic Approval",))
    script_ok, _ = db.has_stage_approval(db_path, idea_id, ("Script Approval",))
    pub_ok, _ = db.has_stage_approval(db_path, idea_id, ("Publishing Approval", "Final Approval"))
    idx = get_stage_index(norm)

    needs_invalidation = False
    if idx <= get_stage_index("Topic Approval") and (topic_ok or script_ok or pub_ok or idea.get("video_preview_approved")):
        needs_invalidation = True
    elif idx <= get_stage_index("Script Approval") and (script_ok or pub_ok or idea.get("video_preview_approved")):
        needs_invalidation = True
    elif pub_ok or idea.get("video_preview_approved"):
        needs_invalidation = True

    if needs_invalidation:
        invalidate_downstream_approvals(db_path, idea_id, from_stage=norm, reason=reason)
        return True
    return False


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
    return ok, msg
