"""Faceless YouTube video production pipeline (FFmpeg + optional MoviePy composition)."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime
import re
import shlex
import shutil
import subprocess
import textwrap
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from config.settings import AppConfig, load_config, ensure_runtime_dirs
from core import database as db
from core.exceptions import MediaValidationError, StudioError
from core.logger import get_logger, setup_logging
from core.validators import ASPECT_RATIOS, TRANSITION_STYLES
from services.asset_service import verify_assets_for_production
from services.caption_service import draw_captions, prepare_caption_track
from services.capability_service import (
    get_ffmpeg_status,
    is_moviepy_installed,
    resolve_ffmpeg_binary,
)
from services.renderer_backends import (
    BACKEND_ORDER,
    BLOCKED_UI_CLI_MESSAGE,
    BackendProbeResult,
    RendererProbeSummary,
    probe_all_renderer_backends,
    probe_renderer_backends,
    windows_to_wsl_path,
)

_COLAB_TEMPLATE_PATH = Path(__file__).resolve().parent / "render_templates" / "render_colab.py"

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
    resolution: str = "",
    transition_style: str = "fade",
    music_path: str = "",
    music_volume: float = 0.15,
) -> dict[str, Any]:
    """Synchronize script scenes and voiceover duration with authorized visual assets."""
    chosen_aspect = aspect_ratio if aspect_ratio in ASPECT_RATIOS else "16:9"
    valid_res_list = RESOLUTION_PRESETS[chosen_aspect]
    chosen_res = resolution if resolution in valid_res_list else valid_res_list[0]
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
    wsl_mode: bool = False,
    ken_burns: bool = True,
) -> list[str]:
    """Build an FFmpeg command synchronizing scenes, Ken Burns motion, transitions, subtitles, and music."""
    def _conv(path_val: str | Path) -> str:
        raw = str(path_val)
        return windows_to_wsl_path(raw) if wsl_mode else raw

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
        scene_input = _conv(scene["asset_path"])
        if scene.get("asset_type") == "image":
            cmd.extend(["-loop", "1", "-t", f"{dur:.2f}", "-i", scene_input])
            if ken_burns:
                frames = max(30, int(round(dur * 30)))
                pan_mode = idx % 3
                if pan_mode == 0:
                    zp_x = "iw/2-(iw/zoom/2)"
                    zp_y = "ih/2-(ih/zoom/2)"
                elif pan_mode == 1:
                    zp_x = "min(on*0.5,iw-iw/zoom)"
                    zp_y = "ih/2-(ih/zoom/2)"
                else:
                    zp_x = "max(0,(iw-iw/zoom)-on*0.5)"
                    zp_y = "ih/2-(ih/zoom/2)"
                filter_parts.append(
                    f"[{idx}:v]scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
                    f"crop={width * 2}:{height * 2},"
                    f"zoompan=z='min(zoom+0.0012,1.12)':x='{zp_x}':y='{zp_y}':d={frames}:s={width}x{height}:fps=30,"
                    f"scale={width}:{height},setsar=1,format=yuv420p[v{idx}]"
                )
            else:
                filter_parts.append(
                    f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p[v{idx}]"
                )
        else:
            cmd.extend(["-stream_loop", "-1", "-t", f"{dur:.2f}", "-i", scene_input])
            filter_parts.append(
                f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p[v{idx}]"
            )

    audio_idx = len(valid_scenes)
    audio_input = _conv(timeline_plan["audio_path"]) if timeline_plan.get("audio_path") else ""
    if audio_input:
        cmd.extend(["-i", audio_input])

    music_path = timeline_plan.get("background_music_path", "")
    has_music = bool(music_path and audio_input)
    music_idx = audio_idx + 1
    if has_music:
        cmd.extend(["-stream_loop", "-1", "-i", _conv(music_path)])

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

    # Burn SRT subtitles cleanly (escaping Windows drive colons/brackets/quotes for FFmpeg filter syntax)
    srt_path = timeline_plan.get("subtitle_path", "")
    if srt_path:
        norm_srt = _conv(srt_path)
        escaped_srt = (
            norm_srt.replace("\\", "/")
            .replace(":", "\\:")
            .replace("'", "\\'")
            .replace("[", "\\[")
            .replace("]", "\\]")
        )
        filter_parts.append(f"{v_chain}subtitles='{escaped_srt}'[vout]")
    else:
        filter_parts.append(f"{v_chain}copy[vout]")

    # Audio mixing (narration + optional ducked background music)
    if audio_input:
        if has_music:
            vol = float(timeline_plan.get("music_volume", 0.15))
            filter_parts.append(
                f"[{music_idx}:a]volume={vol:.2f}[bgm];"
                f"[{audio_idx}:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
            )
        else:
            filter_parts.append(f"[{audio_idx}:a]acopy[aout]")
        cmd.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]", "-map", "[aout]"])
    else:
        cmd.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]"])

    if preview_only:
        cmd.extend(["-t", "15", "-preset", "ultrafast"])
    else:
        cmd.extend(["-preset", "veryfast"])
    if audio_input:
        cmd.extend(["-c:v", "libx264", "-c:a", "aac", "-shortest", _conv(output_path)])
    else:
        cmd.extend(["-c:v", "libx264", _conv(output_path)])
    return cmd


def validate_rendered_video(
    config: AppConfig,
    output_path: Path,
    expected_aspect: str,
    allow_silent: bool = False,
    strict_decode: bool = False,
) -> ValidationReport:
    """Validate rendered MP4 file size and stream properties via ffprobe or PyAV fallback."""
    checks: list[dict[str, str]] = []
    errors: list[str] = []
    warnings: list[str] = []

    if not output_path.exists() or output_path.stat().st_size == 0:
        errors.append(f"Rendered video missing or empty: {output_path}")
        checks.append({"Check": "Output File", "Status": "FAIL", "Details": "Missing MP4"})
        return ValidationReport(passed=False, checks=checks, errors=errors, warnings=warnings)

    size_bytes = output_path.stat().st_size
    checks.append(
        {
            "Check": "Output File",
            "Status": "PASS",
            "Details": f"{output_path.name} ({size_bytes} bytes)",
        }
    )

    if allow_silent:
        warnings.append("Silent video rendered by OpenCV; audio muxing needs another backend.")
        checks.append({"Check": "Audio Stream", "Status": "WARN", "Details": "Silent video (OpenCV)"})

    stream_verified = False
    ffmpeg_bin = resolve_ffmpeg_binary(config)
    ffprobe_bin = ""
    if ffmpeg_bin:
        # Sibling of the ffmpeg binary with the same extension: ffprobe.exe on Windows, ffprobe on Linux/WSL.
        ffmpeg_p = Path(ffmpeg_bin)
        ffprobe_bin = str(ffmpeg_p.with_name("ffprobe" + ffmpeg_p.suffix))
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
                if not v_streams or (not a_streams and not allow_silent):
                    errors.append("Rendered video must contain both video and audio streams.")
                else:
                    vw = int(v_streams[0].get("width", 0))
                    vh = int(v_streams[0].get("height", 0))
                    audio_note = "audio present" if a_streams else "silent video"
                    checks.append({"Check": "Rendered Streams", "Status": "PASS", "Details": f"{vw}x{vh}, {audio_note}, {dur:.1f}s"})
                    if expected_aspect == "9:16" and vw >= vh:
                        errors.append(f"Expected 9:16 vertical resolution, got {vw}x{vh}.")
                    elif expected_aspect == "16:9" and vh >= vw:
                        errors.append(f"Expected 16:9 horizontal resolution, got {vw}x{vh}.")
                stream_verified = True
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(f"ffprobe validation skipped: {exc}")

    # PyAV decode verification fallback when ffprobe is blocked/unavailable (and file is a real MP4 or strict_decode=True)
    if not stream_verified and (strict_decode or size_bytes >= 4096):
        try:
            av = importlib.import_module("av")
            with av.open(str(output_path), mode="r") as container:
                v_streams = [s for s in container.streams if s.type == "video"]
                a_streams = [s for s in container.streams if s.type == "audio"]
                if not v_streams or (not a_streams and not allow_silent):
                    errors.append("Rendered video must contain both video and audio streams.")
                    checks.append({"Check": "Rendered Streams (PyAV)", "Status": "FAIL", "Details": "Missing video/audio stream"})
                else:
                    vs = v_streams[0]
                    vw = int(getattr(vs.codec_context, "width", 0) or 0)
                    vh = int(getattr(vs.codec_context, "height", 0) or 0)
                    # Decode first frame cleanly to confirm MP4 integrity
                    decoded_any = False
                    for _frame in container.decode(video=0):
                        decoded_any = True
                        break
                    if not decoded_any:
                        errors.append("MP4 video stream exists but zero frames could be decoded.")
                        checks.append({"Check": "MP4 Decode (PyAV)", "Status": "FAIL", "Details": "0 decoded frames"})
                    else:
                        audio_note = "audio present" if a_streams else "silent video"
                        checks.append({"Check": "Rendered Streams (PyAV)", "Status": "PASS", "Details": f"{vw}x{vh}, {audio_note}, decodable"})
                        if expected_aspect == "9:16" and vw > 0 and vw >= vh:
                            errors.append(f"Expected 9:16 vertical resolution, got {vw}x{vh}.")
                        elif expected_aspect == "16:9" and vh > 0 and vh >= vw:
                            errors.append(f"Expected 16:9 horizontal resolution, got {vw}x{vh}.")
        except ImportError:
            if strict_decode:
                warnings.append("PyAV not installed; deep MP4 stream decoding skipped.")
        except Exception as exc:
            if strict_decode:
                errors.append(f"MP4 file failed decode check: {exc}")
                checks.append({"Check": "MP4 Decode (PyAV)", "Status": "FAIL", "Details": str(exc)[:120]})
            else:
                warnings.append(f"PyAV stream check skipped: {exc}")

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


def _load_ken_burns_canvas(image_path: str | Path, width: int, height: int) -> Image.Image:
    """Load an image scaled to 1.16x cover size so slow zoom/pan stays crisp without black bars."""
    over_w = max(width + 16, int(round(width * 1.16)))
    over_h = max(height + 16, int(round(height * 1.16)))
    src_path = Path(image_path)
    if not src_path.exists():
        return Image.new("RGB", (over_w, over_h), (18, 24, 38))
    with Image.open(src_path) as img:
        rgb = img.convert("RGB")
        scale = max(over_w / max(1, rgb.width), over_h / max(1, rgb.height))
        new_w = max(over_w, int(round(rgb.width * scale)))
        new_h = max(over_h, int(round(rgb.height * scale)))
        resized = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
        left = (new_w - over_w) // 2
        top = (new_h - over_h) // 2
        return resized.crop((left, top, left + over_w, top + over_h))


def _render_ken_burns_frame(
    oversized: Image.Image,
    progress: float,
    width: int,
    height: int,
    variant: int = 0,
) -> Image.Image:
    """Crop and resize one Ken Burns frame at progress in [0.0, 1.0]."""
    p = max(0.0, min(1.0, float(progress)))
    ow, oh = oversized.size
    max_zoom = 1.12
    # Start slightly wide and zoom in smoothly, or zoom out on alternate variants
    mode = variant % 4
    zoom = 1.0 + (max_zoom - 1.0) * (p if mode != 3 else (1.0 - p))
    crop_w = max(16, int(round(ow / zoom)))
    crop_h = max(16, int(round(oh / zoom)))
    slack_x = max(0, ow - crop_w)
    slack_y = max(0, oh - crop_h)

    if mode == 0:
        left = int(round(slack_x * 0.5))
        top = int(round(slack_y * 0.5))
    elif mode == 1:
        left = int(round(slack_x * p))
        top = int(round(slack_y * 0.5))
    elif mode == 2:
        left = int(round(slack_x * (1.0 - p)))
        top = int(round(slack_y * 0.5))
    else:
        left = int(round(slack_x * 0.5))
        top = int(round(slack_y * p))

    return oversized.resize(
        (width, height), Image.Resampling.BILINEAR, box=(left, top, left + crop_w, top + crop_h)
    )


def _load_subtitle_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for candidate in (
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ):
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                pass
    return ImageFont.load_default()


def _overlay_subtitle_on_frame(frame_img: Image.Image, cue_text: str) -> Image.Image:
    """Burn centered high-contrast SRT subtitle bar onto a Pillow frame."""
    text = (cue_text or "").strip()
    if not text:
        return frame_img
    out = frame_img.copy()
    width, height = out.size
    draw = ImageDraw.Draw(out, "RGBA")
    font_size = max(20, int(height * 0.038))
    font = _load_subtitle_font(font_size)
    lines = textwrap.wrap(text, width=42 if width >= height else 26)[:2]
    line_heights = []
    line_widths = []
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        line_widths.append(bbox[2] - bbox[0])
        line_heights.append(bbox[3] - bbox[1])
    box_w = min(width - 40, (max(line_widths) if line_widths else 100) + 36)
    box_h = sum(line_heights) + max(0, len(lines) - 1) * 8 + 22
    box_x0 = (width - box_w) // 2
    box_y0 = height - box_h - int(height * 0.06)
    draw.rounded_rectangle(
        [box_x0, box_y0, box_x0 + box_w, box_y0 + box_h],
        radius=10,
        fill=(10, 14, 24, 195),
    )
    y_cursor = box_y0 + 10
    for idx, line in enumerate(lines):
        lw = line_widths[idx]
        lx = (width - lw) // 2
        draw.text((lx, y_cursor), line, font=font, fill=(255, 255, 255, 255))
        y_cursor += line_heights[idx] + 8
    return out


def _active_srt_text(cues: list[dict[str, Any]], t_sec: float) -> str:
    for cue in cues:
        if float(cue["start"]) <= t_sec <= float(cue["end"]):
            return str(cue.get("text") or "")
    return ""


def _sample_video_clip_frames_pyav(
    av_mod: Any,
    video_path: Path,
    frame_count: int,
    width: int,
    height: int,
) -> list[Image.Image]:
    """Decode and resize frames from a video clip via PyAV (looping if shorter than frame_count)."""
    decoded: list[Image.Image] = []
    try:
        with av_mod.open(str(video_path), mode="r") as v_in:
            for frame in v_in.decode(video=0):
                pil = frame.to_image().convert("RGB")
                pil.thumbnail((width, height), Image.Resampling.BILINEAR)
                canvas = Image.new("RGB", (width, height), (12, 16, 24))
                canvas.paste(pil, ((width - pil.width) // 2, (height - pil.height) // 2))
                decoded.append(canvas)
                if len(decoded) >= frame_count:
                    break
    except Exception:
        decoded = []

    if not decoded:
        fallback = Image.new("RGB", (width, height), (18, 24, 38))
        return [fallback] * frame_count
    return [decoded[i % len(decoded)] for i in range(frame_count)]


def _sample_video_clip_frames_cv2(
    cv2_mod: Any,
    video_path: Path,
    frame_count: int,
    width: int,
    height: int,
) -> list[Image.Image]:
    """Decode frames from a video clip via OpenCV VideoCapture (looping if needed)."""
    decoded: list[Image.Image] = []
    cap = cv2_mod.VideoCapture(str(video_path))
    try:
        while cap.isOpened() and len(decoded) < frame_count:
            ok, bgr = cap.read()
            if not ok:
                break
            rgb = bgr[:, :, ::-1]
            pil = Image.fromarray(rgb, mode="RGB")
            pil.thumbnail((width, height), Image.Resampling.BILINEAR)
            canvas = Image.new("RGB", (width, height), (12, 16, 24))
            canvas.paste(pil, ((width - pil.width) // 2, (height - pil.height) // 2))
            decoded.append(canvas)
    finally:
        cap.release()

    if not decoded:
        fallback = Image.new("RGB", (width, height), (18, 24, 38))
        return [fallback] * frame_count
    return [decoded[i % len(decoded)] for i in range(frame_count)]


def _render_with_ffmpeg_cli(
    probe: BackendProbeResult,
    timeline_plan: dict[str, Any],
    target_path: Path,
    preview_only: bool = False,
    wsl_mode: bool = False,
) -> tuple[bool, str]:
    """Execute rendering using native FFmpeg, imageio-ffmpeg, or WSL2 FFmpeg."""
    if wsl_mode:
        cmd = build_ffmpeg_render_command(
            "ffmpeg",
            timeline_plan,
            target_path,
            preview_only=preview_only,
            wsl_mode=True,
        )
        if not cmd:
            return False, "No visual scenes found to render."
        wsl_bin = probe.executable_path or "wsl"
        cmd = [wsl_bin, *cmd]
    else:
        ffmpeg_bin = probe.executable_path or "ffmpeg"
        cmd = build_ffmpeg_render_command(
            ffmpeg_bin,
            timeline_plan,
            target_path,
            preview_only=preview_only,
            wsl_mode=False,
        )
        if not cmd:
            return False, "No visual scenes found to render."

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").replace("\x00", "").strip()[-300:]
            return False, f"{probe.backend} exited with code {proc.returncode}: {err}"
    except (OSError, PermissionError, subprocess.SubprocessError) as exc:
        return False, f"{probe.backend} execution failed: {exc}"

    return True, f"Rendered via {probe.display_name}: {target_path}"


RENDER_PROGRESS_FILE = ".render.progress.json"


def _write_render_progress(target_path: Path, done: int, total: int, state: dict[str, float]) -> None:
    """Note how far a render is (at most every ~1.5 s) so the studio can show a real progress bar."""
    now = time.time()
    if done < total and now - state.get("last", 0.0) < 1.5:
        return
    state["last"] = now
    try:
        (target_path.parent / RENDER_PROGRESS_FILE).write_text(
            json.dumps({"done": done, "total": total, "updated": now, "started": state.get("started", now)}),
            encoding="utf-8",
        )
    except OSError:
        pass  # progress is a nicety; never fail a render over it


def read_render_progress(config: AppConfig, idea_id: int) -> dict[str, Any] | None:
    """Frames done / total of the render running for a video, or None when nothing is rendering."""
    path = config.drafts_dir / f"idea_{int(idea_id)}" / RENDER_PROGRESS_FILE
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if time.time() - float(info.get("updated") or 0) > 60:
        return None  # left over from a render that stopped
    return info


def _render_with_pyav(
    timeline_plan: dict[str, Any],
    target_path: Path,
    preview_only: bool = False,
) -> tuple[bool, str]:
    """Render MP4 video with Ken Burns motion, SRT burn-in, video clips & audio muxing via PyAV."""
    try:
        av = importlib.import_module("av")
    except (ImportError, OSError, PermissionError) as exc:
        return False, f"PyAV unavailable: {exc}"

    scenes = [s for s in (timeline_plan.get("scenes") or []) if s.get("asset_path")]
    if not scenes:
        return False, "No visual scenes found to render."

    width, height = parse_resolution(timeline_plan["resolution"])
    if preview_only:
        width = max(360, width // 2)
        height = max(640 if height > width else 360, height // 2)
        width -= width % 2
        height -= height % 2

    fps = 24
    audio_path_str = str(timeline_plan.get("audio_path") or "").strip()
    has_audio = bool(audio_path_str and Path(audio_path_str).exists())
    srt_path_str = str(timeline_plan.get("subtitle_path") or "").strip()
    srt_cues = parse_srt_cues(Path(srt_path_str)) if srt_path_str else []
    caption_pages, caption_note = prepare_caption_track(srt_path_str, srt_cues, vertical=height > width)
    cap_hint = 0

    try:
        container = av.open(str(target_path), mode="w")
        try:
            try:
                vstream = container.add_stream("libx264", rate=fps)
                # "veryfast" is ~2x quicker than the default with little visible loss at this quality.
                vstream.options = {"preset": "veryfast", "crf": "20"}
            except Exception:
                vstream = container.add_stream("mpeg4", rate=fps)
            vstream.width = width
            vstream.height = height
            vstream.pix_fmt = "yuv420p"
            try:
                vstream.thread_type = "AUTO"  # use every CPU core, not just slice threads
            except Exception:  # noqa: BLE001
                pass
            np = importlib.import_module("numpy")

            def _to_av_frame(img: Image.Image) -> Any:
                if img.mode != "RGB":
                    img = img.convert("RGB")
                return av.VideoFrame.from_ndarray(np.asarray(img), format="rgb24")

            astream = container.add_stream("aac", rate=44100) if has_audio else None

            from services.render_motion import iterate_timeline, total_frames as count_frames

            style = dict(timeline_plan.get("render_style") or {})
            base_tr = style.get("transition") or timeline_plan.get("transition_style") or "crossfade"
            render_scenes = [{**sc, "transition": sc.get("transition") or base_tr} for sc in scenes]
            if preview_only:  # a quick look: the first 15 s, at most 4 s per scene
                kept, left = [], 15.0
                for sc in render_scenes:
                    dur = min(float(sc.get("duration_sec") or 2.0), 4.0, left)
                    if dur <= 0:
                        break
                    kept.append({**sc, "duration_sec": dur})
                    left -= dur
                render_scenes = kept
            total = count_frames(render_scenes, fps)
            prog_state: dict[str, float] = {"started": time.time()}
            for g, frame_pil in iterate_timeline(
                render_scenes, width, height, fps,
                motion_style=str(style.get("motion") or "calm"),
                transition_sec=float(style.get("transition_sec") or 0.5),
            ):
                frame_pil, cap_hint = draw_captions(frame_pil, g / fps, caption_pages, cap_hint)
                for packet in vstream.encode(_to_av_frame(frame_pil)):
                    container.mux(packet)
                if not preview_only:
                    _write_render_progress(target_path, g + 1, total, prog_state)

            for packet in vstream.encode():
                container.mux(packet)

            if has_audio and astream is not None:
                resampler = av.AudioResampler(format="fltp", layout="stereo", rate=44100)
                with av.open(audio_path_str, mode="r") as a_in:
                    for frame in a_in.decode(audio=0):
                        for r_frame in resampler.resample(frame):
                            for packet in astream.encode(r_frame):
                                container.mux(packet)
                for packet in astream.encode():
                    container.mux(packet)
        finally:
            container.close()
            (target_path.parent / RENDER_PROGRESS_FILE).unlink(missing_ok=True)
    except Exception as exc:
        return False, f"PyAV render failed: {exc}"

    note = f" {caption_note}" if caption_note else ""
    return True, f"Rendered via PyAV (motion, transitions and word-by-word captions): {target_path}.{note}"


def _render_with_opencv(
    timeline_plan: dict[str, Any],
    target_path: Path,
    preview_only: bool = False,
) -> tuple[bool, str]:
    """Render silent MP4 video with Ken Burns + captions via OpenCV (`cv2.VideoWriter`)."""
    try:
        cv2 = importlib.import_module("cv2")
        np = importlib.import_module("numpy")
    except (ImportError, OSError, PermissionError) as exc:
        return False, f"OpenCV unavailable: {exc}"

    scenes = [s for s in (timeline_plan.get("scenes") or []) if s.get("asset_path")]
    if not scenes:
        return False, "No visual scenes found to render."

    width, height = parse_resolution(timeline_plan["resolution"])
    if preview_only:
        width = max(360, width // 2)
        height = max(640 if height > width else 360, height // 2)
        width -= width % 2
        height -= height % 2

    fps = 24.0
    srt_path_str = str(timeline_plan.get("subtitle_path") or "").strip()
    srt_cues = parse_srt_cues(Path(srt_path_str)) if srt_path_str else []
    caption_pages, caption_note = prepare_caption_track(srt_path_str, srt_cues, vertical=height > width)
    cap_hint = 0

    writer = cv2.VideoWriter(
        str(target_path),
        cv2.VideoWriter_fourcc(*"mp4v"),
        fps,
        (width, height),
    )
    if not writer.isOpened():
        return False, f"OpenCV VideoWriter could not open output file: {target_path}"

    try:
        remaining_preview = 15.0 if preview_only else None
        global_frame_idx = 0
        for scene_idx, scene in enumerate(scenes):
            dur = float(scene.get("duration_sec") or 2.0)
            if preview_only:
                dur = min(dur, 4.0)
                if remaining_preview is not None:
                    dur = min(dur, remaining_preview)
                    remaining_preview = max(0.0, remaining_preview - dur)
            if dur <= 0:
                break
            frame_count = max(1, int(round(dur * fps)))
            asset_path = Path(scene["asset_path"])
            is_video = scene.get("asset_type") == "video" and asset_path.suffix.lower() in {".mp4", ".mov"}
            if is_video and asset_path.exists():
                clip_frames = _sample_video_clip_frames_cv2(cv2, asset_path, frame_count, width, height)
                for pil_img in clip_frames:
                    t_sec = global_frame_idx / fps
                    pil_img, cap_hint = draw_captions(pil_img, t_sec, caption_pages, cap_hint)
                    rgb_arr = np.asarray(pil_img, dtype="uint8")
                    writer.write(rgb_arr[:, :, ::-1].copy())
                    global_frame_idx += 1
            else:
                kb_canvas = _load_ken_burns_canvas(asset_path, width, height)
                for f_idx in range(frame_count):
                    progress = f_idx / max(1, frame_count - 1)
                    pil_img = _render_ken_burns_frame(kb_canvas, progress, width, height, variant=scene_idx)
                    t_sec = global_frame_idx / fps
                    pil_img, cap_hint = draw_captions(pil_img, t_sec, caption_pages, cap_hint)
                    rgb_arr = np.asarray(pil_img, dtype="uint8")
                    writer.write(rgb_arr[:, :, ::-1].copy())
                    global_frame_idx += 1
    finally:
        writer.release()

    return (
        True,
        f"Rendered silent MP4 via OpenCV (cv2.VideoWriter with Ken Burns): {target_path}. {caption_note} "
        "Note: Audio muxing requires another backend (ffmpeg, imageio-ffmpeg, wsl, or pyav).",
    )


def _execute_render_with_backend(
    probe: BackendProbeResult,
    timeline_plan: dict[str, Any],
    target_path: Path,
    preview_only: bool = False,
) -> tuple[bool, str]:
    # Background music is mixed in Python first (ducked under the narration), so every backend,
    # including PyAV which has no mixer of its own, gets the same finished soundtrack.
    # The soundtrack is mastered too: voice and music levels, ducking, a short music tail, loudness to the
    # YouTube reference (-14 LUFS) and a -1 dBTP true-peak ceiling. The report is kept next to the video.
    music = str(timeline_plan.get("background_music_path") or "").strip()
    voice = str(timeline_plan.get("audio_path") or "").strip()
    mixed_path: Path | None = None
    audio_note = ""
    report: dict[str, Any] | None = None
    if voice and Path(voice).exists():
        from services.audio_master import master_soundtrack, summary, write_report

        mixed_path = target_path.with_name(target_path.stem + "_mix.wav")
        has_music = bool(music) and Path(music).exists()
        try:
            report = master_soundtrack(
                Path(voice),
                mixed_path,
                music_path=Path(music) if has_music else None,
                voice_volume=float(timeline_plan.get("voice_volume") or 1.0),
                music_volume=float(timeline_plan.get("music_volume") or 0.15),
                max_seconds=20.0 if preview_only else None,
            )
        except Exception as exc:  # noqa: BLE001
            mixed_path.unlink(missing_ok=True)
            if not preview_only:  # never leave an older render's audio report next to this one
                target_path.with_name(target_path.stem + "_audio.json").unlink(missing_ok=True)
            if has_music:
                return False, f"The soundtrack could not be mixed: {exc}"
            # Voice only: render with the voiceover as it is rather than failing the whole video.
            logger.warning("Soundtrack levelling skipped", extra={"context": {"error": str(exc)}})
            mixed_path.unlink(missing_ok=True)
            mixed_path = None
            report = None
            audio_note = " Audio was not levelled (the voiceover couldn't be read for measuring)."
    if mixed_path is not None and report is not None:
        if not preview_only:
            write_report(target_path.with_name(target_path.stem + "_audio.json"), report)
        audio_note = " " + summary(report) + "."
        scenes = [dict(sc) for sc in timeline_plan.get("scenes") or []]
        if report["tail_sec"] and scenes:  # hold the last picture while the music fades out
            scenes[-1]["duration_sec"] = float(scenes[-1].get("duration_sec") or 2.0) + report["tail_sec"]
        timeline_plan = {**timeline_plan, "audio_path": str(mixed_path), "background_music_path": "", "scenes": scenes}
    # Render into a temporary file and swap it in only when it's complete, so a failed or
    # interrupted render never leaves a half-written MP4 under the real name.
    tmp_path = target_path.with_name(target_path.stem + ".rendering" + target_path.suffix)
    tmp_path.unlink(missing_ok=True)
    try:
        ok, msg = _dispatch_render(probe, timeline_plan, tmp_path, preview_only)
        if not ok:
            return ok, msg
        if not tmp_path.exists():
            return ok, msg  # nothing to swap in; the output check after rendering reports a missing file
        for attempt in range(5):
            try:
                os.replace(tmp_path, target_path)
                break
            except PermissionError:
                if attempt == 4:
                    return False, f"Could not replace {target_path.name}: the file is open in another program."
                time.sleep(1.0)
        return True, msg.replace(str(tmp_path), str(target_path)) + audio_note
    finally:
        tmp_path.unlink(missing_ok=True)
        if mixed_path is not None:
            mixed_path.unlink(missing_ok=True)


def _dispatch_render(
    probe: BackendProbeResult,
    timeline_plan: dict[str, Any],
    target_path: Path,
    preview_only: bool,
) -> tuple[bool, str]:
    if probe.backend in {"ffmpeg", "imageio"}:
        return _render_with_ffmpeg_cli(probe, timeline_plan, target_path, preview_only=preview_only, wsl_mode=False)
    if probe.backend == "wsl":
        return _render_with_ffmpeg_cli(probe, timeline_plan, target_path, preview_only=preview_only, wsl_mode=True)
    if probe.backend == "pyav":
        return _render_with_pyav(timeline_plan, target_path, preview_only=preview_only)
    if probe.backend == "opencv":
        return _render_with_opencv(timeline_plan, target_path, preview_only=preview_only)
    return False, f"Unsupported render backend: {probe.backend}"


def create_render_export_package(
    config: AppConfig,
    idea: dict[str, Any],
    timeline_plan: dict[str, Any],
    blocked_reason: str = "",
    probe_summary: RendererProbeSummary | None = None,
    package_dir: Path | None = None,
) -> tuple[bool, str, Path]:
    """Save a portable export package (MP3, SRT, scene PNGs, manifest.json, render.sh, render.bat, Colab snippet)."""
    video_id = idea.get("id", "export")
    export_dir = package_dir or (config.drafts_dir / f"idea_{video_id}")
    scenes_dir = export_dir / "scenes"
    export_dir.mkdir(parents=True, exist_ok=True)
    scenes_dir.mkdir(parents=True, exist_ok=True)

    # Copy voiceover audio
    audio_rel = ""
    src_audio = Path(str(timeline_plan.get("audio_path") or "")) if timeline_plan.get("audio_path") else None
    if src_audio and src_audio.exists() and src_audio.is_file():
        audio_rel = f"voiceover{src_audio.suffix.lower() or '.mp3'}"
        shutil.copy2(src_audio, export_dir / audio_rel)

    # Copy SRT subtitles
    srt_rel = ""
    src_srt = Path(str(timeline_plan.get("subtitle_path") or "")) if timeline_plan.get("subtitle_path") else None
    if src_srt and src_srt.exists() and src_srt.is_file():
        srt_rel = f"subtitles{src_srt.suffix.lower() or '.srt'}"
        shutil.copy2(src_srt, export_dir / srt_rel)

    # Copy optional background music
    music_rel = ""
    src_music = (
        Path(str(timeline_plan.get("background_music_path") or ""))
        if timeline_plan.get("background_music_path")
        else None
    )
    if src_music and src_music.exists() and src_music.is_file():
        music_rel = f"bgm{src_music.suffix.lower() or '.mp3'}"
        shutil.copy2(src_music, export_dir / music_rel)

    # Copy scene PNGs/media with deterministic relative filenames
    width, height = parse_resolution(timeline_plan.get("resolution") or "1280x720")
    portable_scenes: list[dict[str, Any]] = []
    for idx, scene in enumerate(timeline_plan.get("scenes") or [], start=1):
        src_asset = Path(str(scene.get("asset_path") or "")) if scene.get("asset_path") else None
        suffix = src_asset.suffix.lower() if src_asset and src_asset.suffix else ".png"
        dest_rel = f"scenes/scene_{idx:02d}{suffix}"
        dest_file = export_dir / dest_rel
        if src_asset and src_asset.exists() and src_asset.is_file():
            shutil.copy2(src_asset, dest_file)
        else:
            fallback_img = Image.new("RGB", (width, height), (20, 28, 44))
            draw = ImageDraw.Draw(fallback_img)
            draw.text((40, 40), f"Scene {idx}", fill=(240, 244, 255))
            dest_rel = f"scenes/scene_{idx:02d}.png"
            fallback_img.save(export_dir / dest_rel, format="PNG")

        portable_scenes.append(
            {
                "scene_number": int(scene.get("scene_number", idx)),
                "start_sec": float(scene.get("start_sec", 0.0)),
                "end_sec": float(scene.get("end_sec", 0.0)),
                "duration_sec": float(scene.get("duration_sec", 3.0)),
                "image_file": dest_rel,
                "asset_type": scene.get("asset_type", "image"),
                "license_status": scene.get("license_status", "Authorized"),
                "visual_prompt": scene.get("visual_prompt", ""),
            }
        )

    slug = _slugify(str(idea.get("title", "video")))
    output_filename = f"idea_{video_id}_{slug}.mp4"
    relative_timeline = {
        **timeline_plan,
        "audio_path": audio_rel,
        "subtitle_path": srt_rel,
        "background_music_path": music_rel,
        "scenes": [
            {
                **s,
                "asset_path": s["image_file"],
            }
            for s in portable_scenes
        ],
    }

    manifest = {
        "video_id": video_id,
        "title": idea.get("title", f"Project {video_id}"),
        "aspect_ratio": timeline_plan.get("aspect_ratio", "16:9"),
        "resolution": timeline_plan.get("resolution", "1280x720"),
        "transition_style": timeline_plan.get("transition_style", "fade"),
        "transition_duration_sec": timeline_plan.get("transition_duration_sec", 0.5),
        "total_duration_sec": timeline_plan.get("total_duration_sec", 0.0),
        "fps": 30,
        "audio_file": audio_rel,
        "subtitle_file": srt_rel,
        "background_music_file": music_rel,
        "music_volume": timeline_plan.get("music_volume", 0.15),
        "output_filename": output_filename,
        "scenes": portable_scenes,
        "blocked_reason": blocked_reason or BLOCKED_UI_CLI_MESSAGE,
        "backends_tried": [
            {
                "backend": item.backend,
                "status": item.status_label,
                "reason": item.reason,
            }
            for item in (probe_summary.attempts if probe_summary else ())
        ],
    }
    (export_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    # Build portable relative FFmpeg scripts for unrestricted Linux/macOS/WSL and Windows PCs
    rel_cmd = build_ffmpeg_render_command("ffmpeg", relative_timeline, Path(output_filename), preview_only=False)
    sh_quoted = " ".join(shlex.quote(arg) for arg in rel_cmd)
    render_sh = "\n".join(
        [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            'SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"',
            'cd "$SCRIPT_DIR"',
            sh_quoted,
            f'echo "Rendered: $SCRIPT_DIR/{output_filename}"',
            "",
        ]
    )
    (export_dir / "render.sh").write_text(render_sh, encoding="utf-8")

    bat_args = " ".join(
        f'"{arg}"' if any(ch in arg for ch in (' ', ';', '[', ']', '=', ':', "'", ',')) else arg
        for arg in rel_cmd
    )
    render_bat = "\r\n".join(
        [
            "@echo off",
            'pushd "%~dp0"',
            bat_args,
            f'if %errorlevel% equ 0 echo Rendered %~dp0{output_filename}',
            "popd",
            "",
        ]
    )
    (export_dir / "render.bat").write_text(render_bat, encoding="utf-8")

    colab_snippet = _COLAB_TEMPLATE_PATH.read_text(encoding="utf-8")
    (export_dir / "render_colab.py").write_text(colab_snippet, encoding="utf-8")

    logger.warning(
        "Created render export package due to blocked/unavailable video backends",
        extra={"context": {"video_id": video_id, "export_dir": str(export_dir)}},
    )
    if isinstance(video_id, int) and db.get_video_idea(config.db_path, video_id) is not None:
        db.log_activity(
            db_path=config.db_path,
            idea_id=video_id,
            stage="Video Production",
            action="Export Package Created",
            details=f"Portable render package written to {export_dir}",
        )

    return True, BLOCKED_UI_CLI_MESSAGE, export_dir


RENDER_LOCK_STALE_SECONDS = 4 * 3600
_RENDER_LOCK_GUARD = threading.Lock()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def render_lock_path(config: AppConfig, idea_id: int) -> Path:
    return config.drafts_dir / f"idea_{int(idea_id)}" / ".render.lock"


def read_render_lock(config: AppConfig, idea_id: int) -> dict[str, Any] | None:
    """The live render lock for a video, or None (stale locks from crashed renders are ignored)."""
    path = render_lock_path(config, idea_id)
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pid = int(info.get("pid") or 0)
    started = float(info.get("started") or 0)
    if time.time() - started > RENDER_LOCK_STALE_SECONDS or not _pid_alive(pid):
        return None
    if pid == os.getpid() and int(info.get("thread") or 0) not in {t.ident for t in threading.enumerate()}:
        return None
    return info


@contextmanager
def render_lock(config: AppConfig, idea_id: int) -> Any:
    """Allow one render per video at a time, across the app and the background worker.

    Yields True when this caller holds the lock (or already held it higher up the same thread),
    False when another render of the same video is running.
    """
    path = render_lock_path(config, idea_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    me = {"pid": os.getpid(), "thread": threading.get_ident()}
    with _RENDER_LOCK_GUARD:
        live = read_render_lock(config, idea_id)
        if live is not None:
            if int(live.get("pid") or 0) == me["pid"] and int(live.get("thread") or 0) == me["thread"]:
                acquired, owner = True, False  # re-entered by the same render
            else:
                acquired, owner = False, False
        else:
            path.unlink(missing_ok=True)
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump({**me, "started": time.time()}, fh)
                acquired, owner = True, True
            except FileExistsError:
                acquired, owner = False, False
    try:
        yield acquired
    finally:
        if owner:
            path.unlink(missing_ok=True)


def render_busy_message(config: AppConfig, idea_id: int) -> str:
    info = read_render_lock(config, idea_id) or {}
    started = float(info.get("started") or time.time())
    mins = max(0, int((time.time() - started) // 60))
    at = datetime.fromtimestamp(started).strftime("%H:%M")
    return (
        f"This video is already being rendered (started {at}, {mins} min ago). "
        "Wait for that render to finish instead of starting a second one."
    )


def render_video_artifact(config: AppConfig, idea: dict[str, Any], *args: Any, **kwargs: Any) -> tuple[bool, str, Path | None]:
    """Render a video for a project; refuses to start while another render of the same video runs."""
    with render_lock(config, int(idea["id"])) as acquired:
        if not acquired:
            return False, render_busy_message(config, int(idea["id"])), None
        return _render_video_artifact_unlocked(config, idea, *args, **kwargs)


def _render_video_artifact_unlocked(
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
    allow_automated_draft: bool = False,
) -> tuple[bool, str, Path | None]:
    """Render a production preview or final draft MP4 into content/drafts/, falling back to export package."""
    if not config.ffmpeg_enabled:
        ffmpeg_status = get_ffmpeg_status(config, probe_execution=False)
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

    probe_summary = probe_renderer_backends(config, probe_execution=True)

    # If no backend works at all, automatically create the portable export package instead of crashing.
    if probe_summary.selected_backend is None:
        _, export_msg, export_dir = create_render_export_package(
            config=config,
            idea=idea,
            timeline_plan=timeline,
            blocked_reason=probe_summary.plain_reason,
            probe_summary=probe_summary,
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
            output_path=str(export_dir),
            duration_seconds=timeline["total_duration_sec"],
            engine="Export Package (No Local Backend)",
            status="Export Package Ready",
            policy_blocked_reason=probe_summary.plain_reason,
        )
        return False, export_msg, export_dir

    if not preview_only and not allow_automated_draft and not idea.get("video_preview_approved"):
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
        return False, "MoviePy is not installed yet.", None

    # Gather available backend attempts to execute (single forced backend or auto-fallback chain).
    candidate_probes: list[BackendProbeResult] = [
        item for item in probe_summary.attempts if item.available
    ]
    if config.render_backend == "auto":
        # If probe stopped at first working backend and runtime execution fails later, probe remaining ones.
        tried_names = {item.backend for item in probe_summary.attempts}
        if len(tried_names) < len(BACKEND_ORDER):
            full_summary = probe_all_renderer_backends(config)
            candidate_probes = [item for item in full_summary.attempts if item.available]
            probe_summary = full_summary

    used_backend: str | None = None
    last_error = ""
    for candidate in candidate_probes:
        logger.info(
            "Executing video render with backend",
            extra={
                "context": {
                    "idea_id": idea["id"],
                    "backend": candidate.backend,
                    "preview_only": preview_only,
                    "target": str(target_path),
                }
            },
        )
        ok_exec, exec_msg = _execute_render_with_backend(
            candidate,
            timeline,
            target_path,
            preview_only=preview_only,
        )
        if ok_exec:
            used_backend = candidate.backend
            break
        last_error = exec_msg
        logger.warning(
            "Render backend execution failed, trying fallback if available",
            extra={"context": {"backend": candidate.backend, "error": exec_msg}},
        )

    if used_backend is None:
        _, export_msg, export_dir = create_render_export_package(
            config=config,
            idea=idea,
            timeline_plan=timeline,
            blocked_reason=last_error or probe_summary.plain_reason,
            probe_summary=probe_summary,
        )
        return False, f"{export_msg} Details: {last_error}" if last_error else export_msg, export_dir

    out_report = validate_rendered_video(
        config,
        target_path,
        timeline["aspect_ratio"],
        allow_silent=(used_backend == "opencv"),
    )
    if not out_report.passed:
        return False, "Rendered output validation failed: " + "; ".join(out_report.errors), None

    silent_note = (
        " (Silent MP4 via OpenCV; audio muxing needs another backend)"
        if used_backend == "opencv"
        else ""
    )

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
            engine=f"Renderer: {used_backend}",
            status="Preview Ready",
            validation_report_json=json.dumps(out_report.to_dict(), ensure_ascii=False),
        )
        return True, f"Production preview rendered via '{used_backend}'{silent_note}: {target_path}", target_path

    preserved_preview_approved = bool(idea.get("video_preview_approved")) if allow_automated_draft else True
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
        preview_approved=preserved_preview_approved,
        engine=f"Renderer: {used_backend}",
        status="Ready (Saved in content/drafts)",
        validation_report_json=json.dumps(out_report.to_dict(), ensure_ascii=False),
    )
    return True, f"Final draft saved via '{used_backend}'{silent_note} to {target_path} (no auto-publishing).", target_path


def run_test_render(
    config: AppConfig,
    backend_override: str | None = None,
    duration_seconds: int = 3,
) -> dict[str, Any]:
    """Render a 3-second test video from 1 PNG + 3s silence audio to verify the active backend."""
    config.previews_dir.mkdir(parents=True, exist_ok=True)
    config.drafts_dir.mkdir(parents=True, exist_ok=True)
    test_workdir = config.previews_dir / "test_render_assets"
    test_workdir.mkdir(parents=True, exist_ok=True)

    img_path = test_workdir / "test_card.png"
    wav_path = test_workdir / "test_silence.wav"

    card = Image.new("RGB", (1280, 720), (22, 34, 56))
    draw = ImageDraw.Draw(card)
    draw.rectangle((48, 48, 1232, 672), outline=(96, 165, 250), width=4)
    draw.text((96, 280), "YouTube AI Studio - Backend Test Render (3s)", fill=(241, 245, 249))
    card.save(img_path, format="PNG")

    sample_rate = 22050
    num_frames = sample_rate * max(1, int(duration_seconds))
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * num_frames)

    test_timeline = {
        "idea_id": "test",
        "aspect_ratio": "16:9",
        "resolution": "1280x720",
        "transition_style": "none",
        "transition_duration_sec": 0.0,
        "total_duration_sec": float(duration_seconds),
        "audio_path": str(wav_path),
        "subtitle_path": "",
        "background_music_path": "",
        "music_volume": 0.0,
        "scenes": [
            {
                "scene_number": 1,
                "start_sec": 0.0,
                "end_sec": float(duration_seconds),
                "duration_sec": float(duration_seconds),
                "asset_path": str(img_path),
                "asset_type": "image",
                "license_status": "Original Creation",
                "visual_prompt": "Test Render card",
            }
        ],
    }

    summary = probe_renderer_backends(
        config,
        probe_execution=True,
        backend_override=backend_override,
    )

    if not config.ffmpeg_enabled:
        return {
            "ok": False,
            "backend": None,
            "message": summary.plain_reason,
            "output_path": None,
            "export_package_path": None,
            "probe_summary": summary,
        }

    if summary.selected_backend is None:
        _, export_msg, export_dir = create_render_export_package(
            config=config,
            idea={"id": "test_render", "title": "Test Render 3s"},
            timeline_plan=test_timeline,
            blocked_reason=summary.plain_reason,
            probe_summary=summary,
            package_dir=config.drafts_dir / "test_render",
        )
        return {
            "ok": False,
            "backend": None,
            "message": export_msg,
            "output_path": None,
            "export_package_path": str(export_dir),
            "probe_summary": summary,
        }

    candidate = next((a for a in summary.attempts if a.available), None)
    assert candidate is not None
    out_mp4 = config.previews_dir / f"test_render_{candidate.backend}.mp4"
    ok_exec, exec_msg = _execute_render_with_backend(
        candidate,
        test_timeline,
        out_mp4,
        preview_only=False,
    )
    if ok_exec and out_mp4.exists() and out_mp4.stat().st_size > 0:
        logger.info(
            "Test Render succeeded",
            extra={"context": {"backend": candidate.backend, "output_path": str(out_mp4)}},
        )
        return {
            "ok": True,
            "backend": candidate.backend,
            "message": exec_msg,
            "output_path": str(out_mp4),
            "export_package_path": None,
            "probe_summary": summary,
        }

    _, export_msg, export_dir = create_render_export_package(
        config=config,
        idea={"id": "test_render", "title": "Test Render 3s"},
        timeline_plan=test_timeline,
        blocked_reason=exec_msg,
        probe_summary=summary,
        package_dir=config.drafts_dir / "test_render",
    )
    return {
        "ok": False,
        "backend": candidate.backend,
        "message": f"{export_msg} Details: {exec_msg}",
        "output_path": None,
        "export_package_path": str(export_dir),
        "probe_summary": summary,
    }


def _main_cli() -> int:
    parser = argparse.ArgumentParser(description="YouTube AI Studio video renderer backend CLI")
    parser.add_argument("--test-render", action="store_true", help="Run a 3-second test video render")
    parser.add_argument("--status", action="store_true", help="Probe and print all renderer backend statuses")
    parser.add_argument(
        "--backend",
        choices=["auto", "ffmpeg", "imageio", "wsl", "pyav", "opencv"],
        default=None,
        help="Optional backend override (defaults to RENDER_BACKEND from .env)",
    )
    args = parser.parse_args()

    cfg = load_config()
    ensure_runtime_dirs(cfg)
    setup_logging(cfg.logs_dir, cfg.log_level)

    if args.test_render:
        res = run_test_render(cfg, backend_override=args.backend)
        summary: RendererProbeSummary = res["probe_summary"]
        print(f"Configured mode: {summary.configured_mode} | Selected backend: {res['backend'] or 'None'}")
        print(f"Reason: {summary.plain_reason}")
        for att in summary.attempts:
            print(f"  - [{att.status_label}] {att.backend}: {att.reason}")
        print(f"Result: {res['message']}")
        if res["output_path"]:
            print(f"Output MP4: {res['output_path']}")
        if res["export_package_path"]:
            print(f"Export Package: {res['export_package_path']}")
        return 0 if res["ok"] else 1

    diag = probe_all_renderer_backends(cfg) if args.status or not args.test_render else probe_renderer_backends(cfg)
    print(f"FFMPEG_ENABLED={cfg.ffmpeg_enabled} | RENDER_BACKEND={cfg.render_backend}")
    print(f"Selected backend: {diag.selected_backend or 'None'}")
    print(f"Summary: {diag.plain_reason}")
    for att in diag.attempts:
        print(f"  - [{att.status_label}] {att.backend}: {att.reason}")
    return 0 if diag.selected_backend else 1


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


def _fit_scenes_to_voiceover(idea: dict[str, Any], scenes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stretch scene lengths so the pictures last exactly as long as the voiceover.

    Without this the video track can end seconds before the narration (older scenes.json files
    dropped the pauses between sentences).
    """
    audio_str = str(idea.get("voiceover_audio_path") or "").strip()
    if not scenes or not audio_str or not Path(audio_str).exists():
        return scenes
    from services.tts_providers import measure_audio_duration

    audio_len = measure_audio_duration(Path(audio_str))
    scene_total = sum(float(s.get("duration_sec") or 4.0) for s in scenes)
    if audio_len <= 0 or scene_total <= 0 or abs(audio_len - scene_total) <= 0.3:
        return scenes
    factor = audio_len / scene_total
    if abs(factor - 1.0) > 0.15:
        logger.warning(
            "Scene timing differs a lot from the voiceover; stretching scenes to fit",
            extra={"context": {"idea_id": idea.get("id"), "scenes_sec": round(scene_total, 2), "audio_sec": audio_len}},
        )
    return [{**s, "duration_sec": round(float(s.get("duration_sec") or 4.0) * factor, 3)} for s in scenes]


def _prepend_append_intro_outro(
    config: AppConfig,
    scenes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Prepend INTRO_CLIP_PATH and append OUTRO_CLIP_PATH to scene list if configured and existing."""
    out: list[dict[str, Any]] = []
    intro_str = (config.intro_clip_path or "").strip()
    if intro_str and Path(intro_str).exists() and Path(intro_str).is_file():
        intro_p = Path(intro_str)
        atype = "video" if intro_p.suffix.lower() in {".mp4", ".mov"} else "image"
        out.append(
            {
                "scene_number": 0,
                "start_sec": 0.0,
                "end_sec": 4.0,
                "duration_sec": 4.0,
                "asset_path": str(intro_p),
                "asset_type": atype,
                "license_status": "Original Creation",
                "visual_prompt": "Configured intro clip",
            }
        )

    out.extend(scenes)

    outro_str = (config.outro_clip_path or "").strip()
    if outro_str and Path(outro_str).exists() and Path(outro_str).is_file():
        outro_p = Path(outro_str)
        atype = "video" if outro_p.suffix.lower() in {".mp4", ".mov"} else "image"
        last_end = float(scenes[-1].get("end_sec") or 0.0) if scenes else 0.0
        out.append(
            {
                "scene_number": len(scenes) + 1,
                "start_sec": last_end,
                "end_sec": last_end + 4.0,
                "duration_sec": 4.0,
                "asset_path": str(outro_p),
                "asset_type": atype,
                "license_status": "Original Creation",
                "visual_prompt": "Configured outro clip",
            }
        )
    return out


def assemble_auto_visuals_video(config: AppConfig, idea_id: int, **kwargs: Any) -> tuple[bool, str, Path | None]:
    """Assemble final.mp4 for a project; refuses to start while another render of the same video runs."""
    with render_lock(config, idea_id) as acquired:
        if not acquired:
            return False, render_busy_message(config, idea_id), None
        return _assemble_auto_visuals_video_unlocked(config, idea_id, **kwargs)


def _assemble_auto_visuals_video_unlocked(
    config: AppConfig,
    idea_id: int,
    *,
    aspect_ratio: str | None = None,
    resolution: str | None = None,
    transition_style: str = "fade",
    music_path: str | None = None,
    music_volume: float = 0.15,
    flag_for_approval: bool = True,
    motion_style: str | None = None,
    transition: str | None = None,
    voice_volume: float | None = None,
) -> tuple[bool, str, Path | None]:
    """Assemble Auto Visuals scenes.json + Ken Burns + MP3 + SRT + intro/outro into content/drafts/idea_<id>/final.mp4.

    music_path: a track path, "" for no music, or None to follow Settings ("auto" picks a licence-clean
    track from the music library; "off" uses none).
    """
    if not config.ffmpeg_enabled:
        ffmpeg_status = get_ffmpeg_status(config, probe_execution=False)
        return False, ffmpeg_status.details, None

    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        return False, f"Project #{idea_id} not found.", None
    if music_path is None:
        music_path = ""
        if db.get_preference(config.db_path, "background_music_mode", "auto") == "auto":
            from services.music_library_service import pick_track_for_idea
            from services.scene_selection_service import auto_music_for_idea

            try:
                picked = auto_music_for_idea(config, idea)  # fits the topic and the scenes' moods, rotates
            except Exception:  # noqa: BLE001 - fall back to the simple rotation
                logger.warning("Mood-based music pick failed; using rotation", extra={"context": {"idea_id": idea_id}})
                picked = pick_track_for_idea(config.db_path, idea)
            if picked:
                music_path = picked["file_path"]
                music_volume = float(db.get_preference(config.db_path, "background_music_volume", "0.15") or 0.15)
    if music_path:
        from services.music_library_service import music_license_check

        music_issues = music_license_check(config.db_path, idea, music_path)
        if music_issues:
            return False, "Background music blocked: " + " ".join(music_issues), None

    draft_dir = config.drafts_dir / f"idea_{int(idea_id)}"
    scenes_json_file = draft_dir / "scenes.json"
    if not scenes_json_file.exists():
        return False, f"scenes.json not found in {draft_dir}. Generate Auto Visuals scenes first.", None

    try:
        manifest = json.loads(scenes_json_file.read_text(encoding="utf-8"))
        raw_scenes = list(manifest.get("scenes") or [])
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"Failed to parse scenes.json: {exc}", None

    if not raw_scenes:
        return False, "scenes.json contains no scenes to assemble.", None

    chosen_aspect = aspect_ratio or (
        "9:16"
        if (idea.get("script_format") == "Shorts (30-60s)" or idea.get("target_format") == "Shorts (30-60s)")
        else (idea.get("video_aspect_ratio") or "16:9")
    )
    if chosen_aspect not in ASPECT_RATIOS:
        chosen_aspect = "16:9"
    from services.render_motion import MOTION_STYLES, choose_resolution, low_res_scenes, normalise_transition

    valid_res = RESOLUTION_PRESETS[chosen_aspect]
    chosen_res, res_reason = choose_resolution(chosen_aspect, raw_scenes, resolution if resolution in valid_res else None)
    chosen_transition = transition_style if transition_style in TRANSITION_STYLES else "fade"
    saved = dict((idea.get("step_drafts") or {}).get("Video") or {})
    motion = motion_style or str(saved.get("motion") or "calm")
    motion = motion if motion in MOTION_STYLES else "calm"
    scene_transition = normalise_transition(transition or str(saved.get("transition") or "crossfade"))
    voice_gain = float(voice_volume if voice_volume is not None else saved.get("voice_volume") or 1.0)

    raw_scenes = _fit_scenes_to_voiceover(idea, raw_scenes)
    full_scenes = _prepend_append_intro_outro(config, raw_scenes)
    total_dur = round(sum(float(s.get("duration_sec") or 4.0) for s in full_scenes), 2)
    timeline = {
        "idea_id": int(idea_id),
        "aspect_ratio": chosen_aspect,
        "resolution": chosen_res,
        "transition_style": chosen_transition,
        "transition_duration_sec": 0.5 if chosen_transition != "none" else 0.0,
        "total_duration_sec": total_dur,
        "audio_path": idea.get("voiceover_audio_path", ""),
        "subtitle_path": idea.get("voiceover_subtitle_path", ""),
        "background_music_path": music_path,
        "music_volume": round(max(0.0, min(1.0, float(music_volume))), 2),
        "voice_volume": round(max(0.0, min(2.0, voice_gain)), 2),
        "render_style": {"motion": motion, "transition": scene_transition, "transition_sec": 0.5},
        "scenes": full_scenes,
    }

    final_path = draft_dir / "final.mp4"
    draft_dir.mkdir(parents=True, exist_ok=True)
    probe_summary = probe_renderer_backends(config, probe_execution=True)

    if probe_summary.selected_backend is None:
        _, export_msg, export_dir = create_render_export_package(
            config=config,
            idea=idea,
            timeline_plan=timeline,
            blocked_reason=probe_summary.plain_reason,
            probe_summary=probe_summary,
            package_dir=draft_dir,
        )
        db.upsert_generated_video_notes(
            db_path=config.db_path,
            idea_id=int(idea_id),
            aspect_ratio=chosen_aspect,
            resolution=chosen_res,
            transition_style=chosen_transition,
            background_music_path=music_path,
            music_volume=timeline["music_volume"],
            subtitle_path=timeline["subtitle_path"],
            output_path=str(export_dir),
            duration_seconds=total_dur,
            engine="Export Package (No Local Backend)",
            status="Export Package Ready",
            policy_blocked_reason=probe_summary.plain_reason,
            timeline_plan_json=json.dumps(timeline, ensure_ascii=False),
        )
        if flag_for_approval:
            db.create_pending_approval_request(
                db_path=config.db_path,
                idea_id=int(idea_id),
                gate_stage="Publishing Approval",
                reviewer_notes="Auto Visuals Export Package created (rendering blocked locally); human review required.",
            )
        return False, export_msg, export_dir

    candidate_probes = [item for item in probe_summary.attempts if item.available]
    if config.render_backend == "auto" and len(probe_summary.attempts) < len(BACKEND_ORDER):
        full_diag = probe_all_renderer_backends(config)
        candidate_probes = [item for item in full_diag.attempts if item.available]
        probe_summary = full_diag
    if config.render_backend == "auto":
        # PyAV runs the studio's own render engine (motion, cover crop, clips from their best part, word
        # captions, exact length). The FFmpeg command line is a simpler renderer (letterboxed clips, and
        # crossfades shorten the video), so in auto mode it is only the fallback.
        candidate_probes.sort(key=lambda item: item.backend != "pyav")

    used_backend: str | None = None
    last_error = ""
    for candidate in candidate_probes:
        logger.info(
            "Assembling Auto Visuals final.mp4",
            extra={
                "context": {
                    "idea_id": idea_id,
                    "backend": candidate.backend,
                    "scene_count": len(full_scenes),
                    "target": str(final_path),
                }
            },
        )
        ok_exec, exec_msg = _execute_render_with_backend(
            candidate,
            timeline,
            final_path,
            preview_only=False,
        )
        if ok_exec:
            used_backend = candidate.backend
            break
        last_error = exec_msg

    if used_backend is None:
        _, export_msg, export_dir = create_render_export_package(
            config=config,
            idea=idea,
            timeline_plan=timeline,
            blocked_reason=last_error or probe_summary.plain_reason,
            probe_summary=probe_summary,
            package_dir=draft_dir,
        )
        return False, f"{export_msg} Details: {last_error}" if last_error else export_msg, export_dir

    out_report = validate_rendered_video(
        config,
        final_path,
        chosen_aspect,
        allow_silent=(used_backend == "opencv"),
    )
    if not out_report.passed:
        return False, "Assembled final.mp4 validation failed: " + "; ".join(out_report.errors), None

    w_out, h_out = parse_resolution(chosen_res)
    soft = low_res_scenes(raw_scenes, w_out, h_out)
    audio_file = final_path.with_name(final_path.stem + "_audio.json")
    try:
        audio_report = json.loads(audio_file.read_text(encoding="utf-8")) if audio_file.exists() else {}
    except (OSError, ValueError):
        audio_report = {}
    render_report = {
        "resolution": chosen_res,
        "resolution_reason": res_reason,
        "motion": motion,
        "transition": scene_transition,
        "low_res_scenes": soft,
        "audio": audio_report,
        "backend": used_backend,
        "rendered_at": time.time(),
    }
    qa: dict[str, Any] | None = None
    if used_backend != "opencv":  # the silent OpenCV fallback is already reported as incomplete
        from services.render_qa import check_render, failure_message

        sub = Path(str(timeline.get("subtitle_path") or ""))
        try:
            qa = check_render(
                final_path,
                scenes=raw_scenes,
                expected_size=(w_out, h_out),
                voice_sec=float(audio_report.get("voice_sec") or idea.get("voiceover_duration") or total_dur),
                captions=parse_srt_cues(sub) if timeline.get("subtitle_path") and sub.is_file() else None,
                audio_report=audio_report or None,
                licensed_rows=db.list_media_assets(config.db_path, int(idea_id)),
                low_res=soft,
            )
        except Exception as exc:  # noqa: BLE001 - a check that can't run is a failed check, never a silent pass
            logger.exception("Render checks could not run", extra={"context": {"idea_id": idea_id}})
            qa = {"passed": False, "fails": 1, "warns": 0, "probe": {},
                  "checks": [{"key": "qa", "label": "Quality checks", "status": "FAIL",
                              "details": f"The checks could not read the video: {exc}", "fix": "Create the video again."}]}
        render_report["qa"] = qa
    (draft_dir / "render_report.json").write_text(json.dumps(render_report, indent=2), encoding="utf-8")
    if qa is not None and not qa["passed"]:
        # Keep the file for inspection, but under a name nothing treats as the finished video.
        failed = final_path.with_name(final_path.stem + "_failed_checks.mp4")
        try:
            failed.unlink(missing_ok=True)
            final_path.replace(failed)
        except OSError:
            logger.warning("Could not move the failed render aside", extra={"context": {"idea_id": idea_id}})
        db.log_activity(
            db_path=config.db_path,
            idea_id=int(idea_id),
            stage="Video Rendering",
            action="Render Failed Checks",
            details="; ".join(f"{c['label']}: {c['details']}" for c in qa["checks"] if c["status"] == "FAIL")[:900],
        )
        return False, failure_message(qa), None

    db.upsert_generated_video_notes(
        db_path=config.db_path,
        idea_id=int(idea_id),
        production_notes="Assembled automatically via Auto Visuals pipeline (Ken Burns + SRT + audio)",
        aspect_ratio=chosen_aspect,
        resolution=chosen_res,
        transition_style=chosen_transition,
        background_music_path=music_path,
        music_volume=timeline["music_volume"],
        subtitle_path=timeline["subtitle_path"],
        output_path=str(final_path),
        preview_path=str(final_path),
        preview_approved=True,
        duration_seconds=total_dur,
        engine=f"Auto Visuals ({used_backend})",
        status="Ready (Auto Visuals final.mp4)",
        validation_report_json=json.dumps(out_report.to_dict(), ensure_ascii=False),
        timeline_plan_json=json.dumps(timeline, ensure_ascii=False),
    )
    db.log_activity(
        db_path=config.db_path,
        idea_id=int(idea_id),
        stage="Video Rendering",
        action="Auto Visuals Assembled",
        details=f"backend={used_backend} -> {final_path} ({total_dur}s)",
    )

    if flag_for_approval:
        from services.project_service import submit_for_approval

        submit_for_approval(
            config.db_path,
            int(idea_id),
            "Publishing Approval",
            config.ffmpeg_enabled,
        )
        db.create_pending_approval_request(
            db_path=config.db_path,
            idea_id=int(idea_id),
            gate_stage="Publishing Approval",
            reviewer_notes=f"Auto Visuals video assembled ({final_path.name}); human review required before upload.",
        )

    silent_note = (
        " (Silent MP4 via OpenCV; audio muxing needs another backend)"
        if used_backend == "opencv"
        else ""
    )
    if music_path and used_backend != "opencv":
        try:
            from services.music_library_service import record_music_usage

            record_music_usage(config.db_path, music_path, int(idea_id))
        except Exception:  # noqa: BLE001 - usage history must never fail a finished render
            logger.warning("Could not record music usage", extra={"context": {"idea_id": idea_id}})
    if used_backend != "opencv":
        try:
            from services.media_library_service import set_video_media_usage

            manifest = json.loads(scenes_json_file.read_text(encoding="utf-8")) if scenes_json_file.exists() else {}
            pairs = [
                (int(sc["library_asset_id"]), int(sc.get("scene_number") or 0))
                for sc in manifest.get("scenes") or []
                if isinstance(sc, dict) and sc.get("library_asset_id")
            ]
            set_video_media_usage(config.db_path, int(idea_id), pairs)
        except Exception:  # noqa: BLE001 - usage history must never fail a finished render
            logger.warning("Could not record library usage", extra={"context": {"idea_id": idea_id}})
    soft_note = f" {len(soft)} scene(s) use small pictures and may look soft: {', '.join(str(x['scene']) for x in soft)}." if soft else ""
    audio_note = ""
    if audio_report:
        from services.audio_master import summary

        audio_note = " " + summary(audio_report) + "."
    qa_note = ""
    if qa is not None:
        qa_note = f" Checks: {len(qa['checks']) - qa['warns']} passed" + (f", {qa['warns']} to look at" if qa["warns"] else "") + "."
    return (
        True,
        f"Assembled final video via '{used_backend}'{silent_note} at {chosen_res} ({res_reason}): {final_path}.{audio_note}{soft_note}{qa_note}",
        final_path,
    )


def attach_external_render(config: AppConfig, idea_id: int, source_path: Path) -> tuple[bool, str, Path | None]:
    """Attach an MP4 rendered outside the app (e.g. from the export package) as the project's final video.

    The file is copied into content/drafts/ and validated (size, streams, aspect ratio) before it is
    recorded, so an unreadable or wrong-shaped file never counts as a finished video.
    """
    idea = db.get_video_idea(config.db_path, int(idea_id))
    if not idea:
        return False, "Project not found.", None
    src = Path(source_path)
    if src.suffix.lower() != ".mp4" or not src.exists() or src.stat().st_size == 0:
        return False, "Choose a non-empty .mp4 file.", None
    is_short = (idea.get("script_format") or idea.get("target_format") or "").startswith("Shorts")
    aspect = "9:16" if is_short else str(idea.get("video_aspect_ratio") or "16:9")
    dest_dir = config.drafts_dir / f"idea_{int(idea_id)}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "final_external.mp4"
    if src.resolve() != dest.resolve():
        shutil.copyfile(src, dest)
    # strict_decode: when ffprobe is blocked, PyAV must actually decode the file, so a broken or
    # non-video file can't be attached.
    report = validate_rendered_video(config, dest, aspect, strict_decode=True)
    if not report.passed:
        dest.unlink(missing_ok=True)
        return False, "This MP4 can't be used: " + "; ".join(report.errors), None
    width, height = (1080, 1920) if aspect == "9:16" else (1920, 1080)
    db.upsert_generated_video_notes(
        db_path=config.db_path,
        idea_id=int(idea_id),
        production_notes="Rendered outside the app from the export package and attached manually",
        aspect_ratio=aspect,
        resolution=f"{width}x{height}",
        output_path=str(dest),
        preview_path=str(dest),
        preview_approved=True,
        engine="External render (attached)",
        status="Ready (attached MP4)",
        validation_report_json=json.dumps(report.to_dict(), ensure_ascii=False),
    )
    db.log_activity(
        db_path=config.db_path,
        idea_id=int(idea_id),
        stage="Video Rendering",
        action="External MP4 Attached",
        details=f"{src.name} -> {dest}",
    )
    warn = (" Notes: " + "; ".join(report.warnings)) if report.warnings else ""
    return True, f"Attached and checked {src.name}.{warn}", dest


if __name__ == "__main__":
    raise SystemExit(_main_cli())
