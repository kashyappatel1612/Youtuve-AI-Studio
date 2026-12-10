"""Videos Workspace: left 8-step vertical column + right step workspace matching reference layout."""

from __future__ import annotations

from typing import Callable

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.workflow_view import (
    StepState,
    get_home_bucket,
    get_workspace_step_states,
    is_short_video,
    stage_to_workspace_step,
)
from ui.layout import render_empty_state
from ui.pages.workspace import (
    step_approval,
    step_publish,
    step_script,
    step_seo,
    step_thumbnail,
    step_topic,
    step_video,
    step_voiceover,
)

STEP_RENDERERS: dict[str, Callable[[AppConfig, dict], None]] = {
    "Topic": step_topic.render,
    "Script": step_script.render,
    "Voiceover": step_voiceover.render,
    "Video": step_video.render,
    "Thumbnail": step_thumbnail.render,
    "SEO": step_seo.render,
    "Approval": step_approval.render,
    "Publish": step_publish.render,
}


def _inject_step_rail_css(states: list[StepState], viewing_step: str) -> None:
    """Style each of the 8 left-column step buttons so all 8 fit above the fold at 1920x1080."""
    rules: list[str] = [
        ".st-key-ws_step_rail [data-testid='stVerticalBlock'] { gap: 0.34rem !important; }",
        ".st-key-ws_step_rail button, .st-key-ws_step_rail button > div {"
        "  text-align: left !important;"
        "  justify-content: flex-start !important;"
        "  align-items: flex-start !important;"
        "  width: 100% !important;"
        "}"
        ".st-key-ws_step_rail button {"
        "  padding: 0.38rem 0.72rem !important;"
        "  min-height: 2.95rem !important;"
        "  line-height: 1.18 !important;"
        "  border-radius: 0.55rem !important;"
        "  background-color: #1A1F28 !important;"
        "  border: 1px solid rgba(148, 163, 184, 0.22) !important;"
        "}",
        ".st-key-ws_step_rail [data-testid='stMarkdownContainer'] { text-align: left !important; width: 100% !important; }",
        ".st-key-ws_step_rail button p { margin: 0 !important; font-size: 0.87rem !important; line-height: 1.2 !important; }",
    ]
    for st_obj in states:
        sel = f".st-key-ws_step_{st_obj.key} button"
        if st_obj.key == viewing_step:
            rules.append(
                f"{sel} {{ border: 1.5px solid #EF5350 !important; background-color: rgba(239, 83, 80, 0.14) !important; }}"
            )
        elif st_obj.status == "redo":
            rules.append(
                f"{sel} {{ border: 1px solid rgba(245, 158, 11, 0.65) !important; background-color: rgba(245, 158, 11, 0.08) !important; }}"
            )
        elif st_obj.status == "issue":
            rules.append(
                f"{sel} {{ border: 1px solid rgba(239, 68, 68, 0.65) !important; background-color: rgba(239, 68, 68, 0.10) !important; }}"
            )
        elif st_obj.status == "locked":
            rules.append(f"{sel} {{ opacity: 0.52 !important; background-color: #161A22 !important; }}")
    st.markdown(f"<style>{''.join(rules)}</style>", unsafe_allow_html=True)


def _format_step_button_label(step: StepState) -> str:
    status_text = {
        "done": ":green[Done]",
        "current": ":red[Current]",
        "redo": ":orange[Needs redo]",
        "issue": ":red[Needs fix]",
        "locked": "Locked",
    }.get(step.status, "Locked")
    return f"**{step.label}**  \n{status_text}"


def render(config: AppConfig) -> None:
    """Render the 8-step Video Workspace cleanly without horizontal clipping or left-rail scrolling."""
    active_list = db.list_video_ideas(config.db_path)
    if not active_list:
        st.title("Videos")
        render_empty_state(
            "No active videos yet",
            "Go to **Home** and click **+ New video** to add your first video idea.",
        )
        if st.button("Go to Home", type="primary", key="videos_empty_home"):
            st.session_state["pending_nav_page"] = "Home"
            st.rerun()
        return

    selected_id = st.session_state.get("selected_project_id")
    default_idx = next((i for i, item in enumerate(active_list) if item["id"] == selected_id), 0)
    cur_proj = active_list[default_idx]

    # Top Header Bar: Title + Format/Bucket subtitle | Switcher | Archive button
    h_title, h_switch, h_arch = st.columns([3.0, 1.5, 0.8], vertical_alignment="center")
    with h_switch:
        labels = [f"#{p['id']} · {p['title']}" for p in active_list]
        chosen = st.selectbox(
            "Video",
            options=labels,
            index=default_idx,
            label_visibility="collapsed",
            key="ws_video_switcher",
        )
        cur_proj = active_list[labels.index(chosen)]
        st.session_state["selected_project_id"] = int(cur_proj["id"])

    idea_id = int(cur_proj["id"])
    fmt_tag = "Short" if is_short_video(cur_proj) else "Long-form"
    bucket_tag = get_home_bucket(config.db_path, cur_proj)

    with h_title:
        st.title(cur_proj["title"])
        st.caption(f"{fmt_tag} · {bucket_tag}")

    with h_arch:
        if st.button("Archive", use_container_width=True, key=f"ws_arch_btn_{idea_id}"):
            st.session_state[f"ws_confirm_arch_{idea_id}"] = True

    if st.session_state.get(f"ws_confirm_arch_{idea_id}"):
        with st.container(border=True):
            c_msg, c_yes, c_no = st.columns([3.2, 1.0, 0.9], vertical_alignment="center")
            with c_msg:
                st.warning(f"Archive **#{idea_id} {cur_proj['title']}**? Nothing is deleted; you can restore it from Home.")
            with c_yes:
                if st.button("Yes, archive", type="primary", use_container_width=True, key=f"ws_arch_yes_{idea_id}"):
                    db.archive_video_idea(config.db_path, idea_id)
                    st.session_state.pop(f"ws_confirm_arch_{idea_id}", None)
                    st.session_state.pop("selected_project_id", None)
                    st.session_state["pending_nav_page"] = "Home"
                    st.session_state["flash_message"] = ("success", f"Archived video #{idea_id}.")
                    st.rerun()
            with c_no:
                if st.button("Cancel", use_container_width=True, key=f"ws_arch_no_{idea_id}"):
                    st.session_state.pop(f"ws_confirm_arch_{idea_id}", None)
                    st.rerun()

    redo_steps = list(cur_proj.get("redo_steps") or [])
    if redo_steps:
        st.warning(f"Earlier step edited — steps needing redo before publish: **{', '.join(redo_steps)}**")

    states = get_workspace_step_states(config.db_path, cur_proj)
    unlocked_keys = [s.key for s in states if s.status != "locked"]
    default_step = (
        redo_steps[0]
        if redo_steps and redo_steps[0] in unlocked_keys
        else stage_to_workspace_step(str(cur_proj.get("current_stage") or "Research"))
    )

    if st.session_state.get("workspace_video_id") != idea_id:
        st.session_state["workspace_video_id"] = idea_id
        # Preserve an explicit step passed via _open_workspace if unlocked, else default
        requested = st.session_state.get("workspace_step")
        if requested not in unlocked_keys:
            st.session_state["workspace_step"] = default_step
    elif st.session_state.get("workspace_step") not in unlocked_keys:
        st.session_state["workspace_step"] = default_step

    active_step_key = str(st.session_state.get("workspace_step") or default_step)
    _inject_step_rail_css(states, active_step_key)

    col_rail, col_panel = st.columns([1.05, 3.65], gap="medium")
    with col_rail:
        with st.container(key="ws_step_rail"):
            for step in states:
                is_locked = step.status == "locked"
                if st.button(
                    _format_step_button_label(step),
                    disabled=is_locked,
                    use_container_width=True,
                    key=f"ws_step_{step.key}",
                ):
                    st.session_state["workspace_step"] = step.key
                    st.rerun()

    with col_panel:
        renderer = STEP_RENDERERS.get(active_step_key, step_topic.render)
        renderer(config, cur_proj)
