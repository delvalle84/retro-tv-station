"""Situational awareness for the director: the station clock, what's on, and the calendar."""

from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime, timedelta

from station.scheduling import timeline


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-th weekday (Mon=0) of a month; n=-1 for the last."""
    if n > 0:
        d = date(year, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def holidays(year: int) -> list[tuple[date, str]]:
    """Dates a broadcaster would program around (US-centric defaults; easy to extend)."""
    fixed = [
        (1, 1, "New Year's Day"), (2, 14, "Valentine's Day"), (3, 17, "St. Patrick's Day"),
        (4, 1, "April Fools' Day"), (4, 12, "Yuri Gagarin's flight anniversary (1961)"),
        (7, 4, "Independence Day"), (7, 20, "Apollo 11 Moon landing anniversary (1969)"),
        (10, 4, "Sputnik launch anniversary (1957)"), (10, 31, "Halloween"),
        (12, 24, "Christmas Eve"), (12, 25, "Christmas Day"), (12, 31, "New Year's Eve"),
    ]
    out = [(date(year, m, d), name) for m, d, name in fixed]
    out += [
        (_nth_weekday(year, 11, 3, 4), "Thanksgiving (US)"),
        (_nth_weekday(year, 5, 0, -1), "Memorial Day (US)"),
        (_nth_weekday(year, 9, 0, 1), "Labor Day (US)"),
    ]
    out += [(date(year, m, 13), "Friday the 13th") for m in range(1, 13) if date(year, m, 13).weekday() == 4]
    return sorted(out)


def upcoming_holidays(today: date, days: int = 21) -> list[tuple[date, str]]:
    window = [today + timedelta(days=i) for i in range(days + 1)]
    all_days = holidays(today.year) + holidays(today.year + 1)
    return [(d, n) for d, n in all_days if window[0] <= d <= window[-1]]


def situation(conn: sqlite3.Connection, station_name: str, now: float | None = None, hours: str | None = None) -> str:
    """A short briefing prepended to each request. Kept out of the system prompt so caching holds."""
    now = now or time.time()
    dt = datetime.fromtimestamp(now)
    lines = [f"Station clock: {dt:%A %Y-%m-%d %H:%M} (station local time, {time.strftime('%Z')})."]

    on = timeline.entry_at(conn, now)
    if on:
        series = f" ({on.series_title} {on.episode and f'E{on.episode}' or ''})" if on.series_title else ""
        lines.append(
            f"On air now: \"{on.title}\"{series} [{on.kind}, media_id={on.media_id}, entry_id={on.id}], "
            f"{datetime.fromtimestamp(on.start):%H:%M}-{datetime.fromtimestamp(on.end):%H:%M}, block \"{on.block}\"."
        )
    nxt = [e for e in timeline.upcoming(conn, on.end if on else now, 40) if e.kind in ("program", "short")][:4]
    if nxt:
        lines.append("Up next: " + "; ".join(
            f"{datetime.fromtimestamp(e.start):%H:%M} \"{e.title}\" (entry_id={e.id})" for e in nxt) + ".")

    if hours:
        lines.append(hours)

    hol = upcoming_holidays(dt.date())
    if hol:
        lines.append("Upcoming dates: " + "; ".join(f"{d:%a %b %d}: {n}" for d, n in hol) + ".")
    return f"<station_briefing station=\"{station_name}\">\n" + "\n".join(lines) + "\n</station_briefing>"
