"""Multi-backend video renderer detection, WDAC-safe probing, and WSL path helpers."""

from __future__ import annotations

import importlib
import json
import re
import time
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from config.settings import AppConfig, VALID_RENDER_BACKENDS
from core.logger import get_logger

logger = get_logger("renderer_backends")

BACKEND_ORDER: tuple[str, ...] = ("ffmpeg", "imageio", "wsl", "pyav", "opencv")

BACKEND_DISPLAY_NAMES: dict[str, str] = {
    "ffmpeg": "Native FFmpeg (FFMPEG_PATH / PATH)",
    "imageio": "imageio-ffmpeg (Bundled Binary)",
    "wsl": "WSL2 FFmpeg (wsl ffmpeg)",
    "pyav": "PyAV (av library)",
    "opencv": "OpenCV (cv2.VideoWriter - Silent Video)",
}

BLOCKED_UI_CLI_MESSAGE = (
    "Video rendering is blocked by Windows Application Control. "
    "Export package created. Render on an unrestricted machine or ask IT to allowlist ffmpeg.exe."
)

_LAST_PROBE_CACHE: dict[tuple[bool, str, str], "RendererProbeSummary"] = {}


@dataclass(frozen=True)
class BackendProbeResult:
    """Result of probing a single video rendering backend."""

    backend: str
    display_name: str
    available: bool
    status_label: str
    reason: str
    executable_path: str = ""
    version_info: str = ""
    is_policy_blocked: bool = False
    supports_audio_muxing: bool = True


@dataclass(frozen=True)
class RendererProbeSummary:
    """Aggregated result across candidate video rendering backends."""

    selected_backend: str | None
    selected_display_name: str
    configured_mode: str
    ffmpeg_enabled: bool
    policy_blocked: bool
    plain_reason: str
    attempts: tuple[BackendProbeResult, ...]


def is_application_control_error(exc_or_text: BaseException | str) -> bool:
    """Return True when an error indicates Windows Defender Application Control / WinError 4551."""
    if isinstance(exc_or_text, OSError) and getattr(exc_or_text, "winerror", None) == 4551:
        return True
    text = str(exc_or_text).lower()
    return (
        "4551" in text
        or "application control" in text
        or "device guard" in text
        or "blocked this file" in text
        or "blocked by your organization" in text
    )


def format_policy_block_reason(target: str, exc_or_text: BaseException | str) -> str:
    """Format a plain-language explanation for WinError 4551 / Device Guard blocks."""
    if is_application_control_error(exc_or_text):
        return (
            f"WinError 4551 / Windows Defender Application Control (Device Guard) blocked "
            f"'{target}'. Your organization's security policy prevents running this executable/module."
        )
    return f"Execution failed for '{target}': {exc_or_text}"


def windows_to_wsl_path(path: str | Path) -> str:
    """Convert a Windows path (e.g. C:\\Users\\foo\\a.mp4) to a WSL2 /mnt/<drive>/... path."""
    raw = str(path).strip()
    if not raw:
        return ""
    if raw.startswith("/mnt/") or raw.startswith("/"):
        return raw.replace("\\", "/")

    match = re.match(r"^([A-Za-z]):[\\/](.*)$", raw)
    if match:
        drive = match.group(1).lower()
        rest = match.group(2).replace("\\", "/").lstrip("/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"

    resolved = str(Path(raw).resolve())
    match_res = re.match(r"^([A-Za-z]):[\\/](.*)$", resolved)
    if match_res:
        drive = match_res.group(1).lower()
        rest = match_res.group(2).replace("\\", "/").lstrip("/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"

    return raw.replace("\\", "/")


def _import_optional_backend(name: str) -> object:
    """Import an optional renderer backend package cleanly (isolated for testing)."""
    return importlib.import_module(name)


def resolve_native_ffmpeg_path(config: AppConfig) -> str:
    """Return configured FFMPEG_PATH or PATH ffmpeg executable without executing it."""
    if config.ffmpeg_path:
        return config.ffmpeg_path
    return shutil.which("ffmpeg") or ""


def _clean_proc_output(proc: subprocess.CompletedProcess[str]) -> str:
    raw = (proc.stderr or proc.stdout or "").replace("\x00", "").strip()
    return raw[:240]


# Windows takes ~20-30 s to refuse a blocked ffmpeg.exe, and every render used to test it twice.
# A block is remembered for a day (or until the file changes), so renders start straight away.
FFMPEG_BLOCK_MEMORY_SECONDS = 24 * 3600
_FFMPEG_BLOCK_MEMORY: dict[str, tuple[float, BackendProbeResult]] = {}


def _ffmpeg_block_file(config: AppConfig) -> Path:
    return Path(config.db_path).parent / "renderer_ffmpeg_block.json"


def _ffmpeg_fingerprint(target: str) -> str:
    try:
        st = Path(target).stat()
        return f"{Path(target).resolve()}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        return str(target)


def _remembered_ffmpeg_block(config: AppConfig, target: str) -> BackendProbeResult | None:
    fp = _ffmpeg_fingerprint(target)
    hit = _FFMPEG_BLOCK_MEMORY.get(fp)
    if hit and time.time() - hit[0] < FFMPEG_BLOCK_MEMORY_SECONDS:
        return hit[1]
    try:
        saved = json.loads(_ffmpeg_block_file(config).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if saved.get("fingerprint") != fp or time.time() - float(saved.get("at") or 0) >= FFMPEG_BLOCK_MEMORY_SECONDS:
        return None
    result = BackendProbeResult(
        backend="ffmpeg",
        display_name=BACKEND_DISPLAY_NAMES["ffmpeg"],
        available=False,
        status_label="Blocked by Policy",
        reason=str(saved.get("reason") or "") + " (remembered from an earlier check)",
        executable_path=target,
        is_policy_blocked=True,
    )
    _FFMPEG_BLOCK_MEMORY[fp] = (float(saved["at"]), result)
    return result


def _remember_ffmpeg_block(config: AppConfig, target: str, result: BackendProbeResult) -> None:
    fp = _ffmpeg_fingerprint(target)
    now = time.time()
    _FFMPEG_BLOCK_MEMORY[fp] = (now, result)
    try:
        _ffmpeg_block_file(config).write_text(
            json.dumps({"fingerprint": fp, "at": now, "reason": result.reason}), encoding="utf-8"
        )
    except OSError:
        pass


def forget_ffmpeg_block(config: AppConfig) -> None:
    """Re-test ffmpeg on the next probe (e.g. after IT allows it)."""
    _FFMPEG_BLOCK_MEMORY.clear()
    _ffmpeg_block_file(config).unlink(missing_ok=True)


def _probe_native_ffmpeg(config: AppConfig, execute: bool = True) -> BackendProbeResult:
    target = resolve_native_ffmpeg_path(config)
    display_name = BACKEND_DISPLAY_NAMES["ffmpeg"]
    if not target or not Path(target).exists():
        return BackendProbeResult(
            backend="ffmpeg",
            display_name=display_name,
            available=False,
            status_label="Missing Binary",
            reason=(
                f"Configured FFMPEG_PATH not found ({target})"
                if config.ffmpeg_path
                else "No native ffmpeg.exe found in FFMPEG_PATH or system PATH."
            ),
        )

    remembered = _remembered_ffmpeg_block(config, target) if execute else None
    if remembered is not None:
        return remembered

    if not execute:
        return BackendProbeResult(
            backend="ffmpeg",
            display_name=display_name,
            available=True,
            status_label="Configured (Not Probed)",
            reason=f"Binary exists at {target}; click Test Render or Run Probe to verify execution.",
            executable_path=target,
        )

    try:
        proc = subprocess.run(
            [target, "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, PermissionError, subprocess.SubprocessError) as exc:
        blocked = is_application_control_error(exc) or isinstance(exc, PermissionError)
        result = BackendProbeResult(
            backend="ffmpeg",
            display_name=display_name,
            available=False,
            status_label="Blocked by Policy" if blocked else "Execution Error",
            reason=format_policy_block_reason(target, exc),
            executable_path=target,
            is_policy_blocked=blocked,
        )
        if blocked:
            _remember_ffmpeg_block(config, target, result)
        return result

    output = _clean_proc_output(proc)
    if proc.returncode != 0:
        blocked = is_application_control_error(output)
        if blocked:
            result = BackendProbeResult(
                backend="ffmpeg",
                display_name=display_name,
                available=False,
                status_label="Blocked by Policy",
                reason=format_policy_block_reason(target, output),
                executable_path=target,
                is_policy_blocked=True,
            )
            _remember_ffmpeg_block(config, target, result)
            return result
        return BackendProbeResult(
            backend="ffmpeg",
            display_name=display_name,
            available=False,
            status_label="Blocked by Policy" if blocked else "Failed",
            reason=(
                format_policy_block_reason(target, output)
                if blocked
                else f"ffmpeg -version exited with code {proc.returncode}: {output or 'unknown error'}"
            ),
            executable_path=target,
            is_policy_blocked=blocked,
        )

    first_line = (proc.stdout or output).splitlines()[0].strip() if (proc.stdout or output) else "ffmpeg ready"
    return BackendProbeResult(
        backend="ffmpeg",
        display_name=display_name,
        available=True,
        status_label="Ready",
        reason=f"Verified native FFmpeg binary: {target}",
        executable_path=target,
        version_info=first_line[:120],
    )


def _probe_imageio_ffmpeg(execute: bool = True) -> BackendProbeResult:
    display_name = BACKEND_DISPLAY_NAMES["imageio"]
    try:
        mod = _import_optional_backend("imageio_ffmpeg")
        exe = str(mod.get_ffmpeg_exe() or "").strip()
    except (ImportError, OSError, PermissionError, RuntimeError) as exc:
        blocked = is_application_control_error(exc) or isinstance(exc, PermissionError)
        return BackendProbeResult(
            backend="imageio",
            display_name=display_name,
            available=False,
            status_label="Blocked by Policy" if blocked else "Not Installed",
            reason=(
                format_policy_block_reason("imageio-ffmpeg", exc)
                if blocked
                else f"imageio-ffmpeg is not available ({exc}). Install optional package: pip install imageio-ffmpeg"
            ),
            is_policy_blocked=blocked,
        )

    if not exe or not Path(exe).exists():
        return BackendProbeResult(
            backend="imageio",
            display_name=display_name,
            available=False,
            status_label="Missing Binary",
            reason="imageio-ffmpeg imported, but get_ffmpeg_exe() did not return an existing executable.",
            executable_path=exe,
        )

    if not execute:
        return BackendProbeResult(
            backend="imageio",
            display_name=display_name,
            available=True,
            status_label="Configured (Not Probed)",
            reason=f"imageio-ffmpeg binary found at {exe}.",
            executable_path=exe,
        )

    try:
        proc = subprocess.run(
            [exe, "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, PermissionError, subprocess.SubprocessError) as exc:
        blocked = is_application_control_error(exc) or isinstance(exc, PermissionError)
        return BackendProbeResult(
            backend="imageio",
            display_name=display_name,
            available=False,
            status_label="Blocked by Policy" if blocked else "Execution Error",
            reason=format_policy_block_reason(exe, exc),
            executable_path=exe,
            is_policy_blocked=blocked,
        )

    output = _clean_proc_output(proc)
    if proc.returncode != 0:
        blocked = is_application_control_error(output)
        return BackendProbeResult(
            backend="imageio",
            display_name=display_name,
            available=False,
            status_label="Blocked by Policy" if blocked else "Failed",
            reason=(
                format_policy_block_reason(exe, output)
                if blocked
                else f"imageio-ffmpeg exited with code {proc.returncode}: {output or 'unknown error'}"
            ),
            executable_path=exe,
            is_policy_blocked=blocked,
        )

    first_line = (proc.stdout or output).splitlines()[0].strip() if (proc.stdout or output) else "imageio-ffmpeg ready"
    return BackendProbeResult(
        backend="imageio",
        display_name=display_name,
        available=True,
        status_label="Ready",
        reason=f"Verified imageio-ffmpeg binary: {exe}",
        executable_path=exe,
        version_info=first_line[:120],
    )


def _probe_wsl_ffmpeg(execute: bool = True) -> BackendProbeResult:
    display_name = BACKEND_DISPLAY_NAMES["wsl"]
    wsl_bin = shutil.which("wsl") or ""
    if not wsl_bin:
        return BackendProbeResult(
            backend="wsl",
            display_name=display_name,
            available=False,
            status_label="Unavailable",
            reason="wsl.exe was not found on PATH (WSL2 not installed).",
        )

    if not execute:
        return BackendProbeResult(
            backend="wsl",
            display_name=display_name,
            available=False,
            status_label="Not Probed",
            reason="wsl.exe detected; run probe/Test Render to check if ffmpeg is installed in WSL2.",
            executable_path=wsl_bin,
        )

    try:
        proc = subprocess.run(
            [wsl_bin, "ffmpeg", "-version"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, PermissionError, subprocess.SubprocessError) as exc:
        blocked = is_application_control_error(exc) or isinstance(exc, PermissionError)
        return BackendProbeResult(
            backend="wsl",
            display_name=display_name,
            available=False,
            status_label="Blocked by Policy" if blocked else "Execution Error",
            reason=format_policy_block_reason("wsl ffmpeg", exc),
            executable_path=wsl_bin,
            is_policy_blocked=blocked,
        )

    output = _clean_proc_output(proc)
    if proc.returncode != 0:
        blocked = is_application_control_error(output)
        return BackendProbeResult(
            backend="wsl",
            display_name=display_name,
            available=False,
            status_label="Blocked by Policy" if blocked else "Unavailable",
            reason=(
                format_policy_block_reason("wsl ffmpeg", output)
                if blocked
                else f"wsl ffmpeg -version failed (code {proc.returncode}): {output or 'ffmpeg not installed in WSL2'}"
            ),
            executable_path=wsl_bin,
            is_policy_blocked=blocked,
        )

    first_line = (proc.stdout or output).splitlines()[0].strip() if (proc.stdout or output) else "wsl ffmpeg ready"
    return BackendProbeResult(
        backend="wsl",
        display_name=display_name,
        available=True,
        status_label="Ready",
        reason="Verified WSL2 FFmpeg with automatic Windows -> /mnt/ path mapping.",
        executable_path=wsl_bin,
        version_info=first_line[:120],
    )


def _probe_pyav() -> BackendProbeResult:
    display_name = BACKEND_DISPLAY_NAMES["pyav"]
    try:
        av = _import_optional_backend("av")
        if not hasattr(av, "open"):
            return BackendProbeResult(
                backend="pyav",
                display_name=display_name,
                available=False,
                status_label="Invalid Package",
                reason="PyAV (`av`) module imported, but `av.open` is missing.",
            )
    except (ImportError, OSError, PermissionError) as exc:
        blocked = is_application_control_error(exc) or isinstance(exc, PermissionError)
        return BackendProbeResult(
            backend="pyav",
            display_name=display_name,
            available=False,
            status_label="Blocked by Policy" if blocked else "Not Installed",
            reason=(
                format_policy_block_reason("PyAV (av)", exc)
                if blocked
                else f"PyAV (`av`) is not installed ({exc}). Install optional package: pip install av"
            ),
            is_policy_blocked=blocked,
        )

    version = str(getattr(av, "__version__", "installed"))
    return BackendProbeResult(
        backend="pyav",
        display_name=display_name,
        available=True,
        status_label="Ready",
        reason=f"PyAV (`av` {version}) available for in-process video + audio muxing.",
        version_info=f"av {version}",
    )


def _probe_opencv() -> BackendProbeResult:
    display_name = BACKEND_DISPLAY_NAMES["opencv"]
    try:
        cv2 = _import_optional_backend("cv2")
        if not hasattr(cv2, "VideoWriter") or not hasattr(cv2, "VideoWriter_fourcc"):
            return BackendProbeResult(
                backend="opencv",
                display_name=display_name,
                available=False,
                status_label="Invalid Package",
                reason="OpenCV (`cv2`) imported without VideoWriter support.",
                supports_audio_muxing=False,
            )
    except (ImportError, OSError, PermissionError) as exc:
        blocked = is_application_control_error(exc) or isinstance(exc, PermissionError)
        return BackendProbeResult(
            backend="opencv",
            display_name=display_name,
            available=False,
            status_label="Blocked by Policy" if blocked else "Not Installed",
            reason=(
                format_policy_block_reason("OpenCV (cv2)", exc)
                if blocked
                else f"OpenCV (`cv2`) is not installed ({exc}). Install optional package: pip install opencv-python"
            ),
            is_policy_blocked=blocked,
            supports_audio_muxing=False,
        )

    version = str(getattr(cv2, "__version__", "installed"))
    return BackendProbeResult(
        backend="opencv",
        display_name=display_name,
        available=True,
        status_label="Ready (Silent Video Only)",
        reason=(
            f"OpenCV (`cv2` {version}) can render silent MP4 video via VideoWriter; "
            "audio muxing requires another backend (ffmpeg, imageio, wsl, or pyav)."
        ),
        version_info=f"opencv {version}",
        supports_audio_muxing=False,
    )


def _probe_single_backend(backend: str, config: AppConfig, execute: bool) -> BackendProbeResult:
    if backend == "ffmpeg":
        return _probe_native_ffmpeg(config, execute=execute)
    if backend == "imageio":
        return _probe_imageio_ffmpeg(execute=execute)
    if backend == "wsl":
        return _probe_wsl_ffmpeg(execute=execute)
    if backend == "pyav":
        return _probe_pyav()
    if backend == "opencv":
        return _probe_opencv()
    raise ValueError(f"Unknown render backend: {backend}")


def get_cached_probe_summary(config: AppConfig) -> RendererProbeSummary | None:
    """Return the most recent executed probe summary matching the current config, if any."""
    cache_key = (bool(config.ffmpeg_enabled), config.ffmpeg_path, config.render_backend)
    return _LAST_PROBE_CACHE.get(cache_key)


def probe_renderer_backends(
    config: AppConfig,
    probe_execution: bool = True,
    backend_override: str | None = None,
) -> RendererProbeSummary:
    """Probe renderer backends in priority order (or single forced backend) without policy bypass."""
    configured_mode = (backend_override or config.render_backend or "auto").strip().lower()
    if configured_mode not in VALID_RENDER_BACKENDS:
        configured_mode = "auto"

    if not config.ffmpeg_enabled:
        summary = RendererProbeSummary(
            selected_backend=None,
            selected_display_name="Disabled (Policy)",
            configured_mode=configured_mode,
            ffmpeg_enabled=False,
            policy_blocked=True,
            plain_reason=(
                "Live video rendering is disabled until rendering is enabled in settings "
                "(FFMPEG_ENABLED=false)."
            ),
            attempts=(),
        )
        return summary

    candidates = BACKEND_ORDER if configured_mode == "auto" else (configured_mode,)
    attempts: list[BackendProbeResult] = []
    selected: BackendProbeResult | None = None

    for backend in candidates:
        result = _probe_single_backend(backend, config, execute=probe_execution)
        attempts.append(result)
        if result.available and selected is None:
            selected = result
            if configured_mode == "auto" and probe_execution:
                # Stop probing once an executable backend works when running live auto-selection.
                break

    policy_blocked = any(item.is_policy_blocked for item in attempts)

    if selected is not None:
        plain_reason = selected.reason
        if selected.backend != "ffmpeg" and any(a.backend == "ffmpeg" and a.is_policy_blocked for a in attempts):
            plain_reason = (
                f"Native ffmpeg.exe was blocked by Windows Application Control (WinError 4551), "
                f"so '{selected.backend}' ({selected.display_name}) was selected as fallback."
            )
    elif policy_blocked:
        blocked_items = [a for a in attempts if a.is_policy_blocked]
        first_msg = blocked_items[0].reason if blocked_items else BLOCKED_UI_CLI_MESSAGE
        plain_reason = (
            f"{first_msg} All fallback backends failed or are not installed. {BLOCKED_UI_CLI_MESSAGE}"
        )
    else:
        plain_reason = (
            f"No configured rendering backend is available (tried: {', '.join(a.backend for a in attempts)})."
        )

    summary = RendererProbeSummary(
        selected_backend=selected.backend if selected else None,
        selected_display_name=selected.display_name if selected else "Unavailable",
        configured_mode=configured_mode,
        ffmpeg_enabled=True,
        policy_blocked=policy_blocked,
        plain_reason=plain_reason,
        attempts=tuple(attempts),
    )

    if probe_execution:
        cache_key = (bool(config.ffmpeg_enabled), config.ffmpeg_path, configured_mode)
        _LAST_PROBE_CACHE[cache_key] = summary
        if selected is not None:
            logger.info(
                "Renderer backend selected",
                extra={
                    "context": {
                        "selected_backend": selected.backend,
                        "mode": configured_mode,
                        "supports_audio_muxing": selected.supports_audio_muxing,
                        "tried": [f"{a.backend}:{a.status_label}" for a in attempts],
                    }
                },
            )
        else:
            logger.warning(
                "No usable video renderer backend found",
                extra={
                    "context": {
                        "mode": configured_mode,
                        "policy_blocked": policy_blocked,
                        "tried": [f"{a.backend}:{a.status_label} ({a.reason})" for a in attempts],
                    }
                },
            )

    return summary


def probe_all_renderer_backends(config: AppConfig) -> RendererProbeSummary:
    """Probe every backend (even after one succeeds) for full diagnostics in UI/CLI."""
    if not config.ffmpeg_enabled:
        return probe_renderer_backends(config, probe_execution=False)

    configured_mode = (config.render_backend or "auto").strip().lower()
    if configured_mode not in VALID_RENDER_BACKENDS:
        configured_mode = "auto"

    attempts = tuple(_probe_single_backend(backend, config, execute=True) for backend in BACKEND_ORDER)
    policy_blocked = any(item.is_policy_blocked for item in attempts)

    if configured_mode == "auto":
        selected = next((a for a in attempts if a.available), None)
    else:
        selected = next((a for a in attempts if a.backend == configured_mode and a.available), None)

    if selected is not None:
        if selected.backend != "ffmpeg" and any(a.backend == "ffmpeg" and a.is_policy_blocked for a in attempts):
            plain_reason = (
                f"Native ffmpeg.exe is blocked by Windows Application Control (WinError 4551); "
                f"using fallback backend '{selected.backend}'."
            )
        else:
            plain_reason = selected.reason
    elif policy_blocked:
        blocked_items = [a for a in attempts if a.is_policy_blocked]
        plain_reason = (
            f"{blocked_items[0].reason} {BLOCKED_UI_CLI_MESSAGE}"
            if blocked_items
            else BLOCKED_UI_CLI_MESSAGE
        )
    else:
        plain_reason = "No video renderer backend is ready on this machine."

    summary = RendererProbeSummary(
        selected_backend=selected.backend if selected else None,
        selected_display_name=selected.display_name if selected else "Unavailable",
        configured_mode=configured_mode,
        ffmpeg_enabled=True,
        policy_blocked=policy_blocked,
        plain_reason=plain_reason,
        attempts=attempts,
    )
    _LAST_PROBE_CACHE[(bool(config.ffmpeg_enabled), config.ffmpeg_path, configured_mode)] = summary
    if selected is not None:
        logger.info(
            "Renderer diagnostics completed",
            extra={
                "context": {
                    "selected_backend": selected.backend,
                    "mode": configured_mode,
                    "tried": [f"{a.backend}:{a.status_label}" for a in attempts],
                }
            },
        )
    else:
        logger.warning(
            "Renderer diagnostics found no active backend",
            extra={
                "context": {
                    "mode": configured_mode,
                    "policy_blocked": policy_blocked,
                    "tried": [f"{a.backend}:{a.status_label}" for a in attempts],
                }
            },
        )
    return summary
