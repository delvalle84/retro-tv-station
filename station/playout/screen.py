"""mpv's options for a Raspberry Pi drawing straight to the TV, with no desktop.

station.toml only says what the Pi is plugged into (playout.output); everything that differs between a Pi 4 and a
Pi 5, or from one boot to the next, is looked up here each time the player starts:

  crt        an old TV through a converter box (HDMI to coax, or HDMI to composite) on the Pi's HDMI port
  hdmi       a modern TV or monitor, straight from the Pi's HDMI port
  composite  an old TV from the Pi's own composite output (Pi 4: the 3.5 mm jack, which switches HDMI off)

Anything in playout.extra_args comes after these and wins.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

OUTPUTS = ("hdmi", "crt", "composite")
CRT_MODES = ("720x480", "720x576", "640x480")     # what a converter passes on line for line: NTSC, PAL, and a fallback


@dataclass(frozen=True)
class Connector:
    card: str            # card1
    name: str            # HDMI-A-1
    connected: bool
    modes: tuple[str, ...]


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace").strip("\x00\n ")
    except OSError:
        return ""


def connectors(root: Path = Path("/")) -> list[Connector]:
    """Every video output the kernel knows about. The cards are numbered differently on a Pi 4 and a Pi 5, and not
    always the same from one boot to the next, and one of them only does 3D and has no outputs at all."""
    out = []
    for d in sorted((root / "sys/class/drm").glob("card*-*")):
        m = re.match(r"(card\d+)-(.+)$", d.name)
        if m:
            out.append(Connector(m[1], m[2], _read(d / "status") == "connected", tuple(_read(d / "modes").split())))
    return out


def pi_generation(root: Path = Path("/")) -> int | None:
    """4 for a Pi 4, 400 or Compute Module 4; 5 for a Pi 5, 500 or Compute Module 5; None for anything else."""
    m = re.search(r"Raspberry Pi (?:Compute Module )?([45])(?:00)?\b", _read(root / "proc/device-tree/model"))
    return int(m[1]) if m else None


def _mode(output: str, generation: int | None, modes: tuple[str, ...]) -> str | None:
    """The size to draw at, or None to leave it to the screen. Only ever one the screen says it has."""
    if output == "composite":
        return None                                  # the kernel already picked NTSC or PAL
    if output == "hdmi":
        # A Pi 4 can't draw smoothly at a 4K screen's own size, and the screen scales up better than it can.
        wanted = ("1280x720", "1920x1080") if generation == 4 else ("1920x1080", "1280x720")
    else:
        wanted = CRT_MODES
    return next((m for m in wanted if m in modes), None)


def mpv_args(output: str, root: Path = Path("/")) -> list[str]:
    kind = "Composite" if output == "composite" else "HDMI-A"
    found = [c for c in connectors(root) if c.name.startswith(kind)]
    args = ["--vo=gpu", "--gpu-context=drm"]
    if output in ("crt", "composite"):
        args.append("--monitoraspect=4:3")           # 720x480 isn't 4:3 by its own count, but the tube is
    generation = pi_generation(root)
    # A Pi 4 decodes H.264 in hardware. A Pi 5 doesn't, and its processor is fast enough not to need it.
    args.append("--hwdec=v4l2m2m-copy" if generation == 4 else "--hwdec=no")
    if not found:
        log.warning("No %s output found on this machine; leaving the choice of screen to mpv", output)
        return args

    c = next((c for c in found if c.connected), found[0])
    args += [f"--drm-device=/dev/dri/{c.card}", f"--drm-connector={c.name}"]
    mode = _mode(output, generation, c.modes)
    if mode:
        args.append(f"--drm-mode={mode}" + ("@60" if mode in ("720x480", "640x480") else ""))

    if output == "composite":
        card, device = "Headphones", "plughw"        # the jack's sound; a Pi 5 has none, so mpv picks (USB, say)
    else:
        card, device = f"vc4hdmi{int(c.name.rsplit('-', 1)[1]) - 1}", "hdmi"
    if (root / "proc/asound" / card).exists():
        args.append(f"--audio-device=alsa/{device}:CARD={card},DEV=0")
    return args
