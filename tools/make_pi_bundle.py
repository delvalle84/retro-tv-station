"""Package the station for the Raspberry Pi.

    python tools/make_pi_bundle.py E:/      # writes "E:/RetroTV Setup/retrotv-bundle.tar.gz" + retrotv-install.sh

Run it right before you unplug the library drive from this PC and move it to the Pi. The bundle
carries the program, the station's own media (test card, station ID, ads) and a snapshot of the
database with every file path rewritten for the Pi, so nothing is lost: hidden items, tags,
collections, blocks, series settings and air history all come along.

    E:\\...                 ->  /mnt/retro/...        (the library drive, mounted on the Pi)
    <this project>\\...      ->  /opt/retrotv/...        (where the installer puts the program)

The PC's own copy is untouched. config/station.toml in the bundle is a Pi version of this PC's
config: same station name, channel and schedule rules; Pi paths, composite video and port 80.
"""

from __future__ import annotations

import io
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
import tomllib
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
LIB_MOUNT = "/mnt/retro"
APP_DIR = "/opt/retrotv"
SKIP_DIRS = {".venv", "node_modules", "data", "__pycache__", ".git", ".pytest_cache"}
SKIP_TOP_FILES = {".csv"}  # rename plans/undo files describe Windows paths; they stay on the PC


def pi_config(pc: dict) -> str:
    st, sch = pc.get("station", {}), pc.get("schedule", {})
    q = lambda s: '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'  # noqa: E731
    return f"""# UHF 13 on the Raspberry Pi. Made by tools/make_pi_bundle.py from the PC's config.

data_dir = "data"                 # on the SD card: small, and the library drive stays read-mostly

[station]
name = {q(st.get("name", "UHF 13"))}
channel = {int(st.get("channel", 13))}
tagline = {q(st.get("tagline", ""))}

[library]
paths = ["{LIB_MOUNT}/", "media/commercials", "media/bumpers", "media/shorts"]
ffprobe_path = "ffprobe"
scan_on_start = true

[schedule]
slot_minutes = {int(sch.get("slot_minutes", 30))}
horizon_hours = 168               # a week ahead, so a network outage never empties the schedule
program_cooldown_hours = {int(sch.get("program_cooldown_hours", 72))}
filler_cooldown_minutes = {int(sch.get("filler_cooldown_minutes", 90))}

[playout]
backend = "mpv"
mpv_path = "mpv"
fullscreen = true
drift_tolerance_s = 2.5
# Straight to HDMI with no desktop (a monitor, or the HDMI-to-coax modulator for the CRT).
# - The Pi 4 has two graphics devices (v3d for 3D, vc4 for outputs); mpv must be told the vc4 one.
# - A fixed, modest output mode: at a 4K monitor's native mode the Pi 4 draws ~10 frames/s and
#   video plays at a third of normal speed. 720x480@60 is the CRT's own size (via the HDMI-to-coax
#   converter); --monitoraspect=4:3 tells mpv that screen is 4:3, or 4:3 shows get side bars.
# - Hardware H.264 decoding, and sound out the first HDMI port (the one beside the power socket).
extra_args = ["--vo=gpu", "--gpu-context=drm", "--drm-device=/dev/dri/by-path/platform-gpu-card",
              "--drm-mode=720x480@60", "--monitoraspect=4:3", "--hwdec=v4l2m2m-copy",
              "--audio-device=alsa/hdmi:CARD=vc4hdmi0,DEV=0"]
standby_image = "media/standby.png"

[web]
host = "0.0.0.0"
port = 80                         # so the address is just http://retrotv.local
"""


def to_pi(path: str, lib_root: str) -> str:
    if path.upper().startswith(lib_root.upper()):
        rest = path[len(lib_root):].replace("\\", "/").strip("/")
        return f"{LIB_MOUNT}/{rest}" if rest else LIB_MOUNT
    proj = str(PROJECT)
    if path.lower().startswith(proj.lower()):
        return APP_DIR + path[len(proj):].replace("\\", "/")
    return path


def snapshot_db(lib_root: str, out: Path) -> tuple[int, int]:
    src = sqlite3.connect(PROJECT / "data" / "station.db")
    dst = sqlite3.connect(out)
    src.backup(dst)  # consistent copy even while the station is running
    src.close()
    rows = dst.execute("SELECT id, path, root FROM media").fetchall()
    moved = 0
    for mid, path, root in rows:
        new_path, new_root = to_pi(path, lib_root), to_pi(root, lib_root)
        if (new_path, new_root) != (path, root):
            dst.execute("UPDATE media SET path = ?, root = ? WHERE id = ?", (new_path, new_root, mid))
            moved += 1
    left = dst.execute("SELECT COUNT(*) FROM media WHERE path LIKE '%\\%'").fetchone()[0]
    dst.commit()
    dst.execute("VACUUM")
    dst.close()
    return moved, left


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    drive = Path(argv[0])
    lib_root = os.path.normpath(str(drive))  # "E:/" -> "E:\\", matching how the scanner stored it
    if not lib_root.endswith("\\"):
        lib_root += "\\"
    out_dir = drive / "RetroTV Setup"
    out_dir.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "station.db"
        moved, left = snapshot_db(lib_root, db)
        print(f"database: {moved} file paths rewritten for the Pi, {left} still Windows-style")
        if left:
            print("  (these point outside the library drive and the project; they will show as missing)")
        pc = tomllib.loads((PROJECT / "config" / "station.toml").read_text(encoding="utf-8-sig"))

        bundle = out_dir / "retrotv-bundle.tar.gz"
        partial = bundle.with_suffix(".partial")
        count = 0
        with tarfile.open(partial, "w:gz") as tar:
            for path in sorted(PROJECT.rglob("*")):
                rel = path.relative_to(PROJECT)
                if any(part in SKIP_DIRS for part in rel.parts) or not path.is_file():
                    continue
                if len(rel.parts) == 1 and path.suffix.lower() in SKIP_TOP_FILES:
                    continue
                if rel.as_posix() == "config/station.toml":
                    continue  # replaced by the Pi version below
                info = tar.gettarinfo(str(path), arcname="retrotv/" + rel.as_posix())
                info.mode = 0o755 if path.suffix == ".sh" else 0o644
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with path.open("rb") as f:
                    tar.addfile(info, f)
                count += 1
            for arc, data in (("retrotv/config/station.toml", pi_config(pc).encode()),
                              ("retrotv/data/station.db", db.read_bytes())):
                info = tarfile.TarInfo(arc)
                info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
                tar.addfile(info, io.BytesIO(data))
                count += 1
        partial.replace(bundle)

    shutil.copyfile(PROJECT / "deploy" / "pi" / "install-from-bundle.sh", out_dir / "retrotv-install.sh")
    print(f"bundle: {count} files, {bundle.stat().st_size / 1e6:.0f} MB -> {bundle}")
    print(f"installer: {out_dir / 'retrotv-install.sh'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
