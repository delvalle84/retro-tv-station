"""Picture and sound adjustments for the CRT: black-and-white, sharpening, contrast, brightness, gamma, white
limit, how widescreen fits the screen, volume levelling, subtitles, and the title card.

All of them are mpv properties that change live while a program plays, so the dashboard can toggle
them and the TV updates within a second. They're saved to data/picture.json and re-applied whenever
the player (re)starts.
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path

from station.playout import subtitles
from station.playout.night import PATTERNS, SHOWS
from station.playout.titlecard import STYLES

log = logging.getLogger(__name__)

# name -> (default, min, max). black_and_white and auto are switches; the rest are numbers.
FIELDS: dict[str, tuple[float, float, float]] = {
    "black_and_white": (0, 0, 1),   # no color signal: removes the color dot pattern on a black-and-white set
    "auto": (0, 0, 1),              # correct each program from its measured levels; the sliders adjust on top
    "sharpen": (0.0, 0.0, 1.5),     # mpv's GPU unsharp mask, at the file's own size; 0.5 is noticeable
    "contrast": (0, -30, 30),
    "brightness": (0, -30, 30),
    "gamma": (0, -30, 30),          # lifts or deepens the mid-grays without moving black and white
    # Brightest the picture may get, in % of full white; 100 = off. Highlights roll off toward it
    # (white_limit.glsl). Full white leaks into the sound on an RF hookup as a raspy buzz.
    "white_limit": (100, 70, 100),
    # Widescreen on a 4:3 set: 0 = the whole picture with bars, 1 = fills the screen with the sides cropped,
    # 0.5 = halfway. A title or series can have its own (media.fill_screen, series.fill_screen).
    "fill": (0.0, 0.0, 1.0),
    "trim_bars": (1, 0, 1),         # cut off black bars that were recorded into the video (library/bars.py)
    # How much smaller the picture is drawn, in %, for a set that hides the edges (overscan). Split over both sides.
    "margin": (0, 0, 10),
    "leveller": (0, 0, 2),          # evens out the volume between programs and ads: 0 = off, 1 = normal, 2 = loud
    "title_card": (0, 0, 1),        # show what's on, and what's next, as a program starts (titlecard.py)
    # A full screen of the next few programs, in place of stand-by, during breaks: 0 = never, 1 = most of the time, 2 = always.
    "coming_up": (0, 0, 2),
    "subtitle_size": (100, 70, 160),   # % of normal
    "subtitle_height": (6, 0, 40),     # how far up from the bottom, in % of the screen
    "night_sound": (0, 0, 1),       # a quiet tone with the test pattern, and a hiss with the static, while off the air
}
# The first is the default.
CHOICES = {"title_card_style": tuple(STYLES), "night_show": SHOWS, "night_pattern": tuple(PATTERNS),
           "subtitle_style": tuple(subtitles.STYLES)}
FILLS = (0.0, 0.5, 1.0)

# FFmpeg's dynaudnorm follows the level over a few seconds (f = step in ms, g = how many steps it looks across), so
# a quiet film comes up and a blaring ad comes down without pumping. m caps the boost, so silence and film hiss
# aren't blown up; t leaves near-silence alone. Stereo first: otherwise 5.1 is levelled before its dialogue is
# mixed in. Tried on 40 titles from a real library; see docs/ARCHITECTURE.md.
LEVELLERS = {
    0: "",
    1: "lavfi=[aformat=channel_layouts=stereo,dynaudnorm=f=500:g=31:p=0.71:m=6:r=0.12:t=0.01]",
    2: "lavfi=[aformat=channel_layouts=stereo,dynaudnorm=f=300:g=15:p=0.71:m=15:r=0.16:t=0.005]",
}
SWITCHES = ("black_and_white", "auto", "title_card", "night_sound", "trim_bars")
DEFAULTS = {k: (bool(v[0]) if k in SWITCHES else v[0]) for k, v in FIELDS.items()} | {k: v[0] for k, v in CHOICES.items()}

# Automatic adjustment. It aims every program at the same picture, but only part of the way
# (STRENGTH), so a film that is dark on purpose stays darker than a bright sitcom.
TARGET_WHITE = 0.96   # leave a little headroom: a CRT blooms on full white
TARGET_MID = 0.42     # where the average brightness should land, 0 = black, 1 = white
STRENGTH = 0.75       # share of the black/white correction applied
GAMMA_STRENGTH = 0.5  # share of the mid-gray correction applied
LIMITS = {"contrast": (-15, 45),"brightness": (-15, 15), "gamma": (-20, 20)}


def clean(values: dict) -> dict:
    """Validate a (partial) update; unknown keys raise ValueError, numbers are clamped to range."""
    out = {}
    for k, v in values.items():
        if k in CHOICES:
            if v not in CHOICES[k]:
                raise ValueError(f"{k} must be one of {', '.join(CHOICES[k])}")
            out[k] = v
            continue
        if k not in FIELDS:
            raise ValueError(f"Unknown picture setting {k!r}")
        if k in SWITCHES:
            out[k] = bool(v)
        else:
            _, lo, hi = FIELDS[k]
            out[k] = round(min(hi, max(lo, float(v))), 2)
            if k == "fill":
                out[k] = clean_fill(out[k])
            elif k in ("leveller", "coming_up"):
                out[k] = round(out[k])
    return out


def clean_fill(v: float) -> float:
    return min(FILLS, key=lambda f: abs(f - float(v)))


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


def _clamp(v: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, v))


def auto_adjust(lo: float | None, hi: float | None, avg: float | None, height: int | None,
                width: int | None = None) -> dict:
    """The correction for one program, in the same units as the sliders.

    mpv computes out = c * x + b on the picture (0 = black, 1 = white), with contrast = (c - 1) * 100
    and brightness = b * 100, then raises the result to 1 / 8**(gamma / 100). So stretching the
    measured darkest/brightest parts to black/white is a contrast and a brightness, and moving the
    average to TARGET_MID is a gamma.
    """
    out = {"contrast": 0, "brightness": 0, "gamma": 0, "sharpen_scale": sharpen_scale(height, width)}
    if lo is None or hi is None or avg is None:
        return out
    lo_n, hi_n, avg_n = ((min(235.0, max(16.0, v)) - 16) / 219 for v in (lo, hi, avg))
    if hi_n - lo_n < 0.2:   # a nearly flat picture (title cards, a test pattern): leave it alone
        return out
    c = TARGET_WHITE / (hi_n - lo_n)
    c = 1 + (c - 1) * STRENGTH
    b = -lo_n * c * STRENGTH
    contrast = _clamp((c - 1) * 100, *LIMITS["contrast"])
    brightness = _clamp(b * 100, *LIMITS["brightness"])
    c, b = 1 + contrast / 100, brightness / 100

    gamma = 0.0
    mid = c * avg_n + b
    if 0.03 < mid < 0.97:
        g = math.log(math.log(mid) / math.log(TARGET_MID)) / math.log(8) * 100
        gamma = _clamp(g * GAMMA_STRENGTH, *LIMITS["gamma"])
    out.update(contrast=round(contrast), brightness=round(brightness), gamma=round(gamma))
    return out


def sharpen_scale(height: int | None, width: int | None = None) -> float:
    """Sharp HD sources need less sharpening on the CRT than soft SD ones. Full HD gets none, even without Auto: it's
    lost when the frame is shrunk for the tube, and a Pi 4 needs 27 ms a frame for it, which made films stutter."""
    if (height or 0) > 720 or (width or 0) > 1280:
        return 0.0
    return 1.0 if not height or height <= 576 else 0.6


def mpv_properties(settings: dict, auto: dict | None = None, fill: float | None = None, bars: str | None = None) -> dict:
    """mpv properties for the settings. With Auto on, `auto` (from auto_adjust) is added to the
    sliders, which then act as a fine-tune for the TV itself. `fill` is the program's own, if it has one."""
    a = auto if settings.get("auto") and auto else {"contrast": 0, "brightness": 0, "gamma": 0, "sharpen_scale": 1.0}
    sharpen_by = 0.0 if auto and auto["sharpen_scale"] == 0 else a["sharpen_scale"]
    return {
        "saturation": -100 if settings["black_and_white"] else 0,
        "sharpen": round(settings["sharpen"] * sharpen_by, 2),
        "contrast": round(_clamp(settings["contrast"] + a["contrast"], -100, 100)),
        "brightness": round(_clamp(settings["brightness"] + a["brightness"], -100, 100)),
        "gamma": round(_clamp(settings["gamma"] + a["gamma"], -100, 100)),
        "panscan": settings["fill"] if fill is None else fill,
        "video-crop": bars if bars and settings["trim_bars"] else "",
        **{f"video-margin-ratio-{side}": settings["margin"] / 200 for side in ("left", "right", "top", "bottom")},
        **subtitles.mpv_properties(settings["subtitle_style"], settings["subtitle_size"], settings["subtitle_height"], settings["white_limit"]),
        # Not mpv properties: the player turns them into a shader and an audio filter (see MpvPlayer.apply_picture).
        "white_limit": round(settings["white_limit"]),
        "leveller": settings["leveller"],
    }


# Where luma 255 lands, above white, in a limited-range file. mpv passes it on, and VHS or camcorder copies often reach it.
SUPER_WHITE = (255 - 16) / 219


def light_properties(properties: dict) -> dict:
    """The same picture for a Zero 2, whose graphics processor is too small for extra drawing passes: no sharpening, and
    the white limit done with contrast (and, for lifted blacks, brightness) instead of a shader. Contrast lowers the whole
    picture in step rather than only rolling off the highlights, so it leaves room for super-white as well, and keeps
    the buzz out of the sound just as well. A picture that is already dim enough is left alone."""
    out = properties | {"sharpen": 0.0}
    if properties.get("white_limit", 100) >= 100:
        return out
    out["white_limit"] = 100
    # mpv raises the picture to 1 / 8**(gamma / 100) last, so undo that to find the limit before it.
    white = (properties["white_limit"] / 100) ** (8 ** (properties["gamma"] / 100))
    c, b = 1 + properties["contrast"] / 100, properties["brightness"] / 100
    if b > 0 and (white - b) / SUPER_WHITE < c / 2:
        # Raised blacks leave little room under the limit: give some brightness back before more than half the
        # contrast goes, or the picture would flatten to grey.
        out["brightness"] = math.floor(max(0.0, white - c / 2 * SUPER_WHITE) * 100 + 1e-9)
        b = out["brightness"] / 100
    room = (white - b) / SUPER_WHITE
    if c > room:
        out["contrast"] = math.floor(_clamp((room - 1) * 100, -100, 100) + 1e-9)
    return out
