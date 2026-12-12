"""Analytics page: authorized YouTube Analytics API v2 reports + real local SQLite counts."""

from __future__ import annotations

from datetime import date, timedelta

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.workflow import WORKFLOW_STAGES
from services.channel_performance_service import (
    build_performance_report,
    fetch_audience_retention,
    latest_channel_stats,
    sync_channel_video_stats,
)
from services.research_agent import run_topic_research, save_researched_topic
from services.shorts_monitoring_service import run_post_publish_monitoring
from services.youtube_client import quota_blocked_until
from services.youtube_analytics_service import (
    fetch_channel_analytics_report,
    fetch_video_analytics_report,
)
from services.youtube_auth import get_auth_status
from ui.layout import render_page_header, render_table


def render(config: AppConfig) -> None:
    """Render authorized YouTube Analytics API reports + factual local DB counts."""
    auth_status = get_auth_status(config)
    render_page_header(
        title="Analytics",
        subtitle="Authorized YouTube Analytics API v2 reports and factual local studio counts.",
        status_label="OAuth Connected" if auth_status["authenticated"] else "API Not Connected",
        status_kind="ok" if auth_status["authenticated"] else "warn",
    )

    if not auth_status["authenticated"]:
        st.info(
            "**No fake analytics:** views, subscribers and retention come only from YouTube. Connect your "
            "YouTube account in **YouTube Publishing** to see them."
        )
    else:
        _render_channel_section(config)

    _render_performance_section(config, connected=bool(auth_status["authenticated"]))

    with st.expander("Detailed YouTube Analytics reports", expanded=False):
        _render_detailed_reports(config, connected=bool(auth_status["authenticated"]))

    st.divider()
    st.subheader("Local Studio Database Summary (SQLite)")
    pipeline_counts = db.get_pipeline_counts(config.db_path)
    model_counts = db.get_model_row_counts(config.db_path)

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Video Ideas by Workflow Stage**")
        stage_rows = [
            {"Stage": stage, "Count": pipeline_counts.get(stage, 0)}
            for stage in WORKFLOW_STAGES
        ]
        render_table(stage_rows)

    with c2:
        st.markdown("**SQLAlchemy Table Row Counts**")
        table_rows = [{"Model": name, "Rows": count} for name, count in model_counts.items()]
        render_table(table_rows)


def _render_channel_section(config: AppConfig) -> None:
    stats = latest_channel_stats(config.db_path)
    head_l, head_r = st.columns([3, 1])
    with head_r:
        if st.button("Refresh channel stats", type="primary", key="an_sync"):
            with st.spinner("Reading your channel from YouTube..."):
                try:
                    res = sync_channel_video_stats(config)
                    st.session_state["flash_message"] = ("success", f"Updated stats for {len(res['videos'])} video(s).")
                    st.rerun()
                except StudioError as exc:
                    st.error(str(exc))
    with head_l:
        if stats:
            st.caption(f"Channel **{stats.get('title', '')}** · updated {str(stats.get('fetched_at', ''))[:16].replace('T', ' ')} UTC")
        else:
            st.caption("Click **Refresh channel stats** to load your real numbers from YouTube.")
    if stats:
        c1, c2, c3 = st.columns(3)
        c1.metric("Subscribers", f"{stats['subscribers']:,}" if stats.get("subscribers") is not None else "Hidden")
        c2.metric("Total views", f"{stats['total_views']:,}" if stats.get("total_views") is not None else "-")
        c3.metric("Videos", stats.get("video_count") if stats.get("video_count") is not None else "-")
    blocked = quota_blocked_until(config)
    if blocked is not None:
        st.warning(f"YouTube's daily API quota is used up; it resets around {blocked.astimezone().strftime('%d %b %H:%M')}.")


def _render_performance_section(config: AppConfig, connected: bool) -> None:
    report = build_performance_report(config.db_path)
    st.subheader("How your videos are doing")
    st.caption(report["summary"])
    rows = report["videos"]
    if not rows:
        return
    render_table([
        {
            "Video": r["title"][:60],
            "Format": r["format"],
            "Views": r["views"],
            "Views/day": r["views_per_day"] if r["views_per_day"] is not None else "-",
            "Like rate": f"{r['like_rate_pct']}%" if r["like_rate_pct"] is not None else "-",
            "Comments": r["comments"] if r["comments"] is not None else "-",
            "Avg % viewed": f"{r['avg_percentage_viewed']:.0f}%" if r["avg_percentage_viewed"] is not None else "-",
        }
        for r in rows
    ])
    if report.get("formats"):
        st.markdown("**Shorts vs long-form** (each compared on its own numbers)")
        render_table([
            {
                "Format": fmt,
                "Videos": s["videos"],
                "Median views": s["median_views"],
                "Median views/day": s["median_views_per_day"] if s["median_views_per_day"] is not None else "-",
                "Avg % viewed": f"{s['avg_percent_viewed']}%" if s["avg_percent_viewed"] is not None else "not reported yet",
                "Median like rate": f"{s['median_like_rate_pct']}%" if s["median_like_rate_pct"] is not None else "-",
            }
            for fmt, s in report["formats"].items()
        ])

    if connected:
        with st.expander("Audience retention for one video", expanded=False):
            choice = st.selectbox("Video", options=[r["video_id"] for r in rows],
                                  format_func=lambda v: next(r["title"][:70] for r in rows if r["video_id"] == v),
                                  key="an_ret_vid")
            if st.button("Load retention", key="an_ret_go"):
                try:
                    meta = next(r for r in rows if r["video_id"] == choice)
                    published = ""
                    if meta.get("age_days"):
                        published = (date.today() - timedelta(days=int(meta["age_days"]))).isoformat()
                    st.session_state["an_ret_result"] = fetch_audience_retention(config, choice, published)
                except StudioError as exc:
                    st.error(str(exc))
            ret = st.session_state.get("an_ret_result")
            if ret and ret.get("video_id") == choice:
                if ret["curve"]:
                    st.line_chart(
                        {"Still watching %": [p["still_watching_pct"] for p in ret["curve"]]},
                        x_label="Position in video (%)", y_label="% of viewers",
                    )
                for note in ret["summary"]:
                    st.markdown(f"- {note}")

    st.subheader("What to make next")
    if not report["has_enough_data"]:
        st.caption("Recommendations appear once enough of your videos have real views (see the note above).")
        return
    for rec in report["recommendations"] or ["No clear pattern yet: your videos perform similarly."]:
        st.markdown(f"- {rec}")
    for idx, topic in enumerate(report["next_topics"]):
        c1, c2 = st.columns([4, 1])
        c1.markdown(f"**More like:** {topic['seed'][:80]}  \n:gray[{topic['why']} · {topic['format']}]")
        if c2.button("Research ideas", key=f"an_next_{idx}"):
            with st.spinner("Researching topics like this one..."):
                try:
                    res = run_topic_research(
                        config, seed_topic=topic["seed"], category=topic["category"] or "AI",
                        target_format="Shorts (30-60s)" if topic["format"] == "Shorts" else "Long-form (5-10m)",
                    )
                    st.session_state["an_next_result"] = res
                except StudioError as exc:
                    st.error(str(exc))
    res = st.session_state.get("an_next_result")
    if res is not None:
        st.markdown("**Suggested topics** (nothing is saved until you click Save)")
        for idx, cand in enumerate(res.candidates):
            c1, c2 = st.columns([4, 1])
            dup = " :orange[(similar to an existing video)]" if getattr(cand, "similar_topics", None) else ""
            c1.markdown(f"- {cand.title}{dup}")
            if c2.button("Save", key=f"an_save_{idx}"):
                ok, msg, _ = save_researched_topic(config.db_path, cand, allow_duplicate=False)
                (st.success if ok else st.warning)(msg)


def _render_detailed_reports(config: AppConfig, connected: bool) -> None:
    if connected:
        d1, d2, d3, d4 = st.columns(4)
        with d1:
            start_d = st.date_input("Start Date", value=date.today() - timedelta(days=28))
        with d2:
            end_d = st.date_input("End Date", value=date.today())
        with d3:
            if st.button("Fetch Channel Report", key="yt_an_channel"):
                try:
                    rows = fetch_channel_analytics_report(config, start_date=start_d.isoformat(), end_date=end_d.isoformat())
                    st.success(f"Fetched and saved {len(rows)} daily channel report row(s).")
                except StudioError as exc:
                    st.error(str(exc))
        with d4:
            if st.button("Fetch Video Report", key="yt_an_video"):
                try:
                    rows = fetch_video_analytics_report(config, start_date=start_d.isoformat(), end_date=end_d.isoformat())
                    st.success(f"Fetched and saved {len(rows)} video report row(s).")
                except StudioError as exc:
                    st.error(str(exc))
        if st.button("Collect Due Shorts Snapshots (1h / 3h / 6h / 24h / 48h / 7d)", key="yt_an_monitor"):
            mon = run_post_publish_monitoring(config, trigger_source="manual")
            st.success(mon["message"]) if mon["ok"] else st.warning(mon["message"])

    analytics_rows = db.list_analytics_records(config.db_path, limit=50)
    if not analytics_rows:
        st.caption("No YouTube report rows saved yet.")
        return
    ideas_by_id = {p["id"]: p["title"] for p in db.list_video_ideas(config.db_path)}
    render_table([
        {
            "Date": r["metric_date"],
            "Source": r.get("source", ""),
            "Window": r.get("snapshot_window", "daily"),
            "Project": ideas_by_id.get(r["idea_id"], "Channel / Unlinked") if r.get("idea_id") else "Channel / Unlinked",
            "Video ID": r["youtube_video_id"] or "Channel Total",
            "Views": r["views"] if r["views"] is not None else "-",
            "Avg % Viewed": f"{r['avg_percentage_viewed']}%" if r.get("avg_percentage_viewed") is not None else "-",
            "Likes": r["likes"] if r["likes"] is not None else "-",
            "Comments": r["comments"] if r.get("comments") is not None else "-",
            "Subs +": r["subscribers_gained"] if r["subscribers_gained"] is not None else "-",
            "Note": r["status_note"],
        }
        for r in analytics_rows
    ])
