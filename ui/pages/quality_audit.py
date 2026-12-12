"""Quality Audit page: the pre-publishing audit for every video, with scores and how to fix each problem."""

from __future__ import annotations

from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.workflow_view import is_short_video
from services.quality_audit_service import run_quality_audit
from ui.layout import render_page_header, render_table

_STATUS_TEXT = {"passed": ":green[Passed]", "warnings": ":orange[Warnings]", "failed": ":red[Blocked]"}


def _latest(config: AppConfig, idea_id: int) -> dict[str, Any] | None:
    # The pre-publishing audit is saved as "standard"; Shorts optimisation reports are a separate kind.
    return db.get_latest_quality_report(config.db_path, idea_id, audit_kind="standard")


def render(config: AppConfig) -> None:
    ideas = db.list_video_ideas(config.db_path)
    reports = {int(i["id"]): _latest(config, int(i["id"])) for i in ideas}
    blocked = sum(1 for r in reports.values() if r and (r.get("blocking_issues") or r.get("overall_status") == "failed"))
    render_page_header(
        title="Quality Audit",
        subtitle="Checks every video before final approval: picture, sound, subtitles, rights, hook, scenes, thumbnail and SEO.",
        status_label=f"{blocked} blocked" if blocked else "No blocked videos",
        status_kind="warn" if blocked else "ok",
    )
    if not ideas:
        st.info("No videos yet. Approve a topic in **Videos** first.")
        return

    render_table([
        {
            "Video": f"#{i['id']} {str(i.get('seo_title') or i['title'])[:60]}",
            "Format": "Short" if is_short_video(i) else "Long-form",
            "Stage": i["current_stage"],
            "Score": f"{float(r['score']):.0f}" if r else "not audited",
            "Result": {"passed": "Passed", "warnings": "Warnings", "failed": "Blocked"}.get(str(r.get("overall_status")), "-") if r else "-",
            "Blocking": len(r.get("blocking_issues") or []) if r else "-",
            "Audited (UTC)": str(r.get("created_at") or "")[:16] if r else "-",
        }
        for i in ideas
        for r in [reports[int(i["id"])]]
    ])

    c1, c2 = st.columns([3, 1])
    with c1:
        idea_id = st.selectbox(
            "Video", options=[int(i["id"]) for i in ideas],
            format_func=lambda v: next(f"#{i['id']} {str(i.get('seo_title') or i['title'])[:70]}" for i in ideas if int(i["id"]) == v),
            key="qa_page_idea",
        )
    with c2:
        st.write("")
        st.write("")
        if st.button("Run audit now", type="primary", key="qa_page_run", use_container_width=True):
            with st.spinner("Checking the video file, audio, subtitles, rights, thumbnail and SEO..."):
                try:
                    res = run_quality_audit(config, int(idea_id), save_to_db=True)
                    st.session_state["flash_message"] = (
                        "success" if res.overall_status != "failed" else "warning",
                        f"Audit finished: score {res.score:.0f}/100 ({res.overall_status}).",
                    )
                    st.rerun()
                except StudioError as exc:
                    st.error(str(exc))

    rep = reports.get(int(idea_id))
    if not rep:
        st.caption("This video hasn't been audited yet. Click **Run audit now**.")
        return
    st.markdown(
        f"### {float(rep['score']):.0f}/100 · {_STATUS_TEXT.get(str(rep.get('overall_status')), rep.get('overall_status'))}"
    )
    st.caption(f"Audited {str(rep.get('created_at') or '')[:16]} UTC. Re-run after any change; scores are capped at 59 while anything blocks.")
    cats = dict((rep.get("readiness_breakdown") or {}).get("categories") or {})
    if cats:
        cols = st.columns(min(len(cats), 6))
        for idx, (name, val) in enumerate(cats.items()):
            cols[idx % len(cols)].metric(name, f"{float(val):.0f}")
    for issue in rep.get("blocking_issues") or []:
        st.error(str(issue))
    recs = list((rep.get("optimization_payload") or {}).get("recommendations") or [])
    if recs:
        st.markdown("**How to improve**")
        for r in recs:
            st.markdown(f"- {r}")
    checks = list(rep.get("checks") or [])
    if checks:
        with st.expander(f"All checks ({len(checks)})", expanded=False):
            render_table([
                {"Check": c.get("Check", ""), "Result": c.get("Status", ""), "Details": c.get("Details", ""),
                 "How to fix": c.get("How to fix", "")}
                for c in checks
            ])
