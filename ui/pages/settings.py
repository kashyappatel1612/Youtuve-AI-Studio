"""Settings page for environment diagnostics, AI provider checks, preferences, and logs."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from config.settings import AppConfig, validate_config
from core import database as db
from services.ai_providers import get_ai_provider
from services.capability_service import get_integration_statuses, get_local_storage_summary
from services.renderer_backends import (
    get_cached_probe_summary,
    probe_all_renderer_backends,
    probe_renderer_backends,
)
from services.video_production_service import run_test_render
from ui.layout import render_page_header, render_table


def _tail_log_file(log_path: Path, max_lines: int = 50) -> str:
    """Read the last `max_lines` of a log file safely."""
    if not log_path.exists():
        return "Log file has not been created yet."
    with log_path.open("r", encoding="utf-8", errors="replace") as handle:
        lines = handle.readlines()
    return "".join(lines[-max_lines:]) if lines else "Log file is empty."


def render(config: AppConfig) -> None:
    """Render Settings and diagnostics page."""
    render_page_header(
        title="Settings",
        subtitle="Environment configuration status (read-only), AI provider checks, storage, and defaults.",
        status_label=config.app_env.upper(),
        status_kind="neutral",
    )

    config_warnings = validate_config(config)
    for warning_msg in config_warnings:
        st.warning(warning_msg)

    st.subheader("Environment & AI Provider Configuration")
    st.caption(
        "API keys and provider flags are loaded from environment variables / `.env` and are "
        "never stored in SQLite or displayed in plain text."
    )

    env_rows = [
        {"Setting": "APP_NAME", "Value": config.app_name},
        {"Setting": "APP_ENV", "Value": config.app_env},
        {"Setting": "LOG_LEVEL", "Value": config.log_level},
        {"Setting": "AI_PROVIDER (Default)", "Value": config.ai_provider},
        {"Setting": "OLLAMA_BASE_URL", "Value": config.ollama_base_url},
        {"Setting": "OLLAMA_MODEL", "Value": config.ollama_model},
        {"Setting": "OPENAI_MODEL", "Value": config.openai_model},
        {"Setting": "GEMINI_MODEL", "Value": config.gemini_model},
        {"Setting": "AI_REQUEST_TIMEOUT", "Value": f"{config.ai_request_timeout}s"},
        {"Setting": "TTS_PROVIDER (Default)", "Value": config.tts_provider},
        {"Setting": "TTS_DEFAULT_VOICE", "Value": config.tts_default_voice},
        {"Setting": "TTS_DEFAULT_RATE", "Value": config.tts_default_rate},
        {"Setting": "CONTENT_DIR", "Value": str(config.content_dir)},
        {"Setting": "CREDENTIALS_DIR", "Value": str(config.credentials_dir)},
        {"Setting": "DATABASE_URL", "Value": config.database_url},
        {"Setting": "FFMPEG_ENABLED", "Value": str(config.ffmpeg_enabled).lower()},
        {"Setting": "RENDER_BACKEND", "Value": config.render_backend},
        {"Setting": "FFMPEG_PATH", "Value": config.ffmpeg_path or "Auto (PATH)"},
        {"Setting": "YOUTUBE_CHANNEL_ID", "Value": config.youtube_channel_id or "Auto via OAuth"},
    ]
    render_table(env_rows)

    if st.button("Test Active AI Provider Connection", key="settings_test_ai"):
        provider = get_ai_provider(config)
        ok_hc, msg_hc = provider.health_check()
        if ok_hc:
            st.success(msg_hc)
        else:
            st.warning(msg_hc)

    st.subheader("API Key & Integration Status")
    cap_rows = [
        {
            "Integration": item.name,
            "Status": item.status_label,
            "Details": item.details,
        }
        for item in get_integration_statuses(config)
    ]
    render_table(cap_rows)

    st.subheader("Video Renderer Backends Diagnostics")
    # A full probe executes native FFmpeg and WSL. On managed Windows devices
    # those calls can be slow or blocked, so page rendering must stay passive.
    # Explicitly requested diagnostics are cached for the remainder of the app
    # process and shown on subsequent visits.
    diag_summary = get_cached_probe_summary(config) or probe_renderer_backends(
        config, probe_execution=False
    )
    if diag_summary.selected_backend:
        st.success(f"Selected backend: `{diag_summary.selected_backend}` — {diag_summary.plain_reason}")
    else:
        st.warning(diag_summary.plain_reason)
    if diag_summary.attempts:
        render_table(
            [
                {
                    "Backend": item.backend,
                    "Status": item.status_label,
                    "Audio Support": "Yes" if item.supports_audio_muxing else "Silent Video Only",
                    "Reason": item.reason,
                }
                for item in diag_summary.attempts
            ]
        )
    if st.button("Run Full Renderer Diagnostics", key="settings_probe_renderers"):
        with st.spinner("Checking available renderer backends..."):
            diag_summary = probe_all_renderer_backends(config)
            st.session_state["renderer_probe_notice"] = (
                "success" if diag_summary.selected_backend else "warning",
                diag_summary.plain_reason,
            )
        st.rerun()
    probe_notice = st.session_state.pop("renderer_probe_notice", None)
    if isinstance(probe_notice, tuple) and len(probe_notice) == 2:
        level, text = probe_notice
        (st.success if level == "success" else st.warning)(text)
    if st.button("Run 3-Second Test Render", key="settings_test_render"):
        tr = run_test_render(config)
        if tr["ok"]:
            st.success(f"Test Render succeeded ({tr['backend']}): `{tr['output_path']}`")
        else:
            st.error(tr["message"])

    st.subheader("Workspace Defaults & Hybrid Policy (Saved in SQLite)")
    current_niche = db.get_preference(config.db_path, "default_niche", "")
    current_audience = db.get_preference(config.db_path, "default_target_audience", "")
    req_script_gate = db.get_preference(
        config.db_path,
        "hybrid_require_script_approval",
        "true" if config.hybrid_require_script_approval else "false",
    ).lower() in {"1", "true", "yes", "on"}
    worker_hb = db.get_preference(config.db_path, "worker_last_heartbeat_utc", "Not started")
    st.caption(f"Automation Mode: `{config.automation_mode}` | Timezone: `{config.default_timezone}` | Worker Heartbeat: `{worker_hb}`")
    with st.form("workspace_prefs_form"):
        new_niche = st.text_input("Default Niche / Category", value=current_niche)
        new_audience = st.text_input("Default Target Audience", value=current_audience)
        new_script_gate = st.checkbox(
            "Require manual Script Approval gate before Voiceover (uncheck for 2-gate Hybrid automation)",
            value=req_script_gate,
        )
        if st.form_submit_button("Save Workspace Defaults", type="primary"):
            db.set_preference(config.db_path, "default_niche", new_niche)
            db.set_preference(config.db_path, "default_target_audience", new_audience)
            db.set_preference(config.db_path, "hybrid_require_script_approval", "true" if new_script_gate else "false")
            db.log_activity(config.db_path, "Settings", "Preferences Updated", "Updated workspace defaults & hybrid gate policy")
            st.success("Workspace defaults and hybrid gate policy saved to SQLite.")

    st.subheader("Local Storage & Logs")
    storage = get_local_storage_summary(config)
    s1, s2 = st.columns(2)
    s1.metric("SQLite Database Size", storage["db_size"])
    s2.metric("Logs Directory Size", storage["logs_size"])
    st.caption(f"Database path: `{storage['db_path']}`")
    st.caption(f"Logs directory: `{storage['logs_dir']}`")

    with st.expander("View Recent Application Logs (logs/studio.log)"):
        st.code(_tail_log_file(config.logs_dir / "studio.log", max_lines=50), language="text")
