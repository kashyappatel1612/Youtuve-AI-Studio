"""Shared Streamlit UI styling, navigation, status badges, and error boundary."""

from __future__ import annotations

import html
from typing import Any, Callable

import streamlit as st

from core.logger import get_logger, redact_sensitive_text
from core.workflow import WORKFLOW_STAGES, get_stage_index

logger = get_logger("ui")

PAGE_DEFINITIONS: tuple[tuple[str, str], ...] = (
    ("Home", "🏠"),
    ("Videos", "🎬"),
    ("Calendar", "🗓️"),
    ("Analytics", "📊"),
    ("Settings", "⚙️"),
)

# Full sidebar, grouped: (group, internal page key, label shown). Internal keys stay stable because
# buttons across the app jump to pages by key (e.g. "YouTube Publishing").
SIDEBAR_SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("Studio", "Home", "Home"),
    ("Studio", "Overview", "Overview Dashboard"),
    ("Studio", "Videos", "Videos (workspace)"),
    ("Create", "Topic Research", "Topic Research"),
    ("Create", "Approval Center", "Approval Center"),
    ("Create", "Script Studio", "Script Studio"),
    ("Create", "Voiceover Studio", "Voice Studio"),
    ("Create", "Video Production", "Video Production"),
    ("Create", "Thumbnail Studio", "Thumbnail Studio"),
    ("Create", "SEO Studio", "SEO Studio"),
    ("Create", "Quality Audit", "Quality Audit"),
    ("Grow", "YouTube Publishing", "Publishing Center"),
    ("Grow", "Analytics", "YouTube Analytics"),
    ("Grow", "Calendar", "Calendar"),
    ("Grow", "Settings", "Settings"),
)
SIDEBAR_KEYS: tuple[str, ...] = tuple(key for _, key, _ in SIDEBAR_SECTIONS)
SIDEBAR_LABELS: dict[str, str] = {key: label for _, key, label in SIDEBAR_SECTIONS}
# Old names that other pages still use when jumping.
PAGE_ALIASES: dict[str, str] = {"Content Calendar": "Calendar", "Voice Studio": "Voiceover Studio",
                                "Publishing Center": "YouTube Publishing", "YouTube Analytics": "Analytics"}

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
    "Quality Audit",
)

PAGE_NAMES: tuple[str, ...] = tuple(name for name, _ in PAGE_DEFINITIONS)


def inject_lightweight_css() -> None:
    """Inject calm charcoal/coral dark-mode CSS tuned for 1920x1080 Chrome with zero clipped buttons/text."""
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.05rem !important;
            padding-bottom: 1.25rem !important;
            padding-left: 1.85rem !important;
            padding-right: 1.85rem !important;
            max-width: 100% !important;
        }
        [data-testid="stHeader"] {
            background: transparent !important;
            height: 2.1rem !important;
        }
        [data-testid="stAppDeployButton"], .stAppDeployButton {
            display: none !important;
        }
        [data-testid="stSidebar"] {
            background-color: #191D24 !important;
            border-right: 1px solid rgba(148, 163, 184, 0.14) !important;
            min-width: 195px !important;
            max-width: 215px !important;
        }
        [data-testid="stSidebar"] > div:first-child {
            padding-top: 1rem !important;
            padding-left: 0.85rem !important;
            padding-right: 0.85rem !important;
        }
        [data-testid="stSidebar"] [data-testid="stRadio"] div[role="radiogroup"] {
            gap: 0.2rem !important;
        }
        [data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"] > div:first-child {
            display: none !important;
        }
        [data-testid="stSidebar"] [data-testid="stRadio"] div[role="radiogroup"] label {
            padding: 0.48rem 0.78rem !important;
            border-radius: 0.5rem !important;
            margin: 0 !important;
            width: 100% !important;
            transition: background-color 0.12s ease !important;
        }
        [data-testid="stSidebar"] [data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked) {
            background-color: rgba(148, 163, 184, 0.18) !important;
            font-weight: 600 !important;
        }
        [data-testid="stSidebar"] [data-testid="stRadio"] div[role="radiogroup"] label p {
            font-size: 0.96rem !important;
            line-height: 1.25 !important;
        }
        h1 {
            font-size: 1.75rem !important;
            font-weight: 700 !important;
            margin-top: 0 !important;
            margin-bottom: 0.2rem !important;
            line-height: 1.2 !important;
        }
        h2 {
            font-size: 1.22rem !important;
            font-weight: 600 !important;
            margin-top: 0.35rem !important;
            margin-bottom: 0.25rem !important;
        }
        h3 {
            font-size: 1.05rem !important;
            font-weight: 600 !important;
            margin-top: 0.2rem !important;
            margin-bottom: 0.2rem !important;
        }
        hr {
            margin: 0.65rem 0 !important;
        }
        button[kind] {
            white-space: normal !important;
            word-break: normal !important;
            overflow-wrap: break-word !important;
            height: auto !important;
            min-height: 2.25rem !important;
            line-height: 1.25 !important;
            padding: 0.42rem 0.85rem !important;
        }
        button[kind="primary"] {
            background-color: #EF5350 !important;
            border-color: #EF5350 !important;
            color: #FFFFFF !important;
            font-weight: 600 !important;
        }
        button[kind="primary"]:hover {
            background-color: #E04340 !important;
            border-color: #E04340 !important;
        }
        [data-testid="stVerticalBlockBorderWrapper"] {
            border-radius: 0.65rem !important;
            border-color: rgba(148, 163, 184, 0.2) !important;
            background-color: #191D25 !important;
        }
        video, [data-testid="stVideo"], [data-testid="stVideo"] video {
            max-height: 310px !important;
            width: 100% !important;
            object-fit: contain !important;
            background: #0D1016 !important;
            border-radius: 0.5rem !important;
        }
        .studio-badge {
            display: inline-block;
            padding: 0.22rem 0.62rem;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            border: 1px solid rgba(148, 163, 184, 0.28);
            vertical-align: middle;
            white-space: nowrap;
        }
        .badge-ok { background: rgba(34, 197, 94, 0.16); color: #4ADE80; border-color: rgba(74, 222, 128, 0.35); }
        .badge-warn { background: rgba(245, 158, 11, 0.18); color: #FBBF24; border-color: rgba(251, 191, 36, 0.38); }
        .badge-blocked { background: rgba(239, 68, 68, 0.16); color: #F87171; border-color: rgba(248, 113, 113, 0.38); }
        .badge-neutral { background: rgba(148, 163, 184, 0.14); color: #CBD5E1; border-color: rgba(148, 163, 184, 0.28); }
        .studio-card {
            padding: 0.85rem 1.05rem;
            border-radius: 0.65rem;
            background: #191D25;
            border: 1px solid rgba(148, 163, 184, 0.18);
            margin-bottom: 0.65rem;
        }
        .step-pill {
            padding: 0.4rem 0.5rem;
            border-radius: 0.5rem;
            border: 1px solid rgba(148, 163, 184, 0.22);
            background: #141820;
            font-size: 0.78rem;
            text-align: center;
            margin-bottom: 0.3rem;
        }
        .step-done { border-color: rgba(74, 222, 128, 0.45); background: rgba(34, 197, 94, 0.12); color: #86EFAC; }
        .step-current { border-color: #EF5350; background: rgba(239, 83, 80, 0.16); color: #EFF6FF; font-weight: 600; }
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
        .pipeline-current { border-color: #EF5350; background: rgba(239, 83, 80, 0.18); font-weight: 600; }
        .pipeline-done { border-color: rgba(74, 222, 128, 0.45); background: rgba(34, 197, 94, 0.12); }
        .pipeline-disabled { border-color: rgba(248, 113, 113, 0.4); background: rgba(239, 68, 68, 0.1); }
        .studio-table-wrap {
            overflow-x: auto;
            border: 1px solid rgba(148, 163, 184, 0.2);
            border-radius: 0.6rem;
            margin-bottom: 0.75rem;
        }
        .studio-table {
            width: 100%;
            border-collapse: collapse;
            font-size: 0.9rem;
        }
        .studio-table th, .studio-table td {
            text-align: left;
            padding: 0.5rem 0.75rem;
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
    """Render a compact, crisp header with a non-clipping status badge."""
    col_title, col_badge = st.columns([3.5, 1.5])
    with col_title:
        st.title(title)
        if subtitle:
            st.caption(subtitle)
    with col_badge:
        st.markdown(
            f"<div style='text-align:right; padding-top:0.4rem;'>{badge_html(status_label, status_kind)}</div>",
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
            st.code(redact_sensitive_text(str(exc)))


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
