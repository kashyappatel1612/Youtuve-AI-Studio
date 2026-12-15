"""Turn any clip PyAV can read (WebM, OGV, M4V...) into a silent H.264 MP4 the renderer can play.

Uses PyAV's own bundled codecs, not an FFmpeg program, so it works where ffmpeg.exe is blocked. The sound
is dropped (scenes use the voiceover and music track), the picture is scaled down so the longest side is
at most ``max_side`` and only the first ``max_seconds`` are kept.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from core.exceptions import StudioError

MAX_SIDE = 1920
MAX_SECONDS = 45.0  # a scene is at most about 16 s, played from 15% in


def _even(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)


def transcode_to_mp4(src: Path, dest: Path, *, max_side: int = MAX_SIDE, max_seconds: float = MAX_SECONDS) -> dict[str, float]:
    """Write ``dest`` (MP4, H.264, no sound). Returns width, height and seconds written."""
    import av

    try:
        with av.open(str(src)) as inp:
            stream = next((s for s in inp.streams if s.type == "video"), None)
            if stream is None:
                raise StudioError("The clip has no video picture.")
            stream.thread_type = "AUTO"
            w0, h0 = int(stream.codec_context.width or 0), int(stream.codec_context.height or 0)
            if not w0 or not h0:
                raise StudioError("The clip has no readable picture size.")
            scale = min(1.0, max_side / max(w0, h0))
            w, h = _even(w0 * scale), _even(h0 * scale)
            rate = stream.average_rate or stream.guessed_rate or Fraction(30, 1)
            fps = max(12, min(60, int(round(float(rate)))))
            tb = float(stream.time_base or 0) or 1 / fps
            written, start = 0, None
            with av.open(str(dest), "w", format="mp4") as out:
                vs = out.add_stream("libx264", rate=fps)
                vs.width, vs.height, vs.pix_fmt = w, h, "yuv420p"
                vs.options = {"preset": "veryfast", "crf": "20"}
                for frame in inp.decode(stream):
                    t = float(frame.pts or 0) * tb
                    start = t if start is None else start
                    t -= start
                    if t >= max_seconds:
                        break
                    # Constant frame rate output: repeat or skip source frames to follow their timestamps.
                    while written / fps <= t + 0.5 / fps:
                        img = frame.reformat(width=w, height=h, format="yuv420p")
                        img.pts, img.time_base = written, Fraction(1, fps)
                        for pkt in vs.encode(img):
                            out.mux(pkt)
                        written += 1
                for pkt in vs.encode():
                    out.mux(pkt)
    except StudioError:
        dest.unlink(missing_ok=True)
        raise
    except Exception as exc:  # noqa: BLE001 - any decoder problem becomes a readable message
        dest.unlink(missing_ok=True)
        raise StudioError(f"The clip couldn't be converted to MP4: {exc.__class__.__name__}: {exc}") from exc
    if written == 0:
        dest.unlink(missing_ok=True)
        raise StudioError("The clip has no frames that could be read.")
    return {"width": w, "height": h, "seconds": round(written / fps, 2)}
