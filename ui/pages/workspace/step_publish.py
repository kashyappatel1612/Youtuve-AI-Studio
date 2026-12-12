"""Step 8: Publish — explicit final confirmation, schedule or upload, and YouTube status."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import WorkflowPolicyError
from services.publishing_scheduler_service import UPLOAD_MODES, schedule_approved_publish
from services.youtube_auth import FORCE_SSL_SCOPE, authenticate_desktop_app, get_auth_status, has_scope
from services.youtube_client import quota_blocked_until
from services.youtube_data_service import post_comment_on_own_video, upload_approved_video
from ui.pages.workspace._common import handle_step_error, render_legacy_tool_shortcut, render_step_card_header


def render(config: AppConfig, idea: dict[str, Any]) -> None:
    """Render compact Step 8: Publish inside the right workspace panel."""
    idea_id = int(idea["id"])
    pub_approved, _ = db.has_final_approval(config.db_path, idea_id)
    redo_steps = list(idea.get("redo_steps") or [])
    auth_status = get_auth_status(config)
    existing_upload = db.has_completed_youtube_upload(config.db_path, idea_id)
    can_publish = bool(pub_approved and not redo_steps and auth_status["authenticated"] and existing_upload is None)

    with st.container(border=True):
        pub_clicked = render_step_card_header(
            8,
            "Publish",
            "Choose visibility, confirm final details, and upload or schedule.",
            cta_label="Publish to YouTube",
            cta_key=f"ws_pub_go_{idea_id}",
            cta_disabled=not can_publish,
        )

        quota_until = quota_blocked_until(config)
        if quota_until is not None:
            st.warning(f"YouTube's daily API quota is used up; uploads wait until about {quota_until.astimezone().strftime('%d %b %H:%M')}.")
        if redo_steps:
            st.error(f"Blocked: Earlier edits mean steps need redo first ({', '.join(redo_steps)}).")
        elif not pub_approved:
            st.warning("Final Video Approval in Step 7 is required before uploading.")

        col_l, col_r = st.columns([1.3, 1.3])
        with col_l:
            privacy_val = st.selectbox(
                "Visibility",
                options=["private", "unlisted", "public"],
                index=["private", "unlisted", "public"].index(
                    idea.get("intended_privacy") if idea.get("intended_privacy") in {"private", "unlisted", "public"} else "private"
                ),
                key=f"ws_pub_priv_{idea_id}",
            )
            release_mode = st.radio(
                "When to publish",
                options=["Publish now", "Schedule for later"],
                horizontal=True,
                key=f"ws_pub_when_{idea_id}",
            )
            sched_iso = ""
            if release_mode == "Schedule for later":
                s1, s2 = st.columns(2)
                with s1:
                    sched_d = st.date_input("Date (UTC)", value=(datetime.now(timezone.utc) + timedelta(days=1)).date(), key=f"ws_pub_d_{idea_id}")
                with s2:
                    sched_t = st.time_input("Time (UTC)", value=time(12, 30), key=f"ws_pub_t_{idea_id}")
                sched_iso = datetime.combine(sched_d, sched_t, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            confirmed = st.checkbox(
                "I reviewed the title, video, thumbnail, and visibility settings",
                value=False,
                key=f"ws_pub_confirm_{idea_id}",
            )

            with st.expander("Advanced options", expanded=False):
                yt_cat = st.text_input("YouTube category ID", value="28", key=f"ws_pub_cat_{idea_id}")
                upload_thumb = st.checkbox("Upload selected thumbnail", value=True, key=f"ws_pub_thumb_{idea_id}")
                caps_allowed = has_scope(config, FORCE_SSL_SCOPE)
                upload_caps = st.checkbox(
                    "Upload subtitles as YouTube captions",
                    value=caps_allowed,
                    disabled=not caps_allowed,
                    help="Needs 'Allow captions & comments' in YouTube Publishing. Recommended for Hindi videos, "
                    "whose captions can't be burned into the picture on this PC.",
                    key=f"ws_pub_caps_{idea_id}",
                )
                if not auth_status["authenticated"] and st.button("Connect YouTube OAuth", key=f"ws_pub_oauth_{idea_id}"):
                    try:
                        authenticate_desktop_app(config)
                        st.success("Connected YouTube account.")
                        st.rerun()
                    except Exception as exc:  # noqa: BLE001
                        st.error(str(exc))
                render_legacy_tool_shortcut("YouTube Publishing", f"pub_{idea_id}")

        with col_r:
            with st.container(border=True):
                if existing_upload:
                    vid_id = existing_upload.get("youtube_video_id")
                    st.markdown(":green[**Published on YouTube**]")
                    st.code(f"https://www.youtube.com/watch?v={vid_id}", language="text")
                    pinned = str(idea.get("seo_pinned_comment") or "").strip()
                    if pinned:
                        st.caption("Prepared pinned comment:")
                        st.code(pinned, language="text")
                        if has_scope(config, FORCE_SSL_SCOPE):
                            if st.button("Post this comment on the video", key=f"ws_pub_comment_{idea_id}"):
                                try:
                                    post_comment_on_own_video(config, str(vid_id), pinned)
                                    db.log_activity(config.db_path, "YouTube Publishing", "Comment Posted", f"video_id={vid_id}", idea_id=idea_id)
                                    st.success("Posted. Now pin it: YouTube Studio > Comments > ⋮ > Pin (YouTube's API can't pin).")
                                except Exception as exc:  # noqa: BLE001
                                    st.error(str(exc))
                        else:
                            st.caption("Copy it, post it under your video and pin it (or allow captions & comments in YouTube Publishing to post it from here).")
                else:
                    st.markdown(":green[**YouTube connected**]" if auth_status["authenticated"] else ":orange[**YouTube not connected**]")
                    st.caption(f"**Title:** {idea.get('seo_title') or idea.get('title')}")
                    st.caption(f"**Audience:** {'Made for Kids' if idea.get('made_for_kids') else 'General / Not Made for Kids'}")
                    st.caption(f"**Final Video Approval:** {':green[Approved]' if pub_approved else ':orange[Pending]'}")
                    last = next((h for h in db.list_publishing_history(config.db_path, limit=50)
                                 if int(h["idea_id"]) == idea_id and not h.get("youtube_video_id")), None)
                    if last and last.get("error_message"):
                        st.caption(f":orange[Last attempt ({last['status']}): {last['error_message'][:200]}]")

        if pub_clicked:
            if not confirmed:
                st.warning("Check the confirmation box before uploading to YouTube.")
            else:
                try:
                    if release_mode == "Schedule for later" and sched_iso:
                        ok_s, msg_s, _ = schedule_approved_publish(
                            db_path=config.db_path,
                            idea_id=idea_id,
                            target_publish_at_utc=sched_iso,
                            approved_privacy=privacy_val,
                            upload_mode=UPLOAD_MODES[0],
                            youtube_category_id=yt_cat,
                        )
                        if ok_s:
                            db.clear_redo_step(config.db_path, idea_id, "Publish")
                            st.session_state["flash_message"] = ("success", msg_s)
                            st.rerun()
                        st.error(msg_s)
                    else:
                        with st.spinner("Uploading video to YouTube..."):
                            up = upload_approved_video(
                                config=config,
                                idea_id=idea_id,
                                privacy_status=privacy_val,
                                youtube_category_id=yt_cat,
                                upload_thumbnail=upload_thumb,
                                allow_public_override=(privacy_val == "public"),
                                upload_captions=upload_caps,
                            )
                        db.clear_redo_step(config.db_path, idea_id, "Publish")
                        extra = " ".join(x for x in (up.get("captions") or "", f"Thumbnail: {up['thumbnail_error']}" if up.get("thumbnail_error") else "") if x)
                        st.session_state["flash_message"] = ("success", f"Uploaded to YouTube: {up.get('video_id')}. {extra}".strip())
                        st.rerun()
                except WorkflowPolicyError as exc:
                    st.error(str(exc))
                except Exception as exc:  # noqa: BLE001
                    handle_step_error(exc, "Check YouTube OAuth connection or privacy permissions.", retry_key=f"ws_pub_retry_{idea_id}")
