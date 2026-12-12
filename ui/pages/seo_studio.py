"""SEO Studio page: AI/local SEO generation, chapters, anti-clickbait checks & metadata preview."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from services.ai_providers import SUPPORTED_PROVIDERS
from services.project_service import move_project_stage
from services.seo_service import (
    build_chapter_timestamps,
    confirm_metadata_preview,
    generate_ai_seo_package,
    generate_local_seo_package,
    save_seo_package,
    validate_seo_quality,
    seo_extras,
)
from services.quality_audit_service import run_quality_audit
from services.shorts_optimizer_service import is_shorts_project, optimize_shorts_project
from services.thumbnail_service import load_brand_profile
from ui.layout import render_page_header, render_project_selector, render_table


def render(config: AppConfig) -> None:
    """Render SEO Studio with multi-title suggestions, chapters, quality check & preview."""
    render_page_header(
        title="SEO Studio",
        subtitle="Generate original, non-clickbait titles, descriptions, tags, hashtags, chapters & metadata preview.",
        status_label=f"AI: {config.ai_provider.title()}",
        status_kind="ok",
    )

    projects = db.list_video_ideas(config.db_path)
    project = render_project_selector(projects, key_prefix="seo")
    if not project:
        return

    st.subheader("1. Generate SEO Package (Grounded in Actual Video)")
    g1, g2, g3 = st.columns(3)
    with g1:
        prov_idx = (
            SUPPORTED_PROVIDERS.index(config.ai_provider)
            if config.ai_provider in SUPPORTED_PROVIDERS
            else 0
        )
        ai_provider = st.selectbox(
            "AI Provider",
            options=list(SUPPORTED_PROVIDERS),
            index=prov_idx,
            key=f"seo_prov_{project['id']}",
        )
    with g2:
        st.write("")
        st.write("")
        if st.button("Generate SEO Package (AI)", type="primary", key=f"seo_ai_gen_{project['id']}"):
            with st.spinner(f"Generating SEO metadata via {ai_provider}..."):
                try:
                    pkg = generate_ai_seo_package(config, project, provider_override=ai_provider)
                    save_seo_package(
                        db_path=config.db_path,
                        idea_id=project["id"],
                        seo_title=pkg.selected_title,
                        seo_description=pkg.description,
                        seo_tags=pkg.tags,
                        seo_hashtags=pkg.hashtags,
                        seo_chapters=pkg.chapters,
                        title_suggestions=pkg.title_suggestions,
                        **seo_extras(pkg),
                    )
                    st.success("AI SEO package generated and saved to SQLite.")
                    st.rerun()
                except StudioError as exc:
                    st.error(str(exc))
    with g3:
        st.write("")
        st.write("")
        if st.button("Draft SEO Package (Local)", key=f"seo_local_gen_{project['id']}"):
            pkg = generate_local_seo_package(project)
            save_seo_package(
                db_path=config.db_path,
                idea_id=project["id"],
                seo_title=pkg.selected_title,
                seo_description=pkg.description,
                seo_tags=pkg.tags,
                seo_hashtags=pkg.hashtags,
                seo_chapters=pkg.chapters,
                title_suggestions=pkg.title_suggestions,
                **seo_extras(pkg),
            )
            st.success("Grounded local SEO draft saved to SQLite.")
            st.rerun()

    # Title Suggestions Picker
    title_options = project.get("seo_title_options") or []
    if title_options:
        st.markdown("**Title Suggestions (Click to Apply)**")
        t_cols = st.columns(min(2, len(title_options)))
        for idx, opt in enumerate(title_options):
            with t_cols[idx % len(t_cols)]:
                if st.button(f"Use: {opt}", key=f"pick_title_{project['id']}_{idx}"):
                    save_seo_package(
                        db_path=config.db_path,
                        idea_id=project["id"],
                        seo_title=opt,
                        seo_description=project.get("seo_description", ""),
                        seo_tags=project.get("seo_tags", ""),
                        seo_hashtags=project.get("seo_hashtags", ""),
                        seo_chapters=project.get("seo_chapters", ""),
                    )
                    st.rerun()

    st.subheader("2. Edit SEO Metadata & Chapters")
    seo_title = st.text_input(
        "Selected YouTube Title (max 100 chars)",
        value=project.get("seo_title", "") or project.get("title", ""),
        max_chars=100,
        key=f"seo_title_{project['id']}",
    )
    st.caption(f"Title length: {len(seo_title)} / 100 characters")

    seo_description = st.text_area(
        "Video Description",
        value=project.get("seo_description", ""),
        height=180,
        placeholder="Summary, key takeaways, chapters, disclosures, and hashtags...",
        key=f"seo_desc_{project['id']}",
    )
    st.caption(f"Description length: {len(seo_description)} / 5000 characters")

    c_tag, c_hash = st.columns(2)
    with c_tag:
        seo_tags = st.text_input(
            "Tags (comma-separated, max 500 chars)",
            value=project.get("seo_tags", ""),
            max_chars=500,
            key=f"seo_tags_{project['id']}",
        )
    with c_hash:
        seo_hashtags = st.text_input(
            "Hashtags (3-5 recommended)",
            value=project.get("seo_hashtags", ""),
            max_chars=300,
            key=f"seo_hashtags_{project['id']}",
        )

    default_chapters = project.get("seo_chapters", "")
    if not default_chapters and project.get("script_format") != "Shorts (30-60s)":
        default_chapters = build_chapter_timestamps(project)

    seo_chapters = st.text_area(
        "Chapter Timestamps (Long-form videos; must start at 00:00)",
        value=default_chapters,
        height=110,
        key=f"seo_chapters_{project['id']}",
    )

    if st.button("Save SEO Metadata", type="primary", key=f"save_seo_{project['id']}"):
        ok, msg = save_seo_package(
            db_path=config.db_path,
            idea_id=project["id"],
            seo_title=seo_title,
            seo_description=seo_description,
            seo_tags=seo_tags,
            seo_hashtags=seo_hashtags,
            seo_chapters=seo_chapters,
        )
        if ok:
            st.success(msg)
            st.rerun()
        else:
            st.warning(msg)

    # Anti-clickbait & SEO Quality Report
    quality = validate_seo_quality(
        idea=project,
        seo_title=seo_title,
        seo_description=seo_description,
        seo_tags=seo_tags,
        seo_hashtags=seo_hashtags,
        seo_chapters=seo_chapters,
    )
    with st.expander("Anti-Clickbait & SEO Quality Checks", expanded=True):
        render_table(quality.checks)
        for err in quality.errors:
            st.error(err)
        for warn in quality.warnings:
            st.warning(warn)

    # 3. Metadata Preview Before Approval
    st.divider()
    st.subheader("3. Metadata Preview Before Final Video Approval")
    brand = load_brand_profile(config.db_path)
    selected_thumb = project.get("selected_thumbnail")

    with st.container(border=True):
        p_thumb, p_meta = st.columns([1, 2])
        with p_thumb:
            if selected_thumb and selected_thumb.get("image_path") and Path(selected_thumb["image_path"]).exists():
                st.image(selected_thumb["image_path"], width=320)
                st.caption(
                    f"Selected Thumbnail: {selected_thumb['variant_label']} "
                    f"({selected_thumb['width']}x{selected_thumb['height']})"
                )
            else:
                st.info("No Pillow thumbnail selected yet (create one in Thumbnail Studio).")
        with p_meta:
            st.markdown(f"### {seo_title or '(Untitled Video)'}")
            st.caption(
                f"Channel: **{brand.brand_name}** | Format: `{project.get('script_format', '')}` | "
                f"Category: `{project.get('category', 'AI')}`"
            )
            if seo_hashtags:
                st.caption(seo_hashtags)
            st.text(seo_description[:500] + ("..." if len(seo_description) > 500 else ""))
            if seo_tags:
                st.caption(f"**Tags:** {seo_tags}")

    st.caption(
        f"Metadata Preview Confirmed: **{'Yes' if project.get('metadata_preview_approved') else 'No'}**"
    )
    a1, a2 = st.columns(2)
    with a1:
        if st.button("Confirm Metadata Preview", key=f"confirm_meta_{project['id']}"):
            # Persist current edits first, then validate & confirm
            save_seo_package(
                db_path=config.db_path,
                idea_id=project["id"],
                seo_title=seo_title,
                seo_description=seo_description,
                seo_tags=seo_tags,
                seo_hashtags=seo_hashtags,
                seo_chapters=seo_chapters,
                reset_preview_approval=False,
            )
            ok_c, msg_c = confirm_metadata_preview(config.db_path, project["id"])
            if ok_c:
                st.success(msg_c)
                st.rerun()
            else:
                st.error(msg_c)
    with a2:
        can_submit_final = bool(project.get("metadata_preview_approved"))
        if st.button(
            "Send to Final Video Approval",
            disabled=not can_submit_final,
            key=f"submit_final_{project['id']}",
        ):
            ok_fp, msg_fp = move_project_stage(
                config.db_path,
                project["id"],
                "Final Preview",
                config.ffmpeg_enabled,
            )
            if not ok_fp:
                st.error(msg_fp)
                return
            run_quality_audit(config, project["id"], save_to_db=True)
            if is_shorts_project(project):
                optimize_shorts_project(config, project["id"], allow_ai=False, save_to_db=True)
            ok, msg = move_project_stage(
                config.db_path,
                project["id"],
                "Publishing Approval",
                config.ffmpeg_enabled,
            )
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)
