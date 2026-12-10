"""Analytics page: authorized YouTube Analytics API v2 reports + real local SQLite counts."""

from __future__ import annotations

from datetime import date, timedelta

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.workflow import WORKFLOW_STAGES
from services.shorts_monitoring_service import (
    build_performance_recommendations,
    run_post_publish_monitoring,
)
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
            "**No Fake Analytics Policy:** YouTube channel views, watch time, subscriber growth, "
            "and video metrics are never mocked. Connect your YouTube OAuth 2.0 account in "
            "**YouTube Publishing** to fetch authorized YouTube Analytics API v2 reports."
        )
        p1, p2, p3, p4 = st.columns(4)
        p1.metric("Views", "Not Connected")
        p2.metric("Watch Time (min)", "Not Connected")
        p3.metric("Subscribers Gained", "Not Connected")
        p4.metric("Likes / Comments", "Not Connected")
    else:
        st.subheader("Fetch Authorized YouTube Analytics API v2 Reports")
        d1, d2, d3, d4 = st.columns(4)
        with d1:
            start_d = st.date_input("Start Date", value=date.today() - timedelta(days=28))
        with d2:
            end_d = st.date_input("End Date", value=date.today())
        with d3:
            st.write("")
            st.write("")
            if st.button("Fetch Channel Report", type="primary", key="yt_an_channel"):
                try:
                    rows = fetch_channel_analytics_report(
                        config, start_date=start_d.isoformat(), end_date=end_d.isoformat()
                    )
                    st.success(f"Fetched and saved {len(rows)} daily channel report row(s).")
                    st.rerun()
                except StudioError as exc:
                    st.error(str(exc))
        with d4:
            st.write("")
            st.write("")
            if st.button("Fetch Video Report", key="yt_an_video"):
                try:
                    rows = fetch_video_analytics_report(
                        config, start_date=start_d.isoformat(), end_date=end_d.isoformat()
                    )
                    st.success(f"Fetched and saved {len(rows)} video report row(s).")
                    st.rerun()
                except StudioError as exc:
                    st.error(str(exc))

        if st.button("Collect Due Shorts Snapshots (1h / 3h / 6h / 24h / 48h / 7d)", key="yt_an_monitor"):
            mon = run_post_publish_monitoring(config, trigger_source="manual")
            st.success(mon["message"]) if mon["ok"] else st.warning(mon["message"])
            if mon["snapshots_collected"] > 0:
                st.rerun()

    analytics_rows = db.list_analytics_records(config.db_path, limit=50)
    st.subheader("Saved YouTube Analytics Reports (SQLite)")
    if not analytics_rows:
        st.caption("`analytics` table has 0 rows (no fake rows seeded; waiting for authorized API report fetch).")
    else:
        total_views = sum(int(r.get("views") or 0) for r in analytics_rows)
        total_watch = round(sum(float(r.get("watch_time_minutes") or 0.0) for r in analytics_rows), 1)
        total_subs = sum(int(r.get("subscribers_gained") or 0) for r in analytics_rows)
        total_likes = sum(int(r.get("likes") or 0) for r in analytics_rows)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Reported Views", total_views)
        m2.metric("Watch Time (min)", total_watch)
        m3.metric("Subs Gained", total_subs)
        m4.metric("Likes", total_likes)

        ideas_by_id = {p["id"]: p["title"] for p in db.list_video_ideas(config.db_path)}
        render_table(
            [
                {
                    "Date": r["metric_date"],
                    "Window": r.get("snapshot_window", "daily"),
                    "Project": ideas_by_id.get(r["idea_id"], "Channel / Unlinked") if r.get("idea_id") else "Channel / Unlinked",
                    "Video ID": r["youtube_video_id"] or "Channel Total",
                    "Views": r["views"] if r["views"] is not None else "—",
                    "Engaged": r["engaged_views"] if r.get("engaged_views") is not None else "—",
                    "Viewed %": f"{r['viewed_vs_swiped_percent']}%" if r.get("viewed_vs_swiped_percent") is not None else "—",
                    "Avg View (s)": r["avg_view_duration_seconds"] if r["avg_view_duration_seconds"] is not None else "—",
                    "Avg % Viewed": f"{r['avg_percentage_viewed']}%" if r.get("avg_percentage_viewed") is not None else "—",
                    "Likes": r["likes"] if r["likes"] is not None else "—",
                    "Comments": r["comments"] if r.get("comments") is not None else "—",
                    "Shares": r["shares"] if r.get("shares") is not None else "—",
                    "Subs +": r["subscribers_gained"] if r["subscribers_gained"] is not None else "—",
                    "Note": r["status_note"],
                }
                for r in analytics_rows
            ]
        )

    st.divider()
    st.subheader("Data-Driven Performance Recommendations")
    recs = build_performance_recommendations(config.db_path)
    st.caption(recs["summary"])
    if recs.get("has_sufficient_data"):
        rc1, rc2, rc3, rc4 = st.columns(4)
        rc1.write("**Top Hooks**\n" + ("\n".join(f"- {x}" for x in recs["recommended_hooks"]) or "- Pending"))
        rc2.write("**Top Categories**\n" + ("\n".join(f"- {x}" for x in recs["recommended_categories"]) or "- Pending"))
        rc3.write("**Top Formats**\n" + ("\n".join(f"- {x}" for x in recs["recommended_formats"]) or "- Pending"))
        rc4.write("**Best Publish Hours**\n" + ("\n".join(f"- {x}" for x in recs["recommended_publish_hours_utc"]) or "- Pending"))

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
