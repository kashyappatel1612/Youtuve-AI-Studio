"""Main Streamlit entrypoint for YouTube AI Studio (Foundation Phase)."""

from __future__ import annotations

import importlib
from typing import Callable

import streamlit as st

import core.database as _db_mod
import core.models as _models_mod
import ui.layout as _layout_mod


def _reload_stale_modules() -> None:
    """Streamlit hot-reload only re-runs app.py; reload core modules that predate newer code.

    Each check looks for an attribute added in a later stage. When it's missing, the process is
    still holding an old copy of the module, so it is reloaded in dependency order.
    """
    if not hasattr(_models_mod.VideoIdea, "is_archived"):
        importlib.reload(_models_mod)
    if not hasattr(_db_mod, "CURRENT_SCHEMA_VERSION") or not hasattr(_db_mod, "ensure_schema_current"):
        importlib.reload(_db_mod)
    if not hasattr(_layout_mod, "render_workspace_stepper"):
        importlib.reload(_layout_mod)


_reload_stale_modules()

from config.settings import AppConfig, ensure_runtime_dirs, load_config
from core.database import CURRENT_SCHEMA_VERSION, ensure_schema_current, init_db
from core.logger import get_logger, setup_logging
from services.scheduler_service import get_scheduler
from services.youtube_auth import get_auth_status
from ui.layout import (
    PAGE_ALIASES,
    SIDEBAR_KEYS,
    SIDEBAR_LABELS,
    SIDEBAR_SECTIONS,
    inject_lightweight_css,
    run_with_error_boundary,
)
from ui.pages import (
    analytics,
    approval_center,
    content_calendar,
    home,
    overview,
    quality_audit,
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
    "Quality Audit": quality_audit.render,
}


# Cache key includes the AppConfig field names so adding a setting automatically rebuilds the cached
# runtime after a hot reload (no manual "does the cached config have field X?" checks needed).
_CONFIG_SIGNATURE = tuple(AppConfig.__dataclass_fields__)


@st.cache_resource
def bootstrap_runtime(
    schema_version: str = CURRENT_SCHEMA_VERSION,
    config_signature: tuple[str, ...] = _CONFIG_SIGNATURE,
) -> AppConfig:
    """Initialize config, directories, logging, and SQLite schema once per schema version."""
    config = load_config()
    ensure_runtime_dirs(config)
    setup_logging(config.logs_dir, config.log_level)
    init_db(config.db_path)
    get_scheduler(config, start_if_enabled=config.automation_enabled)
    get_logger("app").info("Runtime bootstrapped (env=%s, schema=%s)", config.app_env, schema_version)
    return config


def render_sidebar(config: AppConfig) -> str:
    """Sidebar with every studio section, grouped Studio / Create / Grow."""
    group_of = {key: group for group, key, _ in SIDEBAR_SECTIONS}

    def _label(key: str) -> str:
        label = SIDEBAR_LABELS.get(key, key)
        prev = SIDEBAR_KEYS[SIDEBAR_KEYS.index(key) - 1] if SIDEBAR_KEYS.index(key) else None
        # Show the group name on the first item of each group.
        return f"{label}" if prev and group_of[prev] == group_of[key] else f"{label}   ·  {group_of[key]}"

    with st.sidebar:
        st.markdown("### AI Studio")
        if st.session_state.get("nav_page_radio") not in SIDEBAR_KEYS:
            st.session_state["nav_page_radio"] = "Home"
        selected_page = st.radio(
            "Navigation",
            options=list(SIDEBAR_KEYS),
            format_func=_label,
            label_visibility="collapsed",
            key="nav_page_radio",
        )
        st.divider()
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
        config = bootstrap_runtime(CURRENT_SCHEMA_VERSION, _CONFIG_SIGNATURE)
        ensure_schema_current(config.db_path)
    except Exception as exc:  # noqa: BLE001
        st.error("Failed to initialize YouTube AI Studio runtime.")
        st.code(str(exc))
        return

    pending_page = st.session_state.pop("pending_nav_page", None)
    if pending_page:
        pending_page = PAGE_ALIASES.get(pending_page, pending_page)
        if pending_page in SIDEBAR_KEYS:
            st.session_state["nav_page_radio"] = pending_page
        if st.session_state.get("active_tool_page") not in (None, pending_page):
            st.session_state.pop("active_tool_page", None)
        # A programmatic jump is not a manual sidebar click: keep the "back to workspace" link.
        st.session_state["_last_nav_radio"] = st.session_state.get("nav_page_radio")

    prev_nav = st.session_state.get("_last_nav_radio")
    selected_page = render_sidebar(config)
    cur_nav = st.session_state.get("nav_page_radio")
    if prev_nav is not None and cur_nav != prev_nav:
        st.session_state.pop("active_tool_page", None)
    st.session_state["_last_nav_radio"] = cur_nav

    route_page = selected_page
    opened_from_workspace = st.session_state.get("active_tool_page") == route_page and route_page != "Videos"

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

    if opened_from_workspace:
        if st.button("<- Back to video workspace", key="legacy_to_hub"):
            st.session_state.pop("active_tool_page", None)
            st.session_state["pending_nav_page"] = "Videos"
            st.rerun()

    page_renderer = PAGE_REGISTRY.get(route_page, home.render)
    run_with_error_boundary(page_renderer, config)


if __name__ == "__main__":
    main()
