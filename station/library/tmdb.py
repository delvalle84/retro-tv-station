"""Who directed and who's in it, from The Movie Database (themoviedb.org), with the key the owner pastes on the dashboard.

Only titles and years are sent. A wrong cast is worse than none, so a match has to be earned: a film by its title and year, or
by the people its write-up already names; a show by its name and year, and by its episodes being called what TMDB calls them.

This product uses the TMDB API but is not endorsed or certified by TMDB.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from station import db, private_file
from station.config import Config
from station.library.duplicates import plain

log = logging.getLogger(__name__)

API = "https://api.themoviedb.org/3"
TIMEOUT_S = 20
PAUSE_S = 0.3                    # between requests
IDLE_S, RETRY_S, FIRST_S = 600, 900, 60
KEEP_S = 150 * 86400             # looked up again after this; TMDB doesn't want its data kept longer than six months
CAST = 8
SAME_EPISODES = 0.25             # share of a show's episode titles that TMDB has to know


class TmdbError(Exception):
    """A message for the user."""


class KeyRefused(TmdbError):
    pass


@dataclass(frozen=True)
class Client:
    key: str

    def get(self, path: str, **query: Any) -> dict:
        headers = {"Accept": "application/json", "User-Agent": "retro-tv-station"}
        query = {k: v for k, v in query.items() if v is not None}
        if len(self.key) > 40:              # TMDB hands out two kinds: a long token, and a short key
            headers["Authorization"] = f"Bearer {self.key}"
        else:
            query["api_key"] = self.key
        req = urllib.request.Request(f"{API}{path}?{urllib.parse.urlencode(query)}", headers=headers)
        for last in (False, False, True):
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                    d = json.load(r)
                return d if isinstance(d, dict) else {}
            except urllib.error.HTTPError as e:
                e.close()
                if e.code == 401:
                    raise KeyRefused("TMDB didn't accept that key") from None
                if e.code == 404:
                    return {}
                if e.code != 429 or last:
                    raise TmdbError(f"TMDB answered with an error ({e.code})") from None
                time.sleep(10)
            except (OSError, ValueError):      # never with the address in it: that can hold the key
                raise TmdbError("Can't reach TMDB. Is the station online?") from None
        return {}


# ---- what's kept ----------------------------------------------------------------------------------


def _role(s: Any) -> str:
    return re.sub(r"\s*\((voice|archive footage|uncredited)[^)]*\)", "", str(s or ""), flags=re.I).strip()


def people(cast: list[dict], limit: int) -> list[list[str]]:
    """[name, part] in billing order, without anyone uncredited."""
    out, seen = [], set()
    for c in sorted(cast or [], key=lambda c: c.get("order") if isinstance(c.get("order"), int) else 999):
        name = str(c.get("name") or "").strip()
        if name and name not in seen and "uncredited" not in str(c.get("character") or "").lower():
            seen.add(name)
            out.append([name, _role(c.get("character"))])
    return out[:limit]


def directors(crew: list[dict]) -> list[str]:
    return list(dict.fromkeys(str(c["name"]) for c in crew or [] if c.get("job") == "Director" and c.get("name")))[:3]


def _wikidata(d: dict) -> str | None:
    q = (d.get("external_ids") or {}).get("wikidata_id")
    return q if isinstance(q, str) and re.fullmatch(r"Q\d{1,12}", q) else None


# ---- films ------------------------------------------------------------------------------------------


def _year(d: dict, key: str = "release_date") -> int | None:
    m = re.match(r"(\d{4})", str(d.get(key) or ""))
    return int(m[1]) if m else None


def _named(details: dict, info: str | None) -> bool:
    """Whether our own write-up names this film's director, or two of its cast."""
    if not info:
        return False
    text = plain(info)
    credits = details.get("credits") or {}
    has = lambda name: f" {plain(name)} " in f" {text} "  # noqa: E731
    return any(has(n) for n in directors(credits.get("crew"))) or sum(has(n) for n, _ in people(credits.get("cast"), 12)) >= 2


def _near(details: dict, duration: float | None, share: float) -> bool:
    minutes = details.get("runtime") or 0
    return bool(minutes and duration) and abs(minutes * 60 - duration) <= share * minutes * 60


def find_film(get: Callable[..., dict], title: str, year: int | None, duration: float | None, info: str | None) -> dict | None:
    names = [title] + ([title.split(" - ", 1)[1]] if " - " in title else [])     # "Some Show - The Film"
    for name in names:
        found = get("/search/movie", query=name, year=year, include_adult="false").get("results") or []
        if year and not found:
            found = get("/search/movie", query=name, include_adult="false").get("results") or []
        same = [r for r in found if plain(name) in (plain(str(r.get("title") or "")), plain(str(r.get("original_title") or "")))]
        if year:
            same = sorted((r for r in same if _year(r) and abs(_year(r) - year) <= 1), key=lambda r: abs(_year(r) - year))
            # Known here under another name than there: only the first answer, and only if the write-up agrees.
            others = [] if same else [r for r in found[:2] if _year(r) and abs(_year(r) - year) <= 1]
        else:
            others = []
        looked = [get(f"/movie/{int(r['id'])}", append_to_response="credits,external_ids") for r in (same or others)[:5] if r.get("id")]
        looked = [d for d in looked if d.get("id")]
        pick = next((d for d in looked if _named(d, info)), None)
        if pick is None and same and year:
            close = [d for d in looked if _near(d, duration, 0.2)]
            pick = (close or looked or [None])[0] if len(looked) == 1 or len(close) == 1 else next((d for d in close or looked if _year(d) == year), None)
        elif pick is None and same and len(looked) == 1 and _near(looked[0], duration, 0.06):
            pick = looked[0]
        if pick:
            credits = pick.get("credits") or {}
            return {"director": directors(credits.get("crew")), "cast": people(credits.get("cast"), CAST),
                    "tmdb": f"movie/{int(pick['id'])}", "wikidata": _wikidata(pick), "source": "tmdb"}
    return None


# ---- shows ------------------------------------------------------------------------------------------

_JUNK = re.compile(r"\b(\d{3,4}p|x26[45]|h\.?26[45]|blu-?ray|web-?(dl|rip)|dvd-?rip|hdtv|xvid)\b.*$", re.I)


def episode_name(title: str, series: str) -> str | None:
    """"The Munsters S01E04 Rock-A-Bye Munster" -> "Rock-A-Bye Munster". None when the file only has a number."""
    t = title.strip()
    if t.lower().startswith(series.lower()):
        t = t[len(series):]
    t = re.sub(r"^[\s\-–—:·.]*(S\d+\s*E\d+(-?E\d+)?)?[\s\-–—:·.]*", "", t, flags=re.I)
    t = _JUNK.sub("", t).strip(" -.")
    return t if re.search(r"[A-Za-z]{2}", t) and not re.fullmatch(r"(episode|part)\s*\d+", t, re.I) else None


def series_year(paths: list[str], years: list[int | None]) -> int | None:
    """From the folder, as in "The Outer Limits (1963-1965)", or the episodes' own year."""
    for p in paths[:3]:
        if m := re.search(r"\((19\d\d|20\d\d)\b[^)]*\)", p):
            return int(m[1])
    return min((y for y in years if y), default=None)


def find_series(get: Callable[..., dict], name: str, year: int | None, episodes: list[dict]) -> dict[int, dict]:
    """Credits for a show's episodes, by our media id. `episodes`: {id, title, season, episode}."""
    query = re.sub(r"\s*\([^)]*\)\s*$", "", name) or name
    found = get("/search/tv", query=query, first_air_date_year=year).get("results") or []
    if not found:
        found = get("/search/tv", query=query).get("results") or []
    want = plain(query)
    alike = lambda r: max((2 if want == plain(str(r.get(k) or "")) else f" {want} " in f" {plain(str(r.get(k) or ''))} ") for k in ("name", "original_name"))  # noqa: E731
    found = [r for r in found if r.get("id") and alike(r) and (not year or not _year(r, "first_air_date") or abs(_year(r, "first_air_date") - year) <= 1)]
    found.sort(key=lambda r: -alike(r))
    seasons = sorted({e["season"] or 1 for e in episodes})
    best: tuple[float, dict, dict[int, dict]] | None = None
    for r in found[:4]:
        pages = {s: get(f"/tv/{int(r['id'])}/season/{s}", append_to_response="credits") for s in seasons}
        known = [(e, episode_name(e["title"], name)) for e in episodes]
        titled = [(e, n) for e, n in known if n]
        index = {plain(str(x.get("name") or "")) for p in pages.values() for x in p.get("episodes") or []}
        score = sum(plain(n) in index for _, n in titled) / len(titled) if len(titled) >= 3 else (1.0 if len(found) == 1 else 0.0)
        if best is None or score > best[0]:
            best = (score, r, pages)
    if best is None or best[0] < SAME_EPISODES:
        return {}
    _, show, pages = best
    details = get(f"/tv/{int(show['id'])}", append_to_response="credits,external_ids")
    by_name = {plain(str(x.get("name") or "")): x | {"season_number": s} for s, p in pages.items() for x in p.get("episodes") or []}
    by_number = {(s, x.get("episode_number")): x | {"season_number": s} for s, p in pages.items() for x in p.get("episodes") or []}
    out: dict[int, dict] = {}
    for e in episodes:
        season, title = e["season"] or 1, episode_name(e["title"], name)
        if title:
            x = by_name.get(plain(title))
            if x is None:            # spelled a little differently, but still in this season
                names = [n for n, v in by_name.items() if v["season_number"] == season and n]
                close = difflib.get_close_matches(plain(title), names, 1, 0.82)
                x = by_name[close[0]] if close else None
        else:
            x = by_number.get((season, e["episode"]))
        regulars = people(((pages.get(season) or {}).get("credits") or {}).get("cast") or (details.get("credits") or {}).get("cast"), 4)
        guests = [g for g in people((x or {}).get("guest_stars"), CAST) if g[0] not in {r[0] for r in regulars}]
        out[e["id"]] = {"director": directors((x or {}).get("crew")), "cast": (regulars + guests)[:CAST],
                        "tmdb": f"tv/{int(show['id'])}" + (f"/season/{x['season_number']}/episode/{x['episode_number']}" if x else ""),
                        "wikidata": _wikidata(details), "source": "tmdb"}
    return out


# ---- the connection -----------------------------------------------------------------------------------


class Tmdb:
    """The saved key, and a worker that looks up whatever has no credits yet: what airs soonest first."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.error: str | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()

    @property
    def _path(self) -> Path:
        return self.cfg.data_dir / "tmdb.json"

    def _key(self) -> str | None:
        key = (private_file.load(self._path) or {}).get("api_key")
        return key if isinstance(key, str) and key else None

    def state(self) -> dict:
        """For the dashboard. Never includes the key."""
        with db.session(self.cfg.db_path) as conn:
            done, found, total = conn.execute("SELECT COUNT(credits_at), COUNT(credits), COUNT(*) FROM media WHERE kind = 'program' AND available = 1").fetchone()
        return {"connected": self._key() is not None, "done": done, "found": found, "total": total, "error": self.error}

    def connect(self, key: str) -> None:
        key = key.strip()
        if not re.fullmatch(r"[0-9a-fA-F]{32}|[A-Za-z0-9_\-.]{100,1000}", key):
            raise TmdbError("That doesn't look like a TMDB key. Copy the API Key or the API Read Access Token.")
        Client(key).get("/configuration")
        private_file.save(self._path, {"api_key": key})
        self.error = None
        with db.session(self.cfg.db_path) as conn:      # whatever wasn't found before gets another chance
            conn.execute("UPDATE media SET credits_at = NULL WHERE credits IS NULL")
        self._wake.set()

    def disconnect(self) -> None:
        self._path.unlink(missing_ok=True)
        self.error = None

    def start(self) -> None:
        threading.Thread(target=self._run, name="tmdb", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _run(self) -> None:
        wait: float = FIRST_S
        while not self._stop.is_set():
            self._wake.wait(wait)
            self._wake.clear()
            wait = IDLE_S
            key = self._key()
            if key is None:
                continue
            try:
                while not self._stop.is_set() and self._key() == key and self.look_up_one(self._paced(Client(key))):
                    self.error = None
            except TmdbError as e:
                self.error, wait = str(e), RETRY_S
                log.warning("TMDB: %s", e)
            except Exception:
                log.exception("TMDB")
                wait = RETRY_S

    def _paced(self, client: Client) -> Callable[..., dict]:
        def get(path: str, **query: Any) -> dict:
            self._stop.wait(PAUSE_S)
            return client.get(path, **query)
        return get

    def look_up_one(self, get: Callable[..., dict]) -> bool:
        """One film, or all of one show's episodes. False when there's nothing left to do."""
        now = time.time()
        old = now - KEEP_S
        due = "m.kind = 'program' AND m.available = 1 AND (m.credits_at IS NULL OR (m.credits_at < ? AND m.credits LIKE '%\"source\": \"tmdb\"%'))"
        with db.session(self.cfg.db_path) as conn:
            row = conn.execute(f"SELECT m.* FROM schedule_entry s JOIN media m ON m.id = s.media_id WHERE s.end_ts > ? AND {due} ORDER BY s.start_ts LIMIT 1", (now, old)).fetchone() \
                or conn.execute(f"SELECT m.* FROM media m WHERE {due} ORDER BY m.series_id IS NOT NULL, m.id LIMIT 1", (old,)).fetchone()
            if row is None:
                return False
            show = eps = None
            if row["series_id"] is not None:
                show = conn.execute("SELECT title FROM series WHERE id = ?", (row["series_id"],)).fetchone()[0]
                eps = [dict(r) for r in conn.execute("SELECT id, path, title, season, episode, year FROM media WHERE series_id = ? AND kind = 'program' AND available = 1", (row["series_id"],))]
        if show is not None and eps:
            got = find_series(get, show, series_year([e["path"] for e in eps], [e["year"] for e in eps]), eps)
            results = [(got.get(e["id"]), e["id"]) for e in eps]
        else:
            results = [(find_film(get, row["title"], row["year"], row["duration_s"], row["info"]), row["id"])]
        with db.session(self.cfg.db_path) as conn:
            for credits, media_id in results:
                # Jellyfin's own credits stay; so does what was found before if it can't be found again.
                conn.execute("UPDATE media SET credits = COALESCE(?, credits), credits_at = ? WHERE id = ? AND (credits IS NULL OR credits LIKE '%\"source\": \"tmdb\"%')",
                             (json.dumps(credits, ensure_ascii=False) if credits else None, now, media_id))
                conn.execute("UPDATE media SET credits_at = ? WHERE id = ? AND credits_at IS NULL", (now, media_id))
        return True
