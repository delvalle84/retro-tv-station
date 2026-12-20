"""Poster-frame thumbnails, generated lazily with FFmpeg and cached on disk. Source files are only read."""

from __future__ import annotations

import logging
import subprocess
import threading
from pathlib import Path
from typing import Callable

from station.library.levels import _nice, _threads

log = logging.getLogger(__name__)

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def thumb_path(thumb_dir: Path, media_id: int) -> Path:
    return thumb_dir / f"{media_id}.jpg"


def ensure_thumbnail(thumb_dir: Path, media_id: int, source: str, duration_s: float | None,
                     ffmpeg: str = "ffmpeg", fetch: Callable[[], bytes | None] | None = None) -> Path | None:
    """`fetch`, for a streamed title, returns a ready-made picture instead of a frame from the file."""
    out = thumb_path(thumb_dir, media_id)
    if out.exists():
        return out
    with _locks_guard:
        lock = _locks.setdefault(media_id, threading.Lock())
    with lock:
        if out.exists():
            return out
        thumb_dir.mkdir(parents=True, exist_ok=True)
        at = max(1.0, (duration_s or 10) * 0.12)  # skip cold opens and black leaders
        tmp = out.with_suffix(".tmp.jpg")
        if fetch is not None:
            image = fetch()
            if not image:
                return None
            tmp.write_bytes(image)
            tmp.replace(out)
            return out
        cmd = _nice() + [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *_threads(), "-ss", f"{at:.1f}", "-i", source,
               "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", str(tmp)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=30, check=True)
            tmp.replace(out)
            return out
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("Thumbnail failed for media %s: %s", media_id, e)
            tmp.unlink(missing_ok=True)
            return None
