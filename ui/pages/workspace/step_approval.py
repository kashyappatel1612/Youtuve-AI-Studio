"""Step 7: Approval — all 4 approval checks, QA/Shorts audit, video/thumbnail preview, and unlock Publish."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.workflow import get_stage_index
from core.workflow_view import get_four_approval_checks, is_short_video
from services.project_service import move_project_stage, submit_approval_decision, submit_for_approval
from services.quality_audit_service import run_quality_audit
from services.shorts_optimizer_service import optimize_shorts_project, select_shorts_hook
from ui.pages.workspace._common import (
    advance_to_step,
    render_legacy_tool_shortcut,
    render_step_card_header,
)


def render(config: AppConfig, idea: dict[str, Any]) -> None:
    """Render compact Step 7: Approval inside the right workspace panel."""
    idea_id = int(idea["id"])
    checks = get_four_approval_checks(config.db_path, idea)
    latest_qa = db.get_latest_quality_report(config.db_path, idea_id)

    with st.container(border=True):
        audit_clicked = render_step_card_header(
            7,
            "Approval",
            "Verify quality checks, confirm final preview, and unlock publishing.",
            cta_label="Run QA check",
            cta_key=f"ws_app_qa_{idea_id}",
        )

        if audit_clicked:
            with st.spinner("Running quality, audio, visual, and rights audit..."):
                res_qa = run_quality_audit(config, idea_id, save_to_db=True)
                if is_short_video(idea):
                    optimize_shorts_project(config, idea_id, allow_ai=False, save_to_db=True)
            st.session_state["flash_message"] = (
                "success" if res_qa.overall_status != "failed" else "warning",
                f"QA audit complete: {res_qa.overall_status.upper()}",
            )
            st.rerun()

        col_l, col_r = st.columns([1.25, 1.5])
        with col_l:
            st.markdown("**All 4 approval checks**")
            for item in checks.values():
                mark = ":green[Approved]" if item["approved"] else f":orange[{item['decision']}]"
                st.caption(f"• **{item['label']}** ({item['step']}): {mark}")

            if latest_qa:
                qa_status = str(latest_qa.get("overall_status") or "pending").upper()
                st.caption(f"Latest QA audit: **{qa_status}** · score **{float(latest_qa.get('score') or 0):.0f}/100**")
                cats = dict((latest_qa.get("readiness_breakdown") or {}).get("categories") or {})
                if cats:
                    st.caption(" · ".join(f"{k} {v:.0f}" for k, v in cats.items()))
                for b in (latest_qa.get("blocking_issues") or [])[:3]:
                    st.error(str(b))
                recs = list((latest_qa.get("optimization_payload") or {}).get("recommendations") or [])
                if recs:
                    with st.expander(f"How to improve ({len(recs)})", expanded=bool(latest_qa.get("blocking_issues"))):
                        for rec in recs[:8]:
                            st.markdown(f"- {rec}")

            rev_notes = st.text_input(
                "Review note",
                value="",
                placeholder="Optional note recorded in audit log",
                key=f"ws_app_note_{idea_id}",
            )

            # Separate explicit check 3 (Final Preview) and check 4 (Publishing Approval)
            b_prev, b_pub = st.columns(2)
            with b_prev:
                prev_ok = checks["preview"]["approved"]
                if st.button(
                    "Preview Approved ✓" if prev_ok else "Approve Final Preview",
                    type="secondary" if prev_ok else "primary",
                    use_container_width=True,
                    key=f"ws_app_prev_btn_{idea_id}",
                ):
                    if not prev_ok:
                        db.upsert_generated_video_notes(config.db_path, idea_id=idea_id, preview_approved=True)
                        st.session_state["flash_message"] = ("success", "Final Preview approved.")
                        st.rerun()

            with b_pub:
                qa_failed = bool(latest_qa and (latest_qa.get("overall_status") == "failed" or latest_qa.get("blocking_issues")))
                if st.button(
                    "Approve for Publishing ->",
                    type="primary",
                    disabled=qa_failed,
                    use_container_width=True,
                    key=f"ws_app_pub_btn_{idea_id}",
                ):
                    if latest_qa is None:
                        latest_res = run_quality_audit(config, idea_id, save_to_db=True)
                        if latest_res.overall_status == "failed" or latest_res.blocking_issues:
                            st.error("QA audit found blocking issues. Fix them before approving.")
                            st.rerun()
                    db.upsert_generated_video_notes(config.db_path, idea_id=idea_id, preview_approved=True)
                    if get_stage_index(idea["current_stage"]) < get_stage_index("Publishing Approval"):
                        ok_m, msg_m = move_project_stage(config.db_path, idea_id, "Publishing Approval", config.ffmpeg_enabled)
                        if not ok_m:
                            st.error(msg_m)
                            return
                    submit_for_approval(config.db_path, idea_id, "Publishing Approval", config.ffmpeg_enabled)
                    ok_p, msg_p = submit_approval_decision(
                        config.db_path,
                        idea_id,
                        "Publishing Approval",
                        "Approved",
                        reviewer_notes=rev_notes or "Approved in Video Workspace",
                        ffmpeg_enabled=config.ffmpeg_enabled,
                    )
                    if ok_p:
                        db.clear_redo_step(config.db_path, idea_id, "Approval")
                        advance_to_step("Publish", flash=("success", "Approved for publishing — opening Publish."))
                    else:
                        st.error(msg_p)

            with st.expander("Advanced options", expanded=False):
                if st.button("Request changes", key=f"ws_app_rej_{idea_id}"):
                    submit_for_approval(config.db_path, idea_id, "Publishing Approval", config.ffmpeg_enabled)
                    submit_approval_decision(
                        config.db_path,
                        idea_id,
                        "Publishing Approval",
                        "Changes Requested",
                        reviewer_notes=rev_notes or "Requested changes in workspace",
                        ffmpeg_enabled=config.ffmpeg_enabled,
                    )
                    st.warning("Marked as Changes Requested.")
                    st.rerun()

                if is_short_video(idea) and latest_qa:
                    payload = latest_qa.get("optimization_payload") or {}
                    hooks = list(payload.get("hook_alternatives") or [])
                    if hooks:
                        picked = st.selectbox("Shorts hook option", options=hooks, key=f"ws_app_hook_{idea_id}")
                        if st.button("Select hook", key=f"ws_app_hook_btn_{idea_id}"):
                            select_shorts_hook(config.db_path, idea_id, picked)
                            st.success("Hook updated.")
                render_legacy_tool_shortcut("Approval Center", f"app_{idea_id}")

        with col_r:
            with st.container(border=True):
                vid_path = Path(idea.get("video_output_path") or "") if idea.get("video_output_path") else None
                if vid_path and vid_path.exists():
                    st.video(str(vid_path))
                thumbs = db.list_thumbnails(config.db_path, idea_id)
                sel_th = next((t for t in thumbs if t.get("is_selected")), thumbs[0] if thumbs else None)
                if sel_th and Path(sel_th.get("image_path") or "").exists():
                    st.image(sel_th["image_path"], width=220)
                st.caption(f"**Title:** {idea.get('seo_title') or idea.get('title')}")
                st.caption(f"**Tags:** {idea.get('seo_tags') or 'None'}")
