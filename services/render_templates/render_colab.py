"""Google Colab-compatible FFmpeg renderer for this export package."""
import json
import shutil
import subprocess
from pathlib import Path

if shutil.which("ffmpeg") is None:
    subprocess.run(["apt-get", "update", "-qq"], check=True)
    subprocess.run(["apt-get", "install", "-y", "-qq", "ffmpeg"], check=True)

pkg_dir = Path(".").resolve()
manifest = json.loads((pkg_dir / "manifest.json").read_text(encoding="utf-8"))
width, height = [int(x) for x in manifest["resolution"].split("x")]
scenes = manifest["scenes"]
output_file = pkg_dir / manifest["output_filename"]

cmd = ["ffmpeg", "-y"]
filters = []
for idx, scene in enumerate(scenes):
    dur = float(scene["duration_sec"])
    cmd.extend(["-loop", "1", "-t", f"{dur:.2f}", "-i", str(pkg_dir / scene["image_file"])])
    filters.append(
        f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p[v{idx}]"
    )

audio_idx = len(scenes)
has_audio = bool(manifest.get("audio_file"))
if has_audio:
    cmd.extend(["-i", str(pkg_dir / manifest["audio_file"])])

v_inputs = "".join(f"[v{i}]" for i in range(len(scenes)))
filters.append(f"{v_inputs}concat=n={len(scenes)}:v=1:a=0[vcat]" if len(scenes) > 1 else "[v0]copy[vcat]")
if manifest.get("subtitle_file"):
    srt_escaped = str(pkg_dir / manifest["subtitle_file"]).replace(":", "\\:").replace("'", "\\'")
    filters.append(f"[vcat]subtitles='{srt_escaped}'[vout]")
else:
    filters.append("[vcat]copy[vout]")

cmd.extend(["-filter_complex", ";".join(filters), "-map", "[vout]"])
if has_audio:
    cmd.extend(["-map", f"{audio_idx}:a", "-c:a", "aac", "-shortest"])
cmd.extend(["-c:v", "libx264", "-preset", "veryfast", str(output_file)])
subprocess.run(cmd, check=True)
print(f"Rendered video saved at: {output_file}")

try:
    from google.colab import files
    files.download(str(output_file))
except ImportError:
    pass
