"""Main Streamlit entrypoint for YouTube AI Studio (Foundation Phase)."""

from __future__ import annotations

from typing import Callable

import streamlit as st

from config.settings import AppConfig, ensure_runtime_dirs, load_config
from core.database import init_db
from core.logger import get_logger, setup_logging
from services.capability_service import get_ffmpeg_status
from services.scheduler_service import get_scheduler
from services.youtube_auth import get_auth_status
from ui.layout import (
    PAGE_DEFINITIONS,
    inject_lightweight_css,
    run_with_error_boundary,
)
from ui.pages import (
    analytics,
    approval_center,
    content_calendar,
    overview,
    script_studio,
    seo_studio,
    settings,
    thumbnail_studio,
    topic_research,
    video_production,
    voiceover_studio,
    youtube_publishing,
)

PAGE_REGISTRY: dict[str, Callable[[AppConfig], None]] = {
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
    "Analytics": analytics.render,
    "Settings": settings.render,
}


@st.cache_resource
def bootstrap_runtime() -> AppConfig:
    """Initialize config, directories, logging, and SQLite schema once per process."""
    config = load_config()
    ensure_runtime_dirs(config)
    setup_logging(config.logs_dir, config.log_level)
    init_db(config.db_path)
    get_scheduler(config, start_if_enabled=config.automation_enabled)
    get_logger("app").info("Runtime bootstrapped (env=%s)", config.app_env)
    return config


def render_sidebar(config: AppConfig) -> str:
    """Render sidebar navigation and compact policy/status summary."""
    with st.sidebar:
        st.title("🎬 YouTube AI Studio")
        st.caption("Lightweight Local Studio · Approval-Gated Pipeline")

        labels = [f"{icon} {name}" for name, icon in PAGE_DEFINITIONS]
        selected_label = st.radio(
            "Navigation",
            options=labels,
            label_visibility="collapsed",
            key="nav_page_radio",
        )
        selected_page = selected_label.split(" ", 1)[1]

        st.divider()
        ffmpeg_status = get_ffmpeg_status(config)
        yt_auth = get_auth_status(config)
        yt_label = (
            "Connected (OAuth)"
            if yt_auth["authenticated"]
            else ("Secret Ready" if yt_auth["client_secrets_found"] else "Not Connected")
        )
        st.caption("**Environment Status**")
        st.caption("• SQLite: Ready")
        st.caption(f"• Video Production: {ffmpeg_status.status_label}")
        st.caption(f"• YouTube OAuth: {yt_label}")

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
        config = bootstrap_runtime()
        if not hasattr(config, "visual_mode") or not hasattr(config, "render_backend"):
            bootstrap_runtime.clear()
            config = load_config()
    except Exception as exc:  # noqa: BLE001
        st.error("Failed to initialize YouTube AI Studio runtime.")
        st.code(str(exc))
        return

    pending_page = st.session_state.pop("pending_nav_page", None)
    if pending_page:
        matching_label = next(
            (f"{icon} {name}" for name, icon in PAGE_DEFINITIONS if name == pending_page),
            None,
        )
        if matching_label:
            st.session_state["nav_page_radio"] = matching_label

    selected_page = render_sidebar(config)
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

    page_renderer = PAGE_REGISTRY.get(selected_page, overview.render)
    run_with_error_boundary(page_renderer, config)


if __name__ == "__main__":
    main()
