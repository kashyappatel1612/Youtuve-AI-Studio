"""Shared Streamlit UI styling, navigation, status badges, and error boundary."""

from __future__ import annotations

import html
from typing import Any, Callable

import streamlit as st

from core.logger import get_logger
from core.workflow import WORKFLOW_STAGES, get_stage_index

logger = get_logger("ui")

PAGE_DEFINITIONS: tuple[tuple[str, str], ...] = (
    ("Home", "🏠"),
    ("Videos", "🎬"),
    ("Calendar", "🗓️"),
    ("Analytics", "📊"),
    ("Settings", "⚙️"),
)

LEGACY_TOOL_PAGES: tuple[str, ...] = (
    "Overview",
    "Topic Research",
    "Content Calendar",
    "Script Studio",
    "Voiceover Studio",
    "Video Production",
    "Thumbnail Studio",
    "SEO Studio",
    "Approval Center",
    "YouTube Publishing",
)

PAGE_NAMES: tuple[str, ...] = tuple(name for name, _ in PAGE_DEFINITIONS)


def inject_lightweight_css() -> None:
    """Inject calm dark-mode CSS optimized for 1920x1080 readability and spacious cards."""
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.5rem;
            padding-bottom: 2.5rem;
            max-width: 1420px;
        }
        [data-testid="stSidebar"] {
            background-color: #0F172A;
            border-right: 1px solid rgba(148, 163, 184, 0.14);
        }
        .studio-badge {
            display: inline-block;
            padding: 0.24rem 0.65rem;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            border: 1px solid rgba(148, 163, 184, 0.28);
            vertical-align: middle;
        }
        .badge-ok { background: rgba(34, 197, 94, 0.16); color: #4ADE80; border-color: rgba(74, 222, 128, 0.35); }
        .badge-warn { background: rgba(245, 158, 11, 0.18); color: #FBBF24; border-color: rgba(251, 191, 36, 0.38); }
        .badge-blocked { background: rgba(239, 68, 68, 0.16); color: #F87171; border-color: rgba(248, 113, 113, 0.38); }
        .badge-neutral { background: rgba(148, 163, 184, 0.14); color: #CBD5E1; border-color: rgba(148, 163, 184, 0.28); }
        .studio-card {
            padding: 1rem 1.15rem;
            border-radius: 0.75rem;
            background: #131C31;
            border: 1px solid rgba(148, 163, 184, 0.16);
            margin-bottom: 0.85rem;
        }
        .step-pill {
            padding: 0.45rem 0.55rem;
            border-radius: 0.5rem;
            border: 1px solid rgba(148, 163, 184, 0.22);
            background: #0F172A;
            font-size: 0.78rem;
            text-align: center;
            margin-bottom: 0.35rem;
        }
        .step-done { border-color: rgba(74, 222, 128, 0.45); background: rgba(34, 197, 94, 0.12); color: #86EFAC; }
        .step-current { border-color: #3B82F6; background: rgba(59, 130, 246, 0.2); color: #EFF6FF; font-weight: 600; }
        .step-redo { border-color: #F59E0B; background: rgba(245, 158, 11, 0.18); color: #FDE68A; font-weight: 600; }
        .step-issue { border-color: #EF4444; background: rgba(239, 68, 68, 0.16); color: #FCA5A5; font-weight: 600; }
        .step-locked { opacity: 0.55; color: #94A3B8; }
        .pipeline-step {
            padding: 0.45rem 0.6rem;
            border-radius: 0.45rem;
            border: 1px solid rgba(148, 163, 184, 0.24);
            font-size: 0.8rem;
            text-align: center;
            margin-bottom: 0.4rem;
        }
        .pipeline-current { border-color: #3B82F6; background: rgba(59, 130, 246, 0.18); font-weight: 600; }
        .pipeline-done { border-color: rgba(74, 222, 128, 0.45); background: rgba(34, 197, 94, 0.12); }
        .pipeline-disabled { border-color: rgba(248, 113, 113, 0.4); background: rgba(239, 68, 68, 0.1); }
        .studio-table-wrap {
            overflow-x: auto;
            border: 1px solid rgba(148, 163, 184, 0.2);
            border-radius: 0.6rem;
            margin-bottom: 0.85rem;
        }
        .studio-table {
            width: 100%;
            border-collapse: collapse;
            font-size: 0.9rem;
        }
        .studio-table th, .studio-table td {
            text-align: left;
            padding: 0.55rem 0.75rem;
            border-bottom: 1px solid rgba(148, 163, 184, 0.15);
        }
        .studio-table th {
            background: rgba(148, 163, 184, 0.08);
            font-weight: 600;
            color: #E2E8F0;
        }
        .studio-table tr:last-child td { border-bottom: none; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_table(rows: list[dict[str, Any]], empty_message: str = "No records yet.") -> None:
    """Render a lightweight, pandas-free responsive HTML table."""
    if not rows:
        st.caption(empty_message)
        return

    headers = list(rows[0].keys())
    head_html = "".join(f"<th>{html.escape(str(col))}</th>" for col in headers)
    body_rows = []
    for row in rows:
        cells = "".join(f"<td>{html.escape(str(row.get(col, '')))}</td>" for col in headers)
        body_rows.append(f"<tr>{cells}</tr>")
    table_html = (
        '<div class="studio-table-wrap"><table class="studio-table">'
        f"<thead><tr>{head_html}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table></div>"
    )
    st.markdown(table_html, unsafe_allow_html=True)


def badge_html(label: str, kind: str = "neutral") -> str:
    """Return safe HTML for a compact status pill."""
    css_class = {
        "ok": "badge-ok",
        "warn": "badge-warn",
        "blocked": "badge-blocked",
        "neutral": "badge-neutral",
    }.get(kind, "badge-neutral")
    return f'<span class="studio-badge {css_class}">{html.escape(label)}</span>'


def render_page_header(
    title: str,
    subtitle: str,
    status_label: str = "Foundation Ready",
    status_kind: str = "neutral",
) -> None:
    """Render a consistent header with an inline status pill."""
    col_title, col_badge = st.columns([4, 1])
    with col_title:
        st.title(title)
        st.caption(subtitle)
    with col_badge:
        st.markdown(
            f"<div style='text-align:right; padding-top:0.8rem;'>{badge_html(status_label, status_kind)}</div>",
            unsafe_allow_html=True,
        )
    st.divider()


def render_project_selector(
    projects: list[dict[str, Any]],
    key_prefix: str,
    empty_message: str = "No projects in local database yet. Create one in **Topic Research** first.",
) -> dict[str, Any] | None:
    """Render a reusable dropdown to pick an active SQLite project."""
    if not projects:
        st.info(empty_message)
        return None

    options = {
        f"#{p['id']} — {p['title']} [{p['current_stage']} · {p['stage_status']}]": p
        for p in projects
    }
    labels = list(options.keys())
    selected_idx = 0
    remembered_id = st.session_state.get("selected_project_id")
    if remembered_id is not None:
        for idx, p in enumerate(projects):
            if p["id"] == remembered_id:
                selected_idx = idx
                break

    selected_label = st.selectbox(
        "Active Project",
        options=labels,
        index=selected_idx,
        key=f"{key_prefix}_project_select",
    )
    selected_project = options[selected_label]
    st.session_state["selected_project_id"] = selected_project["id"]
    return selected_project


def render_workflow_strip(current_stage: str | None, ffmpeg_enabled: bool) -> None:
    """Render a compact responsive summary of the 13-stage workflow."""
    current_idx = get_stage_index(current_stage) if current_stage else -1

    for row_start in range(0, len(WORKFLOW_STAGES), 5):
        cols = st.columns(5)
        for offset, col in enumerate(cols):
            idx = row_start + offset
            if idx >= len(WORKFLOW_STAGES):
                continue
            stage = WORKFLOW_STAGES[idx]
            classes = ["pipeline-step"]
            suffix = ""
            if stage == "Video Rendering" and not ffmpeg_enabled:
                classes.append("pipeline-disabled")
                suffix = "<br/><small>Policy Gated</small>"
            elif current_idx == idx:
                classes.append("pipeline-current")
                suffix = "<br/><small>Current</small>"
            elif current_idx > idx:
                classes.append("pipeline-done")
                suffix = "<br/><small>Completed</small>"
            else:
                suffix = "<br/><small>Pending</small>"

            with col:
                st.markdown(
                    f'<div class="{" ".join(classes)}">{idx + 1}. {html.escape(stage)}{suffix}</div>',
                    unsafe_allow_html=True,
                )


def run_with_error_boundary(render_fn: Callable[..., None], *args: Any, **kwargs: Any) -> None:
    """Execute a page render function safely and surface friendly errors with recovery."""
    try:
        render_fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unhandled UI error in %s: %s", getattr(render_fn, "__name__", "page"), exc)
        st.error(
            "Something went wrong loading this screen. Try refreshing below, or check Settings -> Logs if it continues."
        )
        if st.button("Try again", key="global_retry_btn"):
            st.rerun()
        with st.expander("Technical Error Details"):
            st.code(str(exc))


def render_empty_state(title: str, next_step: str) -> None:
    """Display a calm, helpful empty state telling the user what to do next."""
    st.info(f"**{title}** — {next_step}")


def render_friendly_error(
    what_happened: str,
    how_to_fix: str,
    retry_key: str | None = None,
) -> bool:
    """Show a plain-language error message with how to fix it and an optional Try again button."""
    st.error(f"**What happened:** {what_happened}\n\n**How to fix:** {how_to_fix}")
    if retry_key:
        return st.button("Try again", key=retry_key)
    return False


def render_workspace_stepper(step_states: list[Any]) -> None:
    """Render compact 8-step workspace progress bar (done / current / redo / locked / issue)."""
    cols = st.columns(len(step_states))
    icon_map = {
        "done": "✓",
        "current": "●",
        "redo": "↻",
        "issue": "!",
        "locked": "•",
    }
    label_map = {
        "done": "Done",
        "current": "Current",
        "redo": "Needs redo",
        "issue": "Needs fix",
        "locked": "Locked",
    }
    css_map = {
        "done": "step-done",
        "current": "step-current",
        "redo": "step-redo",
        "issue": "step-issue",
        "locked": "step-locked",
    }
    for idx, step in enumerate(step_states):
        with cols[idx]:
            ic = icon_map.get(step.status, "•")
            sub = label_map.get(step.status, "")
            cls = css_map.get(step.status, "step-locked")
            st.markdown(
                f'<div class="step-pill {cls}">{ic} {html.escape(step.label)}<br/><small>{sub}</small></div>',
                unsafe_allow_html=True,
            )
