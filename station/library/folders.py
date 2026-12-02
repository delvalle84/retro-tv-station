"""Folder browsing for the Settings page, so library folders are picked instead of typed.

The folders are on the computer running the station, which a browser's own file picker can't see.
The dashboard has no login, so this only ever lists folder names (plus how many videos a folder holds),
and only under the places media is normally kept. Anywhere else can still be set in station.toml.
"""

from __future__ import annotations

import os
import stat
import string
from pathlib import Path

from station.config import PROJECT_ROOT
from station.library.scanner import SKIP_FOLDERS, VIDEO_EXTENSIONS


_WINDOWS_HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM


def _is_hidden(e: os.DirEntry) -> bool:
    if e.name.startswith((".", "$")) or e.name.lower() in SKIP_FOLDERS:
        return True
    return bool(getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0) & _WINDOWS_HIDDEN)


def places() -> list[Path]:
    """Where browsing starts, and the only places it can reach."""
    if os.name == "nt":
        found = [Path(f"{letter}:\\") for letter in string.ascii_uppercase]
    else:
        found = [Path(p) for p in ("/mnt", "/media", "/run/media", "/srv", "/Volumes")]
    out: list[Path] = []
    for p in [*found, Path.home(), PROJECT_ROOT / "media"]:
        try:
            if p.is_dir() and p.resolve() not in out:
                out.append(p.resolve())
        except OSError:
            continue   # an empty card reader or a drive that isn't ready
    return out


def browse(path: str | None) -> dict:
    """Folders inside `path`, or the starting places without one. Raises ValueError with a message for the user."""
    roots = places()
    if not path:
        return {"path": None, "parent": None, "videos": 0,
                "folders": [{"name": f"Home folder ({p})" if p == Path.home().resolve() else str(p), "path": str(p)}
                            for p in roots]}
    try:
        here = Path(path).resolve()   # resolved first, so ".." and links can't lead out of the allowed places
    except (OSError, RuntimeError, ValueError):
        raise ValueError("That folder can't be opened from here") from None
    if not any(here.is_relative_to(r) for r in roots):
        raise ValueError("That folder can't be opened from here")
    folders, videos = [], 0
    try:
        with os.scandir(here) as entries:
            for e in entries:
                try:
                    if _is_hidden(e):
                        continue
                    if e.is_dir():
                        folders.append({"name": e.name, "path": str(here / e.name)})
                    elif Path(e.name).suffix.lower() in VIDEO_EXTENSIONS:
                        videos += 1
                except OSError:
                    continue
    except OSError:
        raise ValueError("Can't open that folder. Is the drive connected?") from None
    folders.sort(key=lambda f: f["name"].lower())
    return {"path": str(here), "parent": None if here in roots else str(here.parent),
            "videos": videos, "folders": folders}
