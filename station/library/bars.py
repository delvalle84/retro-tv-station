"""Find black bars that were recorded into a video, so they can be trimmed.

An old show copied into a widescreen file has bars at its sides; on a 4:3 set the player adds more above and below, and the
picture ends up small in the middle of the screen. Trimming the recorded bars lets it fill the set again.

Cutting into the picture would be worse than leaving a bar, so this only believes bars that are truly black, the same in
samples from all through the film, and about as wide on both sides. Subtitles or a logo in a bar keep it.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from station.library.levels import _nice, _threads

SAMPLES = 14               # frames per file, spread from 6% to 94% of the running time
WIDTH = 480                # frames are shrunk to at most this before looking
BLACK = 34                 # the brightest a bar may get: 16 is black, and old copies have noise in theirs
LIVELY = 40                # a frame averaging less than this is too dark to show where the picture ends
ENOUGH = 5                 # frames that have to be bright enough
AGREE = 0.5                # share of them that must show the same edge: darkness in a scene moves about, a bar doesn't
MIN_TRIM = 0.03            # bars adding up to less of the picture than this aren't worth trimming
MIN_LEFT = 0.4             # and a picture this small a part of its file is something else
LOPSIDED = 0.04            # how much more there may be on one side than the other, as a share of the picture


@dataclass(frozen=True)
class Frame:
    w: int
    h: int
    luma: bytes


def read_frame(source: str, at: float, w: int, h: int, ffmpeg: str = "ffmpeg") -> Frame | None:
    """The brightness of the first keyframe at or after `at` seconds, shrunk to w x h."""
    cmd = _nice() + [ffmpeg, "-hide_banner", "-loglevel", "error", "-skip_frame", "nokey", *_threads(), "-ss", f"{at:.1f}", "-i", source,
                     "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale={w}:{h}:flags=area,format=yuv420p,extractplanes=y", "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    out = subprocess.run(cmd, capture_output=True, timeout=60).stdout
    return Frame(w, h, out) if len(out) == w * h else None


def edges(f: Frame) -> tuple[int, int, int, int] | None:
    """How many black rows and columns there are at the top, bottom, left and right."""
    rows = [i for i in range(f.h) if max(f.luma[i * f.w:(i + 1) * f.w]) > BLACK]
    if not rows:
        return None
    top, bottom = rows[0], rows[-1]
    inside = f.luma[top * f.w:(bottom + 1) * f.w]
    cols = [x for x in range(f.w) if max(inside[x::f.w]) > BLACK]
    return top, f.h - 1 - bottom, cols[0], f.w - 1 - cols[-1]


def _pair(values: list[tuple[int, int]], size: int) -> tuple[int, int]:
    """The bars on two opposite sides, or (0, 0) if they aren't convincing."""
    a, b = min(v[0] for v in values), min(v[1] for v in values)
    slack = max(1, round(size * 0.01))
    agree = sum(v[0] <= a + slack and v[1] <= b + slack for v in values)
    if a + b < size * MIN_TRIM or a + b > size * (1 - MIN_LEFT) or abs(a - b) > size * LOPSIDED or agree < len(values) * AGREE:
        return 0, 0
    return a, b


def find(frames: list[Frame], width: int, height: int) -> tuple[int, int, int, int] | None:
    """The picture inside the bars as (width, height, x, y) in the file's own pixels, or None if there's nothing to trim."""
    bright = [f for f in frames if sum(f.luma) / len(f.luma) >= LIVELY]
    found = [e for e in map(edges, bright) if e]
    if len(found) < ENOUGH:
        return None
    w, h = bright[0].w, bright[0].h
    top, bottom = _pair([(e[0], e[1]) for e in found], h)
    left, right = _pair([(e[2], e[3]) for e in found], w)
    if not (top or bottom or left or right):
        return None
    # Half of the last row can be bar, so one more goes; then to even numbers, which is how video is stored.
    up = lambda n, scale: 2 * round((n + 1) * scale / 2) if n else 0  # noqa: E731
    x, y = up(left, width / w), up(top, height / h)
    cw, ch = width - x - up(right, width / w), height - y - up(bottom, height / h)
    return cw // 2 * 2, ch // 2 * 2, x, y


def measure(source: str, duration_s: float, width: int, height: int, ffmpeg: str = "ffmpeg") -> str | None:
    """What to trim the file to, the way mpv and the database write it ("640x480+160+0"), or None."""
    w = min(WIDTH, width) // 2 * 2
    h = max(2, round(height * w / width / 2) * 2)
    points = [duration_s * (0.06 + 0.88 * i / (SAMPLES - 1)) for i in range(SAMPLES)]
    got = find([f for f in (read_frame(source, at, w, h, ffmpeg) for at in points) if f], width, height)
    return f"{got[0]}x{got[1]}+{got[2]}+{got[3]}" if got else None
