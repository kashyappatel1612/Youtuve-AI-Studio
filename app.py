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
    voiceover_studio,
    youtube_publishing,
)
from core.workflow_view import WORKSPACE_STEPS, get_four_approval_checks, get_workspace_step_states, stage_to_workspace_step

def _render_stage1_videos_hub(config: AppConfig) -> None:
    """Stage-1 transitional Videos hub bridging to existing tool screens until Stage 2 builds step files."""
    st.title("Videos Workspace")
    st.caption("Pick a video and jump to any of its 8 steps. (Dedicated per-step views arrive in Stage 2.)")
    active_list = list_video_ideas(config.db_path)
    if not active_list:
        st.info("No active videos yet. Head to **Home** and click **+ New video** to get started.")
        if st.button("Go to Home", type="primary", key="vh_go_home"):
            st.session_state["pending_nav_page"] = "Home"
            st.rerun()
        return

    selected_id = st.session_state.get("selected_project_id")
    default_idx = next((i for i, p in enumerate(active_list) if p["id"] == selected_id), 0)
    labels = [f"#{p['id']} — {p['title']} [{stage_to_workspace_step(p['current_stage'])}]" for p in active_list]
    chosen_lbl = st.selectbox("Select video", options=labels, index=default_idx, key="vh_select_video")
    proj = active_list[labels.index(chosen_lbl)]
    st.session_state["selected_project_id"] = proj["id"]

    states = get_workspace_step_states(config.db_path, proj)
    render_workspace_stepper(states)

    checks = get_four_approval_checks(config.db_path, proj)
    st.caption(
        "Approval checks — "
        + " | ".join(
            f"{v['label']} ({v['step']}): {'Approved' if v['approved'] else v['decision']}"
            for v in checks.values()
        )
    )

    st.subheader("Open a step")
    cols = st.columns(4)
    for idx, step in enumerate(WORKSPACE_STEPS):
        with cols[idx % 4]:
            st.write(f"**{step['label']}**")
            if step["key"] == "Topic":
                st.caption("Includes Topic Approval")
            elif step["key"] == "Script":
                st.caption("Includes Script Approval")
            elif step["key"] == "Approval":
                st.caption("Preview + Publishing Approval")
            if st.button(f"Open {step['key']}", key=f"vh_open_{proj['id']}_{step['key']}", use_container_width=True):
                st.session_state["active_tool_page"] = step["legacy_page"]
                st.rerun()


PAGE_REGISTRY: dict[str, Callable[[AppConfig], None]] = {
    "Home": home.render,
    "Videos": _render_stage1_videos_hub,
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
    """Render clean 5-item sidebar navigation and plain-language studio status."""
    with st.sidebar:
        st.title("🎬 YouTube AI Studio")
        st.caption("Approval-gated local video studio")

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
            "Connected"
            if yt_auth["authenticated"]
            else ("Ready to connect" if yt_auth["client_secrets_found"] else "Not connected")
        )
        render_label = (
            f"Ready ({ffmpeg_status.selected_backend})"
            if ffmpeg_status.available and ffmpeg_status.selected_backend
            else ("Ready" if ffmpeg_status.available else "Export fallback")
        )
        active_count = len(list_video_ideas(config.db_path))
        st.caption("**Studio Status**")
        st.caption(f"• Active videos: {active_count}")
        st.caption(f"• Video engine: {render_label}")
        st.caption(f"• YouTube: {yt_label}")
        st.caption(f"• AI writer: {config.ai_provider.title()}")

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
            videos_label = next(
                (f"{icon} {name}" for name, icon in PAGE_DEFINITIONS if name == "Videos"),
                None,
            )
            if videos_label:
                st.session_state["nav_page_radio"] = videos_label
        else:
            st.session_state.pop("active_tool_page", None)
            matching_label = next(
                (f"{icon} {name}" for name, icon in PAGE_DEFINITIONS if name == pending_page),
                None,
            )
            if matching_label:
                st.session_state["nav_page_radio"] = matching_label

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
        nav_b1, nav_b2 = st.columns([1, 4])
        with nav_b1:
            if st.button("<- Back to Home", key="legacy_back_home"):
                st.session_state.pop("active_tool_page", None)
                st.session_state["pending_nav_page"] = "Home"
                st.rerun()
        with nav_b2:
            if st.button("All 8 steps for this video", key="legacy_to_hub"):
                st.session_state.pop("active_tool_page", None)
                st.rerun()

    page_renderer = PAGE_REGISTRY.get(route_page, home.render)
    run_with_error_boundary(page_renderer, config)


if __name__ == "__main__":
    main()
