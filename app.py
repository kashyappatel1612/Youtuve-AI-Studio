"""Main Streamlit entrypoint for YouTube AI Studio (Foundation Phase)."""

from __future__ import annotations

import importlib
from typing import Callable

import streamlit as st

import core.database as _db_mod
import core.models as _models_mod
import ui.layout as _layout_mod

if not hasattr(_models_mod.VideoIdea, "is_archived"):
    _models_mod = importlib.reload(_models_mod)
if not hasattr(_db_mod, "CURRENT_SCHEMA_VERSION") or not hasattr(_db_mod, "ensure_schema_current"):
    _db_mod = importlib.reload(_db_mod)
if not hasattr(_layout_mod, "render_workspace_stepper"):
    _layout_mod = importlib.reload(_layout_mod)

from config.settings import AppConfig, ensure_runtime_dirs, load_config
from core.database import CURRENT_SCHEMA_VERSION, ensure_schema_current, get_video_idea, init_db, list_video_ideas
from core.logger import get_logger, setup_logging
from services.capability_service import get_ffmpeg_status
from services.scheduler_service import get_scheduler
from services.youtube_auth import get_auth_status
from ui.layout import (
    LEGACY_TOOL_PAGES,
    PAGE_DEFINITIONS,
    inject_lightweight_css,
    render_workspace_stepper,
    run_with_error_boundary,
)
from ui.pages import (
    analytics,
    approval_center,
    content_calendar,
    home,
    overview,
    script_studio,
    seo_studio,
    settings,
    thumbnail_studio,
    topic_research,
    video_production,
    videos,
    voiceover_studio,
    youtube_publishing,
)
from core.workflow_view import WORKSPACE_STEPS, get_four_approval_checks, get_workspace_step_states, stage_to_workspace_step

def _render_stage1_videos_hub(config: AppConfig) -> None:
    """Delegate Videos route to the Stage 2 modular 8-step workspace."""
    videos.render(config)


PAGE_REGISTRY: dict[str, Callable[[AppConfig], None]] = {
    "Home": home.render,
    "Videos": videos.render,
    "Calendar": content_calendar.render,
    "Analytics": analytics.render,
    "Settings": settings.render,
    # Existing tool pages preserved so all Home buttons and workflows stay 100% usable in Stage 1
    "Overview": overview.render,
    "Topic Research": topic_research.render,
    "Content Calendar": content_calendar.render,
    "Script Studio": script_studio.render,
    "Voiceover Studio": voiceover_studio.render,
    "Video Production": video_production.render,
    "Thumbnail Studio": thumbnail_studio.render,
    "SEO Studio": seo_studio.render,
    "Approval Center": approval_center.render,
    "YouTube Publishing": youtube_publishing.render,
}


@st.cache_resource
def bootstrap_runtime(_schema_version: str = CURRENT_SCHEMA_VERSION) -> AppConfig:
    """Initialize config, directories, logging, and SQLite schema once per schema version."""
    config = load_config()
    ensure_runtime_dirs(config)
    setup_logging(config.logs_dir, config.log_level)
    init_db(config.db_path)
    get_scheduler(config, start_if_enabled=config.automation_enabled)
    get_logger("app").info("Runtime bootstrapped (env=%s, schema=%s)", config.app_env, _schema_version)
    return config


def render_sidebar(config: AppConfig) -> str:
    """Render clean 5-item sidebar navigation matching the reference design."""
    with st.sidebar:
        st.markdown("### AI Studio")
        st.write("")

        labels = [name for name, _ in PAGE_DEFINITIONS]
        selected_page = st.radio(
            "Navigation",
            options=labels,
            label_visibility="collapsed",
            key="nav_page_radio",
        )

        st.markdown("<div style='height: 18vh;'></div>", unsafe_allow_html=True)
        yt_auth = get_auth_status(config)
        if yt_auth["authenticated"]:
            st.caption(":green[YouTube connected]")
        elif yt_auth["client_secrets_found"]:
            st.caption(":orange[YouTube ready to connect]")
        else:
            st.caption(":orange[YouTube not connected]")

    return selected_page


def main() -> None:
    """Configure Streamlit page and route to the selected dashboard view."""
    st.set_page_config(
        page_title="YouTube AI Studio",
        page_icon="🎬",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    inject_lightweight_css()

    try:
        config = bootstrap_runtime(CURRENT_SCHEMA_VERSION)
        if not hasattr(config, "visual_mode") or not hasattr(config, "render_backend"):
            bootstrap_runtime.clear()
            config = bootstrap_runtime(CURRENT_SCHEMA_VERSION)
        ensure_schema_current(config.db_path)
    except Exception as exc:  # noqa: BLE001
        st.error("Failed to initialize YouTube AI Studio runtime.")
        st.code(str(exc))
        return

    pending_page = st.session_state.pop("pending_nav_page", None)
    if pending_page:
        if pending_page in LEGACY_TOOL_PAGES:
            st.session_state["active_tool_page"] = pending_page
            st.session_state["nav_page_radio"] = "Videos"
        else:
            st.session_state.pop("active_tool_page", None)
            if any(name == pending_page for name, _ in PAGE_DEFINITIONS):
                st.session_state["nav_page_radio"] = pending_page
        # A programmatic jump is not a manual sidebar click: don't let the check below
        # clear the tool page we just opened.
        st.session_state["_last_nav_radio"] = st.session_state.get("nav_page_radio")

    prev_nav = st.session_state.get("_last_nav_radio")
    selected_page = render_sidebar(config)
    cur_nav = st.session_state.get("nav_page_radio")
    if prev_nav is not None and cur_nav != prev_nav:
        st.session_state.pop("active_tool_page", None)
    st.session_state["_last_nav_radio"] = cur_nav

    active_tool = st.session_state.get("active_tool_page") if selected_page == "Videos" else None
    route_page = active_tool or selected_page

    flash = st.session_state.pop("flash_message", None)
    if isinstance(flash, tuple) and len(flash) == 2:
        level, text = flash
        if level == "success":
            st.success(text)
        elif level == "warning":
            st.warning(text)
        elif level == "error":
            st.error(text)
        else:
            st.info(text)

    flash_toast = st.session_state.pop("flash_toast", None)
    if isinstance(flash_toast, tuple) and len(flash_toast) == 2:
        t_level, t_text = flash_toast
        t_icon = "✅" if t_level == "success" else ("⚠️" if t_level == "warning" else "❌")
        st.toast(t_text, icon=t_icon)

    if active_tool:
        nav_b1, nav_b2 = st.columns([1.2, 4])
        with nav_b1:
            if st.button("<- Back to Home", key="legacy_back_home"):
                st.session_state.pop("active_tool_page", None)
                st.session_state["pending_nav_page"] = "Home"
                st.rerun()
        with nav_b2:
            if st.button("Back to Video Workspace", key="legacy_to_hub"):
                st.session_state.pop("active_tool_page", None)
                st.rerun()

    page_renderer = PAGE_REGISTRY.get(route_page, home.render)
    run_with_error_boundary(page_renderer, config)


if __name__ == "__main__":
    main()
