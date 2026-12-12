"""YouTube Publishing page: OAuth 2.0 Desktop App, read-only channel/videos, resumable upload."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from services.youtube_auth import FORCE_SSL_SCOPE, authenticate_desktop_app, clear_tokens, get_auth_status, has_scope
from services.youtube_client import quota_blocked_until
from services.youtube_data_service import (
    YOUTUBE_CATEGORIES,
    default_category_for_studio,
    get_authenticated_channel_info,
    list_existing_channel_videos,
    upload_approved_video,
)
from services.project_service import request_public_publishing_approval
from ui.layout import render_page_header, render_project_selector, render_table


def render(config: AppConfig) -> None:
    """Render YouTube Publishing with OAuth 2.0, strict approval checks & resumable upload."""
    auth_status = get_auth_status(config)
    render_page_header(
        title="YouTube Publishing",
        subtitle="OAuth 2.0 Desktop App auth, read-only channel viewer, and approval-gated resumable upload.",
        status_label="OAuth Connected" if auth_status["authenticated"] else "Not Authenticated",
        status_kind="ok" if auth_status["authenticated"] else "warn",
    )

    # 1. OAuth 2.0 Desktop App Authentication
    st.subheader("1. OAuth 2.0 Authentication (`credentials/`)")
    c_auth1, c_auth2, c_auth3 = st.columns(3)
    c_auth1.metric(
        "Client Secret JSON",
        auth_status["client_secrets_filename"] or "Missing",
    )
    c_auth2.metric(
        "DPAPI Token Store",
        "Encrypted & Saved" if auth_status["authenticated"] else "Not Connected",
    )
    c_auth3.caption(f"Credentials dir: `{auth_status['credentials_dir']}`")

    if not auth_status["client_secrets_found"]:
        st.info(
            "Place your Google Cloud OAuth 2.0 **Desktop App** `client_secret_*.json` file inside "
            f"`{config.credentials_dir}` to enable authentication."
        )

    b_conn, b_disc, b_info = st.columns(3)
    with b_conn:
        if st.button(
            "Connect YouTube Account (OAuth 2.0)",
            type="primary",
            disabled=not auth_status["client_secrets_found"],
            key="yt_oauth_connect",
        ):
            with st.spinner("Waiting for Google OAuth browser sign-in..."):
                try:
                    authenticate_desktop_app(config)
                    st.success("Authenticated and stored DPAPI-encrypted OAuth token.")
                    st.rerun()
                except StudioError as exc:
                    st.error(str(exc))
    if auth_status["authenticated"]:
        caps_ok = has_scope(config, FORCE_SSL_SCOPE)
        if caps_ok:
            st.caption(":green[Captions & comments allowed]: subtitle files upload with each video, and you can post the prepared pinned comment.")
        elif st.button("Allow captions & comments (sign in again)", key="yt_oauth_caps",
                       help="Adds YouTube's 'manage your videos' permission, needed to upload caption files and post a comment on your own video. Nothing is posted without you clicking."):
            with st.spinner("Waiting for Google sign-in..."):
                try:
                    authenticate_desktop_app(config, include_captions_scope=True)
                    st.success("Captions & comments allowed.")
                    st.rerun()
                except StudioError as exc:
                    st.error(str(exc))
    blocked = quota_blocked_until(config)
    if blocked is not None:
        st.warning(f"YouTube's daily API quota is used up; uploads wait until about {blocked.astimezone().strftime('%d %b %H:%M')}.")

    with b_disc:
        if st.button(
            "Disconnect / Clear Token",
            disabled=not auth_status["authenticated"],
            key="yt_oauth_disconnect",
        ):
            clear_tokens(config, revoke_remote=True)
            st.session_state.pop("yt_channel_info", None)
            st.session_state.pop("yt_existing_videos", None)
            st.success("Cleared encrypted YouTube OAuth token.")
            st.rerun()
    with b_info:
        if st.button(
            "Fetch Channel & Videos (Read-Only)",
            disabled=not auth_status["authenticated"],
            key="yt_fetch_channel",
        ):
            try:
                st.session_state["yt_channel_info"] = get_authenticated_channel_info(config)
                st.session_state["yt_existing_videos"] = list_existing_channel_videos(config, max_results=15)
            except StudioError as exc:
                st.error(str(exc))

    if auth_status["authenticated"] and "yt_channel_info" not in st.session_state:
        st.caption("OAuth token is ready. Click **Fetch Channel & Videos (Read-Only)** above to load live channel stats.")

    channel_info = st.session_state.get("yt_channel_info")
    if channel_info:
        with st.container(border=True):
            handle_suffix = f" ({channel_info['custom_url']})" if channel_info.get("custom_url") else ""
            st.markdown(
                f"**Authenticated Channel:** {channel_info['title']}{handle_suffix} "
                f"| **Channel ID:** `{channel_info['channel_id']}`"
            )
            m1, m2, m3 = st.columns(3)
            m1.metric("Subscribers", channel_info["subscriber_count"])
            m2.metric("Channel Videos", channel_info["video_count"])
            m3.metric("Channel Views", channel_info["view_count"])

        existing_videos = st.session_state.get("yt_existing_videos") or []
        with st.expander(f"Existing Channel Videos — Read-Only ({len(existing_videos)})"):
            st.caption("Existing videos and channel settings are strictly read-only.")
            if existing_videos:
                render_table(
                    [
                        {
                            "Video ID": v["video_id"],
                            "Title": v["title"],
                            "Privacy": v["privacy_status"],
                            "Views": v["views"],
                            "Published": v["published_at"],
                        }
                        for v in existing_videos
                    ]
                )
            else:
                st.caption("No existing videos returned.")

    st.divider()

    # 2. Approval-Gated Resumable Upload & Scheduling
    st.subheader("2. Upload Approved Video (Resumable)")
    projects = db.list_video_ideas(config.db_path)
    project = render_project_selector(projects, key_prefix="publishing")
    if project:
        has_approval, approval_info = db.has_final_approval(config.db_path, project["id"])
        video_path_str = project.get("video_output_path") or ""
        video_exists = bool(video_path_str and Path(video_path_str).exists())
        sel_thumb = project.get("selected_thumbnail")
        thumb_exists = bool(sel_thumb and sel_thumb.get("image_path") and Path(sel_thumb["image_path"]).exists())

        checklist = [
            ("Final Video Approval recorded", has_approval),
            ("Production Preview Approved", bool(project.get("video_preview_approved"))),
            ("Metadata Preview Confirmed", bool(project.get("metadata_preview_approved"))),
            ("Final MP4 Exists in content/drafts/", video_exists),
            ("SEO Title & Description Present", bool(project.get("seo_title") or project.get("title"))),
            ("Custom Pillow Thumbnail Ready", thumb_exists),
        ]
        for label, passed in checklist:
            st.write(f"{'✅' if passed else '⬜'} {label}")

        if approval_info and has_approval:
            st.caption(f"Verified Final Video Approval #{approval_info['id']} at `{approval_info['decided_at']}`.")
        else:
            st.warning("Upload is blocked until this specific video has an approved **Final Video Approval**.")

        aud_txt = "Made for Kids" if project.get("made_for_kids") else "General Audience (Not Made for Kids)"
        st.caption(
            f"**Selected Title:** {project.get('seo_title') or project['title']} | "
            f"**Hashtags:** `{project.get('seo_hashtags') or 'None'}` | **Audience:** `{aud_txt}`"
        )

        u1, u2 = st.columns(2)
        with u1:
            priv_opts = ["private", "unlisted", "public"]
            cur_priv = project.get("intended_privacy", "private")
            p_idx = priv_opts.index(cur_priv) if cur_priv in priv_opts else 0
            privacy_status = st.selectbox(
                "Privacy Status (private default; test with private/unlisted first)",
                options=priv_opts,
                index=p_idx,
                key=f"yt_privacy_{project['id']}",
            )
            cat_keys = list(YOUTUBE_CATEGORIES.keys())
            default_cat = default_category_for_studio(project.get("category", "AI"))
            cat_idx = cat_keys.index(default_cat) if default_cat in cat_keys else 0
            chosen_cat = st.selectbox(
                "YouTube Category",
                options=cat_keys,
                index=cat_idx,
                format_func=lambda cid: f"{cid} — {YOUTUBE_CATEGORIES[cid]}",
                key=f"yt_cat_{project['id']}",
            )
        with u2:
            upload_thumb = st.checkbox(
                "Upload selected custom thumbnail via thumbnails.set (requires YouTube Intermediate Features / phone verification)",
                value=False if not thumb_exists else True,
                disabled=not thumb_exists,
                key=f"yt_set_thumb_{project['id']}",
            )
            enable_schedule = st.checkbox(
                "Schedule publish time (UTC; allowed only after Final Video Approval)",
                value=False,
                disabled=not has_approval,
                key=f"yt_sched_chk_{project['id']}",
            )
            scheduled_iso = ""
            if enable_schedule:
                s_date = st.date_input("Publish Date (UTC)", value=date.today() + timedelta(days=1))
                s_time = st.time_input("Publish Time (UTC)", value=time(14, 0))
                scheduled_iso = datetime.combine(s_date, s_time, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                st.caption(f"Scheduled UTC timestamp: `{scheduled_iso}`")

        allow_public = False
        if privacy_status == "public" and not enable_schedule:
            allow_public = st.checkbox(
                "I tested this video via private/unlisted first and explicitly confirm public visibility.",
                key=f"yt_pub_confirm_{project['id']}",
            )
            approved_privacy = str(
                ((approval_info or {}).get("approved_snapshot") or {}).get("intended_privacy") or "private"
            )
            if has_approval and approved_privacy in {"private", "unlisted"}:
                st.warning(
                    f"This project was approved as `{approved_privacy}`. Public visibility needs a new Final Video Approval."
                )
                if st.button(
                    "Request Fresh Public Publishing Approval",
                    key=f"yt_request_public_approval_{project['id']}",
                ):
                    ok, msg = request_public_publishing_approval(
                        config.db_path, project["id"], config.ffmpeg_enabled
                    )
                    if ok:
                        st.session_state["selected_project_id"] = project["id"]
                        st.session_state["pending_nav_page"] = "Approval Center"
                        st.session_state["flash_message"] = ("success", msg)
                        st.rerun()
                    else:
                        st.error(msg)

        can_upload = bool(auth_status["authenticated"] and has_approval and video_exists)
        if st.button(
            "Upload Approved Video (Resumable)",
            type="primary",
            disabled=not can_upload,
            key=f"yt_upload_btn_{project['id']}",
        ):
            prog = st.progress(0.0)
            with st.spinner("Uploading video via YouTube Data API v3 resumable upload..."):
                try:
                    res = upload_approved_video(
                        config=config,
                        idea_id=project["id"],
                        privacy_status=privacy_status,
                        youtube_category_id=chosen_cat,
                        scheduled_publish_at=scheduled_iso,
                        upload_thumbnail=upload_thumb,
                        allow_public_override=allow_public,
                        progress_callback=lambda frac: prog.progress(frac),
                    )
                    st.session_state["yt_last_upload_result"] = res
                    st.rerun()
                except StudioError as exc:
                    st.error(str(exc))

        last_upload = st.session_state.get("yt_last_upload_result")
        if last_upload:
            st.success(
                f"Uploaded video `{last_upload['video_id']}` ({last_upload['privacy_status']}) — "
                f"Thumbnail uploaded: `{last_upload['thumbnail_uploaded']}` | URL: {last_upload['url']}"
            )
            if last_upload.get("thumbnail_error"):
                st.warning(
                    f"Video uploaded successfully, but custom thumbnail upload returned an error: "
                    f"{last_upload['thumbnail_error']}\n\n"
                    "To enable custom thumbnails (`thumbnails.set`), verify your channel's **Intermediate Features** "
                    "(phone number verification) in **YouTube Studio → Settings → Channel → Feature eligibility** "
                    "(https://www.youtube.com/verify)."
                )

    st.divider()
    st.subheader("3. Publishing History (SQLite)")
    history = db.list_publishing_history(config.db_path, limit=25)
    if not history:
        st.caption("No publishing attempts recorded yet.")
    else:
        render_table(
            [
                {
                    "Time (UTC)": h["attempted_at"],
                    "Project": f"#{h['idea_id']} {h['project_title']}",
                    "YouTube ID": h["youtube_video_id"] or "—",
                    "Privacy": h["privacy_status"],
                    "Scheduled": h["scheduled_publish_at"] or "—",
                    "Thumb Set": "Yes" if h["thumbnail_uploaded"] else "No",
                    "Status": h["status"],
                    "Notes / error": (h.get("error_message") or "")[:160],
                }
                for h in history
            ]
        )
