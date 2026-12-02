"""Backups: one zip with everything that was set up on the station, and putting one back.

Inside: the database (library details, series, collections, blocks, schedule, air history, Director conversations), the
dashboard's settings, the picture settings and when programming meetings are held. Left out: the films themselves, and the AI
and Jellyfin keys, because a backup gets copied to phones and clouds.

A restore is checked first, then left for the next start (apply_pending), before anything has the database open. If the
library drive has another name on this station, as on a new SD card, its folder is found by looking for the backup's files.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

from station import __version__, db, settings, welcome
from station.config import Config
from station.library import folders
from station.scheduling.generator import ScheduleGenerator

log = logging.getLogger(__name__)

FORMAT = 1
APP = "uhf13"
MAX_UPLOAD = 300_000_000
MAX_DB = 1_000_000_000
MAX_JSON = 1_000_000
JSON_FILES = ("picture.json", "meetings.json")
KEEP = {"auto": 7, "before-restore": 3}        # automatic copies on the station itself
UPLOADED = "uploaded.zip"
CHECK_EVERY_S, FIRST_S, DAILY_S = 3600, 600, 23.5 * 3600
SAMPLE = 40                                    # files looked for when finding where a library folder went


class BackupError(Exception):
    """A message for the user."""


def folder(cfg: Config) -> Path:
    return cfg.data_dir / "backups"


def _pending(cfg: Config) -> Path:
    return cfg.data_dir / "restore-pending.zip"


def _result(cfg: Config) -> Path:
    return cfg.data_dir / "restore-result.json"


# ---- making one ----

def create(cfg: Config, path: Path) -> None:
    """Write a backup of the running station to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".making-") as tmp:
        copy = Path(tmp) / "station.db"
        db.copy(cfg.db_path, copy)
        conn = sqlite3.connect(copy)
        try:
            conn.execute("PRAGMA journal_mode = DELETE")       # everything in the one file
        finally:
            conn.close()
        manifest = {"app": APP, "format": FORMAT, "version": __version__, "created": time.time(), "name": cfg.station.name,
                    "settings": settings.snapshot(cfg), "folders": [os.path.normpath(str(p)) for p in cfg.library.paths]}
        part = Path(tmp) / "backup.zip"
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps(manifest, indent=1))
            z.write(copy, "station.db")
            for name in JSON_FILES:
                if (cfg.data_dir / name).is_file():
                    z.write(cfg.data_dir / name, name)
        part.replace(path)


def keep_copy(cfg: Config, kind: str) -> Path:
    """Make a copy that stays on the station, and drop the oldest of its kind."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = folder(cfg) / f"{kind}-{stamp}.zip"
    create(cfg, path)
    for old in sorted(folder(cfg).glob(f"{kind}-*.zip"))[:-KEEP[kind]]:
        old.unlink(missing_ok=True)
    return path


def copies(cfg: Config) -> list[dict]:
    """The copies kept on the station, newest first."""
    out = []
    for kind in KEEP:
        for p in folder(cfg).glob(f"{kind}-*.zip"):
            try:
                st = p.stat()
            except OSError:
                continue
            out.append({"name": p.name, "kind": kind, "created": st.st_mtime, "bytes": st.st_size})
    return sorted(out, key=lambda c: -c["created"])


class Daily:
    """One copy a day, so a mistake can be undone."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="backups", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        wait = FIRST_S
        while not self._stop.wait(wait):
            wait = CHECK_EVERY_S
            try:
                self.make_if_due()
            except Exception:             # a full card, say; never a reason to stop trying
                log.exception("Daily backup")

    def make_if_due(self) -> bool:
        last = max((c["created"] for c in copies(self.cfg) if c["kind"] == "auto"), default=0)
        if 0 <= time.time() - last < DAILY_S:
            return False
        keep_copy(self.cfg, "auto")
        return True


# ---- checking one ----

def find(cfg: Config, name: str) -> Path:
    if re.fullmatch(r"(auto|before-restore)-[0-9-]{1,20}\.zip|uploaded\.zip", name) and (folder(cfg) / name).is_file():
        return folder(cfg) / name
    raise BackupError("That backup isn't there any more")


def _extract(z: zipfile.ZipFile, name: str, limit: int, to: Path) -> None:
    """Copy one file out, counting what really comes out instead of trusting the size the zip claims."""
    left = limit
    with z.open(name) as src, open(to, "wb") as dst:
        while chunk := src.read(1 << 20):
            left -= len(chunk)
            if left < 0:
                raise BackupError("That file is too large to be a backup")
            dst.write(chunk)


def _is_windows(path: str) -> bool:
    return bool(re.match(r"[A-Za-z]:[\\/]|\\\\", path))


def _pure(path: str) -> PurePath:
    return PureWindowsPath(path) if _is_windows(path) else PurePosixPath(path)


def unpack(path: Path, into: Path) -> dict:
    """Take a backup apart and check it. Returns its manifest. Raises BackupError if it can't be used."""
    not_one = BackupError("That isn't a UHF 13 backup, or it's damaged")
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if not {"manifest.json", "station.db"} <= names:
                raise not_one
            _extract(z, "manifest.json", MAX_JSON, into / "manifest.json")
            manifest = json.loads((into / "manifest.json").read_text(encoding="utf-8"))
            if not isinstance(manifest, dict) or manifest.get("app") != APP:
                raise not_one
            if not isinstance(manifest.get("format"), int) or manifest["format"] > FORMAT:
                raise BackupError("This backup was made by a newer version. Update this station first.")
            _extract(z, "station.db", MAX_DB, into / "station.db")
            for name in JSON_FILES:
                if name in names:
                    _extract(z, name, MAX_JSON, into / name)
                    if not isinstance(json.loads((into / name).read_text(encoding="utf-8")), dict):
                        raise not_one
        if (not isinstance(manifest.get("created"), (int, float)) or not isinstance(manifest.get("folders"), list)
                or not all(isinstance(f, str) for f in manifest["folders"])):
            raise not_one
        manifest["settings"] = settings.clean(manifest.get("settings"))
        manifest["name"] = str(manifest.get("name") or "")[:24]
        conn = sqlite3.connect(into / "station.db")
        try:
            conn.execute("PRAGMA trusted_schema = OFF")
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise not_one
            if conn.execute("PRAGMA user_version").fetchone()[0] > db.SCHEMA_VERSION:
                raise BackupError("This backup was made by a newer version. Update this station first.")
            if conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type IN ('trigger', 'view') OR sql LIKE 'CREATE VIRTUAL%'").fetchone()[0]:
                raise not_one                 # the station makes none, and they could run things of their own
            for (p,) in conn.execute("SELECT path FROM media"):
                # Anything else could be an address the player would go and fetch.
                if not (p.startswith("/") or _is_windows(p) or re.fullmatch(r"jellyfin://[0-9A-Za-z-]{1,64}", p)) or ".." in _pure(p).parts:
                    raise not_one
            count = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
            manifest["counts"] = {"titles": count("SELECT COUNT(*) FROM media WHERE kind = 'program' AND available = 1"),
                                  "blocks": count("SELECT COUNT(*) FROM block_template"), "collections": count("SELECT COUNT(*) FROM collection")}
        finally:
            conn.close()
    except (zipfile.BadZipFile, sqlite3.Error, ValueError, KeyError, EOFError, NotImplementedError, RuntimeError, OSError) as e:
        log.warning("Unusable backup: %s", e)
        raise not_one from None
    return manifest


def summary(cfg: Config, name: str) -> dict:
    """What a backup holds, to show before anyone says yes."""
    path = find(cfg, name)
    with tempfile.TemporaryDirectory(dir=folder(cfg), prefix=".checking-") as tmp:
        m = unpack(path, Path(tmp))
        where = locate(cfg, m["folders"], Path(tmp) / "station.db")
    return {"name": name, "created": m["created"], "station": m["name"], "version": str(m.get("version", ""))[:20], **m["counts"],
            "missing": [f for f, found in where.items() if found is None],
            "moved": [{"from": f, "to": found} for f, found in where.items() if found and found != f]}


# ---- putting one back ----

def request(cfg: Config, name: str) -> None:
    """Check it once more and leave it for the next start."""
    path = find(cfg, name)
    summary(cfg, name)
    part = _pending(cfg).with_suffix(".part")
    shutil.copyfile(path, part)
    part.replace(_pending(cfg))


def result(cfg: Config) -> dict | None:
    """How the last restore went."""
    try:
        d = json.loads(_result(cfg).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _relative(path: str, root: str) -> tuple[str, ...] | None:
    try:
        return _pure(path).relative_to(_pure(root)).parts
    except ValueError:
        return None


def locate(cfg: Config, roots: list[str], database: Path) -> dict[str, str | None]:
    """Where each of the backup's library folders is on this station: the same place, somewhere else with the same files in
    it, or None."""
    here = {os.path.normpath(str(p)) for p in cfg.library.paths}
    out: dict[str, str | None] = {}
    candidates: list[Path] | None = None
    conn = sqlite3.connect(database)
    try:
        paths = [p for (p,) in conn.execute("SELECT path FROM media WHERE available = 1 AND path NOT LIKE 'jellyfin://%' ORDER BY id")]
    finally:
        conn.close()
    for root in roots:
        native = _is_windows(root) == (os.name == "nt")
        inside = [r for r in (_relative(p, root) for p in paths) if r]
        sample = inside[::max(1, len(inside) // SAMPLE)][:SAMPLE]
        there = lambda base: sum(base.joinpath(*r).is_file() for r in sample)  # noqa: E731, B023
        if native and ((Path(root).is_dir() and (not sample or there(Path(root)))) or root in here and not Path(root).is_dir()):
            out[root] = root               # or it's this station's own folder, on a drive that's only unplugged
            continue
        if candidates is None:
            candidates = _places(cfg)
        best = max(candidates, key=there, default=None) if sample else None
        if best is not None and there(best) * 2 >= len(sample):
            out[root] = os.path.normpath(str(best))
        else:
            out[root] = root if native and Path(root).is_dir() else None
    return out


def _places(cfg: Config) -> list[Path]:
    """Folders a library could be in: this station's own, the drives, and one or two levels inside where drives appear."""
    out = list(cfg.library.paths)
    for place in folders.places():
        out.append(place)
        try:
            inner = [d for d in place.iterdir() if d.is_dir() and not d.name.startswith((".", "$"))][:50]
            out += inner
            if place.name == "media" and place.parent == Path("/"):      # /media/<user>/<drive>
                out += [d for i in inner for d in i.iterdir() if d.is_dir()][:50]
        except OSError:
            continue
    return list(dict.fromkeys(out))


def _move(conn: sqlite3.Connection, old: str, new: str) -> None:
    for mid, path, root in conn.execute("SELECT id, path, root FROM media WHERE path NOT LIKE 'jellyfin://%'").fetchall():
        inside = _relative(path, old)
        if inside is None:
            continue
        inner_root = _relative(root, old)
        conn.execute("UPDATE OR IGNORE media SET path = ?, root = ? WHERE id = ?",
                     (os.path.normpath(os.path.join(new, *inside)), os.path.normpath(os.path.join(new, *(inner_root or ()))), mid))


def apply_pending(cfg: Config) -> bool:
    """Called at startup, before anything else opens the database. Returns whether the station's data was replaced."""
    if not _pending(cfg).exists():
        return False
    try:
        _apply(cfg)
        return True
    except Exception as e:                # the station goes on with what it has
        log.exception("The restore failed")
        _save_json(_result(cfg), {"ok": False, "at": time.time(), "error": str(e) if isinstance(e, BackupError) else
                                  "Something went wrong. Details are in the station's log."})
        return False
    finally:
        _pending(cfg).unlink(missing_ok=True)


def _save_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def _apply(cfg: Config) -> None:
    with tempfile.TemporaryDirectory(dir=cfg.data_dir, prefix=".restore-") as tmp:
        new = Path(tmp)
        m = unpack(_pending(cfg), new)
        where = locate(cfg, m["folders"], new / "station.db")
        db.init_db(new / "station.db")                # brings an older backup up to this version
        missing = [f for f, found in where.items() if found is None]
        conn = db.connect(new / "station.db")
        try:
            for old, found in where.items():
                if found and found != old:
                    _move(conn, old, found)
            if not (cfg.data_dir / "jellyfin.json").exists():      # back again, details and all, once it's connected
                conn.execute("UPDATE media SET available = 0 WHERE path LIKE 'jellyfin://%'")
            for f in missing:
                for mid, path in conn.execute("SELECT id, path FROM media WHERE available = 1").fetchall():
                    if _relative(path, f) is not None:
                        conn.execute("UPDATE media SET available = 0 WHERE id = ?", (mid,))
            # Titles that aren't here would be long stretches of "please stand by", so the schedule is made again from the first one.
            first = conn.execute("SELECT MIN(start_ts) FROM schedule_entry WHERE end_ts > ? AND media_id IN "
                                 "(SELECT id FROM media WHERE available = 0)", (time.time(),)).fetchone()[0]
            if first is not None:
                ScheduleGenerator(conn, cfg.schedule).regenerate_from(first)
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA journal_mode = DELETE")
        finally:
            conn.close()

        values = m["settings"]
        paths = list(dict.fromkeys(f for f in where.values() if f)) or [str(p) for p in cfg.library.paths]
        values.setdefault("library", {})["paths"] = paths
        _save_json(new / "settings.json", values)
        if (new / "meetings.json").exists():          # an old date there would hold (and bill) a meeting straight away
            then, now = (_json(p) for p in (new / "meetings.json", cfg.data_dir / "meetings.json"))
            runs = [d["last_run"] for d in (then, now) if isinstance(d.get("last_run"), (int, float))]
            _save_json(new / "meetings.json", then | {"last_run": max(runs, default=None)})

        if cfg.db_path.exists():
            keep_copy(cfg, "before-restore")
        for extra in ("-wal", "-shm"):
            Path(f"{cfg.db_path}{extra}").unlink(missing_ok=True)
        for name in ("station.db", "settings.json", *JSON_FILES):
            if (new / name).exists():
                (new / name).replace(cfg.data_dir / name)
            else:
                (cfg.data_dir / name).unlink(missing_ok=True)
    shutil.rmtree(cfg.thumb_dir, ignore_errors=True)  # named by title number, which can differ; made again as they're needed
    welcome.close(cfg)                                # it has been set up already
    _save_json(_result(cfg), {"ok": True, "at": time.time(), "created": m["created"], "missing": missing})
    log.info("Restored the backup of %s (%s)", time.strftime("%Y-%m-%d %H:%M", time.localtime(m["created"])), m["counts"])


def _json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}
