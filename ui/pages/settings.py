"""Settings page for environment diagnostics, AI provider checks, preferences, and logs."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from config.settings import AppConfig, validate_config
from core import database as db
from services.ai_providers import get_ai_provider
from services.capability_service import get_integration_statuses, get_local_storage_summary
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

    st.subheader("Workspace Defaults (Saved in SQLite)")
    current_niche = db.get_preference(config.db_path, "default_niche", "")
    current_audience = db.get_preference(config.db_path, "default_target_audience", "")
    with st.form("workspace_prefs_form"):
        new_niche = st.text_input("Default Niche / Category", value=current_niche)
        new_audience = st.text_input("Default Target Audience", value=current_audience)
        if st.form_submit_button("Save Workspace Defaults", type="primary"):
            db.set_preference(config.db_path, "default_niche", new_niche)
            db.set_preference(config.db_path, "default_target_audience", new_audience)
            db.log_activity(config.db_path, "Settings", "Preferences Updated", "Updated default niche/audience")
            st.success("Workspace defaults saved to SQLite.")

    st.subheader("Local Storage & Logs")
    storage = get_local_storage_summary(config)
    s1, s2 = st.columns(2)
    s1.metric("SQLite Database Size", storage["db_size"])
    s2.metric("Logs Directory Size", storage["logs_size"])
    st.caption(f"Database path: `{storage['db_path']}`")
    st.caption(f"Logs directory: `{storage['logs_dir']}`")

    with st.expander("View Recent Application Logs (logs/studio.log)"):
        st.code(_tail_log_file(config.logs_dir / "studio.log", max_lines=50), language="text")
