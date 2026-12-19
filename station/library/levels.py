"""Measure how dark, bright and contrasty each video is, for the CRT's automatic picture adjustment.

A background worker samples a handful of frames from every file once, with FFmpeg, and stores three
numbers per file: the darkest 1%, the brightest 1% and the average brightness, as luma code values
(16 = video black, 235 = video white). picture.auto_adjust turns them into a per-program correction.

It decodes keyframes only, at low priority, so it barely touches the CPU the player needs.
Source files are only read.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from station import db
from station.playout import screen

log = logging.getLogger(__name__)

SAMPLES = 10               # frames per file, spread from 10% to 90% of the running time
W, H = 160, 90             # frames are shrunk to this before measuring
DARK_FRAME = 24            # a frame averaging below this luma is a fade or black leader: skipped
BAR = 24                   # rows or columns averaging below this at the edges are letterbox bars: cropped
LOCAL = "m.path NOT LIKE 'jellyfin://%'"   # streamed titles aren't measured
IDLE_S = 600               # how long the worker waits before looking for new files again


def _nice() -> list[str]:
    return ["nice", "-n", "19"] if sys.platform != "win32" and shutil.which("nice") else []


def _threads() -> list[str]:
    """FFmpeg keeps frames in memory for every thread it decodes with, and a Zero 2 has little to spare."""
    return ["-threads", "1"] if screen.is_light() else []


def read_frame(source: str, at: float, ffmpeg: str = "ffmpeg") -> bytes | None:
    """The luma plane of the first keyframe at or after `at` seconds, W x H bytes, or None."""
    cmd = _nice() + [ffmpeg, "-hide_banner", "-loglevel", "error", "-skip_frame", "nokey", *_threads(),
                     "-ss", f"{at:.1f}", "-i", source, "-map", "0:v:0", "-frames:v", "1",
                     "-vf", f"scale={W}:{H}:flags=fast_bilinear,format=yuv420p,extractplanes=y",
                     "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    out = subprocess.run(cmd, capture_output=True, timeout=60).stdout
    return out if len(out) == W * H else None


def crop_bars(frame: bytes) -> list[bytes]:
    """The picture's rows without black bars at the top/bottom (letterbox) or sides (pillarbox)."""
    rows = [frame[i * W:(i + 1) * W] for i in range(H)]
    live = [i for i, r in enumerate(rows) if sum(r) / W >= BAR]
    if not live:
        return []
    rows = rows[live[0]:live[-1] + 1]
    cols = [x for x in range(W) if sum(r[x] for r in rows) / len(rows) >= BAR]
    if not cols:
        return []
    return [r[cols[0]:cols[-1] + 1] for r in rows]


def stats(frames: list[bytes]) -> dict | None:
    """Darkest 1%, brightest 1% and average luma over the frames that aren't black or fades."""
    hist = [0] * 256
    for frame in frames:
        if not frame or sum(frame) / len(frame) < DARK_FRAME:
            continue
        for row in crop_bars(frame):
            for v in row:
                hist[v] += 1
    total = sum(hist)
    if total == 0:
        return None

    def percentile(p: float) -> int:
        target, seen = total * p, 0
        for v, n in enumerate(hist):
            seen += n
            if seen >= target:
                return v
        return 255

    avg = sum(v * n for v, n in enumerate(hist)) / total
    return {"lo": float(percentile(0.01)), "hi": float(percentile(0.99)), "avg": round(avg, 1)}


def measure(source: str, duration_s: float, ffmpeg: str = "ffmpeg") -> dict | None:
    points = [duration_s * (0.1 + 0.8 * i / (SAMPLES - 1)) for i in range(SAMPLES)]
    return stats([f for f in (read_frame(source, at, ffmpeg) for at in points) if f])


def next_unmeasured(conn, skip: set[int] | frozenset = frozenset(), column: str = "levels_at") -> tuple | None:
    """What airs soonest comes first, then everything else in the order it was added."""
    now = time.time()
    not_skipped = f" AND m.id NOT IN ({','.join(map(str, skip))})" if skip else ""
    row = conn.execute(
        "SELECT m.id, m.path, m.duration_s, m.width, m.height FROM schedule_entry s JOIN media m ON m.id = s.media_id "
        f"WHERE s.end_ts > ? AND s.start_ts < ? AND m.{column} IS NULL AND m.available = 1 "
        f"AND {LOCAL} "
        f"AND m.duration_s > 0{not_skipped} ORDER BY s.start_ts LIMIT 1", (now, now + 86400)).fetchone()
    return row or conn.execute(
        f"SELECT m.id, m.path, m.duration_s, m.width, m.height FROM media m WHERE m.{column} IS NULL AND m.available = 1 "
        f"AND {LOCAL} "
        f"AND m.duration_s > 0{not_skipped} ORDER BY m.id LIMIT 1").fetchone()


class LevelsWorker:
    def __init__(self, db_path: Path, ffmpeg: str = "ffmpeg"):
        self.db_path, self.ffmpeg = db_path, ffmpeg
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="levels", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _find_bars(self, row) -> None:
        from station.library import bars

        got = None
        try:
            if row["width"] and row["height"]:
                got = bars.measure(row["path"], row["duration_s"], row["width"], row["height"], self.ffmpeg)
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("Looking for black bars failed for media %s: %s", row["id"], e)
        with db.session(self.db_path) as conn:
            conn.execute("UPDATE media SET bars = ?, bars_at = ? WHERE id = ?", (got, time.time(), row["id"]))

    def _run(self) -> None:
        missing: set[int] = set()   # files not on disk right now (drive unplugged?): tried again later
        while not self._stop.is_set():
            try:
                with db.session(self.db_path) as conn:
                    row = next_unmeasured(conn, missing)
                    look = row is None and next_unmeasured(conn, missing, "bars_at")     # after the levels: it takes longer
                if look and os.path.exists(look["path"]):
                    self._find_bars(look)
                    self._stop.wait(0.5)
                    continue
                if look:
                    missing.add(look["id"])
                    continue
                if row is None:
                    missing.clear()
                    self._stop.wait(IDLE_S)
                    continue
                if not os.path.exists(row["path"]):
                    missing.add(row["id"])
                    continue
                try:
                    got = measure(row["path"], row["duration_s"], self.ffmpeg)
                except FileNotFoundError:
                    log.error("FFmpeg not found (%s): picture levels won't be measured", self.ffmpeg)
                    return
                except (OSError, subprocess.SubprocessError) as e:
                    log.warning("Measuring picture levels failed for media %s: %s", row["id"], e)
                    got = None
                with db.session(self.db_path) as conn:
                    conn.execute("UPDATE media SET luma_lo = ?, luma_hi = ?, luma_avg = ?, levels_at = ? WHERE id = ?",
                                 (got and got["lo"], got and got["hi"], got and got["avg"], time.time(), row["id"]))
            except Exception:  # never let one bad file stop the worker
                log.exception("Picture levels worker")
                self._stop.wait(30)
            self._stop.wait(0.5)
