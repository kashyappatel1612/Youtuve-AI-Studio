"""Shared Streamlit UI styling, navigation, status badges, and error boundary."""

from __future__ import annotations

import html
from typing import Any, Callable

import streamlit as st

from core.logger import get_logger
from core.workflow import WORKFLOW_STAGES, get_stage_index

logger = get_logger("ui")

PAGE_DEFINITIONS: tuple[tuple[str, str], ...] = (
    ("Overview", "🏠"),
    ("Topic Research", "🔎"),
    ("Content Calendar", "🗓️"),
    ("Script Studio", "📝"),
    ("Voiceover Studio", "🎙️"),
    ("Video Production", "🎬"),
    ("Thumbnail Studio", "🖼️"),
    ("SEO Studio", "📈"),
    ("Approval Center", "✅"),
    ("YouTube Publishing", "📤"),
    ("Analytics", "📊"),
    ("Settings", "⚙️"),
)

PAGE_NAMES: tuple[str, ...] = tuple(name for name, _ in PAGE_DEFINITIONS)


def inject_lightweight_css() -> None:
    """Inject minimal, theme-safe CSS for responsive cards and badges."""
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.4rem;
            padding-bottom: 2rem;
            max-width: 1280px;
        }
        .studio-badge {
            display: inline-block;
            padding: 0.22rem 0.6rem;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            border: 1px solid rgba(128, 128, 128, 0.35);
            vertical-align: middle;
        }
        .badge-ok { background: rgba(34, 197, 94, 0.14); color: #16a34a; border-color: rgba(34, 197, 94, 0.4); }
        .badge-warn { background: rgba(234, 179, 8, 0.16); color: #ca8a04; border-color: rgba(234, 179, 8, 0.4); }
        .badge-blocked { background: rgba(239, 68, 68, 0.14); color: #dc2626; border-color: rgba(239, 68, 68, 0.4); }
        .badge-neutral { background: rgba(100, 116, 139, 0.14); color: inherit; border-color: rgba(100, 116, 139, 0.35); }
        .studio-card {
            padding: 0.9rem 1rem;
            border-radius: 0.6rem;
            border: 1px solid rgba(128, 128, 128, 0.25);
            margin-bottom: 0.75rem;
        }
        .pipeline-step {
            padding: 0.45rem 0.6rem;
            border-radius: 0.45rem;
            border: 1px solid rgba(128, 128, 128, 0.25);
            font-size: 0.8rem;
            text-align: center;
            margin-bottom: 0.4rem;
        }
        .pipeline-current {
            border-color: #2563eb;
            background: rgba(37, 99, 235, 0.12);
            font-weight: 600;
        }
        .pipeline-done {
            border-color: rgba(34, 197, 94, 0.45);
            background: rgba(34, 197, 94, 0.1);
        }
        .pipeline-disabled {
            border-color: rgba(239, 68, 68, 0.4);
            background: rgba(239, 68, 68, 0.08);
        }
        .studio-table-wrap {
            overflow-x: auto;
            border: 1px solid rgba(128, 128, 128, 0.25);
            border-radius: 0.5rem;
            margin-bottom: 0.75rem;
        }
        .studio-table {
            width: 100%;
            border-collapse: collapse;
            font-size: 0.88rem;
        }
        .studio-table th, .studio-table td {
            text-align: left;
            padding: 0.48rem 0.7rem;
            border-bottom: 1px solid rgba(128, 128, 128, 0.18);
        }
        .studio-table th {
            background: rgba(128, 128, 128, 0.08);
            font-weight: 600;
        }
        .studio-table tr:last-child td {
            border-bottom: none;
        }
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
    """Execute a page render function safely and surface friendly errors."""
    try:
        render_fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unhandled UI error in %s: %s", getattr(render_fn, "__name__", "page"), exc)
        st.error(
            "An unexpected error occurred while rendering this page. "
            "Details have been written to `logs/studio.log`."
        )
        with st.expander("Technical Error Details"):
            st.code(str(exc))
