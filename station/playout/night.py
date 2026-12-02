"""What the TV shows while the station is off the air: a goodnight card, then a test pattern, static or nothing, and a card
before the first program.

Cards and patterns are drawn like the title cards (titlecard.py), in the station's own name. A still picture can mark an old
tube, so a pattern is never drawn at full brightness, drifts a few pixels a minute, and by default goes dark after half an hour.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Callable

from station.playout import titlecard as tc
from station.playout.titlecard import BOTTOM, GOTHIC, GOTHIC_HEAVY, H, HEAVY, LEFT, LOGO, RIGHT, SANS, SERIF, W, Pen

CARD_S = 30.0                    # the goodnight card, and the good morning one
PATTERN_S = 30 * 60.0            # how long the pattern stays before the screen goes dark
SHOWS = ("pattern_dark", "pattern", "static", "dark")
DRIFT = 10                       # pixels
CX, CY = W / 2, H / 2
LIGHT, DARK = 0.8, 0.05

# Made by mpv itself. Static is drawn small and scaled up, so it's coarse like the real thing and costs the Pi little.
_STATIC = "color=c=0x6a6a6a:s=360x270:r=30,format=yuv420p,noise=c0s=100:c0f=t"
_BLACK = "color=c=black:s=64x48:r=5"


def phase(start: float, end: float, now: float, show: str, opening: bool = True, closing: bool = True) -> str:
    """goodnight | pattern | static | dark | morning. `opening` and `closing` say whether the cards belong here: not when a
    film signs the station off or on, or when the night was only interrupted."""
    if opening and now < start + CARD_S:
        return "goodnight"
    if closing and now >= end - CARD_S:
        return "morning"
    if show == "pattern_dark":
        return "pattern" if now < start + CARD_S + PATTERN_S else "dark"
    return show


def source(phase: str, sound: bool) -> str:
    """What the player should play for a phase. Cards and patterns are drawn over black: always a live picture, so there's
    something to draw them on."""
    if phase == "static":
        return f"av://lavfi:{_STATIC}[out0];anoisesrc=c=pink:a=0.04[out1]" if sound else f"av://lavfi:{_STATIC}"
    if phase == "pattern" and sound:
        return f"av://lavfi:{_BLACK}[out0];sine=frequency=1000,volume=0.1[out1]"
    return f"av://lavfi:{_BLACK}"


# ---- cards ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Notice:
    over: str                    # Wednesday night on UHF 13
    headline: str
    lines: tuple[str, ...]
    brand: str
    channel: int


def _hour(ts: float) -> str:
    return f"{tc._clock(ts)} {'AM' if time.localtime(ts).tm_hour < 12 else 'PM'}"


def goodnight(now: float, back: float, first: str | None, name: str, channel: int) -> Notice:
    brand = tc._brand(name)
    return Notice(f"{tc._when(now)} on {brand} {channel}", "Good Night",
                  ("This concludes our broadcast day.", f"We return at {_hour(back)}" + (f" with {first}" if first else "")), brand, channel)


def morning(back: float, first: str | None, name: str, channel: int) -> Notice:
    brand, t = tc._brand(name), time.localtime(back)
    greeting = "Good Morning" if t.tm_hour < 12 else "Good Afternoon" if t.tm_hour < 17 else "Good Evening"
    return Notice(f"{time.strftime('%A', t)} on {brand} {channel}", greeting,
                  ("We now begin our broadcast day.", f"First, at {_hour(back)}: {first}" if first else ""), brand, channel)


def _feature(p: Pen, n: Notice) -> None:
    p.box(0, 0, W, H, 0.06)
    tc._frame(p, 88, 130, 784, 460)
    p.text(CX, 208, n.over.upper(), 30, SERIF, 0.82, an=5, tags="\\b1", spacing=3, room=680)
    p.text(CX, 322, n.headline, 124, SERIF, an=5, tags="\\b1\\i1", room=700)
    p.box(CX - 150, 408, 130, 2, 0.82)
    p.box(CX + 20, 408, 130, 2, 0.82)
    p.shape(CX - 9, 400, "m 9 0 l 18 9 9 18 0 9", 0.82)
    for i, s in enumerate(n.lines):
        p.text(CX, 460 + 52 * i, s, 38, SERIF, 0.9, an=5, tags="\\b1\\i1", room=700)


def _lower_third(p: Pen, n: Notice) -> None:
    p.box(0, 0, W, H, 0.07)
    p.text(LEFT, 96, n.brand, 76, LOGO, tags="\\i1", room=420)
    x = LEFT + min(tc.text_width(n.brand, 76, LOGO), 420) + 18
    p.box(x, 98, 92, 74, 0.95)
    p.text(x + 46, 135, str(n.channel), 68, HEAVY, 0.07, an=5)
    p.text(LEFT, 300, n.headline, 132, HEAVY, room=RIGHT - LEFT)
    p.box(LEFT, 458, RIGHT - LEFT, 3, 0.5)
    for i, s in enumerate(n.lines):
        p.text(LEFT, 490 + 54 * i, s, 42, SANS, 0.9 if i == 0 else 0.72, room=RIGHT - LEFT)


def _listing(p: Pen, n: Notice) -> None:
    paper, ink = min(0.62, p.white), 0.05
    p.box(0, 0, W, H, paper)
    p.box(LEFT, 110, RIGHT - LEFT, 70, ink)
    p.text(LEFT + 20, 121, n.over.upper(), 44, GOTHIC_HEAVY, paper, spacing=1, room=RIGHT - LEFT - 40)
    p.text(LEFT, 250, n.headline.upper(), 124, GOTHIC_HEAVY, ink, room=RIGHT - LEFT)
    p.box(LEFT, 412, RIGHT - LEFT, 3, ink)
    for i, s in enumerate(n.lines):
        p.text(LEFT, 446 + 56 * i, s, 42, GOTHIC_HEAVY if i else GOTHIC, ink, room=RIGHT - LEFT)


def _pattern(p: Pen, n: Notice) -> None:
    p.box(0, 0, W, H, 0.3)
    for i in range(1, 12):
        p.box(80 * i - 1, 0, 2, H, 0.46)
    for i in range(1, 9):
        p.box(0, 80 * i - 1, W, 2, 0.46)
    tc._bullseye(p, CX, 150, n.channel, LIGHT, 0.07)
    p.box(LEFT, 250, RIGHT - LEFT, 360, 0.07)
    p.box(LEFT, 250, RIGHT - LEFT, 4, LIGHT)
    p.box(LEFT, 606, RIGHT - LEFT, 4, LIGHT)
    p.text(CX, 300, n.over.upper(), 31, GOTHIC, LIGHT, an=5, spacing=3, room=RIGHT - LEFT - 60)
    p.text(CX, 394, n.headline.upper(), 108, GOTHIC_HEAVY, an=5, room=RIGHT - LEFT - 60)
    for i, s in enumerate(n.lines):
        p.text(CX, 492 + 50 * i, s.upper(), 33, GOTHIC, LIGHT, an=5, spacing=1, room=RIGHT - LEFT - 60)


CARDS: dict[str, Callable[[Pen, Notice], None]] = {"feature": _feature, "lower_third": _lower_third, "listing": _listing, "pattern": _pattern}


def draw_card(style: str, n: Notice, white_limit: float = 100, fade: float = 1.0) -> str:
    pen = Pen(white_limit / 100, fade)
    CARDS.get(style, _feature)(pen, n)
    return "\n".join(pen.events)


# ---- test patterns ----------------------------------------------------------------------------------


class _Plotter(Pen):
    """A pen for geometry. Everything can be moved together, and clipped to a circle."""

    def __init__(self, white: float, fade: float, dx: float, dy: float):
        super().__init__(white, fade)
        self.dx, self.dy = dx, dy
        self.clip = ""

    def shape(self, x: float, y: float, path: str, level: float, opacity: float = 1.0) -> None:
        super().shape(x + self.dx, y + self.dy, path, level, opacity)
        if self.clip:
            self.events[-1] = "{" + self.clip + self.events[-1][1:]

    def _text(self, x, y, s, size, font, level, an, tags) -> str:
        return super()._text(x + self.dx, y + self.dy, s, size, font, level, an, tags)

    def paper(self, level: float) -> None:
        self.box(-2 * DRIFT, -2 * DRIFT, W + 4 * DRIFT, H + 4 * DRIFT, level)

    def poly(self, points, level: float) -> None:
        self.shape(0, 0, "m " + " l ".join(f"{x:.1f} {y:.1f}" for x, y in points), level)

    def line(self, x1, y1, x2, y2, t1: float, level: float, t2: float | None = None) -> None:
        d = math.hypot(x2 - x1, y2 - y1)
        nx, ny = (y1 - y2) / d / 2, (x2 - x1) / d / 2
        t2 = t1 if t2 is None else t2
        self.poly([(x1 + nx * t1, y1 + ny * t1), (x2 + nx * t2, y2 + ny * t2), (x2 - nx * t2, y2 - ny * t2), (x1 - nx * t1, y1 - ny * t1)], level)

    def arc(self, cx, cy, r, t, level, a0, a1) -> None:
        n = max(8, int((a1 - a0) / 3))
        at = lambda rr, i: (cx + rr * math.cos(math.radians(a0 + (a1 - a0) * i / n)), cy + rr * math.sin(math.radians(a0 + (a1 - a0) * i / n)))  # noqa: E731
        self.poly([at(r, i) for i in range(n + 1)] + [at(r - t, i) for i in range(n, -1, -1)], level)

    def inside(self, cx, cy, r) -> None:
        cx, cy, k = cx + self.dx, cy + self.dy, r * 0.5523
        f = lambda *v: " ".join(str(round(x)) for x in v)  # noqa: E731
        self.clip = (f"\\clip(m {f(cx, cy - r)} b {f(cx + k, cy - r, cx + r, cy - k, cx + r, cy)} b {f(cx + r, cy + k, cx + k, cy + r, cx, cy + r)} "
                     f"b {f(cx - k, cy + r, cx - r, cy + k, cx - r, cy)} b {f(cx - r, cy - k, cx - k, cy - r, cx, cy - r)})")

    def target(self, x, y, r) -> None:
        for size, level in ((1, DARK), (1 - 4 / r, LIGHT), (0.72, DARK), (0.72 - 4 / r, LIGHT), (0.44, DARK), (0.44 - 4 / r, LIGHT), (0.16, DARK)):
            self.circle(x, y, r * size, level)
        self.box(x - r, y - 1.5, 2 * r, 3, DARK)
        self.box(x - 1.5, y - r, 3, 2 * r, DARK)


def _grid(p: _Plotter, thick: float) -> None:
    for i in range(W // 60 + 1):
        p.box(i * 60 - thick / 2, -2 * DRIFT, thick, H + 4 * DRIFT, LIGHT)
    for i in range(H // 60 + 1):
        p.box(-2 * DRIFT, i * 60 - thick / 2, W + 4 * DRIFT, thick, LIGHT)


def _name(p: _Plotter, x: float, y: float, s: str, size: float, room: float) -> None:
    """The station's name, as small as it has to be."""
    p.text(x, y, s, max(24, min(size, size * room / tc.text_width(s, size, HEAVY))), HEAVY, LIGHT, an=5, room=room)


def transmitter(p: _Plotter, brand: str, channel: int) -> None:
    """A mast at night on a sunburst."""
    p.paper(0.36)
    for i in range(24):
        a, b = math.radians(i * 15), math.radians(i * 15 + 7.5)
        p.poly([(CX, CY), (CX + 700 * math.cos(a), CY + 700 * math.sin(a)), (CX + 700 * math.cos(b), CY + 700 * math.sin(b))], 0.58)
    for x in (104, W - 104):
        for y in (104, H - 104):
            p.target(x, y, 66)
    for r, level in ((316, DARK), (308, LIGHT), (262, DARK), (256, 0.2)):
        p.circle(CX, CY, r, level)
    for i in range(72):
        a, long = math.radians(i * 5), i % 6 == 0
        r0, r1 = (264, 300) if long else (268, 284)
        p.line(CX + r0 * math.cos(a), CY + r0 * math.sin(a), CX + r1 * math.cos(a), CY + r1 * math.sin(a), 6 if long else 3, DARK)
    rng = random.Random(8)
    for _ in range(80):
        a, r, size = rng.uniform(math.pi, 2 * math.pi), 250 * math.sqrt(rng.random()), rng.choice((1.6, 2, 2.8))
        x, y = CX + r * math.cos(a), CY + 60 + r * math.sin(a)
        if math.hypot(x - CX, y - CY) < 240 and abs(x - CX) > 84 and y < CY + 80:
            p.circle(x, y, size, 0.75)
    p.inside(CX, CY, 256)
    p.poly([(CX - 260, CY + 118), (CX - 150, CY + 92), (CX - 40, CY + 108), (CX + 70, CY + 88), (CX + 190, CY + 112), (CX + 260, CY + 98),
            (CX + 260, CY + 270), (CX - 260, CY + 270)], DARK)
    p.clip = ""
    top, foot, half = CY - 116, CY + 112, 62
    for s in (-1, 1):
        p.line(CX + s * half, foot, CX + s * 7, top, 7, LIGHT, 4)
    ys = [foot - (foot - top) * (1 - 0.8 ** i) / (1 - 0.8 ** 8) for i in range(9)]
    wide = lambda y: 7 + (half - 7) * (y - top) / (foot - top)  # noqa: E731
    for a, b in zip(ys, ys[1:]):
        p.line(CX - wide(a), a, CX + wide(b), b, 3.5, LIGHT)
        p.line(CX + wide(a), a, CX - wide(b), b, 3.5, LIGHT)
        p.line(CX - wide(b), b, CX + wide(b), b, 3.5, LIGHT)
    p.line(CX, top + 2, CX, top - 52, 6, LIGHT)
    p.circle(CX, top - 56, 9, LIGHT)
    for r in (40, 68, 96):
        for a in (-32, 148):
            p.arc(CX, top - 56, r, 6, LIGHT, a, a + 64)
    _name(p, CX, CY + 160, f"{brand} {channel}", 78, 350)
    for i in range(8):
        p.box(CX - 112 + i * 28, CY + 204, 28, 22, 0.05 + i * 0.75 / 7)


def monoscope(p: _Plotter, brand: str, channel: int) -> None:
    """The 1950s kind. The fans of lines close up toward the middle: the finer you can still see, the sharper the set."""
    p.paper(0.5)
    _grid(p, 2.5)
    for x in (112, W - 112):
        for y in (112, H - 112):
            p.target(x, y, 80)
    for r, level in ((318, DARK), (312, LIGHT), (300, DARK), (297.5, LIGHT)):
        p.circle(CX, CY, r, level)
    for side in (-1, 1):
        for i in range(-5, 6):
            p.line(CX + 290 * side, CY + i * 11, CX + 120 * side, CY + i * 4.6, 5.5, DARK, 2.3)
            p.line(CX + i * 11, CY + 290 * side, CX + i * 4.6, CY + 120 * side, 5.5, DARK, 2.3)
    for k in range(4):
        a = math.radians(45 + 90 * k)
        at = lambda r, s: (CX + math.cos(a) * r - math.sin(a) * s, CY + math.sin(a) * r + math.cos(a) * s)  # noqa: E731, B023
        p.poly([at(123.5, -32.5), at(284.5, -32.5), at(284.5, 32.5), at(123.5, 32.5)], DARK)
        for i in range(6):
            p.poly([at(126 + 26 * i, -30), at(152 + 26 * i, -30), at(152 + 26 * i, 30), at(126 + 26 * i, 30)], 0.06 + i * 0.148)
    for r, level in ((116, DARK), (110, LIGHT), (102, DARK), (98, LIGHT)):
        p.circle(CX, CY, r, level)
    p.text(CX, CY - 46, brand, 46, LOGO, DARK, an=5, tags="\\i1", room=150)
    p.text(CX, CY + 22, str(channel), 112, HEAVY, DARK, an=5)


def electronic(p: _Plotter, brand: str, channel: int) -> None:
    """The 1970s kind. Its toothed edge shows how much of the picture the set cuts off."""
    p.paper(0.34)
    _grid(p, 3)
    for i in range(16):
        for y, h in ((-2 * DRIFT, 30 + 2 * DRIFT), (H - 30, 30 + 2 * DRIFT)):
            p.box(i * 60, y, 60, h, LIGHT if i % 2 else DARK)
    for i in range(1, 11):
        for x, w in ((-2 * DRIFT, 30 + 2 * DRIFT), (W - 30, 30 + 2 * DRIFT)):
            p.box(x, i * 60, w, 60, LIGHT if i % 2 else DARK)
    r = 300
    left, y = CX - r, CY - r
    p.circle(CX, CY, r + 4, LIGHT)
    p.inside(CX, CY, r)
    p.box(left, y, 2 * r, 110, LIGHT)
    p.box(CX - 150, y + 34, 300, 56, DARK)
    for i in range(20):
        p.box(left + i * 30, y + 110, 30, 40, LIGHT if i % 2 else DARK)
    for i, level in enumerate((0.05, 0.2, 0.35, 0.5, 0.65, 0.8)):
        p.box(left + i * 100, y + 150, 100, 90, level)
    p.box(left, y + 240, 2 * r, 120, DARK)
    for i in range(1, 10):
        p.box(left + i * 60 - 1.5, y + 240, 3, 120, LIGHT)
    p.box(left, CY - 1.5, 2 * r, 3, LIGHT)
    p.box(CX - 90, y + 240, 180, 120, LIGHT)
    p.box(CX - 87, y + 240, 174, 120, DARK)
    for i, width in enumerate((12, 8, 6, 4, 3)):
        x = left + 120 * i
        p.box(x, y + 360, 120, 90, LIGHT)
        for j in range(int(60 / width)):
            p.box(x + 2 * j * width, y + 360, width, 90, DARK)
    p.box(left, y + 450, 2 * r, 50, LIGHT)
    p.box(CX - 120, y + 450, 240, 50, DARK)
    p.box(left, y + 500, 2 * r, 120, DARK)
    p.clip = ""
    _name(p, CX, y + 62, f"{brand} {channel}", 46, 280)
    p.text(CX, CY, str(channel), 118, HEAVY, LIGHT, an=5)
    p.text(CX, y + 532, "END OF BROADCAST DAY", 25, GOTHIC_HEAVY, LIGHT, an=5, spacing=2, room=330)


PATTERNS: dict[str, Callable[[_Plotter, str, int], None]] = {"transmitter": transmitter, "monoscope": monoscope, "electronic": electronic}


def draw_pattern(style: str, name: str, channel: int, white_limit: float = 100, fade: float = 1.0, minutes: int = 0) -> str:
    """`minutes` it has been up moves it round a small circle and, after half an hour, dims it."""
    a = math.radians(minutes * 24)
    r = DRIFT if minutes else 0
    p = _Plotter(white_limit / 100, fade, round(r * math.cos(a)), round(r * math.sin(a)))
    PATTERNS.get(style, transmitter)(p, tc._brand(name), channel)
    if minutes >= PATTERN_S / 60:
        p.dx = p.dy = 0
        p.box(0, 0, W, H, 0, 0.45)
    return "\n".join(p.events)
