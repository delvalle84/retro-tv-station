"""Titles that are both on the station's own drive and in Jellyfin. Scheduled as two, they'd air twice as often."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass

PREFIX = "jellyfin://"
CHOICES = ("jellyfin", "station", "both")      # whose copy plays; both = treat them as two titles
CLOSE = 0.04                                   # how much running times may differ where the years don't settle it


@dataclass(frozen=True)
class Title:
    id: int
    path: str
    title: str
    year: int | None
    series_id: int | None
    season: int | None
    episode: int | None
    duration: float

    @property
    def remote(self) -> bool:
        return self.path.startswith(PREFIX)


def plain(title: str) -> str:
    """"The Thing from Another World!" and "Thing From Another World, The" come out the same."""
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    words = re.sub(r"['’]", "", s)
    words = re.sub(r"[^a-z0-9]+", " ", words).strip()
    words = re.sub(r"^(the|a|an) ", "", words)
    return re.sub(r" (the|a|an)$", "", words) or title.strip().lower()


def _same(a: Title, b: Title) -> bool:
    if a.series_id is not None:
        return True                            # same show, season and episode
    if a.year and b.year and a.year == b.year:
        return True
    # A year is missing, or the two sources count it differently: then the running time has to agree.
    near = not a.year or not b.year or abs(a.year - b.year) == 1
    return near and abs(a.duration - b.duration) <= CLOSE * max(a.duration, b.duration)


def _key(t: Title) -> tuple | None:
    if t.series_id is not None:
        return (t.series_id, t.season or 1, t.episode) if t.episode is not None else None
    return (plain(t.title),)


def pairs(titles: list[Title]) -> dict[int, list[int]]:
    """Each title on the station's drive that Jellyfin also has: {local id: [Jellyfin ids]}."""
    remote: dict[tuple, list[Title]] = {}
    for t in titles:
        if t.remote and (k := _key(t)):
            remote.setdefault(k, []).append(t)
    out: dict[int, list[int]] = {}
    if remote:
        for t in titles:
            if not t.remote and (found := [r.id for r in remote.get(_key(t) or (), []) if _same(t, r)]):
                out[t.id] = found
    return out


def load(conn: sqlite3.Connection) -> list[Title]:
    return [Title(*r) for r in conn.execute(
        "SELECT id, path, title, year, series_id, season, episode, duration_s FROM media "
        "WHERE kind = 'program' AND available = 1 AND enabled = 1 AND duration_s > 1 ORDER BY id")]
