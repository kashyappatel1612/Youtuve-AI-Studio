"""Faceless YouTube video production pipeline (FFmpeg + optional MoviePy composition)."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from config.settings import AppConfig
from core import database as db
from core.exceptions import MediaValidationError, StudioError, WorkflowPolicyError
from core.logger import get_logger
from core.validators import ASPECT_RATIOS, TRANSITION_STYLES
from services.asset_service import verify_assets_for_production
from services.capability_service import (
    get_ffmpeg_status,
    is_moviepy_installed,
    resolve_ffmpeg_binary,
)

logger = get_logger("video_production")

RESOLUTION_PRESETS: dict[str, tuple[str, ...]] = {
    "9:16": ("1080x1920", "720x1280"),
    "16:9": ("1920x1080", "1280x720"),
}


@dataclass
class ValidationReport:
    """Result of automatic resolution, audio, subtitle, asset, and duration checks."""

    passed: bool
    checks: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checks": self.checks,
            "errors": self.errors,
            "warnings": self.warnings,
        }


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().lower()).strip("_")
    return slug[:40] or "video"


def parse_resolution(resolution: str) -> tuple[int, int]:
    """Parse 'WxH' resolution string into (width, height)."""
    match = re.fullmatch(r"(\d+)x(\d+)", (resolution or "").strip())
    if not match:
        raise MediaValidationError(f"Invalid resolution '{resolution}'. Expected 'WxH'.")
    return int(match.group(1)), int(match.group(2))


def parse_srt_cues(srt_path: Path) -> list[dict[str, Any]]:
    """Parse an SRT subtitle file into timed cue entries."""
    if not srt_path.exists():
        return []
    raw = srt_path.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\r?\n\r?\n+", raw.strip())
    cues: list[dict[str, Any]] = []
    ts_re = re.compile(
        r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})"
    )
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        ts_line = lines[1] if ts_re.search(lines[1]) else lines[0]
        m = ts_re.search(ts_line)
        if not m:
            continue
        start_s = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000
        end_s = int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7)) + int(m.group(8)) / 1000
        text_lines = lines[2:] if ts_line == lines[1] else lines[1:]
        cues.append({"start": round(start_s, 2), "end": round(end_s, 2), "text": " ".join(text_lines)})
    return cues


def build_timeline_plan(
    idea: dict[str, Any],
    aspect_ratio: str = "16:9",
    resolution: str = "1280x720",
    transition_style: str = "fade",
    music_path: str = "",
    music_volume: float = 0.15,
) -> dict[str, Any]:
    """Synchronize script scenes and voiceover duration with authorized visual assets."""
    chosen_aspect = aspect_ratio if aspect_ratio in ASPECT_RATIOS else "16:9"
    valid_res_list = RESOLUTION_PRESETS[chosen_aspect]
    chosen_res = resolution if resolution in valid_res_list else valid_res_list[-1]
    chosen_transition = transition_style if transition_style in TRANSITION_STYLES else "fade"

    assets = idea.get("media_assets") or []
    visual_assets = [a for a in assets if a.get("asset_type") in {"image", "video"}]
    scenes = idea.get("script_scenes") or []

    total_duration = float(idea.get("voiceover_duration") or 0.0)
    if total_duration <= 0 and idea.get("voiceover_subtitle_path"):
        cues = parse_srt_cues(Path(idea["voiceover_subtitle_path"]))
        if cues:
            total_duration = float(cues[-1]["end"])
    if total_duration <= 0:
        words = max(10, int(idea.get("script_word_count") or 60))
        total_duration = round(words / 2.3, 2)

    if not scenes:
        scenes = [
            {
                "scene_number": idx + 1,
                "narration": f"Visual segment {idx + 1}",
                "visuals": Path(asset["file_path"]).name,
            }
            for idx, asset in enumerate(visual_assets or [{"file_path": "placeholder_scene"}])
        ]

    weights = [max(5, len(str(s.get("narration", "")).split())) for s in scenes]
    total_weight = sum(weights) or len(scenes)

    timeline_scenes: list[dict[str, Any]] = []
    cursor = 0.0
    for idx, scene in enumerate(scenes):
        scene_num = int(scene.get("scene_number", idx + 1))
        seg_dur = round((weights[idx] / total_weight) * total_duration, 2)
        seg_dur = max(2.0, seg_dur)

        matched_asset = next(
            (a for a in visual_assets if a.get("scene_number") == scene_num),
            None,
        )
        if matched_asset is None and visual_assets:
            matched_asset = visual_assets[idx % len(visual_assets)]

        timeline_scenes.append(
            {
                "scene_number": scene_num,
                "start_sec": round(cursor, 2),
                "end_sec": round(cursor + seg_dur, 2),
                "duration_sec": seg_dur,
                "asset_path": matched_asset["file_path"] if matched_asset else "",
                "asset_type": matched_asset["asset_type"] if matched_asset else "missing",
                "license_status": matched_asset["license_status"] if matched_asset else "Missing",
                "visual_prompt": str(scene.get("visuals", "")),
            }
        )
        cursor += seg_dur

    return {
        "idea_id": idea["id"],
        "aspect_ratio": chosen_aspect,
        "resolution": chosen_res,
        "transition_style": chosen_transition,
        "transition_duration_sec": 0.5 if chosen_transition != "none" else 0.0,
        "total_duration_sec": round(cursor, 2),
        "audio_path": idea.get("voiceover_audio_path", ""),
        "subtitle_path": idea.get("voiceover_subtitle_path", ""),
        "background_music_path": music_path,
        "music_volume": round(max(0.0, min(1.0, float(music_volume))), 2),
        "scenes": timeline_scenes,
    }


def validate_production_inputs(
    idea: dict[str, Any],
    timeline_plan: dict[str, Any],
) -> ValidationReport:
    """Automatically validate resolution, audio, subtitles, licensing, and duration."""
    checks: list[dict[str, str]] = []
    errors: list[str] = []
    warnings: list[str] = []

    width, height = parse_resolution(timeline_plan["resolution"])
    expected_aspect = timeline_plan["aspect_ratio"]
    ratio = round(width / height, 2) if height else 0.0
    if expected_aspect == "9:16" and width < height:
        checks.append({"Check": "Target Resolution", "Status": "PASS", "Details": f"{width}x{height} (9:16 Vertical)"})
    elif expected_aspect == "16:9" and width > height:
        checks.append({"Check": "Target Resolution", "Status": "PASS", "Details": f"{width}x{height} (16:9 Horizontal)"})
    else:
        errors.append(f"Resolution {width}x{height} does not match aspect ratio {expected_aspect}.")
        checks.append({"Check": "Target Resolution", "Status": "FAIL", "Details": f"{width}x{height} vs {expected_aspect}"})

    # Validate audio MP3
    audio_path_str = timeline_plan.get("audio_path", "")
    audio_path = Path(audio_path_str) if audio_path_str else None
    if audio_path and audio_path.exists() and audio_path.stat().st_size > 0:
        checks.append({"Check": "Voiceover Audio (MP3)", "Status": "PASS", "Details": f"{audio_path.name} ({audio_path.stat().st_size} bytes)"})
    else:
        errors.append("Voiceover MP3 audio is missing or empty. Generate voiceover first.")
        checks.append({"Check": "Voiceover Audio (MP3)", "Status": "FAIL", "Details": "Missing MP3"})

    # Validate SRT subtitles
    srt_path_str = timeline_plan.get("subtitle_path", "")
    srt_path = Path(srt_path_str) if srt_path_str else None
    cues = parse_srt_cues(srt_path) if srt_path else []
    if srt_path and srt_path.exists() and cues:
        checks.append({"Check": "Subtitles (SRT)", "Status": "PASS", "Details": f"{srt_path.name} ({len(cues)} cues)"})
    else:
        errors.append("Valid SRT subtitle file is missing or contains zero cues.")
        checks.append({"Check": "Subtitles (SRT)", "Status": "FAIL", "Details": "Missing or invalid SRT"})

    # Validate authorized visual/music assets
    assets = list(idea.get("media_assets") or [])
    assets_ok, asset_errors = verify_assets_for_production(assets)
    if assets_ok:
        checks.append({"Check": "Asset Licensing", "Status": "PASS", "Details": f"{len(assets)} authorized asset(s)"})
    else:
        errors.extend(asset_errors)
        checks.append({"Check": "Asset Licensing", "Status": "FAIL", "Details": "; ".join(asset_errors)})

    # Inspect visual asset resolutions via Pillow
    for asset in assets:
        if asset.get("asset_type") == "image" and asset.get("file_path") and Path(asset["file_path"]).exists():
            try:
                with Image.open(asset["file_path"]) as img:
                    aw, ah = img.size
                    if min(aw, ah) < 480:
                        warnings.append(f"Image '{Path(asset['file_path']).name}' is low resolution ({aw}x{ah}).")
            except OSError:
                warnings.append(f"Could not inspect image dimensions for '{asset['file_path']}'.")

    # Validate optional background music
    music_str = timeline_plan.get("background_music_path", "")
    if music_str:
        mpath = Path(music_str)
        if mpath.exists() and mpath.stat().st_size > 0:
            checks.append({"Check": "Background Music", "Status": "PASS", "Details": mpath.name})
        else:
            errors.append(f"Selected background music file not found: {music_str}")
            checks.append({"Check": "Background Music", "Status": "FAIL", "Details": "Missing music file"})

    # Validate duration against script format
    dur = float(timeline_plan.get("total_duration_sec") or 0.0)
    fmt = idea.get("script_format", "Long-form (5-10m)")
    if dur <= 0:
        errors.append("Timeline duration must be greater than 0 seconds.")
        checks.append({"Check": "Duration", "Status": "FAIL", "Details": "0s"})
    elif fmt == "Shorts (30-60s)" and (dur < 20 or dur > 65):
        warnings.append(f"Shorts duration is {dur}s (recommended 30-60s).")
        checks.append({"Check": "Duration", "Status": "WARN", "Details": f"{dur}s (Shorts target 30-60s)"})
    elif fmt == "Long-form (5-10m)" and dur < 180:
        warnings.append(f"Long-form duration is {dur}s (recommended 5-10m / 300-600s).")
        checks.append({"Check": "Duration", "Status": "WARN", "Details": f"{dur}s (Long-form target 5-10m)"})
    else:
        checks.append({"Check": "Duration", "Status": "PASS", "Details": f"{dur}s ({fmt})"})

    return ValidationReport(
        passed=len(errors) == 0,
        checks=checks,
        errors=errors,
        warnings=warnings,
    )


def build_ffmpeg_render_command(
    ffmpeg_binary: str,
    timeline_plan: dict[str, Any],
    output_path: Path,
    preview_only: bool = False,
) -> list[str]:
    """Build an FFmpeg command synchronizing scenes, transitions, subtitles, and background music."""
    scenes = timeline_plan.get("scenes") or []
    width, height = parse_resolution(timeline_plan["resolution"])
    if preview_only:
        width = max(360, width // 2)
        height = max(640 if height > width else 360, height // 2)
        width -= width % 2
        height -= height % 2

    cmd: list[str] = [ffmpeg_binary or "ffmpeg", "-y"]
    filter_parts: list[str] = []

    valid_scenes = [s for s in scenes if s.get("asset_path")]
    if not valid_scenes:
        return []

    for idx, scene in enumerate(valid_scenes):
        dur = float(scene["duration_sec"])
        if preview_only:
            dur = min(dur, 4.0)
        if scene.get("asset_type") == "image":
            cmd.extend(["-loop", "1", "-t", f"{dur:.2f}", "-i", scene["asset_path"]])
        else:
            cmd.extend(["-t", f"{dur:.2f}", "-i", scene["asset_path"]])
        filter_parts.append(
            f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p[v{idx}]"
        )

    audio_idx = len(valid_scenes)
    cmd.extend(["-i", timeline_plan["audio_path"]])

    music_path = timeline_plan.get("background_music_path", "")
    has_music = bool(music_path)
    music_idx = audio_idx + 1
    if has_music:
        cmd.extend(["-stream_loop", "-1", "-i", music_path])

    # Video transitions / concat
    transition = timeline_plan.get("transition_style", "fade")
    trans_dur = float(timeline_plan.get("transition_duration_sec") or 0.0)
    if len(valid_scenes) == 1:
        v_chain = "[v0]"
    elif transition != "none" and trans_dur > 0:
        prev_label = "[v0]"
        offset = max(0.5, float(valid_scenes[0]["duration_sec"]) - trans_dur)
        if preview_only:
            offset = max(0.5, min(float(valid_scenes[0]["duration_sec"]), 4.0) - trans_dur)
        for idx in range(1, len(valid_scenes)):
            out_label = f"[vx{idx}]"
            filter_parts.append(
                f"{prev_label}[v{idx}]xfade=transition={transition}:duration={trans_dur:.2f}:offset={offset:.2f}{out_label}"
            )
            prev_label = out_label
            seg_d = float(valid_scenes[idx]["duration_sec"])
            if preview_only:
                seg_d = min(seg_d, 4.0)
            offset += max(0.5, seg_d - trans_dur)
        v_chain = prev_label
    else:
        inputs = "".join(f"[v{i}]" for i in range(len(valid_scenes)))
        filter_parts.append(f"{inputs}concat=n={len(valid_scenes)}:v=1:a=0[vcat]")
        v_chain = "[vcat]"

    # Burn SRT subtitles cleanly (escaping Windows colons/backslashes for FFmpeg filter syntax)
    srt_path = timeline_plan.get("subtitle_path", "")
    if srt_path:
        escaped_srt = srt_path.replace("\\", "/").replace(":", "\\:")
        filter_parts.append(f"{v_chain}subtitles='{escaped_srt}'[vout]")
    else:
        filter_parts.append(f"{v_chain}copy[vout]")

    # Audio mixing (narration + optional ducked background music)
    if has_music:
        vol = float(timeline_plan.get("music_volume", 0.15))
        filter_parts.append(
            f"[{music_idx}:a]volume={vol:.2f}[bgm];"
            f"[{audio_idx}:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
        )
    else:
        filter_parts.append(f"[{audio_idx}:a]acopy[aout]")

    cmd.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]", "-map", "[aout]"])
    if preview_only:
        cmd.extend(["-t", "15", "-preset", "ultrafast"])
    else:
        cmd.extend(["-preset", "veryfast"])
    cmd.extend(["-c:v", "libx264", "-c:a", "aac", "-shortest", str(output_path)])
    return cmd


def validate_rendered_video(
    config: AppConfig,
    output_path: Path,
    expected_aspect: str,
) -> ValidationReport:
    """Validate rendered MP4 file size and (when FFmpeg/ffprobe is enabled) stream properties."""
    checks: list[dict[str, str]] = []
    errors: list[str] = []
    warnings: list[str] = []

    if not output_path.exists() or output_path.stat().st_size == 0:
        errors.append(f"Rendered video missing or empty: {output_path}")
        checks.append({"Check": "Output File", "Status": "FAIL", "Details": "Missing MP4"})
        return ValidationReport(passed=False, checks=checks, errors=errors, warnings=warnings)

    checks.append(
        {
            "Check": "Output File",
            "Status": "PASS",
            "Details": f"{output_path.name} ({output_path.stat().st_size} bytes)",
        }
    )

    ffmpeg_bin = resolve_ffmpeg_binary(config)
    ffprobe_bin = str(Path(ffmpeg_bin).with_name("ffprobe.exe")) if ffmpeg_bin else ""
    if config.ffmpeg_enabled and ffprobe_bin and Path(ffprobe_bin).exists():
        try:
            proc = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type,width,height:format=duration",
                    "-of",
                    "json",
                    str(output_path),
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0:
                meta = json.loads(proc.stdout)
                streams = meta.get("streams", [])
                v_streams = [s for s in streams if s.get("codec_type") == "video"]
                a_streams = [s for s in streams if s.get("codec_type") == "audio"]
                dur = float((meta.get("format") or {}).get("duration") or 0.0)
                if not v_streams or not a_streams:
                    errors.append("Rendered video must contain both video and audio streams.")
                else:
                    vw = int(v_streams[0].get("width", 0))
                    vh = int(v_streams[0].get("height", 0))
                    checks.append({"Check": "Rendered Streams", "Status": "PASS", "Details": f"{vw}x{vh}, audio present, {dur:.1f}s"})
                    if expected_aspect == "9:16" and vw >= vh:
                        errors.append(f"Expected 9:16 vertical resolution, got {vw}x{vh}.")
                    elif expected_aspect == "16:9" and vh >= vw:
                        errors.append(f"Expected 16:9 horizontal resolution, got {vw}x{vh}.")
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(f"ffprobe validation skipped: {exc}")

    return ValidationReport(passed=len(errors) == 0, checks=checks, errors=errors, warnings=warnings)


def save_production_plan(
    config: AppConfig,
    idea: dict[str, Any],
    aspect_ratio: str,
    resolution: str,
    transition_style: str,
    music_path: str = "",
    music_volume: float = 0.15,
    production_notes: str = "",
) -> tuple[bool, str, dict[str, Any], ValidationReport]:
    """Build timeline plan, validate assets/audio/subtitles/resolution, and save to SQLite."""
    try:
        timeline = build_timeline_plan(
            idea=idea,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            transition_style=transition_style,
            music_path=music_path,
            music_volume=music_volume,
        )
        report = validate_production_inputs(idea, timeline)
        slug = _slugify(idea.get("title", "video"))
        aspect_tag = timeline["aspect_ratio"].replace(":", "x")
        draft_path = config.drafts_dir / f"idea_{idea['id']}_{aspect_tag}_{slug}.mp4"

        ffmpeg_bin = resolve_ffmpeg_binary(config) or "ffmpeg"
        cmd_list = build_ffmpeg_render_command(ffmpeg_bin, timeline, draft_path, preview_only=False)
        cmd_str = " ".join(shlex.quote(part) for part in cmd_list) if cmd_list else ""

        ffmpeg_status = get_ffmpeg_status(config, probe_execution=False)
        status = (
            "Disabled (Policy)"
            if not ffmpeg_status.available
            else ("Validated Plan" if report.passed else "Validation Failed")
        )

        db.upsert_generated_video_notes(
            db_path=config.db_path,
            idea_id=int(idea["id"]),
            production_notes=production_notes,
            aspect_ratio=timeline["aspect_ratio"],
            resolution=timeline["resolution"],
            transition_style=timeline["transition_style"],
            background_music_path=music_path,
            music_volume=timeline["music_volume"],
            subtitle_path=timeline["subtitle_path"],
            output_path=str(draft_path),
            duration_seconds=timeline["total_duration_sec"],
            engine="MoviePy + FFmpeg" if is_moviepy_installed() else "FFmpeg",
            status=status,
            policy_blocked_reason="" if ffmpeg_status.available else ffmpeg_status.details,
            validation_report_json=json.dumps(report.to_dict(), ensure_ascii=False),
            timeline_plan_json=json.dumps(timeline, ensure_ascii=False),
            ffmpeg_command=cmd_str,
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=int(idea["id"]),
            stage="Video Production",
            action="Production Plan Validated",
            details=f"{timeline['aspect_ratio']} {timeline['resolution']} | passed={report.passed}",
        )
        return True, "Production plan and validation report saved.", timeline, report
    except StudioError as exc:
        return False, str(exc), {}, ValidationReport(passed=False, errors=[str(exc)])


def render_video_artifact(
    config: AppConfig,
    idea: dict[str, Any],
    aspect_ratio: str,
    resolution: str,
    transition_style: str,
    music_path: str = "",
    music_volume: float = 0.15,
    production_notes: str = "",
    preview_only: bool = True,
    use_moviepy: bool = False,
) -> tuple[bool, str, Path | None]:
    """Render a production preview or final draft MP4 into content/drafts/ (no auto-publish)."""
    ffmpeg_status = get_ffmpeg_status(config, probe_execution=True)
    if not ffmpeg_status.available:
        return False, ffmpeg_status.details, None

    ok, msg, timeline, report = save_production_plan(
        config=config,
        idea=idea,
        aspect_ratio=aspect_ratio,
        resolution=resolution,
        transition_style=transition_style,
        music_path=music_path,
        music_volume=music_volume,
        production_notes=production_notes,
    )
    if not ok:
        return False, msg, None
    if not report.passed:
        return False, "Pre-render validation failed: " + "; ".join(report.errors), None

    if not preview_only and not idea.get("video_preview_approved"):
        return (
            False,
            "Production preview must be reviewed and approved before rendering/marking final video ready.",
            None,
        )

    slug = _slugify(idea.get("title", "video"))
    aspect_tag = timeline["aspect_ratio"].replace(":", "x")
    target_path = (
        config.previews_dir / f"idea_{idea['id']}_{aspect_tag}_preview.mp4"
        if preview_only
        else config.drafts_dir / f"idea_{idea['id']}_{aspect_tag}_{slug}.mp4"
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)

    if use_moviepy and not is_moviepy_installed():
        return False, "MoviePy is not installed yet (keep optional until FFmpeg is approved).", None

    ffmpeg_bin = resolve_ffmpeg_binary(config)
    cmd = build_ffmpeg_render_command(ffmpeg_bin, timeline, target_path, preview_only=preview_only)
    if not cmd:
        return False, "No visual scenes found to render.", None

    logger.info(
        "Executing FFmpeg render",
        extra={"context": {"idea_id": idea["id"], "preview_only": preview_only, "target": str(target_path)}},
    )
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
        if proc.returncode != 0:
            raise WorkflowPolicyError(f"FFmpeg exited with code {proc.returncode}: {proc.stderr[-300:]}")
    except (OSError, subprocess.SubprocessError, WorkflowPolicyError) as exc:
        return False, f"Render failed: {exc}", None

    out_report = validate_rendered_video(config, target_path, timeline["aspect_ratio"])
    if not out_report.passed:
        return False, "Rendered output validation failed: " + "; ".join(out_report.errors), None

    if preview_only:
        db.upsert_generated_video_notes(
            db_path=config.db_path,
            idea_id=int(idea["id"]),
            production_notes=production_notes,
            aspect_ratio=timeline["aspect_ratio"],
            resolution=timeline["resolution"],
            transition_style=timeline["transition_style"],
            background_music_path=music_path,
            music_volume=timeline["music_volume"],
            subtitle_path=timeline["subtitle_path"],
            preview_path=str(target_path),
            preview_approved=False,
            status="Preview Ready",
            validation_report_json=json.dumps(out_report.to_dict(), ensure_ascii=False),
        )
        return True, f"Production preview rendered: {target_path}", target_path

    db.upsert_generated_video_notes(
        db_path=config.db_path,
        idea_id=int(idea["id"]),
        production_notes=production_notes,
        aspect_ratio=timeline["aspect_ratio"],
        resolution=timeline["resolution"],
        transition_style=timeline["transition_style"],
        background_music_path=music_path,
        music_volume=timeline["music_volume"],
        subtitle_path=timeline["subtitle_path"],
        output_path=str(target_path),
        preview_approved=True,
        status="Ready (Saved in content/drafts)",
        validation_report_json=json.dumps(out_report.to_dict(), ensure_ascii=False),
    )
    return True, f"Final draft saved to {target_path} (no auto-publishing).", target_path


def approve_production_preview(config: AppConfig, idea_id: int) -> tuple[bool, str]:
    """Mark production preview as approved by creator before finalizing video."""
    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        return False, "Project not found."
    db.upsert_generated_video_notes(
        db_path=config.db_path,
        idea_id=idea_id,
        production_notes=idea.get("video_notes", ""),
        aspect_ratio=idea.get("video_aspect_ratio", "16:9"),
        resolution=idea.get("video_resolution", "1280x720"),
        transition_style=idea.get("video_transition", "fade"),
        background_music_path=idea.get("video_music_path", ""),
        music_volume=float(idea.get("video_music_volume", 0.15)),
        subtitle_path=idea.get("video_subtitle_path", ""),
        preview_approved=True,
        status="Preview Approved",
    )
    db.log_activity(
        db_path=config.db_path,
        idea_id=idea_id,
        stage="Video Production",
        action="Preview Approved",
        details="Creator approved production preview",
    )
    return True, "Production preview marked as approved."
