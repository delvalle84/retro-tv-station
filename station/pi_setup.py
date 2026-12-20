"""The parts of install.sh that are easier to get right, and to test, in Python: finding USB drives, the lines that
mount them, and the first station.toml. Uses nothing outside the standard library, because it runs before the
station's own packages are installed.

    python3 -m station.pi_setup drives < lsblk.json      one line per drive: uuid, type, size, label, mount point
    python3 -m station.pi_setup fstab UUID TYPE MOUNT UID GID
    python3 -m station.pi_setup config OUTPUT PORT FOLDER...
"""

from __future__ import annotations

import json
import re
import sys

MIN_SIZE = 1_000_000_000                          # smaller partitions are boot files and recovery areas
# Mounted read-only: the station never writes to a library, and a drive that's only read can't be damaged by
# someone pulling the plug.
OPTIONS = "ro,nofail,noatime,x-systemd.device-timeout=20s"
# fs type -> (what fstab calls it, whether its files need an owner)
FILESYSTEMS = {"ntfs": ("ntfs3", True), "exfat": ("exfat", True), "vfat": ("vfat", True),
               "ext4": ("ext4", False), "ext3": ("ext3", False), "btrfs": ("btrfs", False), "xfs": ("xfs", False)}
SYSTEM_MOUNTS = ("/", "/boot", "/boot/firmware", "[SWAP]")


def _mounts(node: dict) -> list[str]:
    return [m for m in (node.get("mountpoints") or [node.get("mountpoint")]) if m]


def _all(node: dict) -> list[dict]:
    return [node] + [x for c in node.get("children") or [] for x in _all(c)]


def drives(lsblk: dict) -> list[dict]:
    """Partitions that could hold a library, from `lsblk -J -b`. Never the disk the Pi itself runs from."""
    out, taken = [], set()
    for disk in lsblk.get("blockdevices") or []:
        parts = _all(disk)
        if any(m in SYSTEM_MOUNTS for p in parts for m in _mounts(p)):
            continue
        for p in parts:
            if p.get("fstype") not in FILESYSTEMS or not p.get("uuid") or int(p.get("size") or 0) < MIN_SIZE:
                continue
            if not re.fullmatch(r"[0-9A-Za-z-]+", p["uuid"]):
                continue
            mounted = next(iter(_mounts(p)), None)
            name = mounted or mount_point(p.get("label") or "", taken)
            taken.add(name)
            out.append({"uuid": p["uuid"], "fstype": p["fstype"], "size": int(p["size"]), "label": p.get("label") or "",
                        "mount": name, "mounted": bool(mounted)})
    return out


def mount_point(label: str, taken: set[str]) -> str:
    """/mnt/<the drive's name>, made safe for a path and for fstab."""
    base = re.sub(r"[^A-Za-z0-9]+", "-", label).strip("-").lower() or "media"
    name, n = f"/mnt/{base}", 2
    while name in taken:
        name, n = f"/mnt/{base}-{n}", n + 1
    return name


def fstab_line(uuid: str, fstype: str, mount: str, uid: int, gid: int) -> str:
    name, owned = FILESYSTEMS[fstype]
    if not re.fullmatch(r"[0-9A-Za-z-]+", uuid) or not re.fullmatch(r"/mnt/[a-z0-9-]+", mount):
        raise ValueError("unexpected drive name")
    return f"UUID={uuid} {mount} {name} {OPTIONS}{f',uid={uid},gid={gid}' if owned else ''} 0 0"


def config(output: str, port: int, folders: list[str]) -> str:
    paths = ", ".join(json.dumps(p) for p in [*folders, "media"])
    return f"""# The station's settings on this Raspberry Pi. Written by install.sh, which never changes it again.
# The station's name, schedule rules and folders are easier to change on the dashboard's Settings page, and what's
# set there comes first. Everything here: config/station.example.toml. After an edit: sudo systemctl restart retrotv

data_dir = "data"

[station]
name = "UHF 13"
channel = 13
tagline = "Your signal from beyond"

[library]
# "media" is /opt/retrotv/media: put ads in media/commercials and station IDs in media/bumpers.
paths = [{paths}]

[schedule]
horizon_hours = 168               # a week ahead

[playout]
fullscreen = true
# How the TV is connected:
#   "crt"        old TV through a converter box on the Pi's HDMI port
#   "hdmi"       modern TV or monitor, straight from the Pi's HDMI port
#   "composite"  old TV from the Pi 4's own 3.5 mm jack (or a Zero 2's TV pads). This also has to be switched on, so run install.sh again instead
output = "{output}"

[web]
host = "0.0.0.0"                  # any device on your network. There's no login: never open this to the internet
port = {port}
"""


def main(argv: list[str]) -> int:
    match argv:
        case ["drives"]:
            for d in drives(json.load(sys.stdin)):
                size = f"{d['size'] / 1e12:.1f} TB" if d["size"] >= 1e12 else f"{d['size'] / 1e9:.0f} GB"
                label = re.sub(r"[^\x20-\x7e]", "?", d["label"]) or "(no name)"
                print(d["uuid"], d["fstype"], d["mount"].replace(" ", "\\040"), int(d["mounted"]), f"{label}, {size}, {d['fstype']}", sep="\t")
        case ["fstab", uuid, fstype, mount, uid, gid]:
            print(fstab_line(uuid, fstype, mount, int(uid), int(gid)))
        case ["config", output, port, *folders]:
            print(config(output, int(port), folders), end="")
        case _:
            print(__doc__, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
