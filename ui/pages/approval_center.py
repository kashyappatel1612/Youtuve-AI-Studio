"""Approval Center page: full video/thumbnail/metadata preview, pre-approval editing & history."""

from __future__ import annotations

from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.workflow import APPROVAL_GATES, gate_display_name
from services.auto_visuals_service import load_scenes_manifest
from services.project_service import (
    _is_script_approval_required,
    move_project_stage,
    save_approval_edits,
    submit_approval_decision,
    submit_for_approval,
)
from services.publishing_scheduler_service import UPLOAD_MODES, schedule_approved_publish
from services.quality_audit_service import run_quality_audit
from services.shorts_optimizer_service import (
    SCORE_DISCLAIMER,
    is_shorts_project,
    optimize_shorts_project,
    select_shorts_hook,
)
from services.video_production_service import parse_srt_cues
from ui.layout import render_page_header, render_table


def render(config: AppConfig) -> None:
    """Render Approval Center with video/thumbnail preview, privacy, editing, and history."""
    render_page_header(
        title="Approval Center",
        subtitle="Two required gates: Topic Approval and Final Video Approval (Script Approval is optional in Settings).",
        status_label="Approval Gates Active",
        status_kind="ok",
    )

    projects = db.list_video_ideas(config.db_path)
    projects_by_id = {p["id"]: p for p in projects}
    pending_requests = db.list_pending_approval_requests(config.db_path)

    # Offer quick transition from Final Preview -> Publishing Approval
    final_preview_items = [p for p in projects if p["current_stage"] == "Final Preview"]
    if final_preview_items:
        st.subheader("Ready in Final Preview")
        for fp in final_preview_items:
            c1, c2 = st.columns([3, 1])
            with c1:
                st.write(f"**#{fp['id']} — {fp['title']}** (Privacy: `{fp.get('intended_privacy', 'private')}`)")
            with c2:
                if st.button("Send to Final Video Approval", key=f"fp_to_pub_{fp['id']}"):
                    ok, msg = move_project_stage(
                        config.db_path, fp["id"], "Publishing Approval", config.ffmpeg_enabled
                    )
                    if ok:
                        st.session_state["selected_project_id"] = fp["id"]
                        st.session_state["flash_message"] = ("success", msg)
                        st.rerun()
                    else:
                        st.error(msg)

    # Build unified review queue from persisted Pending ApprovalRequest rows + projects at approval gates.
    gate_queue: list[tuple[dict[str, object], str, dict[str, object] | None]] = []
    seen_pairs: set[tuple[int, str]] = set()
    for req in pending_requests:
        proj = projects_by_id.get(req["idea_id"])
        if proj is not None:
            pair = (proj["id"], req["gate_stage"])
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                gate_queue.append((proj, req["gate_stage"], req))

    for proj in projects:
        if proj["current_stage"] in APPROVAL_GATES:
            pair = (proj["id"], proj["current_stage"])
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                gate_queue.append((proj, proj["current_stage"], None))

    # Surface existing projects outside approval gates that still lack required upstream gates.
    # Use the saved Settings preference (same rule the workflow enforces when advancing stages).
    need_script_gate = _is_script_approval_required(config.db_path)
    upstream_needed: list[tuple[dict[str, object], str]] = []
    for proj in projects:
        topic_ok, _ = db.has_stage_approval(config.db_path, proj["id"], ("Topic Approval",))
        script_ok, _ = db.has_stage_approval(config.db_path, proj["id"], ("Script Approval",))
        if not topic_ok and (proj["id"], "Topic Approval") not in seen_pairs:
            upstream_needed.append((proj, "Topic Approval"))
        elif (
            need_script_gate
            and topic_ok
            and not script_ok
            and proj.get("script_draft")
            and (proj["id"], "Script Approval") not in seen_pairs
        ):
            upstream_needed.append((proj, "Script Approval"))

    if upstream_needed:
        st.subheader("Projects Needing Upstream Approval")
        for up_proj, missing_gate in upstream_needed:
            with st.container(border=True):
                u1, u2 = st.columns([3, 1])
                with u1:
                    st.markdown(f"**#{up_proj['id']} — {up_proj['title']}**")
                    st.caption(
                        f"Current Stage: `{up_proj['current_stage']}` (`{up_proj['stage_status']}`) | "
                        f"Missing Required Gate: `{gate_display_name(missing_gate)}`"
                    )
                with u2:
                    if st.button(f"Submit for {gate_display_name(missing_gate)}", type="primary", key=f"ac_sub_{missing_gate}_{up_proj['id']}"):
                        ok_s, msg_s = submit_for_approval(
                            config.db_path, up_proj["id"], missing_gate, config.ffmpeg_enabled
                        )
                        if ok_s:
                            st.session_state["selected_project_id"] = up_proj["id"]
                            st.session_state["flash_message"] = (
                                "success",
                                f"Submitted Project #{up_proj['id']} for {gate_display_name(missing_gate)}. Approve or reject below.",
                            )
                            st.rerun()
                        else:
                            st.error(msg_s)

    active_id = st.session_state.get("selected_project_id")
    st.subheader("Projects Awaiting Approval")
    if not gate_queue:
        st.info("No projects are currently awaiting review at an approval gate.")
    else:
        for proj, gate, req_info in gate_queue:
            score_badge = (
                f" | Score: `{proj['composite_score']}/10`"
                if proj.get("composite_score") is not None
                else ""
            )
            active_badge = " · **Active Project**" if proj["id"] == active_id else ""
            req_badge = f" | Request #{req_info['id']} (`{req_info['decision']}`)" if req_info else ""
            with st.container(border=True):
                st.markdown(
                    f"**#{proj['id']} — {proj['title']}**{active_badge} | Gate: `{gate_display_name(gate)}` | "
                    f"Status: `{proj['stage_status']}`{req_badge} | Upload Privacy: `{proj.get('intended_privacy', 'private')}`{score_badge}"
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

                st.markdown("**Publishing Metadata Preview (Before Upload)**")
                st.write(f"**Selected Title:** {proj.get('seo_title') or proj['title']}")
                if proj.get("seo_hashtags"):
                    st.write(f"**Hashtags:** `{proj['seo_hashtags']}`")
                audience_label = "Made for Kids" if proj.get("made_for_kids") else "General Audience (Not Made for Kids)"
                sched_label = proj.get("target_publish_at_utc") or proj.get("scheduled_date") or "Immediate / Manual Upload"
                st.write(
                    f"**Audience:** {audience_label} | **Privacy Status:** `{proj.get('intended_privacy', 'private')}` | "
                    f"**Schedule:** `{sched_label}`"
                )
                if proj.get("seo_description"):
                    st.text(proj["seo_description"][:500])
                if proj.get("claim_warnings"):
                    st.warning(f"**Claim Warnings:**\n{proj['claim_warnings']}")

                shorts_rep = db.get_latest_quality_report(config.db_path, proj["id"], audit_kind="shorts_optimization")
                is_short = is_shorts_project(proj)
                if is_short or (shorts_rep is not None):
                    with st.expander("AI Shorts Viral Optimization & Readiness Score", expanded=(gate == "Publishing Approval")):
                        st.caption(SCORE_DISCLAIMER)
                        if st.button("Run / Refresh AI Shorts Optimization", key=f"sh_opt_run_{proj['id']}_{gate}"):
                            optimize_shorts_project(config, proj["id"], allow_ai=True, save_to_db=True)
                            st.rerun()
                        if shorts_rep and (shorts_rep.get("optimization_payload") or {}):
                            sp = shorts_rep["optimization_payload"]
                            elig = sp.get("eligibility_status", "pending")
                            r_score = sp.get("readiness_score", shorts_rep["score"])
                            if elig == "eligible":
                                st.success(f"**Readiness Score: {r_score} / 100** — {sp.get('eligibility_message', 'Eligible for final approval.')}")
                            elif elig == "recommend_improvements":
                                st.warning(f"**Readiness Score: {r_score} / 100** — {sp.get('eligibility_message', 'Recommend improvements.')}")
                            else:
                                st.error(f"**Readiness Score: {r_score} / 100** — {sp.get('eligibility_message', 'Blocked or needs revision.')}")

                            bd = sp.get("breakdown") or {}
                            if bd:
                                render_table(
                                    [
                                        {
                                            "Criterion": k.replace("_", " ").title(),
                                            "Score": f"{v.get('score', 0)} / {v.get('max', 0)}",
                                        }
                                        for k, v in bd.items()
                                    ]
                                )

                            hook_opt = sp.get("hook_optimization") or {}
                            alts = hook_opt.get("alternatives") or []
                            if alts:
                                st.markdown("**Hook Alternatives (Select Opening Hook)**")
                                st.caption(f"Recommended: `{hook_opt.get('recommended_hook', '')}` | Active: `{proj.get('selected_hook') or hook_opt.get('selected_hook', '')}`")
                                for h_idx, alt in enumerate(alts):
                                    hc1, hc2 = st.columns([4, 1])
                                    with hc1:
                                        st.write(
                                            f"{h_idx + 1}. **{alt['hook_text']}** "
                                            f"(Clarity {alt['clarity_score']}/10, Curiosity {alt['curiosity_score']}/10, Relevance {alt['relevance_score']}/10)"
                                        )
                                    with hc2:
                                        if st.button(f"Select Hook #{h_idx + 1}", key=f"sh_pick_hook_{proj['id']}_{gate}_{h_idx}"):
                                            select_shorts_hook(config, proj["id"], alt["hook_text"])
                                            st.rerun()

                            seo_opt = sp.get("seo_optimization") or {}
                            st.caption(
                                f"**Recommended Hashtags:** `{seo_opt.get('recommended_hashtags', '')}` | "
                                f"**Title Options:** `{' | '.join(seo_opt.get('title_options') or [])}`"
                            )
                            ret = sp.get("retention_analysis") or {}
                            if ret.get("recommendations"):
                                st.markdown("**Retention Suggestions**")
                                for rec in ret["recommendations"]:
                                    st.caption(f"• {rec}")

                            cap_vis = sp.get("caption_and_visual_checks") or {}
                            qa_rights = sp.get("quality_and_rights_audit") or {}
                            c_cap, c_rig = st.columns(2)
                            with c_cap:
                                st.markdown("**Caption & Format Checks**")
                                st.caption(
                                    f"SRT Synced: `{cap_vis.get('srt_synced')}` ({cap_vis.get('cue_count', 0)} cues) | "
                                    f"9:16 Vertical: `{cap_vis.get('is_vertical_9_16')}` | Audio: `{cap_vis.get('audio_ok')}`"
                                )
                                for ci in cap_vis.get("caption_issues") or []:
                                    st.warning(ci)
                            with c_rig:
                                st.markdown("**Rights & Technical Checks**")
                                st.caption(
                                    f"Rights OK: `{qa_rights.get('rights_ok')}` | MP4 Decodable: `{qa_rights.get('mp4_valid')}`"
                                )
                                for cf in sp.get("critical_failures") or []:
                                    st.error(cf)
                        else:
                            st.info("Click **Run / Refresh AI Shorts Optimization** to score hook, script, retention, captions, SEO & rights.")

                av_manifest = load_scenes_manifest(config, proj["id"])
                if av_manifest and av_manifest.get("scenes"):
                    av_scenes = av_manifest["scenes"]
                    flagged_scenes = [s for s in av_scenes if s.get("safety_flagged")]
                    providers_used = sorted({str(s.get("provider") or "unknown") for s in av_scenes})
                    st.caption(
                        f"**Auto Visuals (`scenes.json`):** {len(av_scenes)} scenes | "
                        f"Mode: `{av_manifest.get('visual_mode', 'hybrid')}` | "
                        f"Providers: `{', '.join(providers_used)}` | "
                        f"Est. AI Cost: `${float((av_manifest.get('usage_metrics') or {}).get('estimated_cost_usd') or 0.0):.4f}`"
                    )
                    if flagged_scenes:
                        flag_details = "; ".join(
                            f"Scene {s['scene_number']}: {', '.join(s.get('safety_notes') or ['Safety sanitized'])}"
                            for s in flagged_scenes
                        )
                        st.warning(f"**Auto Visuals Copyright / Person Safety Check Flag:** {flag_details}")

                qa = db.get_latest_quality_report(config.db_path, proj["id"])
                with st.expander("Automated Quality & Copyright Audit", expanded=(gate == "Publishing Approval")):
                    if qa:
                        st.caption(f"Score: **{qa['score']}/100** | Status: `{qa['overall_status']}` | Checked: `{qa['created_at']}`")
                        if qa.get("checks"):
                            render_table(qa["checks"])
                        for blk in qa.get("blocking_issues") or []:
                            st.error(blk)
                        recs = list((qa.get("optimization_payload") or {}).get("recommendations") or [])
                        if recs:
                            st.markdown("**How to improve**")
                            for rec in recs[:10]:
                                st.markdown(f"- {rec}")
                    else:
                        st.caption("No quality audit report recorded yet.")
                    if st.button("Run Quality & Compliance Audit", key=f"qa_run_{proj['id']}_{gate}"):
                        run_quality_audit(config, proj["id"], save_to_db=True)
                        st.rerun()

                with st.expander("Edit Publishing Metadata Before Final Video Approval", expanded=False):
                    with st.form(f"edit_before_approval_{proj['id']}_{gate}"):
                        ed_title = st.text_input("Working Topic Title", value=proj["title"])
                        ed_notes = st.text_area("Research / Angle Notes", value=proj.get("notes", ""), height=75)
                        ed_seo_title = st.text_input(
                            "YouTube Title", value=proj.get("seo_title") or proj["title"], max_chars=100
                        )
                        ed_seo_desc = st.text_area(
                            "YouTube Description", value=proj.get("seo_description", ""), height=110
                        )
                        ed_c1, ed_c2, ed_c3 = st.columns(3)
                        with ed_c1:
                            ed_tags = st.text_input("Tags", value=proj.get("seo_tags", ""), max_chars=500)
                        with ed_c2:
                            ed_hashtags = st.text_input("Hashtags", value=proj.get("seo_hashtags", ""), max_chars=300)
                        with ed_c3:
                            priv_opts = ["private", "unlisted", "public"]
                            cur_priv = proj.get("intended_privacy", "private")
                            p_idx = priv_opts.index(cur_priv) if cur_priv in priv_opts else 0
                            ed_priv = st.selectbox("Upload Privacy Setting", options=priv_opts, index=p_idx)
                        ed_c4, ed_c5 = st.columns(2)
                        with ed_c4:
                            ed_kids = st.checkbox(
                                "Made for Kids (selfDeclaredMadeForKids)",
                                value=bool(proj.get("made_for_kids", False)),
                            )
                        with ed_c5:
                            ed_sched = st.text_input(
                                "Scheduled Publish UTC (optional ISO e.g. 2026-12-15T14:00:00Z)",
                                value=str(proj.get("target_publish_at_utc") or ""),
                            )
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
                                seo_hashtags=ed_hashtags,
                                made_for_kids=ed_kids,
                                target_publish_at_utc=ed_sched,
                            )
                            if ok_e:
                                st.session_state["selected_project_id"] = proj["id"]
                                st.session_state["flash_message"] = ("success", msg_e)
                                st.rerun()
                            else:
                                st.error(msg_e)

                with st.form(f"approval_form_{proj['id']}_{gate}"):
                    reviewer_notes = st.text_input(
                        "Reviewer Notes",
                        placeholder="Feedback or approval rationale...",
                        key=f"rev_notes_{proj['id']}_{gate}",
                    )
                    schedule_after = False
                    sched_dt_iso = ""
                    sched_mode = "youtube_schedule_publishAt"
                    if gate == "Publishing Approval":
                        schedule_after = st.checkbox(
                            "Queue for Scheduled Publishing after Approval",
                            value=bool(proj.get("target_publish_at_utc")),
                            key=f"ac_sched_chk_{proj['id']}",
                        )
                        if schedule_after:
                            sc1, sc2, sc3 = st.columns(3)
                            with sc1:
                                s_date = st.date_input(
                                    "Publish Date (UTC)",
                                    value=date.today() + timedelta(days=1),
                                    key=f"ac_sdate_{proj['id']}",
                                )
                            with sc2:
                                s_time = st.time_input(
                                    "Publish Time (UTC)",
                                    value=dt_time(14, 0),
                                    key=f"ac_stime_{proj['id']}",
                                )
                            with sc3:
                                sched_mode = st.selectbox(
                                    "Upload Mode",
                                    options=list(UPLOAD_MODES),
                                    key=f"ac_smode_{proj['id']}",
                                )
                            sched_dt_iso = datetime.combine(s_date, s_time, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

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
                            if chosen_decision == "Approved" and gate == "Publishing Approval" and schedule_after and sched_dt_iso:
                                try:
                                    _, smsg, _ = schedule_approved_publish(
                                        db_path=config.db_path,
                                        idea_id=proj["id"],
                                        target_publish_at_utc=sched_dt_iso,
                                        approved_privacy=proj.get("intended_privacy", "private"),
                                        upload_mode=sched_mode,
                                    )
                                    msg = f"{msg} {smsg}"
                                except StudioError as exc:
                                    msg = f"{msg} (Schedule warning: {exc})"
                            st.session_state["selected_project_id"] = proj["id"]
                            st.session_state.pop("voiceover_project_select", None)
                            st.session_state.pop("video_project_select", None)
                            if chosen_decision == "Approved" and gate == "Topic Approval":
                                from services.scheduler_service import queue_production_after_topic_approval

                                _, prod_msg = queue_production_after_topic_approval(config, int(proj["id"]))
                                msg = f"{msg} {prod_msg}"
                            st.session_state["flash_message"] = ("success", msg)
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
