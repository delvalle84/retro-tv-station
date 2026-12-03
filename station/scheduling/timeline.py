"""Read-side queries over the schedule: "what is on at time T?" and "what's next?"."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass

from station.library.credits import for_dashboard

_SELECT = """
SELECT s.id, s.start_ts, s.end_ts, s.kind, s.media_id, s.in_point_s, s.block, s.locked, s.source, s.reason,
       m.title, m.path, m.duration_s, m.available, m.width, m.height, m.video_codec, m.audio_codec,
       m.year, m.season, m.episode, m.series_id, sr.title AS series_title, m.info,
       m.luma_lo, m.luma_hi, m.luma_avg, m.bars, m.credits, COALESCE(m.fill_screen, sr.fill_screen) AS fill
FROM schedule_entry s
LEFT JOIN media m ON m.id = s.media_id
LEFT JOIN series sr ON sr.id = m.series_id
"""


@dataclass(frozen=True)
class TimelineEntry:
    id: int
    start: float
    end: float
    kind: str
    media_id: int | None
    in_point: float
    block: str | None
    title: str
    path: str | None
    media_duration: float | None
    available: bool
    width: int | None = None
    height: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    locked: bool = False
    source: str = "generator"
    reason: str | None = None
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    series_id: int | None = None
    series_title: str | None = None
    info: str | None = None              # program notes (plot, director, cast)
    luma_lo: float | None = None         # measured picture levels, for the automatic picture adjustment
    luma_hi: float | None = None
    luma_avg: float | None = None
    credits: str | None = None           # JSON, see library/credits.py
    bars: str | None = None              # the picture without the black bars recorded around it, "640x480+160+0"
    fill: float | None = None            # screen fill chosen for this title or its series; None = the station's

    @property
    def is_slate(self) -> bool:
        return self.media_id is None

    def offset_at(self, ts: float) -> float:
        """Where in the file playback should be at wall-clock time ts."""
        return self.in_point + (ts - self.start)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("path")  # don't leak filesystem paths to the dashboard
        for k in ("luma_lo", "luma_hi", "luma_avg", "bars", "fill"):
            d.pop(k)
        d["credits"] = for_dashboard(self.credits)
        d["duration"] = self.end - self.start
        return d


def _row(r: sqlite3.Row) -> TimelineEntry:
    has_media = r["media_id"] is not None
    return TimelineEntry(
        id=r["id"], start=r["start_ts"], end=r["end_ts"], kind=r["kind"], media_id=r["media_id"],
        in_point=r["in_point_s"], block=r["block"],
        title=r["title"] if has_media else "Off the Air" if r["kind"] == "off_air" else "Please Stand By",
        path=r["path"], media_duration=r["duration_s"], available=bool(r["available"]) if has_media else True,
        width=r["width"], height=r["height"], video_codec=r["video_codec"], audio_codec=r["audio_codec"],
        locked=bool(r["locked"]), source=r["source"], reason=r["reason"], year=r["year"],
        season=r["season"], episode=r["episode"], series_id=r["series_id"], series_title=r["series_title"],
        info=r["info"] if "info" in r.keys() else None,
        luma_lo=r["luma_lo"], luma_hi=r["luma_hi"], luma_avg=r["luma_avg"], bars=r["bars"], credits=r["credits"], fill=r["fill"],
    )


def entry_at(conn: sqlite3.Connection, ts: float) -> TimelineEntry | None:
    r = conn.execute(
        _SELECT + " WHERE s.start_ts <= ? AND s.end_ts > ? ORDER BY s.start_ts DESC LIMIT 1", (ts, ts)
    ).fetchone()
    return _row(r) if r else None


def entry_by_id(conn: sqlite3.Connection, entry_id: int) -> TimelineEntry | None:
    r = conn.execute(_SELECT + " WHERE s.id = ?", (entry_id,)).fetchone()
    return _row(r) if r else None


def upcoming(conn: sqlite3.Connection, after_ts: float, limit: int = 12) -> list[TimelineEntry]:
    rows = conn.execute(_SELECT + " WHERE s.start_ts >= ? ORDER BY s.start_ts LIMIT ?", (after_ts - 0.001, limit))
    return [_row(r) for r in rows]


def programs_after(conn: sqlite3.Connection, after_ts: float, until_ts: float | None = None,
                   limit: int = 24) -> list[TimelineEntry]:
    """Programs (not break items) starting at or after after_ts, and before until_ts if given."""
    sql = _SELECT + " WHERE s.kind = 'program' AND s.start_ts >= ?"
    args: list = [after_ts - 0.001]
    if until_ts is not None:
        sql += " AND s.start_ts < ?"
        args.append(until_ts)
    rows = conn.execute(sql + " ORDER BY s.start_ts LIMIT ?", (*args, limit))
    return [_row(r) for r in rows]


def between(conn: sqlite3.Connection, start: float, end: float) -> list[TimelineEntry]:
    rows = conn.execute(
        _SELECT + " WHERE s.end_ts > ? AND s.start_ts < ? ORDER BY s.start_ts", (start, end)
    )
    return [_row(r) for r in rows]
