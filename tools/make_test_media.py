"""Generate a fake station library with FFmpeg so you can test without real media.

Programs use FFmpeg's `testsrc` pattern, which burns a running seconds counter into the picture,
so you can check that tuning in mid-program lands at the right offset.

    python tools/make_test_media.py            # writes ./media
    python tools/make_test_media.py --quick    # shorter programs, generates in seconds
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (folder, title, minutes, video source, audio tone Hz)
LIBRARY = [
    ("programs", "Orbital Frontier - Episode 1",      22.5, "testsrc=size=640x480:rate=30,hue=h=0",   220),
    ("programs", "Orbital Frontier - Episode 2",      23.0, "testsrc=size=640x480:rate=30,hue=h=0",   220),
    ("programs", "Orbital Frontier - Episode 3",      22.0, "testsrc=size=640x480:rate=30,hue=h=0",   220),
    ("series/Space Cadets", "Space Cadets - S01E01 - Launch Day",   11.0, "testsrc=size=640x480:rate=30,hue=h=120", 349),
    ("series/Space Cadets", "Space Cadets - S01E02 - Moon Picnic",  11.0, "testsrc=size=640x480:rate=30,hue=h=120", 349),
    ("series/Space Cadets", "Space Cadets - S01E03 - Comet Chase",  11.0, "testsrc=size=640x480:rate=30,hue=h=120", 349),
    ("programs", "The Midnight Laboratory (1972)",    26.0, "testsrc=size=640x480:rate=30,hue=h=90",  247),
    ("programs", "Signals From Andromeda",            48.0, "testsrc=size=640x480:rate=30,hue=h=180", 262),
    ("programs", "Public Access Hour",                19.0, "testsrc=size=640x480:rate=30,hue=s=0",   294),
    ("programs", "Weather Satellite Report",          11.0, "testsrc=size=640x480:rate=30,hue=h=270", 330),
    ("programs", "Late Show Theater - Feature",       84.0, "testsrc=size=640x480:rate=30,hue=h=45",  196),
    ("shorts",   "Space Age Etiquette",                3.5, "testsrc2=size=640x480:rate=30",          392),
    ("shorts",   "How Television Works",               6.0, "testsrc2=size=640x480:rate=30",          440),
    ("commercials", "Moon Cola",                       0.5, "smptebars=size=640x480:rate=30",         523),
    ("commercials", "Hyperion Motors",                 1.0, "smptehdbars=size=640x480:rate=30",       587),
    ("commercials", "Atomic Kitchen Range",            0.5, "rgbtestsrc=size=640x480:rate=30",        659),
    ("commercials", "Telstar Long Distance",           0.25, "smptebars=size=640x480:rate=30",        698),
    ("commercials", "Galaxy Toys",                     0.5, "pal75bars=size=640x480:rate=30",         784),
    ("commercials", "Mercury Insurance Group",         1.0, "pal100bars=size=640x480:rate=30",        880),
    ("bumpers",  "UHF 13 Station Identification",      0.15, "smptebars=size=640x480:rate=30",        1000),
    ("bumpers",  "UHF 13 Channel Ident",               0.1, "rgbtestsrc=size=640x480:rate=30",        1200),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "media")
    ap.add_argument("--quick", action="store_true", help="programs capped at 4 minutes")
    ap.add_argument("--force", action="store_true", help="overwrite existing files")
    args = ap.parse_args()

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        print("ffmpeg not found on PATH. Install FFmpeg first (see README).", file=sys.stderr)
        return 2

    for folder, title, minutes, video, tone in LIBRARY:
        if args.quick and (folder == "programs" or folder.startswith("series")):
            minutes = min(minutes, 4.0)
        out = args.out / folder / f"{title}.mp4"
        if out.exists() and not args.force:
            print(f"  exists  {out.relative_to(args.out)}")
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        seconds = round(minutes * 60, 2)
        print(f"  making  {out.relative_to(args.out)}  ({seconds:.0f}s)")
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"{video},format=yuv420p",
            "-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate=48000",
            "-t", str(seconds),
            "-af", "volume=0.06",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-g", "60", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k",
            "-movflags", "+faststart",
            str(out),
        ]
        result = subprocess.run(cmd)
        if result.returncode != 0:
            print(f"  ! ffmpeg failed for {title}", file=sys.stderr)
            return 1
    print(f"Done. Library at {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
