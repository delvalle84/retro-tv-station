"""Puts a new version in place, and takes it out again if it doesn't work.

After an update the first start is on trial: `python -m station run` calls on_start() before anything else is imported,
and the station confirms itself once its dashboard has answered for a while. If that hasn't happened after a few starts,
the version before comes back on its own. Standard library only, and deliberately small: this file has to work when
the rest of a new version doesn't.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_STARTS = 3
TRIAL_S = 900            # a start that hasn't confirmed itself by then counts as failed (the first scan can be slow)


def _file(root: Path) -> Path:
    return root / ".update.json"


def read(root: Path = ROOT) -> dict:
    """What the last update did: {"state": "trying" | "done" | "failed", "from", "to", ...}. Empty if there was none."""
    try:
        d = json.loads(_file(root).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(root: Path, d: dict) -> None:
    tmp = _file(root).with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(_file(root))


def _remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)


def _sync() -> None:
    if hasattr(os, "sync"):
        os.sync()          # a Pi can lose power at any moment; make sure the files are really on the card


def _schema(db: Path) -> int | None:
    if not db.exists():
        return None
    conn = sqlite3.connect(db)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def swap(new: dict[str, Path], old_version: str, new_version: str, db: Path, db_backup: Path, root: Path = ROOT) -> None:
    """Move each new file or folder into place, keeping what was there as NAME.previous."""
    for name in new:
        _remove(root / f"{name}.previous")
    _sync()
    moved: list[str] = []
    try:
        for name, source in new.items():
            (root / name).rename(root / f"{name}.previous")
            moved.append(name)
            source.rename(root / name)
        _write(root, {"state": "trying", "from": old_version, "to": new_version, "starts": 0, "at": time.time(),
                      "names": list(new), "db": str(db), "db_backup": str(db_backup), "schema": _schema(db_backup)})
    except OSError:
        _put_back(moved, root)
        raise
    _sync()


def _put_back(names: list[str], root: Path) -> None:
    for name in names:
        previous = root / f"{name}.previous"
        if previous.exists():
            _remove(root / f"{name}.failed")
            if (root / name).exists():
                (root / name).rename(root / f"{name}.failed")
            previous.rename(root / name)
            _remove(root / f"{name}.failed")


def roll_back(root: Path = ROOT) -> None:
    d = read(root)
    # Station history since the update is kept unless the new version changed the database in a way the old one may not know.
    db, backup = Path(d["db"]), Path(d["db_backup"])
    if backup.exists() and _schema(db) != d.get("schema"):
        for extra in ("-wal", "-shm"):
            Path(f"{db}{extra}").unlink(missing_ok=True)
        shutil.copyfile(backup, db)
    _put_back(d["names"], root)
    _write(root, d | {"state": "failed"})
    _sync()


def on_start(root: Path = ROOT) -> None:
    """Called first thing by `station run`. Does nothing unless an update is on trial."""
    d = read(root)
    if d.get("state") != "trying":
        return
    if d.get("starts", 0) >= MAX_STARTS:
        print(f"UHF 13 {d.get('to')} didn't start; going back to {d.get('from')}", file=sys.stderr, flush=True)
        roll_back(root)
        os.execv(sys.executable, [sys.executable, "-m", "station", *sys.argv[1:]])
        return
    _write(root, d | {"starts": d.get("starts", 0) + 1})

    def give_up():
        time.sleep(TRIAL_S)
        if read(root).get("state") == "trying":
            os._exit(1)      # started but never came up; systemd starts it again, which counts as another try

    threading.Thread(target=give_up, name="update-trial", daemon=True).start()


def confirm(root: Path = ROOT) -> bool:
    """The new version works. Returns whether there was one on trial."""
    d = read(root)
    if d.get("state") != "trying":
        return False
    _write(root, d | {"state": "done"})
    _remove(root / ".venv.previous")     # large, and the version before runs with the newer packages too
    return True
