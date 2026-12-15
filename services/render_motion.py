"""Frame engine for the PyAV renderer: cover-crop, camera motion, clip playback and transitions.

Everything streams one frame at a time (no scene is held in memory), uses sub-pixel crop boxes so slow
motion is smooth, and never stretches a picture: sources are scaled to cover the frame and centre-cropped.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

from PIL import Image, ImageOps

MOTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right", "ken_burns", "none")
TRANSITIONS = ("crossfade", "fade_black", "cut")
MOTION_STYLES = {
    # canvas oversize, max zoom, pan zoom  (zoom <= oversize, so pictures are never upscaled past the canvas)
    "calm": {"over": 1.10, "zoom": 1.08, "pan_zoom": 1.07, "cycle": ("zoom_in", "pan_right", "zoom_out", "pan_left", "ken_burns")},
    "lively": {"over": 1.20, "zoom": 1.18, "pan_zoom": 1.14, "cycle": ("ken_burns", "pan_left", "zoom_in", "pan_right", "zoom_out")},
    "still": {"over": 1.0, "zoom": 1.0, "pan_zoom": 1.0, "cycle": ("none",)},
}
TRANSITION_ALIASES = {"fade": "crossfade", "dissolve": "crossfade", "slideleft": "crossfade", "none": "cut"}
DEFAULT_TRANSITION_SEC = 0.5
FADE_IN_SEC = 0.3
FADE_OUT_SEC = 0.6
LOW_RES_FACTOR = 1.5  # a source upscaled more than this looks soft


def normalise_transition(value: str | None) -> str:
    value = (value or "").strip().lower()
    value = TRANSITION_ALIASES.get(value, value)
    return value if value in TRANSITIONS else "crossfade"


def ease(p: float) -> float:
    """Smooth start and stop (smoothstep), so motion never jerks at a cut."""
    p = max(0.0, min(1.0, p))
    return p * p * (3.0 - 2.0 * p)


def plan_scene_styles(scenes: list[dict[str, Any]], motion_style: str = "calm", transition: str = "crossfade") -> list[dict[str, Any]]:
    """Give every scene a motion and an outgoing transition (a scene's own choice wins)."""
    style = MOTION_STYLES.get(motion_style, MOTION_STYLES["calm"])
    default_tr = normalise_transition(transition)
    out = []
    for i, sc in enumerate(scenes):
        motion = str(sc.get("motion") or "auto")
        if motion not in MOTIONS:
            motion = style["cycle"][i % len(style["cycle"])]
        tr = normalise_transition(sc.get("transition")) if sc.get("transition") else default_tr
        out.append({**sc, "motion": motion, "transition": tr})
    return out


def cover(img: Image.Image, width: int, height: int, resample: int = Image.Resampling.LANCZOS) -> Image.Image:
    """Scale to cover width x height and centre-crop (never stretch, never letterbox)."""
    return ImageOps.fit(img.convert("RGB"), (width, height), method=resample, centering=(0.5, 0.5))


def source_size(path: Path, kind: str) -> tuple[int, int]:
    """Pixel size of a picture or clip (0, 0 when unreadable)."""
    try:
        if kind == "video":
            import av

            with av.open(str(path)) as c:
                s = c.streams.video[0]
                return int(s.codec_context.width or 0), int(s.codec_context.height or 0)
        with Image.open(path) as img:
            return img.size
    except Exception:  # noqa: BLE001 - unknown size is treated as "can't tell"
        return 0, 0


def upscale_factor(src: tuple[int, int], width: int, height: int) -> float:
    """How much a source must be enlarged to cover the frame (1.0 = native or bigger)."""
    if not src[0] or not src[1]:
        return 1.0
    return max(width / src[0], height / src[1])


PREFETCH = 12  # frames prepared ahead of the encoder


def _pool():
    """Shared worker threads for still-picture frames (Pillow's resize releases the GIL)."""
    global _POOL
    if _POOL is None:
        import os
        from concurrent.futures import ThreadPoolExecutor

        _POOL = ThreadPoolExecutor(max_workers=max(1, min(6, (os.cpu_count() or 2) - 2)), thread_name_prefix="frames")
    return _POOL


_POOL = None


class StillSource:
    """A picture with camera motion; frame(k) for k in 0..n-1 of the scene's extended span.

    Frames are computed a few ahead on worker threads, so moving the picture overlaps captions and encoding.
    """

    def __init__(self, path: Path, width: int, height: int, motion: str, style: str, main_start: int, main_frames: int,
                 span: int | None = None):
        params = MOTION_STYLES.get(style, MOTION_STYLES["calm"])
        self.w, self.h, self.motion = width, height, motion
        self.over = params["over"]
        self.zoom = params["zoom"]
        self.pan_zoom = params["pan_zoom"]
        cw, ch = max(width, round(width * self.over)), max(height, round(height * self.over))
        if path.exists():
            with Image.open(path) as img:
                self.canvas = cover(img, cw, ch)
        else:
            self.canvas = Image.new("RGB", (cw, ch), (18, 24, 38))
        self.main_start, self.main_frames = main_start, max(1, main_frames)
        self.span = span
        self._ahead: dict[int, Any] = {}

    def frame(self, k: int) -> Image.Image:
        if self.span is None:
            return self._render(k)
        pool = _pool()
        for j in range(k, min(self.span, k + PREFETCH)):
            if j not in self._ahead:
                self._ahead[j] = pool.submit(self._render, j)
        fut = self._ahead.pop(k, None)
        for j in [j for j in self._ahead if j < k]:  # skipped frames (never happens in order, but stay bounded)
            self._ahead.pop(j).cancel()
        return fut.result() if fut is not None else self._render(k)

    def close(self) -> None:
        for fut in self._ahead.values():
            fut.cancel()
        self._ahead.clear()

    def _render(self, k: int) -> Image.Image:
        p = ease((k - self.main_start) / max(1, self.main_frames - 1))
        cw, ch = self.canvas.size
        m = self.motion
        if m == "zoom_in":
            z, fx, fy = 1.0 + (self.zoom - 1.0) * p, 0.5, 0.5
        elif m == "zoom_out":
            z, fx, fy = self.zoom - (self.zoom - 1.0) * p, 0.5, 0.5
        elif m == "pan_right":
            z, fx, fy = self.pan_zoom, p, 0.5
        elif m == "pan_left":
            z, fx, fy = self.pan_zoom, 1.0 - p, 0.5
        elif m == "ken_burns":
            z, fx, fy = 1.0 + (self.zoom - 1.0) * p, 0.3 + 0.4 * p, 0.6 - 0.2 * p
        else:
            z, fx, fy = 1.0, 0.5, 0.5
        bw, bh = cw / z, ch / z
        left, top = (cw - bw) * fx, (ch - bh) * fy
        # Float box: sub-pixel positions keep slow pans smooth instead of stepping a pixel at a time.
        return self.canvas.resize((self.w, self.h), Image.Resampling.BILINEAR, box=(left, top, left + bw, top + bh))


class ClipSource:
    """A stock clip played at real speed (frames picked by timestamp), cover-cropped, looped if short.

    ``span`` is how many frames the scene shows. When the clip is longer than that, playback starts past
    the opening (where cameras are often still settling): 15% of the clip in, at least half a second, and
    never so late that the clip would run out and loop. ``start`` sets the start time explicitly instead.
    """

    def __init__(self, path: Path, width: int, height: int, fps: int, *, span: int = 0, start: float | None = None):
        self.path, self.w, self.h, self.fps = path, width, height, fps
        self.span, self.start = span, start
        self._gen: Iterator[Image.Image] | None = None
        self._last = Image.new("RGB", (width, height), (18, 24, 38))
        self._next_k = 0

    def _frames(self) -> Iterator[Image.Image]:
        """Output frame n shows the newest clip frame at or before n / fps (real speed at any clip fps)."""
        import av

        for _loop in range(50):
            produced = 0
            try:
                with av.open(str(self.path)) as c:
                    stream = c.streams.video[0]
                    stream.thread_type = "AUTO"
                    tb = float(stream.time_base or 0) or 1 / 30
                    offset = clip_offset(_clip_seconds(c, stream), self.span / self.fps, self.start)
                    start: float | None = None
                    prev_raw: Any = None
                    prev_img: Image.Image | None = None
                    for frame in c.decode(stream):
                        t = float(frame.pts or 0) * tb
                        start = t if start is None else start
                        t -= start + offset
                        while prev_raw is not None and produced / self.fps < t - 1e-6:
                            if prev_img is None:  # only frames that are shown get scaled
                                prev_img = cover(prev_raw.to_image(), self.w, self.h, Image.Resampling.BILINEAR)
                            produced += 1
                            yield prev_img
                        prev_raw, prev_img = frame, None
                    if prev_raw is not None:
                        produced += 1
                        yield prev_img or cover(prev_raw.to_image(), self.w, self.h, Image.Resampling.BILINEAR)
            except Exception:  # noqa: BLE001 - an unreadable clip shows a plain frame rather than failing
                return
            if produced == 0:
                return

    def close(self) -> None:
        """Release the clip file (the decoder keeps it open while frames are being read)."""
        gen, self._gen = self._gen, iter(())
        if hasattr(gen, "close"):
            gen.close()

    def frame(self, k: int) -> Image.Image:
        if self._gen is None:
            self._gen = self._frames()
        while self._next_k <= k:
            try:
                self._last = next(self._gen)
            except StopIteration:
                self._gen = iter(())
            self._next_k += 1
        return self._last


def _clip_seconds(container: Any, stream: Any) -> float:
    if stream.duration and stream.time_base:
        return float(stream.duration * stream.time_base)
    return float(container.duration or 0) / 1_000_000


def clip_offset(clip_sec: float, need_sec: float, start: float | None = None) -> float:
    """Where in a clip a scene starts playing (seconds). See ClipSource."""
    if start is not None:
        return max(0.0, min(float(start), max(0.0, clip_sec - 0.5)))
    slack = clip_sec - need_sec
    if clip_sec <= 0 or need_sec <= 0 or slack <= 0.3:
        return 0.0
    return round(min(slack - 0.1, max(0.5, 0.15 * clip_sec)), 3)


def _black(img: Image.Image, amount: float) -> Image.Image:
    """amount 0 = unchanged, 1 = black."""
    if amount <= 0:
        return img
    return Image.blend(img, Image.new("RGB", img.size, (0, 0, 0)), min(1.0, amount))


def iterate_timeline(
    scenes: list[dict[str, Any]],
    width: int,
    height: int,
    fps: int,
    *,
    motion_style: str = "calm",
    transition_sec: float = DEFAULT_TRANSITION_SEC,
    fade_edges: bool = True,
) -> Iterator[tuple[int, Image.Image]]:
    """Yield (global frame index, frame) for the whole video.

    Scene i owns frames [cut_i, cut_i+1). A crossfade or fade-through-black is centred on the cut and
    takes half its frames from each side, so the total length (and sync with the voiceover) is unchanged.
    """
    planned = plan_scene_styles(scenes, motion_style)
    cuts = [0]
    acc = 0.0
    for sc in planned:
        acc += max(0.04, float(sc.get("duration_sec") or 2.0))
        cuts.append(int(round(acc * fps)))
    total = cuts[-1]
    halves = []
    for i in range(len(planned) - 1):
        if planned[i]["transition"] == "cut":
            halves.append(0)
            continue
        shortest = min(cuts[i + 1] - cuts[i], cuts[i + 2] - cuts[i + 1])
        halves.append(max(0, min(int(round(transition_sec * fps / 2)), shortest // 3)))
    pre = [0] + halves  # frames borrowed before a scene's cut
    post = halves + [0]  # frames borrowed after a scene's end

    def make(i: int) -> Any:
        sc = planned[i]
        path = Path(str(sc.get("asset_path") or ""))
        main = cuts[i + 1] - cuts[i]
        if sc.get("asset_type") == "video" and path.suffix.lower() in {".mp4", ".mov"} and path.exists():
            start = sc.get("clip_start")
            return ClipSource(path, width, height, fps, span=pre[i] + main + post[i],
                              start=float(start) if isinstance(start, (int, float)) else None)
        return StillSource(path, width, height, sc["motion"], motion_style, pre[i], main, span=pre[i] + main + post[i])

    sources: dict[int, Any] = {}
    fade_in = int(FADE_IN_SEC * fps) if fade_edges else 0
    fade_out = int(FADE_OUT_SEC * fps) if fade_edges else 0
    for g in range(total):
        active = [i for i in range(len(planned)) if cuts[i] - pre[i] <= g < cuts[i + 1] + post[i]]
        for i in active:
            if i not in sources:
                sources[i] = make(i)
        for i in list(sources):
            if i not in active and g >= cuts[i + 1] + post[i]:
                _close(sources.pop(i))  # finished: free its picture and release clip files
        frames = [(i, sources[i].frame(g - (cuts[i] - pre[i]))) for i in active]
        if len(frames) == 1:
            img = frames[0][1]
        else:
            (a, img_a), (b, img_b) = frames[0], frames[-1]
            h = halves[a]
            alpha = (g - (cuts[b] - h) + 0.5) / max(1, 2 * h)
            if planned[a]["transition"] == "fade_black":
                img = _black(img_a, alpha * 2) if alpha < 0.5 else _black(img_b, (1 - alpha) * 2)
            else:
                img = Image.blend(img_a, img_b, max(0.0, min(1.0, alpha)))
        if g < fade_in:
            img = _black(img, 1 - (g + 1) / (fade_in + 1))
        elif g >= total - fade_out:
            img = _black(img, (g - (total - fade_out) + 1) / (fade_out + 1))
        yield g, img
    for src in sources.values():
        _close(src)


def _close(src: Any) -> None:
    if hasattr(src, "close"):
        src.close()


def total_frames(scenes: list[dict[str, Any]], fps: int) -> int:
    return int(round(sum(max(0.04, float(s.get("duration_sec") or 2.0)) for s in scenes) * fps))


def low_res_scenes(scenes: list[dict[str, Any]], width: int, height: int) -> list[dict[str, Any]]:
    """Scenes whose source must be enlarged a lot to fill the frame (they will look soft)."""
    out = []
    for sc in scenes:
        path = Path(str(sc.get("asset_path") or ""))
        if not path.exists():
            continue
        size = source_size(path, "video" if sc.get("asset_type") == "video" else "image")
        factor = upscale_factor(size, width, height)
        if factor > LOW_RES_FACTOR:
            out.append({"scene": sc.get("scene_number"), "size": f"{size[0]}x{size[1]}", "upscale": round(factor, 2)})
    return out


def choose_resolution(aspect: str, scenes: list[dict[str, Any]], requested: str | None = None) -> tuple[str, str]:
    """Output size and the reason. Shorts are always 1080x1920. Long-form drops to 1280x720 when most
    sources are too small for 1080p (enlarging them would only blur), unless a size was asked for."""
    if requested:
        return requested, "as requested"
    if aspect == "9:16":
        return "1080x1920", "Shorts preset"
    sizes = []
    for sc in scenes:
        path = Path(str(sc.get("asset_path") or ""))
        if path.exists() and not sc.get("text_card"):
            w, h = source_size(path, "video" if sc.get("asset_type") == "video" else "image")
            if w and h:
                sizes.append(max(w, h))
    if sizes:
        sizes.sort()
        median = sizes[len(sizes) // 2]
        if median < 1500:
            return "1280x720", f"most pictures are smaller than Full HD (median {median}px wide)"
    return "1920x1080", "long-form preset"
