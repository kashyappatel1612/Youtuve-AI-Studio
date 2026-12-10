"""Settings page for environment diagnostics, AI provider checks, preferences, and logs."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from config.settings import AppConfig, validate_config
from core import database as db
from services.ai_providers import SUPPORTED_PROVIDERS, get_ai_provider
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
        subtitle="AI provider choices, workspace defaults, and system status.",
        status_label=config.app_env.upper(),
        status_kind="neutral",
    )

    config_warnings = validate_config(config)
    for warning_msg in config_warnings:
        st.warning(warning_msg)

    with st.container(border=True):
        st.subheader("AI Writer & Workspace Defaults")
        current_ai = db.get_preference(config.db_path, "preferred_ai_provider", config.ai_provider).lower()
        if current_ai not in SUPPORTED_PROVIDERS:
            current_ai = SUPPORTED_PROVIDERS[0]
        current_niche = db.get_preference(config.db_path, "default_niche", "")
        current_audience = db.get_preference(config.db_path, "default_target_audience", "")
        req_script_gate = db.get_preference(
            config.db_path,
            "hybrid_require_script_approval",
            "true" if config.hybrid_require_script_approval else "false",
        ).lower() in {"1", "true", "yes", "on"}

        c_ai1, c_ai2, c_ai3 = st.columns([1.2, 1.3, 1.2])
        with c_ai1:
            chosen_ai = st.selectbox(
                "Default AI provider",
                options=list(SUPPORTED_PROVIDERS),
                index=list(SUPPORTED_PROVIDERS).index(current_ai),
                key="settings_ai_provider_sel",
            )
        with c_ai2:
            model_hint = {
                "ollama": config.ollama_model,
                "openai": config.openai_model,
                "gemini": config.gemini_model,
            }.get(chosen_ai, "")
            st.text_input("Active model (.env)", value=model_hint, disabled=True, key="settings_ai_model_ro")
        with c_ai3:
            st.write("")
            if st.button("Test AI Connection", use_container_width=True, key="settings_test_ai"):
                provider = get_ai_provider(config, provider_override=chosen_ai)
                ok_hc, msg_hc = provider.health_check()
                (st.success if ok_hc else st.warning)(msg_hc)

        with st.form("workspace_prefs_form"):
            w1, w2 = st.columns(2)
            with w1:
                new_niche = st.text_input("Default category / niche", value=current_niche)
            with w2:
                new_audience = st.text_input("Default target audience", value=current_audience)
            new_script_gate = st.checkbox(
                "Require manual Script Approval gate before Voiceover",
                value=req_script_gate,
            )
            if st.form_submit_button("Save settings", type="primary"):
                db.set_preference(config.db_path, "preferred_ai_provider", chosen_ai)
                db.set_preference(config.db_path, "default_niche", new_niche)
                db.set_preference(config.db_path, "default_target_audience", new_audience)
                db.set_preference(config.db_path, "hybrid_require_script_approval", "true" if new_script_gate else "false")
                db.log_activity(config.db_path, "Settings", "Preferences Updated", "Updated AI provider & workspace defaults")
                st.success("Settings saved.")

    with st.expander("API Keys & Integration Status", expanded=False):
        cap_rows = [
            {"Integration": item.name, "Status": item.status_label, "Details": item.details}
            for item in get_integration_statuses(config)
        ]
        render_table(cap_rows)

    with st.expander("Environment Details (.env Read-Only)", expanded=False):
        env_rows = [
            {"Setting": "AI_PROVIDER (Fallback)", "Value": config.ai_provider},
            {"Setting": "OLLAMA_MODEL", "Value": config.ollama_model},
            {"Setting": "OPENAI_MODEL", "Value": config.openai_model},
            {"Setting": "GEMINI_MODEL", "Value": config.gemini_model},
            {"Setting": "TTS_PROVIDER", "Value": config.tts_provider},
            {"Setting": "RENDER_BACKEND", "Value": config.render_backend},
            {"Setting": "FFMPEG_ENABLED", "Value": str(config.ffmpeg_enabled).lower()},
            {"Setting": "CONTENT_DIR", "Value": str(config.content_dir)},
        ]
        render_table(env_rows)

    with st.expander("Video Renderer Backends Diagnostics", expanded=False):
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

    with st.expander("Storage & Application Logs", expanded=False):
        storage = get_local_storage_summary(config)
        s1, s2 = st.columns(2)
        s1.metric("SQLite Database Size", storage["db_size"])
        s2.metric("Logs Directory Size", storage["logs_size"])
        st.caption(f"Database: `{storage['db_path']}` · Logs: `{storage['logs_dir']}`")
        st.code(_tail_log_file(config.logs_dir / "studio.log", max_lines=50), language="text")
