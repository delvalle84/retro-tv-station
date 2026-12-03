"""Jellyfin as a media source: its movies and episodes join the library, and the player streams them.

Titles come from Jellyfin, not from file names. Each one is an ordinary row in `media` whose path is
"jellyfin://<item id>", so scheduling, blocks, collections and the guide treat it like any other program.
Local folders are scanned separately (scanner.py) and neither touches the other's rows.

A Jellyfin server is a computer that can be asleep or off. That never removes its titles: they stay
scheduled, and if one can't be streamed when its time comes the engine fills in from local files.

The API key is kept in data/jellyfin.json, readable only by the station's user. The dashboard has no
login, so the key is never sent to a browser, and it is only ever sent to the address it was entered for.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from station import __version__, db, private_file
from station.library.scanner import series_id_for

if TYPE_CHECKING:
    from station.config import Config
from station.library import duplicates
from station.scheduling.generator import ScheduleGenerator

log = logging.getLogger(__name__)

PREFIX = "jellyfin://"
PAGE = 500                   # items asked for at a time
TIMEOUT_S = 15.0
QUICK_TIMEOUT_S = 4.0        # when the TV is waiting for the answer
SYNC_EVERY_S = 6 * 3600
CHECK_EVERY_S = 120          # how soon a sync that failed, or found files still being read, is tried again
NOTE_MAX = 600               # longest description kept as a program note
_ID = re.compile(r"^[0-9a-f]{32}$")


class JellyfinError(Exception):
    """Something the owner can act on; the message is shown as is."""


class NotThere(JellyfinError):
    """The server is fine, but doesn't have this title any more."""


def is_remote(path: str | None) -> bool:
    return bool(path) and path.startswith(PREFIX)


def _item_id(value: Any) -> str:
    """Jellyfin ids go into addresses, so nothing but an id may pass."""
    s = str(value).replace("-", "").lower()
    if not _ID.match(s):
        raise JellyfinError("Jellyfin sent something unexpected")
    return s


def clean_url(url: str) -> str:
    """The server's address as people type or paste it: with or without http://, or copied from the browser."""
    url = url.strip()
    if "://" not in url:
        url = "http://" + url
    try:
        u = urllib.parse.urlsplit(url)
        host, _ = u.hostname, u.port   # .port raises for a bad one
    except ValueError:
        host = None
    if not host or u.scheme not in ("http", "https") or "@" in u.netloc or re.search(r"\s", url):
        raise JellyfinError("That doesn't look like a server address. Try something like 192.168.1.20:8096")
    path = re.sub(r"/web(/.*)?$", "", u.path).rstrip("/")
    return f"{u.scheme}://{u.netloc}{path}"


# ---- talking to the server --------------------------------------------------------------------


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the API key to wherever it points."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirects)


@dataclass(frozen=True)
class Client:
    url: str
    api_key: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f'MediaBrowser Client="Retro TV Station", Device="Station", '
                                 f'DeviceId="retro-tv-station", Version="{__version__}", Token="{self.api_key}"'}

    def _open(self, path: str, query: dict | None = None, method: str = "GET", timeout: float = TIMEOUT_S):
        url = self.url + path + ("?" + urllib.parse.urlencode(query) if query else "")
        req = urllib.request.Request(url, headers=self.headers, method=method)
        try:
            return _opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (401, 403):
                raise JellyfinError("Jellyfin didn't accept that API key") from None
            if e.code == 404:
                if path.startswith(("/Videos/", "/Items/")):
                    raise NotThere("Jellyfin doesn't have that any more") from None
                raise JellyfinError("There's no Jellyfin server at that address") from None
            if 300 <= e.code < 400:
                raise JellyfinError("That address forwards to another one. Enter the one your browser ends up at") from None
            raise JellyfinError(f"Jellyfin answered with an error ({e.code})") from None
        except (OSError, ValueError) as e:   # URLError and timeouts are OSErrors
            log.debug("Jellyfin request failed: %s", e)
            raise JellyfinError("Can't reach Jellyfin. Is that computer on?") from None

    def get(self, path: str, query: dict | None = None, timeout: float = TIMEOUT_S) -> Any:
        try:
            with self._open(path, query, timeout=timeout) as r:
                return json.load(r)
        except JellyfinError:
            raise
        except OSError:
            raise JellyfinError("The connection to Jellyfin dropped") from None
        except ValueError:
            raise JellyfinError("There's no Jellyfin server at that address") from None

    def server_name(self) -> str:
        info = self.get("/System/Info")   # needs a valid key, unlike /System/Info/Public
        if not isinstance(info, dict) or not info.get("Version"):
            raise JellyfinError("There's no Jellyfin server at that address")
        return str(info.get("ServerName") or "Jellyfin")

    def libraries(self) -> list[dict]:
        """Libraries that can hold movies or episodes: not music, books or photos."""
        found = self.get("/Library/MediaFolders").get("Items", [])
        return [{"id": _item_id(x["Id"]), "name": str(x.get("Name") or "Library")} for x in found
                if (x.get("CollectionType") or "mixed").lower() in ("movies", "tvshows", "mixed", "homevideos", "unknown")]

    def items(self, library_id: str) -> list[dict]:
        out: list[dict] = []
        while True:
            page = self.get("/Items", {
                "parentId": library_id, "recursive": "true", "includeItemTypes": "Movie,Episode",
                "fields": "Overview,Genres,MediaStreams,People,ProviderIds", "enableUserData": "false", "enableImages": "false",
                "sortBy": "SortName", "startIndex": len(out), "limit": PAGE,
            })
            got = page.get("Items", [])
            out += got
            if not got or len(out) >= int(page.get("TotalRecordCount") or 0):
                return out

    def stream(self, path: str) -> tuple[str, dict[str, str]]:
        """Address and headers for playing the original file. Checked first: the player itself would hang
        for a minute on a computer that's asleep."""
        route = f"/Videos/{_item_id(path.removeprefix(PREFIX))}/stream"
        with self._open(route, {"static": "true"}, method="HEAD", timeout=QUICK_TIMEOUT_S):
            pass
        return f"{self.url}{route}?static=true", self.headers

    def image(self, path: str) -> bytes | None:
        """A wide picture for the dashboard: an episode's still or a film's backdrop, else its poster."""
        item = _item_id(path.removeprefix(PREFIX))
        for kind in ("Backdrop", "Thumb", "Primary"):
            try:
                with self._open(f"/Items/{item}/Images/{kind}", {"maxWidth": 480, "format": "Jpg"}) as r:
                    return r.read(5_000_000)
            except NotThere:
                continue
        return None


# ---- library rows -----------------------------------------------------------------------------


def _credits(item: dict) -> str | None:
    """Director and cast as Jellyfin has them. None when it has neither, and TMDB may be asked instead."""
    people = [p for p in item.get("People") or [] if isinstance(p, dict) and p.get("Name")]
    director = [str(p["Name"]) for p in people if p.get("Type") == "Director"][:3]
    cast = [[str(p["Name"]), str(p.get("Role") or "")] for p in people if p.get("Type") in ("Actor", "GuestStar")][:8]
    if not director and not cast:
        return None
    tmdb = str((item.get("ProviderIds") or {}).get("Tmdb") or "")
    return json.dumps({"director": director, "cast": cast, "tmdb": f"movie/{tmdb}" if item.get("Type") == "Movie" and tmdb.isdigit() else None,
                       "wikidata": None, "source": "jellyfin"}, ensure_ascii=False)


def _note(overview: str | None) -> str | None:
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", overview or "")).strip()
    if len(text) > NOTE_MAX:
        cut = text[:NOTE_MAX]
        end = cut.rfind(". ")
        text = cut[:end + 1] if end > NOTE_MAX // 2 else cut.rsplit(" ", 1)[0] + "…"
    return text or None


def _playable(item: dict) -> bool:
    """Not an episode Jellyfin knows about but has no file for, and not a disc folder."""
    return item.get("LocationType") != "Virtual" and item.get("VideoType") in (None, "VideoFile")


def _row(item: dict) -> dict:
    """What a Jellyfin item becomes in the library."""
    streams = item.get("MediaStreams") or []
    video = next((s for s in streams if s.get("Type") == "Video"), {})
    audio = next((s for s in streams if s.get("Type") == "Audio"), {})
    # An item Jellyfin found no information for keeps its file name as its name.
    title = str(item.get("Name") or "Untitled")
    year = item.get("ProductionYear")
    if year:
        title = re.sub(rf"\s*[(\[]{int(year)}[)\]]\s*$", "", title) or title
    series = season = episode = None
    if item.get("Type") == "Episode" and item.get("SeriesName"):
        series, season, episode = str(item["SeriesName"]), item.get("ParentIndexNumber"), item.get("IndexNumber")
        # Same shape as local files ("Show S01E02 Title"), so both read alike in the guide.
        label = f" S{season if season is not None else 1:02d}E{episode:02d}" if episode is not None else ""
        title = re.sub(r"^.*?\bS\d{1,2}E\d{1,3}\b[\s._-]*", "", title, flags=re.I)
        title = f"{series}{label} {title}".strip()
    return {
        "path": PREFIX + _item_id(item["Id"]), "title": title, "series": series, "season": season, "episode": episode,
        "year": year, "duration_s": item["RunTimeTicks"] / 10_000_000,
        "width": video.get("Width"), "height": video.get("Height"),
        "video_codec": video.get("Codec"), "audio_codec": audio.get("Codec"),
        "tags": json.dumps(sorted({str(g).strip().lower() for g in item.get("Genres") or [] if str(g).strip()})),
        "info": _note(item.get("Overview")), "credits": _credits(item),
    }


def store(conn: sqlite3.Connection, by_library: dict[str, list[dict]]) -> dict[str, int]:
    """Make the Jellyfin rows match what the server has. Nothing is deleted: a title that's gone is marked
    unavailable and keeps its history, and comes back as it was. Edits made by hand are never overwritten."""
    now = time.time()
    had = {r["path"]: r["available"] for r in conn.execute(
        "SELECT path, available FROM media WHERE path LIKE ?", (PREFIX + "%",))}
    counts = {"added": 0, "total": 0, "removed": 0, "skipped": 0, "pending": 0}
    seen: set[str] = set()
    series_cache: dict[str, int] = {}
    for library_id, items in by_library.items():
        for item in items:
            if not _playable(item):
                counts["skipped"] += 1
                continue
            path = PREFIX + _item_id(item["Id"])
            if path in seen:
                continue   # in two libraries
            if not item.get("RunTimeTicks"):
                counts["pending"] += 1   # Jellyfin is still reading the file: leave it as it is and look again soon
                if path in had:
                    seen.add(path)
                continue
            seen.add(path)
            row = _row(item)
            counts["added"] += row["path"] not in had
            row["series_id"] = series_id_for(conn, row["series"], series_cache)
            conn.execute(
                """
                INSERT INTO media (path, root, title, kind, series_id, season, episode, year, duration_s, width, height,
                                   video_codec, audio_codec, tags, info, info_source, available, added_at, last_seen_at)
                VALUES (:path, :root, :title, 'program', :series_id, :season, :episode, :year, :duration_s, :width, :height,
                        :video_codec, :audio_codec, :tags, :info, CASE WHEN :info IS NULL THEN NULL ELSE 'jellyfin' END,
                        1, :now, :now)
                ON CONFLICT(path) DO UPDATE SET
                    root = excluded.root, duration_s = excluded.duration_s, width = excluded.width, height = excluded.height,
                    video_codec = excluded.video_codec, audio_codec = excluded.audio_codec,
                    available = 1, last_seen_at = excluded.last_seen_at
                """, row | {"root": PREFIX + library_id, "now": now})
            conn.execute("UPDATE media SET title = :title, series_id = :series_id, season = :season, episode = :episode, "
                         "year = :year WHERE path = :path AND user_edited = 0", row)
            conn.execute("UPDATE media SET info = :info, info_source = 'jellyfin' WHERE path = :path AND :info IS NOT NULL "
                         "AND (info IS NULL OR info_source = 'jellyfin')", row)
            conn.execute("UPDATE media SET credits = :credits, credits_at = :now WHERE path = :path AND :credits IS NOT NULL", row | {"now": now})
    counts["total"] = len(seen)
    for path, available in had.items():
        if available and path not in seen:
            conn.execute("UPDATE media SET available = 0 WHERE path = ?", (path,))
            counts["removed"] += 1
    conn.commit()
    return counts


def forget_rows(conn: sqlite3.Connection) -> None:
    """After disconnecting: titles go offline but keep their history. Leaving their series lets the next scan
    drop series that only existed in Jellyfin; reconnecting puts them back."""
    conn.execute("UPDATE media SET available = 0, series_id = CASE WHEN user_edited = 1 THEN series_id END "
                 "WHERE path LIKE ?", (PREFIX + "%",))
    conn.commit()


# ---- the connection ---------------------------------------------------------------------------


class JellyfinSource:
    """The one connection, shared by the dashboard, the scanner and the playout engine."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._sync_lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._stop = threading.Event()
        self.pending = 0             # titles Jellyfin hadn't finished reading at the last sync
        self.error: str | None = None
        self.last_sync: float | None = None

    @property
    def _path(self) -> Path:
        return self.cfg.data_dir / "jellyfin.json"

    def _load(self) -> dict | None:
        d = private_file.load(self._path)
        return d if d and d.get("url") and d.get("api_key") else None

    def _save(self, settings: dict) -> None:
        private_file.save(self._path, settings)

    @property
    def connected(self) -> bool:
        return self._load() is not None

    def client(self) -> Client:
        s = self._load()
        if s is None:
            raise JellyfinError("Jellyfin isn't connected")
        return Client(s["url"], s["api_key"])

    def stream(self, path: str) -> tuple[str, dict[str, str]]:
        """Address and headers for a title going on air. A server that's down shows on the dashboard at once, and
        the worker then keeps looking for it."""
        try:
            return self.client().stream(path)
        except NotThere:
            raise
        except JellyfinError as e:
            self.error = str(e)
            raise

    def state(self) -> dict:
        """For the dashboard. Never includes the API key."""
        s = self._load()
        if s is None:
            return {"connected": False}
        with db.session(self.cfg.db_path) as conn:
            n = conn.execute("SELECT COUNT(*) FROM media WHERE available = 1 AND path LIKE ?", (PREFIX + "%",)).fetchone()[0]
            both = len(duplicates.pairs(duplicates.load(conn)))
        return {"connected": True, "url": s["url"], "duplicates": both, "server_name": s.get("server_name") or "Jellyfin",
                "libraries": s.get("libraries", []), "titles": n, "error": self.error, "last_sync": self.last_sync}

    def connect(self, url: str, api_key: str) -> None:
        """Check the address and key against the server before saving them."""
        url, api_key = clean_url(url), api_key.strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", api_key):
            raise JellyfinError("That doesn't look like a Jellyfin API key")
        name = Client(url, api_key).server_name()
        with self._save_lock:
            old = self._load()
            keep = old.get("libraries", []) if old and old["url"] == url else []
            self._save({"url": url, "api_key": api_key, "server_name": name, "libraries": keep})
        self.error = None

    def choose_libraries(self, ids: list[str]) -> dict[str, int]:
        chosen = [x for x in self.client().libraries() if x["id"] in {_item_id(i) for i in ids}]
        with self._save_lock:
            s = self._load()
            if s is None:
                raise JellyfinError("Jellyfin isn't connected")
            self._save(s | {"libraries": chosen})
        return self.sync()

    def disconnect(self) -> None:
        with self._sync_lock, self._save_lock:   # a sync under way would bring the titles back
            self._path.unlink(missing_ok=True)
            with db.session(self.cfg.db_path) as conn:
                forget_rows(conn)
        self.error = self.last_sync = None

    def sync(self) -> dict[str, int]:
        """Bring the library up to date. If the server can't be reached, nothing changes."""
        with self._sync_lock:
            s = self._load()
            if s is None:
                raise JellyfinError("Jellyfin isn't connected")
            client = Client(s["url"], s["api_key"])
            try:
                # Everything is fetched before anything is written, so a dropped connection can't
                # leave half the library marked as gone.
                by_library = {x["id"]: client.items(_item_id(x["id"])) for x in s.get("libraries", [])}
            except JellyfinError as e:
                self.error = str(e)
                raise
            with db.session(self.cfg.db_path) as conn:
                counts = store(conn, by_library)
                if counts["added"]:          # the first titles of a new station go straight on the air
                    ScheduleGenerator(conn, self.cfg.schedule).replace_stand_by()
            self.error, self.last_sync, self.pending = None, time.time(), counts["pending"]
            log.info("Jellyfin sync: %s", counts)
            return counts

    # ---- background sync ------------------------------------------------------------------------

    def start(self) -> None:
        threading.Thread(target=self._run, name="jellyfin", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            due = self.last_sync is None or self.error or self.pending or time.time() - self.last_sync > SYNC_EVERY_S
            if due and self.connected:
                try:
                    self.sync()
                except JellyfinError as e:
                    log.warning("Jellyfin sync: %s", e)
                except Exception:   # never let one odd answer end the worker
                    log.exception("Jellyfin sync")
            self._stop.wait(CHECK_EVERY_S)


def summary(counts: dict[str, int]) -> str:
    out = f"{counts['total']} titles from Jellyfin, {counts['added']} new"
    if counts["removed"]:
        out += f", {counts['removed']} no longer there"
    if counts["pending"]:
        out += f", {counts['pending']} that Jellyfin is still reading (added when they're ready)"
    if counts["skipped"]:
        out += f", {counts['skipped']} that can't be played"
    return out
