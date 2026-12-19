"""Tidy film file names into "Title (Year).ext", the name the scanner reads best.

`propose` looks at the films the station already knows and suggests a name for each whose file name is
messy: dots or underscores for spaces, release tags (1080p, BluRay, x264, the group), a bare year, run-together
words or ALL CAPS. A film that has no year in its name gets one from Wikidata when the match is clear: only
titles are sent, and only when Settings allows Wikipedia lookups. Answers are kept in the data folder, so the
second look is quick.

Only films are touched (not episodes, ads or bumpers), and only in their own folder, never moved. Clean names
without a year are filled in only for a film on its own: at the top of the drive or in a folder named after
it, not in a collection folder such as "MonsterVision Vol 1".

`apply` renames, moves subtitle files along ("Old.en.srt" follows "Old.mp4"), points the database at the
new path so the film keeps its id (and with it its schedule, tags, notes and collections), and writes an
undo list to the data folder. It never overwrites, and it leaves alone the film that is on air.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from station.library.duplicates import plain

log = logging.getLogger(__name__)

SUBTITLES = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup"}
MAX_LOOKUPS = 40                 # per look; the rest wait for the next one
LOOKUP_PAUSE_S = 0.5

_BAD = re.compile(r'[<>"/\\|?*]')
_TAGS = re.compile(
    r"\b(\d{3,4}p|[48]k|x26[45]|h\.?26[45]|hevc|avc|xvid|divx|blu-?ray|brrip|bdrip|web-?(dl|rip)?|dvd-?rip|dvd|hdtv|hdrip|"
    r"remux|remastered|restored|proper|repack|uncut|extended|unrated|criterion|aac\d?|ac3|dts|5\.1|2\.0|10bit|yify|yts|rarbg|"
    r"eng(lish)?\s*subs?|subs?|japanese|french|italian|german|spanish)\b.*$", re.I)
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into", "of", "on", "or", "the", "to", "vs", "with"}

Lookup = Callable[[str, "int | None"], "tuple[str, int] | None"]


def _title_case(t: str) -> str:
    out = []
    for i, w in enumerate(t.split(" ")):
        lw = w.lower()
        out.append(lw if i and lw in _SMALL else lw[:1].upper() + lw[1:])
    return " ".join(out)


def guess(stem: str) -> tuple[str, int | None]:
    """The title and year a messy file name stands for."""
    s = re.sub(r"\[[^\]]*\]|\{[^}]*\}", " ", stem).strip()        # [TGx], [88]
    s = re.sub(r"_\s", " - ", s)                                   # "Lone Wolf and Cub_ 1" was "Cub: 1"
    year = None
    lead = re.match(r"((?:19|20)\d{2})[-._]+(?=[A-Za-z])", s)        # 1962-sanjuro-1080p; not "2001 A Space Odyssey"
    if lead:
        year, s = int(lead.group(1)), s[lead.end():]
    if " " not in s:
        s = re.sub(r"[._]+", " ", s)                               # Dotted.Release.Name, Under_Scored
        if lead or (s.islower() and s.count("-") > 1):
            s = s.replace("-", " ")                                # sanjuro-1080p
        s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)                 # ScarletStreet
        s = re.sub(r"(?<=[A-Za-z])(?=(?:19|20)\d{2}\b)", " ", s)   # Street1945
    else:
        s = s.replace("_", " ")
    paren = None if year else re.search(r"\(((?:19|20)\d{2})\)", s)
    if year:
        pass
    elif paren:
        year = int(paren.group(1))
        s = s[:paren.start()]                                      # "Deep Red (1975) - 1080p": the rest is tags
    else:
        # A bare year ends the title, unless it is the title's first word ("2001 A Space Odyssey").
        for m in _YEAR.finditer(s):
            if s[:m.start()].strip(" -."):
                year, s = int(m.group(1)), s[:m.start()]
                break
    s = _TAGS.sub("", s)
    s = re.sub(r"\(\s*\)", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -.,")
    if s and (s.islower() or s.isupper()):
        s = _title_case(s)
    return s, year


def name_for(title: str, year: int | None) -> str:
    t = _BAD.sub("", title.replace(":", " -"))
    t = re.sub(r"\s+", " ", t).strip(" .")
    return f"{t} ({year})" if year else t


def _is_alone(root: str, path: Path, title: str) -> bool:
    """At the top of its drive, or in a folder named after it."""
    folder = path.parent
    return str(folder) == str(Path(root)) or plain(guess(folder.name)[0]) == plain(title)


class Titles:
    """Films found on Wikidata, kept in the data folder: plain title (and year) -> [title, year], or None for no
    clear answer. The title is Wikidata's own spelling: "Logans Run" comes back "Logan's Run"."""

    def __init__(self, file: Path, get: Callable[..., dict] | None):
        self.file, self.get, self.looked = file, get, 0
        try:
            self.known: dict[str, list | None] = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.known = {}

    def __call__(self, title: str, year: int | None) -> tuple[str, int] | None:
        key = f"{plain(title)}|{year or ''}"
        if key not in self.known:
            if self.get is None or self.looked >= MAX_LOOKUPS:
                return None
            from station.library import wiki
            self.looked += 1
            if self.looked > 1:
                time.sleep(LOOKUP_PAUSE_S)
            try:
                found = [e for e in wiki.search(self.get, title, wiki.FILMS) if plain(title) in wiki._called(e)]
            except Exception as e:  # noqa: BLE001 - a failed lookup leaves the name as guessed, to look again next time
                log.info("Looking up %r: %s", title, e)
                return None
            if year:
                found = [e for e in found if any(abs(y - year) <= 1 for y in wiki._years(e))]
            films = {(self._label(e, title), min(wiki._years(e))) for e in found if wiki._years(e)}
            self.known[key] = list(films.pop()) if len(films) == 1 else None
        hit = self.known[key]
        return (hit[0], year or hit[1]) if hit else None

    @staticmethod
    def _label(entity: dict, title: str) -> str:
        label = ((entity.get("labels") or {}).get("en") or {}).get("value") or ""
        return label if plain(label) == plain(title) else title

    def save(self) -> None:
        try:
            self.file.write_text(json.dumps(self.known, indent=0, sort_keys=True), encoding="utf-8")
        except OSError:
            pass


def on_air_ids(conn, now: float | None = None) -> set[int]:
    now = time.time() if now is None else now
    return {r[0] for r in conn.execute("SELECT media_id FROM schedule_entry WHERE start_ts <= ? AND end_ts > ? AND media_id IS NOT NULL", (now, now))}


def propose(conn, years: Lookup) -> list[dict[str, Any]]:
    """Films whose file name could be tidier, with the suggested name."""
    rows = conn.execute(
        "SELECT id, path, root, title, year, user_edited FROM media "
        "WHERE kind = 'program' AND series_id IS NULL AND available = 1 AND path NOT LIKE 'jellyfin://%' ORDER BY path").fetchall()
    out = []
    for mid, path_s, root, db_title, db_year, edited in rows:
        path = Path(path_s)
        stem = path.stem
        if edited:                                  # the user's own title and year from the Library
            title, year = db_title, db_year
        else:
            title, year = guess(stem)
        if not title:
            continue
        messy = name_for(title, year) != stem
        looked_up = False
        if not edited and (messy or (not year and _is_alone(root, path, title))):
            hit = years(title, year)
            if hit:
                looked_up = not year
                title, year = hit
        new = name_for(title, year)
        if new == stem or not (messy or looked_up):
            continue
        out.append({"id": mid, "folder": str(path.parent), "old": path.name, "new": new + path.suffix,
                    "year_found": looked_up, "no_year": not year})
    return out


def _subtitles(folder: Path, old_stem: str, new_stem: str) -> list[tuple[Path, Path]]:
    pairs = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return pairs
    for name in names:
        p = folder / name
        rest = name[len(old_stem):]
        if p.suffix.lower() in SUBTITLES and name.startswith(old_stem) and rest.startswith("."):
            pairs.append((p, folder / (new_stem + rest)))
    return pairs


class TidyError(Exception):
    """A message for the user."""


def apply(conn, renames: list[dict[str, Any]], undo_dir: Path, now: float | None = None) -> dict[str, Any]:
    """renames: [{"id", "new"}] with new a file name (no folders). Renames each, keeps the database in step."""
    airing = on_air_ids(conn, now)
    done: list[dict[str, Any]] = []
    skipped: list[str] = []
    undo: list[tuple[str, str]] = []
    for r in renames:
        row = conn.execute("SELECT path FROM media WHERE id = ? AND kind = 'program' AND series_id IS NULL", (r["id"],)).fetchone()
        if not row:
            continue
        src = Path(row[0])
        new_name = str(r.get("new") or "").strip()
        stem = Path(new_name).stem if Path(new_name).suffix.lower() == src.suffix.lower() else new_name
        stem = name_for(stem, None)
        if not stem or stem == src.stem:
            continue
        dst = src.with_name(stem + src.suffix)
        if r["id"] in airing:
            skipped.append(f"{src.name}: on the air right now. Try again after it ends.")
            continue
        if dst.exists() and dst.resolve() != src.resolve():
            skipped.append(f"{src.name}: {dst.name} is already there.")
            continue
        if conn.execute("SELECT 1 FROM media WHERE path = ? AND id != ?", (str(dst), r["id"])).fetchone():
            skipped.append(f"{src.name}: the Library already has a {dst.name}.")
            continue
        subs = _subtitles(src.parent, src.stem, stem)
        try:
            src.rename(dst)
        except PermissionError:
            raise TidyError("The station can't rename files on this drive. It is mounted read-only.") from None
        except OSError as e:
            skipped.append(f"{src.name}: {e.strerror or e}")
            continue
        undo.append((str(dst), str(src)))
        conn.execute("UPDATE media SET path = ? WHERE id = ?", (str(dst), r["id"]))
        conn.commit()                    # each rename is on disk the moment it's done; so is its new path
        for s_old, s_new in subs:
            if not s_new.exists():
                try:
                    s_old.rename(s_new)
                    undo.append((str(s_new), str(s_old)))
                except OSError as e:
                    log.warning("Subtitle %s: %s", s_old, e)
        done.append({"id": r["id"], "name": dst.name})
    undo_file = None
    if undo:
        undo_dir.mkdir(parents=True, exist_ok=True)
        undo_file = undo_dir / f"rename-undo-{time.strftime('%Y%m%d-%H%M%S')}.csv"
        with undo_file.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["now_at", "was"])
            w.writerows(undo)
    log.info("Tidied %d file names, skipped %d", len(done), len(skipped))
    return {"renamed": done, "skipped": skipped, "undo_file": str(undo_file) if undo_file else None}
