"""Approval Center page: full video/thumbnail/metadata preview, pre-approval editing & history."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.workflow import APPROVAL_GATES
from services.project_service import (
    move_project_stage,
    save_approval_edits,
    submit_approval_decision,
)
from services.video_production_service import parse_srt_cues
from ui.layout import render_page_header, render_table


def render(config: AppConfig) -> None:
    """Render Approval Center with video/thumbnail preview, privacy, editing, and history."""
    render_page_header(
        title="Approval Center",
        subtitle="Human-in-the-loop review for Topic Approval, Script Approval, and Publishing Approval.",
        status_label="Approval Gates Active",
        status_kind="ok",
    )

    projects = db.list_video_ideas(config.db_path)

    # Offer quick transition from Final Preview -> Publishing Approval
    final_preview_items = [p for p in projects if p["current_stage"] == "Final Preview"]
    if final_preview_items:
        st.subheader("Ready in Final Preview")
        for fp in final_preview_items:
            c1, c2 = st.columns([3, 1])
            with c1:
                st.write(f"**#{fp['id']} — {fp['title']}** (Privacy: `{fp.get('intended_privacy', 'private')}`)")
            with c2:
                if st.button("Send to Publishing Approval", key=f"fp_to_pub_{fp['id']}"):
                    ok, msg = move_project_stage(
                        config.db_path, fp["id"], "Publishing Approval", config.ffmpeg_enabled
                    )
                    if ok:
                        st.success(msg)
                        st.rerun()
                    else:
                        st.error(msg)

    gate_queue = [p for p in projects if p["current_stage"] in APPROVAL_GATES]
    st.subheader("Projects Awaiting Approval")
    if not gate_queue:
        st.info("No projects are currently awaiting review at an approval gate.")
    else:
        for proj in gate_queue:
            gate = proj["current_stage"]
            score_badge = (
                f" | Score: `{proj['composite_score']}/10`"
                if proj.get("composite_score") is not None
                else ""
            )
            with st.container(border=True):
                st.markdown(
                    f"**#{proj['id']} — {proj['title']}** | Gate: `{gate}` | "
                    f"Status: `{proj['stage_status']}` | Upload Privacy: `{proj.get('intended_privacy', 'private')}`{score_badge}"
                )

                # Previews: Video + Thumbnail + Title/Description + Privacy
                p_left, p_right = st.columns(2)
                with p_left:
                    st.markdown("**Video Preview**")
                    preview_mp4 = proj.get("video_preview_path") or proj.get("video_output_path") or ""
                    if preview_mp4 and Path(preview_mp4).exists():
                        st.video(preview_mp4)
                        st.caption(f"Video file: `{preview_mp4}`")
                    else:
                        audio_path = proj.get("voiceover_audio_path") or ""
                        if audio_path and Path(audio_path).exists():
                            st.audio(audio_path, format="audio/mp3")
                        srt_path = proj.get("voiceover_subtitle_path") or ""
                        cues_cnt = len(parse_srt_cues(Path(srt_path))) if srt_path else 0
                        timeline_scenes = (proj.get("video_timeline_plan") or {}).get("scenes") or []
                        st.caption(
                            f"Storyboard preview — Scenes: {len(timeline_scenes)} | "
                            f"SRT cues: {cues_cnt} | "
                            f"Aspect: `{proj.get('video_aspect_ratio', '16:9')}` ({proj.get('video_resolution', '1280x720')})"
                        )

                with p_right:
                    st.markdown("**Thumbnail Preview**")
                    sel_thumb = proj.get("selected_thumbnail")
                    if sel_thumb and sel_thumb.get("image_path") and Path(sel_thumb["image_path"]).exists():
                        st.image(
                            sel_thumb["image_path"],
                            caption=f"{sel_thumb['variant_label']} ({sel_thumb['width']}x{sel_thumb['height']})",
                            width=300,
                        )
                    else:
                        st.caption("No Pillow thumbnail generated/selected yet.")

                st.markdown("**Title, Description & Upload Privacy Preview**")
                st.write(f"**Title:** {proj.get('seo_title') or proj['title']}")
                st.write(f"**Upload Privacy Setting:** `{proj.get('intended_privacy', 'private')}`")
                if proj.get("seo_description"):
                    st.text(proj["seo_description"][:500])
                if proj.get("claim_warnings"):
                    st.warning(f"**Claim Warnings:**\n{proj['claim_warnings']}")

                with st.expander("Edit Details Before Approval", expanded=False):
                    with st.form(f"edit_before_approval_{proj['id']}"):
                        ed_title = st.text_input("Working Topic Title", value=proj["title"])
                        ed_notes = st.text_area("Research / Angle Notes", value=proj.get("notes", ""), height=75)
                        ed_seo_title = st.text_input(
                            "YouTube Title", value=proj.get("seo_title") or proj["title"], max_chars=100
                        )
                        ed_seo_desc = st.text_area(
                            "YouTube Description", value=proj.get("seo_description", ""), height=110
                        )
                        ed_c1, ed_c2 = st.columns(2)
                        with ed_c1:
                            ed_tags = st.text_input("Tags", value=proj.get("seo_tags", ""), max_chars=500)
                        with ed_c2:
                            priv_opts = ["private", "unlisted", "public"]
                            cur_priv = proj.get("intended_privacy", "private")
                            p_idx = priv_opts.index(cur_priv) if cur_priv in priv_opts else 0
                            ed_priv = st.selectbox("Upload Privacy Setting", options=priv_opts, index=p_idx)
                        ed_script = st.text_area(
                            "Script Draft (optional edit)",
                            value=proj.get("script_draft", ""),
                            height=130,
                        )
                        if st.form_submit_button("Save Edits Before Approval"):
                            ok_e, msg_e = save_approval_edits(
                                db_path=config.db_path,
                                idea_id=proj["id"],
                                gate_stage=gate,
                                title=ed_title,
                                notes=ed_notes,
                                seo_title=ed_seo_title,
                                seo_description=ed_seo_desc,
                                seo_tags=ed_tags,
                                intended_privacy=ed_priv,
                                script_draft=ed_script,
                            )
                            if ok_e:
                                st.success(msg_e)
                                st.rerun()
                            else:
                                st.error(msg_e)

                with st.form(f"approval_form_{proj['id']}"):
                    reviewer_notes = st.text_input(
                        "Reviewer Notes",
                        placeholder="Feedback or approval rationale...",
                        key=f"rev_notes_{proj['id']}",
                    )
                    b_app, b_chg, b_rej = st.columns(3)
                    with b_app:
                        approve_clicked = st.form_submit_button("Approve", type="primary")
                    with b_chg:
                        changes_clicked = st.form_submit_button("Request Changes")
                    with b_rej:
                        reject_clicked = st.form_submit_button("Reject")

                    chosen_decision = (
                        "Approved"
                        if approve_clicked
                        else ("Changes Requested" if changes_clicked else ("Rejected" if reject_clicked else None))
                    )
                    if chosen_decision:
                        ok, msg = submit_approval_decision(
                            db_path=config.db_path,
                            idea_id=proj["id"],
                            gate_stage=gate,
                            decision=chosen_decision,
                            reviewer_notes=reviewer_notes,
                            ffmpeg_enabled=config.ffmpeg_enabled,
                        )
                        if ok:
                            st.success(msg)
                            st.rerun()
                        else:
                            st.error(msg)

    st.subheader("Approval History")
    history = db.list_approval_requests(config.db_path, limit=30)
    if not history:
        st.caption("No approval decisions recorded yet.")
    else:
        rows = [
            {
                "Time (UTC)": item["decided_at"],
                "Project": f"#{item['idea_id']} {item['project_title']}",
                "Gate": item["gate_stage"],
                "Decision": item["decision"],
                "Notes": item["reviewer_notes"] or "—",
            }
            for item in history
        ]
        render_table(rows)
