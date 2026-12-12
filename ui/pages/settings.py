"""Settings page for environment diagnostics, AI provider checks, preferences, and logs."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.languages import CONTENT_LANGUAGES, LANGUAGE_KEYS, default_content_language
from services.ai_providers import SUPPORTED_PROVIDERS, get_ai_provider
from services.capability_service import get_integration_statuses, get_local_storage_summary
from services.renderer_backends import (
    get_cached_probe_summary,
    probe_all_renderer_backends,
    probe_renderer_backends,
)
from services.system_health_service import get_system_health
from services.video_production_service import run_test_render
from ui.layout import render_page_header, render_table


def _tail_log_file(log_path: Path, max_lines: int = 50) -> str:
    """Read the last `max_lines` of a log file safely."""
    if not log_path.exists():
        return "Log file has not been created yet."
    with log_path.open("r", encoding="utf-8", errors="replace") as handle:
        lines = handle.readlines()
    return "".join(lines[-max_lines:]) if lines else "Log file is empty."


_HEALTH_ICONS = {"ok": "✅", "info": "ℹ️", "warning": "⚠️", "error": "❌"}


def _render_system_health(config: AppConfig) -> None:
    """Show configuration, worker, API, queue and licence problems in one place."""
    try:
        checks = get_system_health(config)
    except Exception as exc:  # noqa: BLE001 - health panel must never break the Settings page
        st.warning(f"System health check failed: {exc}")
        return
    problems = [c for c in checks if c.status in {"warning", "error"}]
    title = "System health" + (f" — {len(problems)} item(s) need attention" if problems else " — all good")
    with st.expander(title, expanded=bool(problems)):
        for check in checks:
            icon = _HEALTH_ICONS.get(check.status, "•")
            st.markdown(f"{icon} **{check.area}:** {check.detail}")
            if check.fix and check.status != "ok":
                st.caption(f"How to fix: {check.fix}")


def _render_music_library(config: AppConfig) -> None:
    """Licensed background music: add tracks with their licence, see problems, set auto-music."""
    from core.validators import AUTHORIZED_LICENSE_STATUSES
    from services.music_library_service import (
        CC_VARIANTS,
        add_music_track,
        list_music_tracks,
        remove_music_track,
    )

    with st.expander("Music library (background music)", expanded=False):
        st.caption(
            "Add only music you have the rights to use on a monetised channel, e.g. the YouTube Audio "
            "Library (Studio > Audio Library), music you bought a licence for, or CC0 / CC BY tracks. "
            "Music is mixed quietly under the voice and turned down further while the narrator speaks."
        )
        m1, m2 = st.columns(2)
        with m1:
            mode = st.selectbox(
                "Use music automatically when creating videos",
                options=["auto", "off"],
                index=0 if db.get_preference(config.db_path, "background_music_mode", "auto") == "auto" else 1,
                format_func=lambda k: "Yes, pick a licensed track from the library" if k == "auto" else "No",
                key="music_mode",
            )
        with m2:
            vol = st.slider(
                "Music volume (under the voice)",
                min_value=0.05, max_value=0.40, step=0.01,
                value=float(db.get_preference(config.db_path, "background_music_volume", "0.15") or 0.15),
                key="music_volume",
            )
        if st.button("Save music settings", key="music_save"):
            db.set_preference(config.db_path, "background_music_mode", mode)
            db.set_preference(config.db_path, "background_music_volume", f"{vol:.2f}")
            st.success("Music settings saved.")

        with st.form("music_add", clear_on_submit=True):
            up = st.file_uploader("Track (MP3, WAV, M4A, OGG)", type=["mp3", "wav", "m4a", "ogg"])
            a1, a2 = st.columns(2)
            with a1:
                title = st.text_input("Title")
                licence = st.selectbox("Licence", options=list(AUTHORIZED_LICENSE_STATUSES), index=1)
                cc = st.selectbox("Creative Commons type (only for Creative Commons)", options=[""] + list(CC_VARIANTS))
            with a2:
                mood = st.text_input("Mood (optional)", placeholder="calm, upbeat, tech, dramatic")
                source = st.text_input("Licence source", placeholder="URL, licence ID or receipt number")
                credit = st.text_input("Credit text (required for CC BY)", placeholder="Track by Artist (CC BY 4.0) link")
            if st.form_submit_button("Add to library", type="primary"):
                if up is None:
                    st.error("Choose a music file.")
                else:
                    ok, msg, _ = add_music_track(
                        config, up.name, up.getvalue(), title, licence, source, credit, cc, mood
                    )
                    (st.success if ok else st.error)(msg)

        tracks = list_music_tracks(config.db_path)
        if not tracks:
            st.caption("No tracks yet.")
        for track in tracks:
            c1, c2 = st.columns([4, 1])
            with c1:
                status = ":green[OK]" if not track["problems"] else ":red[Not usable]"
                st.markdown(
                    f"**{track['title']}** · {track['license_status']} {track['cc_variant']} · "
                    f"{(track['duration_seconds'] or 0):.0f}s · {track['mood'] or 'any mood'} · {status}"
                )
                for problem in track["problems"]:
                    st.caption(f":red[{problem}]")
            with c2:
                if st.button("Remove", key=f"music_rm_{track['id']}"):
                    remove_music_track(config, int(track["id"]))
                    st.rerun()


def render(config: AppConfig) -> None:
    """Render Settings and diagnostics page."""
    render_page_header(
        title="Settings",
        subtitle="AI provider choices, workspace defaults, and system status.",
        status_label=config.app_env.upper(),
        status_kind="neutral",
    )

    _render_system_health(config)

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
            lang_keys = list(LANGUAGE_KEYS)
            cur_lang = default_content_language(config.db_path)
            new_lang = st.selectbox(
                "Default video language (new videos start with this; change per video in the Script step)",
                options=lang_keys,
                index=lang_keys.index(cur_lang),
                format_func=lambda k: CONTENT_LANGUAGES[k].label,
            )
            new_script_gate = st.checkbox(
                "Also require Script Approval (optional third gate; off = Topic + Final Video approval only)",
                value=req_script_gate,
            )
            if st.form_submit_button("Save settings", type="primary"):
                db.set_preference(config.db_path, "preferred_ai_provider", chosen_ai)
                db.set_preference(config.db_path, "default_niche", new_niche)
                db.set_preference(config.db_path, "default_target_audience", new_audience)
                db.set_preference(config.db_path, "hybrid_require_script_approval", "true" if new_script_gate else "false")
                db.set_preference(config.db_path, "default_content_language", new_lang)
                db.log_activity(config.db_path, "Settings", "Preferences Updated", "Updated AI provider & workspace defaults")
                st.success("Settings saved.")

    _render_music_library(config)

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
