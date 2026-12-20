"""mpv's options for a Raspberry Pi drawing straight to the TV, with no desktop.

station.toml only says what the Pi is plugged into (playout.output); everything that differs between a Pi 4 and a
Pi 5, or from one boot to the next, is looked up here each time the player starts:

  crt        an old TV through a converter box (HDMI to coax, or HDMI to composite) on the Pi's HDMI port
  hdmi       a modern TV or monitor, straight from the Pi's HDMI port
  composite  an old TV from the Pi's own composite output (Pi 4: the 3.5 mm jack, which switches HDMI off;
             Zero 2: the TV pads, which carry no sound, so that comes from a USB sound adapter)

A Zero 2 W (experimental) has a Pi 3's chip, with a small graphics processor and 512 MB of memory, so the player is
also told to take every shortcut it has. See is_light().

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


# Cheaper scaling, no dithering, and buffers that fit in 512 MB (mpv's own are 150 and 50). Every option here is in
# mpv 0.35, the version in Raspberry Pi OS Bookworm: mpv doesn't start at all with one it doesn't know. 0.37 turned
# correct-, linear-downscaling and sigmoid-upscaling on, so all three are switched off here.
LIGHT_ARGS = ("--scale=bilinear", "--dscale=bilinear", "--correct-downscaling=no", "--linear-downscaling=no", "--sigmoid-upscaling=no",
              "--dither-depth=no", "--vd-lavc-skiploopfilter=nonref",
              "--demuxer-max-bytes=24MiB", "--demuxer-max-back-bytes=4MiB")


def is_light(root: Path = Path("/")) -> bool:
    """Is this a Zero 2, which needs the lighter picture?"""
    return pi_generation(root) == 3


def _usb_sound(root: Path) -> str | None:
    """The name of a USB sound adapter, if one is plugged in."""
    for d in sorted((root / "proc/asound").glob("card[0-9]*"), key=lambda d: int(d.name[4:]) if d.name[4:].isdigit() else 0):
        # pcmNp is a playback device: a webcam's microphone is USB sound too, but has only pcmNc.
        if (d / "usbid").exists() and any(d.glob("pcm*p")) and _read(d / "id"):
            return _read(d / "id")
    return None


def pi_generation(root: Path = Path("/")) -> int | None:
    """4 for a Pi 4, 400 or Compute Module 4 (or 4S); 5 for a Pi 5, 500 or Compute Module 5; 3 for a Zero 2, which has a
    Pi 3's chip; None for anything else."""
    if re.search(r"Raspberry Pi Zero 2\b", _read(root / "proc/device-tree/model")):
        return 3
    m = re.search(r"Raspberry Pi (?:Compute Module )?([45])(?:00|S)?\b", _read(root / "proc/device-tree/model"))
    return int(m[1]) if m else None


def _mode(output: str, generation: int | None, modes: tuple[str, ...]) -> str | None:
    """The size to draw at, or None to leave it to the screen. Only ever one the screen says it has."""
    if output == "composite":
        return None                                  # the kernel already picked NTSC or PAL
    if output == "hdmi":
        # A Pi 4 can't draw smoothly at a 4K screen's own size, and the screen scales up better than it can.
        wanted = ("1280x720", "1920x1080") if generation in (3, 4) else ("1920x1080", "1280x720")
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
    # A Pi 4 and a Zero 2 decode H.264 in hardware. A Pi 5 doesn't, and its processor is fast enough not to need it.
    args.append("--hwdec=v4l2m2m-copy" if generation in (3, 4) else "--hwdec=no")
    if generation == 3:
        args += LIGHT_ARGS
    if not found:
        log.warning("No %s output found on this machine; leaving the choice of screen to mpv", output)
        return args

    c = next((c for c in found if c.connected), found[0])
    args += [f"--drm-device=/dev/dri/{c.card}", f"--drm-connector={c.name}"]
    mode = _mode(output, generation, c.modes)
    if mode:
        args.append(f"--drm-mode={mode}" + ("@60" if mode in ("720x480", "640x480") else ""))

    if output == "composite" and generation == 3:
        # There may be a "Headphones" here too, but on a Zero 2 it isn't wired to anything.
        usb = _usb_sound(root)
        if usb:
            args.append(f"--audio-device=alsa/plughw:CARD={usb},DEV=0")
        else:
            log.warning("No USB sound adapter found: a Zero 2 has no sound of its own over composite")
        return args
    if output == "composite":
        card, device = "Headphones", "plughw"        # the jack's sound; a Pi 5 has none, so mpv picks (USB, say)
    else:
        card, device = f"vc4hdmi{int(c.name.rsplit('-', 1)[1]) - 1}", "hdmi"
        if generation == 3:
            card = "vc4hdmi"                         # one port, so it isn't numbered
    if (root / "proc/asound" / card).exists():
        args.append(f"--audio-device=alsa/{device}:CARD={card},DEV=0")
    return args
