"""Picture adjustments for the CRT: black-and-white, sharpening, contrast, brightness, gamma.

All of them are mpv properties that change live while a program plays, so the dashboard can toggle
them and the TV updates within a second. They're saved to data/picture.json and re-applied whenever
the player (re)starts.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

log = logging.getLogger(__name__)

# name -> (default, min, max). black_and_white is a switch; the rest are numbers.
FIELDS: dict[str, tuple[float, float, float]] = {
    "black_and_white": (0, 0, 1),   # no color signal: removes the color dot pattern on a black-and-white set
    "sharpen": (0.0, 0.0, 1.5),     # mpv's GPU unsharp mask, applied after scaling; 0.5 is noticeable
    "contrast": (0, -30, 30),
    "brightness": (0, -30, 30),
    "gamma": (0, -30, 30),          # lifts or deepens the mid-grays without moving black and white
}
DEFAULTS = {k: (bool(v[0]) if k == "black_and_white" else v[0]) for k, v in FIELDS.items()}


def clean(values: dict) -> dict:
    """Validate a (partial) update; unknown keys raise ValueError, numbers are clamped to range."""
    out = {}
    for k, v in values.items():
        if k not in FIELDS:
            raise ValueError(f"Unknown picture setting {k!r}")
        if k == "black_and_white":
            out[k] = bool(v)
        else:
            _, lo, hi = FIELDS[k]
            out[k] = round(min(hi, max(lo, float(v))), 2)
    return out


def load(path: Path) -> dict:
    try:
        return DEFAULTS | clean(json.loads(path.read_text()))
    except FileNotFoundError:
        return dict(DEFAULTS)
    except (ValueError, OSError) as e:
        log.warning("Ignoring unreadable %s: %s", path, e)
        return dict(DEFAULTS)


def save(path: Path, settings: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, indent=1))
    tmp.replace(path)


def mpv_properties(settings: dict) -> dict:
    return {
        "saturation": -100 if settings["black_and_white"] else 0,
        "sharpen": settings["sharpen"],
        "contrast": settings["contrast"],
        "brightness": settings["brightness"],
        "gamma": settings["gamma"],
    }
