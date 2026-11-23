"""Read technical metadata from a media file with ffprobe. Never modifies the file."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


class ProbeError(Exception):
    pass


class ProbeToolMissing(ProbeError):
    """ffprobe itself is missing: a setup problem, not a bad file."""


@dataclass(frozen=True)
class ProbeResult:
    duration_s: float
    width: int | None
    height: int | None
    video_codec: str | None
    audio_codec: str | None


def _float(value) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def probe(path: Path, ffprobe: str = "ffprobe", timeout: float = 60) -> ProbeResult:
    cmd = [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError as e:
        raise ProbeToolMissing(f"ffprobe not found ({ffprobe!r}); install FFmpeg and/or set library.ffprobe_path") from e
    except subprocess.TimeoutExpired as e:
        raise ProbeError(f"ffprobe timed out after {timeout}s") from e
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()
        raise ProbeError(msg[:300] or f"ffprobe exited with {proc.returncode}")

    try:
        data = json.loads(proc.stdout)
    except ValueError as e:
        raise ProbeError("ffprobe returned invalid JSON") from e

    streams = data.get("streams", [])
    video = next(
        (s for s in streams
         if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")),
        None,
    )
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration = (
        _float(data.get("format", {}).get("duration"))
        or _float(video and video.get("duration"))
        or _float(audio and audio.get("duration"))
    )
    if duration is None:
        raise ProbeError("could not determine duration")
    if video is None:
        raise ProbeError("no video stream")

    return ProbeResult(
        duration_s=duration,
        width=video.get("width"),
        height=video.get("height"),
        video_codec=video.get("codec_name"),
        audio_codec=audio.get("codec_name") if audio else None,
    )
