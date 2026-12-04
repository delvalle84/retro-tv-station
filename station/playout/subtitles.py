"""How film subtitles look on the TV: a style, a size and a height, as mpv properties.

An old set is hard on small text. The signal blurs thin outlines and fills the gaps between letters, full white
glows, and the tube hides the edges. So the letters are open, a little below full white, and long lines wrap early.
"""

from __future__ import annotations

from pathlib import Path

from station.playout.titlecard import GOTHIC_HEAVY, SANS, SERIF

SAMPLE = Path(__file__).with_name("subtitle_sample.srt")
SAMPLE_S = 12.0
WHITE = 0.9
SIDE_MARGIN = 105          # of a screen 720 high. Wraps lines before the edges a tube hides.

_OUTLINE = {"sub-border-style": "outline-and-shadow", "sub-border-color": "#FF000000", "sub-back-color": "#FF000000",
            "sub-bold": False, "sub-italic": False}
# "scale" makes the styles about equally large at the same size setting. The first style is the default.
STYLES: dict[str, dict] = {
    "outline": _OUTLINE | {"sub-font": SANS, "scale": 1.2, "sub-spacing": 1.75, "sub-border-size": 2.5, "sub-shadow-offset": 0},
    "shadow": _OUTLINE | {"sub-font": GOTHIC_HEAVY, "scale": 1.2, "sub-spacing": 1, "sub-border-size": 0.8, "sub-shadow-offset": 3},
    "film": _OUTLINE | {"sub-font": SERIF, "scale": 1.3, "sub-spacing": 1.25, "sub-border-size": 1.6, "sub-shadow-offset": 0,
                        "sub-bold": True, "sub-italic": True},
    # Not mpv's "background-box": on the Pi that one lands beside the text when a wide film fills the screen.
    "band": _OUTLINE | {"sub-font": SANS, "scale": 1.2, "sub-spacing": 1.75, "sub-border-size": 4, "sub-shadow-offset": 0,
                        "sub-border-style": "opaque-box", "sub-border-color": "#D0000000", "sub-back-color": "#00000000"},
}


def mpv_properties(style: str, size: float, height: float, white_limit: float = 100) -> dict:
    """`size` is in % of normal, `height` how far up from the bottom, in % of the screen."""
    s = dict(STYLES[style])
    grey = round(255 * min(WHITE, white_limit / 100))
    return {"sub-scale": round(s.pop("scale") * size / 100, 3), "sub-pos": round(100 - height), "sub-margin-x": SIDE_MARGIN,
            "sub-color": f"#FF{grey:02X}{grey:02X}{grey:02X}", **s}
