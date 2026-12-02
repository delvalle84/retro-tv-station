"""Title cards: what's on and what's next, over the bottom of the picture for a few seconds as a program starts.
And the "coming up" board: a whole screen of the next few programs, in the part of a break that nothing fills.

Each style is a function that lays out one card as ASS drawing events on a 960x720 screen; mpv draws them over the
video (see MpvPlayer.overlay). Everything stays inside the part of the picture an old set is sure to show.

Nothing is drawn brighter than the station's white limit. Full white leaks into the sound as a buzz over a coax
hookup, and mpv's white limit only covers the film, not what is drawn on top of it.
"""

from __future__ import annotations

import json
import random
import re
import struct
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

from station.scheduling import timeline
from station.scheduling.timeline import TimelineEntry

W, H = 960, 720
LEFT, RIGHT, BOTTOM = 72, 888, 656       # title-safe: a tube hides about the outer 7%
FONT_DIR = Path(__file__).resolve().parent.parent / "fonts"

START_S = 5.0                            # how far into the program it appears
HOLD_S = 8.0
BOARD_MIN_S = 5.0                        # a gap shorter than this isn't worth reading
STAND_BY_SHARE = 0.25                    # with "most breaks", how often the stand-by card still gets its turn
BOARD_SAMPLE_S = 12.0                    # how long "show it now" keeps it up
BOARD_ROWS, BOARD_HOURS = 5, 12
FADE_S = 0.5
FADE_STEPS = 8

# Fonts in station/fonts (SIL Open Font License). Names as the files give them.
LOGO, HEAVY, SANS = "Inter Tight Black", "Inter Tight ExtraBold", "Inter Tight SemiBold"
GOTHIC, GOTHIC_HEAVY = "Libre Franklin Thin SemiBold", "Libre Franklin Thin ExtraBold"
SERIF = "Gelasio"
FILES = {LOGO: "InterTight-BlackItalic", HEAVY: "InterTight-ExtraBold", SANS: "InterTight-SemiBold",
         GOTHIC: "LibreFranklin-SemiBold", GOTHIC_HEAVY: "LibreFranklin-ExtraBold", SERIF: "Gelasio-Bold"}


@lru_cache
def _widths(font: str) -> tuple[dict[int, float], float]:
    """Each character's width per unit of ASS font size, and an average for any it lacks. Read from the font itself:
    mpv can only report text sizes rounded up, and not in the Pi's non-square pixels."""
    d = (FONT_DIR / f"{FILES[font]}.ttf").read_bytes()
    tables = {d[i:i + 4]: struct.unpack(">II", d[i + 8:i + 16]) for i in range(12, 12 + 16 * struct.unpack(">H", d[4:6])[0], 16)}
    at = lambda tag, off, fmt: struct.unpack_from(">" + fmt, d, tables[tag][0] + off)  # noqa: E731
    ascent, descent = at(b"OS/2", 74, "HH")          # an ASS size covers the font's full line height, not its em
    n_wide = at(b"hhea", 34, "H")[0]
    advance = lambda g: at(b"hmtx", 4 * min(g, n_wide - 1), "H")[0] / (ascent + descent)  # noqa: E731
    out: dict[int, float] = {}
    for i in range(at(b"cmap", 2, "H")[0]):
        sub = at(b"cmap", 4 + 8 * i, "HHI")[2]
        if at(b"cmap", sub, "H")[0] != 4:
            continue
        n = at(b"cmap", sub + 6, "H")[0] // 2
        ends, starts = at(b"cmap", sub + 14, f"{n}H"), at(b"cmap", sub + 16 + 2 * n, f"{n}H")
        deltas, offsets = at(b"cmap", sub + 16 + 4 * n, f"{n}H"), at(b"cmap", sub + 16 + 6 * n, f"{n}H")
        for s, (end, start, delta, off) in enumerate(zip(ends, starts, deltas, offsets)):
            for ch in range(start, min(end, 0xFFFE) + 1):
                g = ch if not off else at(b"cmap", sub + 16 + 6 * n + 2 * s + off + 2 * (ch - start), "H")[0]
                if g or not off:
                    out[ch] = advance((g + delta) & 0xFFFF)
        break
    return out, sum(out[ord(c)] for c in "etaoinsr") / 8


def text_width(s: str, size: float, font: str, spacing: float = 0) -> float:
    widths, average = _widths(font)
    return sum(widths.get(ord(c), average) * size + spacing for c in s)


@dataclass(frozen=True)
class Card:
    title: str
    detail: str                          # a film's year, or an episode's name
    next_title: str | None
    next_time: str | None
    start_time: str
    greeting: str                        # Tonight, This morning...
    genre: str | None
    is_series: bool
    brand: str                           # UHF
    channel: int


@dataclass(frozen=True)
class Board:
    rows: tuple[tuple[str, str, str], ...]   # (time, title, year or episode)
    when: str                                # Wednesday evening
    brand: str
    channel: int


def _brand(name: str) -> str:
    return re.sub(r"\s*\d+\s*$", "", name) or "UHF"


def coming_up(conn, now: float, name: str, channel: int) -> Board | None:
    """The next few programs. Episodes of one show back to back are one line, as a listing would have it."""
    rows: list[tuple[str, str, str]] = []
    for e in timeline.programs_after(conn, now, now + BOARD_HOURS * 3600, limit=40):
        if not rows or rows[-1][1] != _name(e):
            rows.append((_clock(e.start), _name(e), _detail(e)))
        elif rows[-1][2]:
            rows[-1] = (*rows[-1][:2], "")       # several episodes: no one episode's name fits
    return Board(tuple(rows[:BOARD_ROWS]), _when(now), _brand(name), channel) if rows else None


GENRES = ("horror", "science fiction", "sci-fi", "western", "mystery", "thriller", "comedy", "crime", "fantasy", "adventure",
          "war", "musical", "romance", "animation", "cartoon", "documentary", "drama")


def _clock(ts: float) -> str:
    t = time.localtime(ts)
    return f"{(t.tm_hour - 1) % 12 + 1}:{t.tm_min:02d}"


def _greeting(ts: float) -> str:
    hour = time.localtime(ts).tm_hour
    return "Late night" if hour < 5 else "This morning" if hour < 12 else "This afternoon" if hour < 17 else "Tonight"


def board_turn(mode: int, gap_start: float) -> bool:
    """Whether this gap gets the board (True) or the stand-by card. Decided by when the gap starts, so a restart in the
    middle of one doesn't change its mind."""
    return mode == 2 or (mode == 1 and random.Random(f"board:{int(gap_start)}").random() >= STAND_BY_SHARE)


def _when(ts: float) -> str:
    t = time.localtime(ts)
    part = "night" if t.tm_hour < 5 or t.tm_hour >= 21 else "morning" if t.tm_hour < 12 else "afternoon" if t.tm_hour < 17 else "evening"
    if t.tm_hour < 5:                            # 1 a.m. still belongs to the night before
        t = time.localtime(ts - 6 * 3600)
    return f"{time.strftime('%A', t)} {part}"


def _detail(e: TimelineEntry) -> str:
    """A film's year, or an episode's own name from "The Show S01E02 Pilot" or "The Show - S01E02 - Pilot"."""
    if e.series_id is None:
        return str(e.year or "")
    name = re.sub(r"^.*?\bS\d{1,2}E\d{1,3}\b[\s._–-]*", "", e.title, flags=re.I)
    return "" if name == e.title else " ".join(name.split())


def _name(e: TimelineEntry) -> str:
    return " ".join((e.series_title or e.title).split())


def describe(conn, entry: TimelineEntry, name: str, channel: int) -> Card:
    """The card's words for a program on the schedule."""
    nxt = timeline.programs_after(conn, entry.end, limit=1)
    row = conn.execute("SELECT tags FROM media WHERE id = ?", (entry.media_id,)).fetchone()
    try:
        tags = {str(t).lower() for t in json.loads(row["tags"] or "[]")} if row else set()
    except ValueError:
        tags = set()
    genre = next((g for g in GENRES if g in tags), None)
    return Card(
        title=_name(entry), detail=_detail(entry), next_title=_name(nxt[0]) if nxt else None,
        next_time=_clock(nxt[0].start) if nxt else None, start_time=_clock(entry.start), greeting=_greeting(entry.start),
        genre={"sci-fi": "Science Fiction"}.get(genre, genre.title()) if genre else None, is_series=entry.series_id is not None,
        brand=_brand(name), channel=channel)


# ---- drawing ----------------------------------------------------------------------------------


class Pen:
    """Collects ASS events. Grey levels run 0 (black) to 1 (white) and are held under the white limit."""

    def __init__(self, white: float = 1.0, fade: float = 1.0):
        self.white, self.fade = white, fade
        self.events: list[str] = []

    def _colour(self, level: float, opacity: float = 1.0) -> str:
        v = round(255 * min(level, self.white))
        return f"\\1c&H{v:02X}{v:02X}{v:02X}&\\1a&H{round(255 * (1 - opacity * self.fade)):02X}&"

    def shape(self, x: float, y: float, path: str, level: float, opacity: float = 1.0) -> None:
        self.events.append(f"{{\\an7\\pos({x:g},{y:g})\\bord0\\shad0{self._colour(level, opacity)}\\p1}}{path}{{\\p0}}")

    def box(self, x: float, y: float, w: float, h: float, level: float, opacity: float = 1.0) -> None:
        self.shape(x, y, f"m 0 0 l {w:g} 0 {w:g} {h:g} 0 {h:g}", level, opacity)

    def circle(self, cx: float, cy: float, r: float, level: float) -> None:
        k = r * 0.5523
        p = lambda *v: " ".join(f"{n:.1f}" for n in v)  # noqa: E731
        self.shape(cx - r, cy - r, f"m {p(r, 0)} b {p(r + k, 0, 2 * r, r - k, 2 * r, r)} b {p(2 * r, r + k, r + k, 2 * r, r, 2 * r)} "
                                   f"b {p(r - k, 2 * r, 0, r + k, 0, r)} b {p(0, r - k, r - k, 0, r, 0)}", level)

    def _text(self, x, y, s, size, font, level, an, tags) -> str:
        return f"{{\\an{an}\\pos({x:g},{y:g})\\fn{font}\\fs{size:g}\\bord0\\shad0\\q2{self._colour(level)}{tags}}}{escape(s)}"

    def text(self, x: float, y: float, s: str, size: float, font: str, level: float = 0.95, an: int = 7, tags: str = "",
             spacing: float = 0, room: float | None = None) -> None:
        """Text that always fits in `room`: first a little smaller, then cut short."""
        if spacing:
            tags += f"\\fsp{spacing:g}"
        if room and text_width(s, size, font, spacing) > room:
            small = size
            while small > size * 0.75 and text_width(s, small, font, spacing) > room:
                small -= 0.5
            if text_width(s, small, font, spacing) > room:
                while len(s) > 1 and text_width(s + "…", small, font, spacing) > room:
                    s = s[:-1].rstrip(" ,:;·-–")
                s += "…"
            y += (size - small) / 2 if an in (7, 8, 9) else 0
            size = small
        self.events.append(self._text(x, y, s, size, font, level, an, tags))


def escape(s: str) -> str:
    """Titles come from file names and other servers: nothing in them may act as a drawing command."""
    return re.sub(r"[\x00-\x1f]+", " ", s).replace("\\", "/").replace("{", "(").replace("}", ")")


def _line(*parts: str) -> str:
    return "   ·   ".join(p for p in parts if p)


def _next(c: Card, joiner: str = ": ") -> str:
    return f"Next at {c.next_time}{joiner}{c.next_title}" if c.next_title else ""


# ---- pieces the title card and the board share --------------------------------------------------


def _strip(p: Pen, c: Card | Board, top: float) -> float:
    """The lower third's dark strip and logo. Returns where the words start."""
    p.box(0, top, W, BOTTOM - top + 12, 0.06, 0.86)
    p.box(0, top, W, 3, 0.9, 0.45)
    p.text(LEFT, top + 36, c.brand, 46, LOGO, tags="\\i1", room=200)
    x = LEFT + min(text_width(c.brand, 46, LOGO), 200) + 12
    p.box(x, top + 36, 56, 46, 0.95)
    p.text(x + 28, top + 59, str(c.channel), 42, HEAVY, 0.07, an=5)
    return x + 56 + 32


def _frame(p: Pen, x: float, top: float, w: float, h: float) -> None:
    p.box(x, top, w, h, 0.06, 0.9)
    for inset, thick in ((10, 3), (17, 1)):
        p.box(x + inset, top + inset, w - 2 * inset, thick, 0.93)
        p.box(x + inset, top + h - inset - thick, w - 2 * inset, thick, 0.93)
        p.box(x + inset, top + inset, thick, h - 2 * inset, 0.93)
        p.box(x + w - inset - thick, top + inset, thick, h - 2 * inset, 0.93)


def _channel_box(p: Pen, x: float, y: float, channel: int, paper: float, ink: float) -> None:
    p.shape(x, y, "m 8 0 l 46 0 b 54 0 54 0 54 8 l 54 32 b 54 40 54 40 46 40 l 8 40 b 0 40 0 40 0 32 l 0 8 b 0 0 0 0 8 0", ink)
    p.text(x + 27, y + 20, str(channel), 33, GOTHIC_HEAVY, paper, an=5)


def _bullseye(p: Pen, cx: float, cy: float, channel: int, light: float, dark: float) -> None:
    for r, level in ((80, dark), (76, light), (68, dark), (62, light), (54, dark), (49, light)):
        p.circle(cx, cy, r, level)
    for x, y, w, h in ((-80, -2, 30, 4), (50, -2, 30, 4), (-2, -80, 4, 30), (-2, 50, 4, 30)):
        p.box(cx + x, cy + y, w, h, dark)
    p.text(cx, cy, str(channel), 62, HEAVY, dark, an=5)


# ---- title card styles ----------------------------------------------------------------------------


def lower_third(p: Pen, c: Card) -> None:
    """A dark strip with the station's logo."""
    top = 548
    x = _strip(p, c, top)
    more = _line(c.detail, _next(c))
    p.text(x, top + (12 if more else 34), c.title, 50, HEAVY, room=RIGHT - x)
    p.text(x, top + 68, more, 32, SANS, 0.8, room=RIGHT - x)


def feature(p: Pen, c: Card) -> None:
    """A framed card, like the one before the late movie."""
    top, h = 486, 170
    x, w = 120, 720
    _frame(p, x, top, w, h)
    room = w - 72
    p.text(W / 2, top + 42, f"{c.greeting} on {c.brand} {c.channel}".upper(), 29, SERIF, 0.82, an=5, tags="\\b1", spacing=3, room=room)
    nxt = _next(c, ", ")
    more = _line(c.detail, nxt[0].lower() + nxt[1:] if nxt and c.detail else nxt)
    p.text(W / 2, top + (85 if more else 100), c.title, 58, SERIF, an=5, tags="\\b1\\i1", room=room)
    p.text(W / 2, top + 131, more, 32, SERIF, 0.82, an=5, tags="\\b1\\i1", room=room)


def listing(p: Pen, c: Card) -> None:
    """A line clipped from the weekly TV listings. The paper is grey rather than white, for the sake of the sound."""
    x, w, top = LEFT, RIGHT - LEFT, 510
    h = 146 if c.next_title else 96
    paper, ink = min(0.8, p.white), 0.07
    p.box(x + 7, top + 7, w, h, 0.0, 0.55)
    p.box(x, top, w, h, paper)
    p.text(x + 114, top + 14, c.start_time, 40, GOTHIC_HEAVY, ink, an=9, room=100)
    _channel_box(p, x + 130, top + 15, c.channel, paper, ink)
    tx = x + 204
    year = f"({c.detail})" if c.detail and not c.is_series else ""
    label = ("SERIES" if c.is_series else "MOVIE") + (f"–{c.genre}" if c.genre else "")
    if c.is_series and c.detail:
        label = c.detail
    p.text(tx, top + 12, label, 30, GOTHIC, ink, room=x + w - 20 - tx)
    p.text(tx, top + 45, c.title, 43, GOTHIC_HEAVY, ink, room=x + w - 20 - tx - (100 if year else 0))
    if year:
        p.text(x + w - 20, top + 54, year, 31, GOTHIC, ink, an=9)
    if c.next_title:
        p.box(x, top + 98, w, 2, 0.5)
        p.text(x + 114, top + 105, c.next_time or "", 33, GOTHIC_HEAVY, ink, an=9, room=100)
        p.text(tx, top + 105, c.next_title.upper(), 33, GOTHIC, ink, room=x + w - 20 - tx)


def pattern(p: Pen, c: Card) -> None:
    """The test pattern's bullseye as the station's mark."""
    cx, cy, light, dark = LEFT + 76, 578, 0.84, 0.07
    p.box(cx, 530, RIGHT - cx, 96, dark, 0.92)
    p.box(cx, 530, RIGHT - cx, 3, light)
    p.box(cx, 623, RIGHT - cx, 3, light)
    _bullseye(p, cx, cy, c.channel, light, dark)
    x = cx + 102
    more = _line(c.detail, _next(c)).upper()
    p.text(x, 539 if more else 557, c.title.upper(), 40, GOTHIC_HEAVY, spacing=2, room=RIGHT - 16 - x)
    p.text(x, 586, more, 29, GOTHIC, 0.82, spacing=1, room=RIGHT - 16 - x)


# ---- coming-up boards: the whole screen -----------------------------------------------------------


def _rows(b: Board, top: float, bottom: float) -> list[tuple[float, float, tuple[str, str, str]]]:
    """Each row's top and height, spread over the space but never so far apart that a short list looks lost."""
    h = min(96.0, (bottom - top) / len(b.rows))
    first = top + (bottom - top - h * len(b.rows)) / 2
    return [(first + h * i, h, r) for i, r in enumerate(b.rows)]


def lower_third_board(p: Pen, b: Board) -> None:
    p.box(0, 0, W, H, 0.07)
    p.text(LEFT, 66, b.brand, 76, LOGO, tags="\\i1", room=420)
    x = LEFT + min(text_width(b.brand, 76, LOGO), 420) + 18
    p.box(x, 68, 92, 74, 0.95)
    p.text(x + 46, 105, str(b.channel), 68, HEAVY, 0.07, an=5)
    p.text(RIGHT, 70, "Coming up", 40, HEAVY, an=9)
    p.text(RIGHT, 110, b.when, 30, SANS, 0.66, an=9)
    for y, h, (at, title, detail) in _rows(b, 176, BOTTOM):
        p.box(LEFT, y, RIGHT - LEFT, 2, 0.32)
        mid = y + h / 2
        p.text(LEFT + 132, mid - 25, at, 50, HEAVY, 0.72, an=9)
        p.text(LEFT + 164, mid - (40 if detail else 25), title, 50, HEAVY, room=RIGHT - LEFT - 164)
        p.text(LEFT + 164, mid + 8, detail, 29, SANS, 0.66, room=RIGHT - LEFT - 164)


def feature_board(p: Pen, b: Board) -> None:
    p.box(0, 0, W, H, 0.06)
    x, y0, w, h0 = 78, 56, 804, 608
    for inset, thick in ((0, 4), (10, 1)):
        for bx, by, bw, bh in ((inset, inset, w - 2 * inset, thick), (inset, h0 - inset - thick, w - 2 * inset, thick),
                               (inset, inset, thick, h0 - 2 * inset), (w - inset - thick, inset, thick, h0 - 2 * inset)):
            p.box(x + bx, y0 + by, bw, bh, 0.93)
    for cx in (x + 10, x + w - 10):              # notched corners, as on a printed programme
        for cy in (y0 + 10, y0 + h0 - 10):
            p.circle(cx, cy, 17, 0.93)
            p.circle(cx, cy, 13, 0.06)
    p.text(W / 2, 104, f"{b.when} on {b.brand} {b.channel}".upper(), 30, SERIF, 0.82, an=5, tags="\\b1", spacing=3, room=w - 130)
    p.text(W / 2, 158, "Coming Up", 78, SERIF, an=5, tags="\\b1\\i1")
    p.box(W / 2 - 150, 206, 130, 2, 0.82)
    p.box(W / 2 + 20, 206, 130, 2, 0.82)
    p.shape(W / 2 - 9, 198, "m 9 0 l 18 9 9 18 0 9", 0.82)
    for y, h, (at, title, detail) in _rows(b, 220, 640):
        mid = y + h / 2
        p.text(x + 172, mid - 25, at, 50, SERIF, 0.82, an=9, tags="\\b1")
        p.text(x + 200, mid - (40 if detail else 25), title, 50, SERIF, tags="\\b1\\i1", room=w - 200 - 40)
        p.text(x + 200, mid + 8, detail, 29, SERIF, 0.72, tags="\\b1", room=w - 200 - 40)


def listing_board(p: Pen, b: Board) -> None:
    # A whole screen of paper is a lot of light, so it's a darker grey than the one-line title card.
    paper, ink = min(0.62, p.white), 0.05
    p.box(0, 0, W, H, paper)
    p.box(LEFT, 58, RIGHT - LEFT, 70, ink)
    p.text(LEFT + 20, 69, b.when.upper(), 46, GOTHIC_HEAVY, paper, spacing=1, room=500)
    p.text(RIGHT - 20, 76, "COMING UP", 34, GOTHIC, paper, an=9, spacing=2)
    for i, (y, h, (at, title, detail)) in enumerate(_rows(b, 138, BOTTOM)):
        if i:
            p.box(LEFT, y, RIGHT - LEFT, 2, paper * 0.6)
        mid = y + h / 2
        p.text(LEFT + 130, mid - 25, at, 48, GOTHIC_HEAVY, ink, an=9)
        _channel_box(p, LEFT + 148, mid - 21, b.channel, paper, ink)
        p.text(LEFT + 226, mid - (39 if detail else 25), title, 48, GOTHIC_HEAVY, ink, room=RIGHT - LEFT - 236)
        p.text(LEFT + 226, mid + 8, detail, 30, GOTHIC, ink, room=RIGHT - LEFT - 236)


def pattern_board(p: Pen, b: Board) -> None:
    light, dark = 0.8, 0.07
    p.box(0, 0, W, H, 0.3)
    for i in range(1, 12):                       # the test pattern's grid
        p.box(80 * i - 1, 0, 2, H, 0.46)
    for i in range(1, 9):
        p.box(0, 80 * i - 1, W, 2, 0.46)
    top = 182
    p.box(LEFT, top, RIGHT - LEFT, BOTTOM - top, dark)
    p.box(LEFT, top, RIGHT - LEFT, 4, light)
    p.box(LEFT, BOTTOM - 4, RIGHT - LEFT, 4, light)
    for x0, side in ((LEFT, 1), (RIGHT, -1)):    # grey steps, either side of the bullseye
        for i, level in enumerate((0.07, 0.2, 0.35, 0.5, 0.65, 0.8)):
            p.box(x0 + (44 * i if side == 1 else -44 * (i + 1)), 92, 44, 46, level)
    _bullseye(p, W / 2, 128, b.channel, light, dark)
    p.text(W / 2, top + 48, f"Coming up {b.when}".upper(), 31, GOTHIC, light, an=5, spacing=3, room=RIGHT - LEFT - 60)
    for y, h, (at, title, detail) in _rows(b, top + 70, BOTTOM - 14):
        mid = y + h / 2
        p.text(LEFT + 160, mid - 23, at, 45, GOTHIC_HEAVY, light, an=9)
        p.text(LEFT + 188, mid - (37 if detail else 23), title.upper(), 42, GOTHIC_HEAVY, spacing=0.5, room=RIGHT - LEFT - 206)
        p.text(LEFT + 188, mid + 8, detail.upper(), 26, GOTHIC, 0.66, spacing=1, room=RIGHT - LEFT - 214)


# Each style draws both.
STYLES: dict[str, tuple[Callable[[Pen, Card], None], Callable[[Pen, Board], None]]] = {
    "feature": (feature, feature_board), "lower_third": (lower_third, lower_third_board),
    "listing": (listing, listing_board), "pattern": (pattern, pattern_board)}
DEFAULT_STYLE = "feature"


def draw(style: str, card: Card | Board, white_limit: float = 100, fade: float = 1.0) -> str:
    """The card or board at any stage of its fade (0 = gone, 1 = fully there)."""
    pen = Pen(white_limit / 100, fade)
    title_card, board = STYLES.get(style, STYLES[DEFAULT_STYLE])
    board(pen, card) if isinstance(card, Board) else title_card(pen, card)
    return "\n".join(pen.events)
