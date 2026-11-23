"""Infer catalog metadata from file and folder names.

Recognized:
    Show Name - S01E02 - Episode Title.mkv     Show Name 1x02.avi
    Show Name - Episode 3.mp4                  series/Show Name/Season 2/anything.mp4
    Movie Title (1979).mkv                     -> year
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SERIES_FOLDERS = {"series", "tv", "shows", "television"}

_YEAR = re.compile(r"[\(\[]((?:19|20)\d{2})[\)\]]")
_JUNK = re.compile(r"\s*[\[(][^\])]*(?:\d{3,4}p|rip|x26[45]|hevc|web|dvd|vhs)[^\])]*[\])]", re.I)
_SXXEYY = re.compile(r"^(?P<series>.*?)[\s._-]*[Ss](?P<season>\d{1,2})[\s._-]*[Ee](?P<episode>\d{1,3})(?P<rest>.*)$")
_NXNN = re.compile(r"^(?P<series>.*?)[\s._-]+(?P<season>\d{1,2})x(?P<episode>\d{2,3})(?P<rest>.*)$")
_EPISODE = re.compile(r"^(?P<series>.+?)[\s._-]+(?:Episode|Ep\.?|Part)\s*(?P<episode>\d{1,3})(?P<rest>.*)$", re.I)
_SEASON_DIR = re.compile(r"^(?:season|series|s)[\s._-]*(\d{1,2})$", re.I)


@dataclass(frozen=True)
class ParsedName:
    title: str
    series: str | None = None
    season: int | None = None
    episode: int | None = None
    year: int | None = None


def _clean(text: str) -> str:
    text = re.sub(r"[._]+", " ", text)
    text = _JUNK.sub("", text)
    return re.sub(r"\s{2,}", " ", text).strip(" -–—")


def parse_name(relative_parts: tuple[str, ...], stem: str) -> ParsedName:
    year_match = _YEAR.search(stem)
    year = int(year_match.group(1)) if year_match else None
    base = _clean(_YEAR.sub("", stem))
    title = base or stem

    series = season = episode = None
    for rx in (_SXXEYY, _NXNN, _EPISODE):
        m = rx.match(base)
        if m:
            series = _clean(m.group("series")) or None
            episode = int(m.group("episode"))
            season = int(m.group("season")) if "season" in m.groupdict() and m.group("season") else None
            break

    # Folder conventions: series/<Show>/[Season N/]file
    folders = [p for p in relative_parts[:-1]]
    for i, part in enumerate(folders):
        if part.lower() in SERIES_FOLDERS and i + 1 < len(folders):
            series = _clean(folders[i + 1]) or series
        sm = _SEASON_DIR.match(part)
        if sm and season is None:
            season = int(sm.group(1))
    if series and season is None and episode is not None:
        season = 1

    return ParsedName(title=title, series=series, season=season, episode=episode, year=year)
