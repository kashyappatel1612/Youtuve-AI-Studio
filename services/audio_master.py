"""Finished soundtrack for a video: voice and music levels, ducking, music tail, loudness and true peak.

Loudness follows ITU-R BS.1770-4 (K-weighting, 400 ms blocks with 75 % overlap, absolute gate -70 LUFS,
relative gate -10 LU). The K-weighting is applied to each block's spectrum (numpy FFT) because SciPy
isn't installed; that matches a time-domain filter to within about 0.1 dB on programme material.
True peak is measured on a 4x oversampled signal and held under the ceiling by a look-ahead limiter.
"""

from __future__ import annotations

import json
import wave
from pathlib import Path
from typing import Any

import numpy as np

from core.exceptions import StudioError

RATE = 44_100
TARGET_LUFS = -14.0  # YouTube's playback reference
CEILING_DBTP = -1.0
MAX_GAIN_DB = 20.0
MUSIC_TAIL_SEC = 2.0
DUCK_GAIN = 0.35


# ---------------------------------------------------------------- measurement

def _biquad_response(b: tuple[float, float, float], a: tuple[float, float, float], freqs: np.ndarray, rate: int) -> np.ndarray:
    z = np.exp(-1j * 2 * np.pi * freqs / rate)
    return (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)


def k_weighting_power(freqs: np.ndarray, rate: int = RATE) -> np.ndarray:
    """|H(f)|^2 of the BS.1770 pre-filter (high shelf +4 dB at 1.5 kHz) and RLB high-pass (38 Hz)."""
    g, q, fc = 4.0, 1 / np.sqrt(2), 1500.0
    big_a = 10 ** (g / 40)
    w0 = 2 * np.pi * fc / rate
    alpha = np.sin(w0) / (2 * q)
    cw, sa = np.cos(w0), 2 * np.sqrt(big_a) * alpha
    shelf = _biquad_response(
        (big_a * ((big_a + 1) + (big_a - 1) * cw + sa), -2 * big_a * ((big_a - 1) + (big_a + 1) * cw),
         big_a * ((big_a + 1) + (big_a - 1) * cw - sa)),
        ((big_a + 1) - (big_a - 1) * cw + sa, 2 * ((big_a - 1) - (big_a + 1) * cw), (big_a + 1) - (big_a - 1) * cw - sa),
        freqs, rate,
    )
    q, fc = 0.5, 38.0
    w0 = 2 * np.pi * fc / rate
    alpha, cw = np.sin(w0) / (2 * q), np.cos(w0)
    hp = _biquad_response(((1 + cw) / 2, -(1 + cw), (1 + cw) / 2), (1 + alpha, -2 * cw, 1 - alpha), freqs, rate)
    return np.abs(shelf * hp) ** 2


def integrated_loudness(x: np.ndarray, rate: int = RATE) -> float:
    """Integrated loudness in LUFS of a (samples, channels) float array; -inf for silence."""
    if x.ndim == 1:
        x = x[:, None]
    block, hop = int(0.4 * rate), int(0.1 * rate)
    if len(x) < block:
        x = np.concatenate([x, np.zeros((block - len(x), x.shape[1]), dtype=x.dtype)])
    weights = k_weighting_power(np.fft.rfftfreq(block, 1 / rate), rate)
    starts = range(0, len(x) - block + 1, hop)
    powers = np.empty(len(starts))
    for n, s in enumerate(starts):
        spec = np.fft.rfft(x[s : s + block], axis=0)
        energy = (np.abs(spec) ** 2) * weights[:, None]
        # Parseval for a real signal's one-sided spectrum: double every bin except DC (and Nyquist).
        energy[1:-1] *= 2
        powers[n] = energy.sum() / (block * block)  # summed over channels (all weights 1.0 for L/R)
    with np.errstate(divide="ignore"):
        loud = -0.691 + 10 * np.log10(powers)
    gated = powers[loud > -70.0]
    if gated.size == 0:
        return float("-inf")
    rel = -0.691 + 10 * np.log10(gated.mean()) - 10.0
    final = gated[(-0.691 + 10 * np.log10(gated)) > rel]
    return float(-0.691 + 10 * np.log10(final.mean())) if final.size else float("-inf")


def _oversampled_abs(x: np.ndarray, factor: int = 4, chunk: int = 1 << 15, pad: int = 256) -> np.ndarray:
    """Per input sample, the largest |value| among its 4x oversampled points (all channels)."""
    mono_peak = np.zeros(len(x), dtype=np.float32)
    for s in range(0, len(x), chunk):
        a, b = max(0, s - pad), min(len(x), s + chunk + pad)
        seg = x[a:b]
        n = len(seg)
        spec = np.fft.rfft(seg, axis=0)
        up = np.fft.irfft(spec, n * factor, axis=0) * factor
        peaks = np.abs(up).max(axis=1).reshape(n, factor).max(axis=1)
        mono_peak[s : min(len(x), s + chunk)] = peaks[s - a : s - a + min(chunk, len(x) - s)]
    return np.maximum(mono_peak, np.abs(x).max(axis=1))


def true_peak_db(x: np.ndarray) -> float:
    if len(x) == 0:
        return float("-inf")
    peak = float(_oversampled_abs(x).max())
    return 20 * np.log10(peak) if peak > 0 else float("-inf")


# ---------------------------------------------------------------- processing

def _sliding_min(g: np.ndarray, radius: int) -> np.ndarray:
    out = g.copy()
    step = 1
    while step <= radius:  # doubling trick: after k rounds each point holds the min over +-(2^k - 1)
        shifted_l = np.concatenate([out[step:], np.full(step, 1.0, dtype=out.dtype)])
        shifted_r = np.concatenate([np.full(step, 1.0, dtype=out.dtype), out[:-step]])
        out = np.minimum(out, np.minimum(shifted_l, shifted_r))
        step *= 2
    return out


def limit_true_peak(x: np.ndarray, ceiling_db: float = CEILING_DBTP, rate: int = RATE) -> tuple[np.ndarray, int]:
    """Look-ahead limiter: smooth gain reduction wherever the oversampled peak would pass the ceiling.

    Returns (signal, number of samples that needed reduction).
    """
    ceiling = 10 ** ((ceiling_db - 0.1) / 20)  # 0.1 dB margin: the final sample clip can add a little
    peaks = _oversampled_abs(x)
    need = np.minimum(1.0, ceiling / np.maximum(peaks, 1e-9)).astype(np.float32)
    hits = int((need < 1.0).sum())
    if hits == 0:
        return x, 0
    radius = int(0.006 * rate)  # 6 ms hold either side
    held = _sliding_min(need, 2 * radius)
    kernel = np.ones(2 * radius + 1, dtype=np.float32) / (2 * radius + 1)
    smooth = np.convolve(held, kernel, mode="same")  # average inside the held region stays <= the need
    y = x * smooth[:, None]
    return np.clip(y, -ceiling, ceiling), hits


def _envelope(voice: np.ndarray, rate: int = RATE, window_sec: float = 0.05, hold_sec: float = 0.25) -> np.ndarray:
    """0..1 speech envelope for ducking (held through short pauses, smoothed edges)."""
    mono = np.abs(voice).mean(axis=1)
    win = max(1, int(window_sec * rate))
    n = len(mono) // win
    if n == 0:
        return np.zeros(len(mono), dtype=np.float32)
    rms = np.sqrt((mono[: n * win].reshape(n, win) ** 2).mean(axis=1))
    speaking = (rms > max(1e-4, rms.max() * 0.06)).astype(np.float32)
    hold = max(1, int(hold_sec / window_sec))
    held = np.convolve(speaking, np.ones(2 * hold + 1), mode="same") > 0
    kernel = np.ones(max(1, int(0.2 / window_sec)), dtype=np.float32)
    smooth = np.convolve(held.astype(np.float32), kernel / kernel.sum(), mode="same")
    env = np.repeat(smooth, win)
    return np.pad(env, (0, max(0, len(mono) - len(env))), mode="edge")[: len(mono)]


def decode(path: Path, rate: int = RATE, max_seconds: float | None = None) -> np.ndarray:
    import av

    resampler = av.AudioResampler(format="flt", layout="stereo", rate=rate)
    chunks: list[np.ndarray] = []
    limit = int(max_seconds * rate) if max_seconds else None
    got = 0
    with av.open(str(path)) as container:
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                arr = out.to_ndarray().reshape(-1, 2)
                chunks.append(arr)
                got += len(arr)
            if limit and got >= limit:
                break
        else:
            for out in resampler.resample(None):
                chunks.append(out.to_ndarray().reshape(-1, 2))
    if not chunks:
        return np.zeros((0, 2), dtype=np.float32)
    data = np.concatenate(chunks).astype(np.float32)
    return data[:limit] if limit else data


def master_soundtrack(
    voice_path: Path,
    out_path: Path,
    *,
    music_path: Path | None = None,
    voice_volume: float = 1.0,
    music_volume: float = 0.15,
    tail_sec: float = MUSIC_TAIL_SEC,
    target_lufs: float = TARGET_LUFS,
    ceiling_db: float = CEILING_DBTP,
    max_seconds: float | None = None,
) -> dict[str, Any]:
    """Write the finished 16-bit WAV and return a report (loudness before/after, true peak, gain, length).

    Music loops under the voice, is ducked while the narrator speaks, fades in over 1 s and keeps playing
    ``tail_sec`` after the last word while it fades out, so the video doesn't stop dead.
    """
    voice = decode(voice_path, max_seconds=max_seconds) * float(max(0.0, min(2.0, voice_volume)))
    if len(voice) == 0:
        raise StudioError("The voiceover has no audio.")
    tail = int(max(0.0, tail_sec) * RATE) if music_path else 0
    total = len(voice) + tail
    mix = np.zeros((total, 2), dtype=np.float32)
    mix[: len(voice)] += voice
    music_note = ""
    if music_path:
        music = decode(music_path)
        if len(music) == 0:
            raise StudioError("The music track has no audio.")
        bed = np.tile(music, (int(np.ceil(total / len(music))), 1))[:total]
        gain = np.full(total, float(max(0.0, min(1.0, music_volume))), dtype=np.float32)
        env = np.zeros(total, dtype=np.float32)
        env[: len(voice)] = _envelope(voice)
        gain *= 1.0 - (1.0 - DUCK_GAIN) * env
        fade_in = min(total, RATE)
        fade_out = min(total, tail + RATE)  # the fade covers the tail and the last second of speech
        gain[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
        gain[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32) ** 1.5
        mix += bed * gain[:, None]
        music_note = f"music at {music_volume:.2f}, ducked under speech, {tail / RATE:.1f}s tail"
    before = integrated_loudness(mix)
    gain_db = 0.0 if not np.isfinite(before) else max(-30.0, min(MAX_GAIN_DB, target_lufs - before))
    mix *= 10 ** (gain_db / 20)
    mix, limited = limit_true_peak(mix, ceiling_db)
    after = integrated_loudness(mix)
    peak = true_peak_db(mix)
    pcm = (np.clip(mix, -1.0, 1.0) * 32767).astype(np.int16)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(pcm.tobytes())
    return {
        "duration_sec": round(total / RATE, 3),
        "voice_sec": round(len(voice) / RATE, 3),
        "tail_sec": round(tail / RATE, 3),
        "loudness_before_lufs": round(before, 1) if np.isfinite(before) else None,
        "loudness_lufs": round(after, 1) if np.isfinite(after) else None,
        "target_lufs": target_lufs,
        "true_peak_dbtp": round(peak, 2) if np.isfinite(peak) else None,
        "ceiling_dbtp": ceiling_db,
        "gain_db": round(gain_db, 1),
        "limited_samples": limited,
        "voice_volume": round(float(voice_volume), 2),
        "music": music_note,
        "gain_capped": bool(np.isfinite(before) and target_lufs - before > MAX_GAIN_DB),
    }


def summary(report: dict[str, Any]) -> str:
    lufs = report.get("loudness_lufs")
    peak = report.get("true_peak_dbtp")
    parts = [f"{lufs:.1f} LUFS" if lufs is not None else "silent", f"peak {peak:.1f} dBTP" if peak is not None else ""]
    if report.get("gain_capped"):
        parts.append("voice is very quiet, raised by the maximum 20 dB")
    return "Audio: " + ", ".join(p for p in parts if p)


def write_report(path: Path, report: dict[str, Any]) -> None:
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def waveforms(voice_path: Path, music_path: Path | None, *, music_volume: float = 0.15, voice_volume: float = 1.0,
              buckets: int = 480, tail_sec: float = MUSIC_TAIL_SEC) -> dict[str, Any]:
    """Peak outlines of the voice and of the music as it will sit under it (looped, ducked, faded).

    Both use one scale, so the music outline shows its real level against the voice. Decoded at 8 kHz,
    which is plenty for a drawing and keeps this fast.
    """
    rate = 8000
    voice = decode(voice_path, rate=rate) * float(voice_volume)
    if len(voice) == 0:
        raise StudioError("The voiceover has no audio.")
    tail = int(tail_sec * rate) if music_path else 0
    total = len(voice) + tail
    music_line = None
    if music_path:
        music = decode(music_path, rate=rate)
        if len(music):
            bed = np.tile(music, (int(np.ceil(total / len(music))), 1))[:total]
            gain = np.full(total, float(music_volume), dtype=np.float32)
            env = np.zeros(total, dtype=np.float32)
            env[: len(voice)] = _envelope(voice, rate)
            gain *= 1.0 - (1.0 - DUCK_GAIN) * env
            fade_in, fade_out = min(total, rate), min(total, tail + rate)
            gain[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
            gain[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32) ** 1.5
            music_line = np.abs(bed * gain[:, None]).max(axis=1)
    voice_line = np.zeros(total, dtype=np.float32)
    voice_line[: len(voice)] = np.abs(voice).max(axis=1)

    def peaks(line: np.ndarray) -> np.ndarray:
        edges = np.linspace(0, len(line), buckets + 1).astype(int)
        return np.array([line[a:b].max() if b > a else 0.0 for a, b in zip(edges[:-1], edges[1:])], dtype=np.float32)

    v = peaks(voice_line)
    m = peaks(music_line) if music_line is not None else None
    top = float(max(v.max(), m.max() if m is not None else 0.0)) or 1.0
    return {
        "duration_sec": round(total / rate, 3),
        "voice_sec": round(len(voice) / rate, 3),
        "voice": [round(float(x) / top, 3) for x in v],
        "music": [round(float(x) / top, 3) for x in m] if m is not None else None,
    }
