"""Settings that can be changed from the dashboard, without editing station.toml or restarting.

Only what is changed there is saved, in data/settings.json, and it wins over config/station.toml.
Delete that file to go back to station.toml.

Playback, network and storage are left out on purpose: a wrong value there can stop the station from
starting, and the dashboard has no login, so it must never choose which program gets launched.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from station.config import Config

log = logging.getLogger(__name__)
_lock = threading.Lock()

SLOT_CHOICES = (10, 15, 20, 30, 60)

# (section, name) -> what it may hold. Text: shortest and longest. Numbers: lowest and highest.
TEXT = {("station", "name"): (1, 24), ("station", "tagline"): (0, 80)}
NUMBERS = {
    ("station", "channel"): (1, 99),
    ("schedule", "slot_minutes"): (min(SLOT_CHOICES), max(SLOT_CHOICES)),
    ("schedule", "horizon_hours"): (6, 336),
    ("schedule", "program_cooldown_hours"): (0, 8760),
    ("schedule", "series_cooldown_hours"): (0, 8760),
    ("schedule", "filler_cooldown_minutes"): (0, 10080),
    ("schedule", "sign_off_min"): (0, 1439),
    ("schedule", "sign_off_weekend_min"): (0, 1439),
    ("schedule", "sign_on_min"): (0, 1439),
}
CHOICES = {("schedule", "duplicates"): ("jellyfin", "station", "both")}
WHOLE = {("station", "channel"), ("schedule", "slot_minutes"), ("schedule", "sign_off_min"), ("schedule", "sign_off_weekend_min"),
         ("schedule", "sign_on_min")}
SWITCHES = {("library", "scan_on_start"), ("library", "look_up_cast"), ("schedule", "sign_off")}


def _clean_one(section: str, name: str, value: Any) -> Any:
    key, label = (section, name), name.replace("_", " ").capitalize()
    if key in TEXT:
        shortest, longest = TEXT[key]
        if not isinstance(value, str):
            raise ValueError(f"{label} must be text")
        value = value.strip()
        if not value.isprintable() or not shortest <= len(value) <= longest:
            raise ValueError(f"{label} must be {shortest} to {longest} characters on one line")
        return value
    if key in NUMBERS:
        lowest, highest = NUMBERS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{label} must be a number")
        if not lowest <= value <= highest:
            raise ValueError(f"{label} must be from {lowest} to {highest}")
        if key in WHOLE and value != int(value):
            raise ValueError(f"{label} must be a whole number")
        if name == "slot_minutes" and value not in SLOT_CHOICES:
            raise ValueError(f"{label} must be one of {', '.join(map(str, SLOT_CHOICES))}")
        return int(value) if value == int(value) else float(value)
    if key in CHOICES:
        if value not in CHOICES[key]:
            raise ValueError(f"{label} must be one of {', '.join(CHOICES[key])}")
        return value
    if key in SWITCHES:
        if not isinstance(value, bool):
            raise ValueError(f"{label} must be on or off")
        return value
    if key == ("library", "paths"):
        if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
            raise ValueError("Library folders must be a list of folders")
        paths = list(dict.fromkeys(p.strip() for p in value if p.strip()))
        if not paths:
            raise ValueError("Keep at least one library folder")
        return paths
    raise ValueError(f"{section}.{name} can't be changed from the dashboard")


def clean(changes: Any) -> dict[str, dict[str, Any]]:
    """Validate a partial update, {section: {name: value}}. Raises ValueError with a message for the user."""
    if not isinstance(changes, dict) or not all(isinstance(v, dict) for v in changes.values()):
        raise ValueError("Expected settings grouped by section")
    return {s: {n: _clean_one(s, n, v) for n, v in values.items()} for s, values in changes.items()}


def _apply(cfg: Config, values: dict[str, dict[str, Any]]) -> None:
    from station.config import resolve_path

    for section, fields in values.items():
        for name, value in fields.items():
            setattr(getattr(cfg, section), name,
                    [resolve_path(p) for p in value] if name == "paths" else value)


def snapshot(cfg: Config) -> dict[str, dict[str, Any]]:
    """Every setting the dashboard can change, as it is now, except the library folders."""
    out: dict[str, dict[str, Any]] = {}
    for section, name in (*TEXT, *NUMBERS, *CHOICES, *sorted(SWITCHES)):
        out.setdefault(section, {})[name] = getattr(getattr(cfg, section), name)
    return out


def _path(cfg: Config) -> Path:
    return cfg.data_dir / "settings.json"


def _read(path: Path) -> dict[str, dict[str, Any]]:
    """Saved settings. Anything unusable is skipped with a warning: it must never keep the station off air."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as e:
        log.warning("Ignoring unreadable %s: %s", path, e)
        return {}
    out: dict[str, dict[str, Any]] = {}
    for section, fields in (raw.items() if isinstance(raw, dict) else ()):
        for name, value in (fields.items() if isinstance(fields, dict) else ()):
            try:
                out.setdefault(section, {})[name] = _clean_one(section, name, value)
            except ValueError as e:
                log.warning("Ignoring a saved setting in %s: %s", path, e)
    return {s: f for s, f in out.items() if f}


def load_into(cfg: Config) -> None:
    """Put the saved dashboard settings on top of what station.toml said."""
    _apply(cfg, _read(_path(cfg)))


def update(cfg: Config, changes: Any) -> None:
    """Validate, save and apply a partial change. The running station reads `cfg` live, so no restart."""
    from station.config import resolve_path

    values = clean(changes)
    with _lock:
        if "paths" in values.get("library", {}):
            # A folder already in use may be on an unplugged drive; only a new one has to exist.
            known = set(cfg.library.paths)
            for p in values["library"]["paths"]:
                folder = resolve_path(p)
                if folder not in known and not folder.is_dir():
                    raise ValueError(f"Can't find the folder {p}")
        path = _path(cfg)
        saved = _read(path)
        for section, fields in values.items():
            saved.setdefault(section, {}).update(fields)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(saved, indent=1), encoding="utf-8")
        tmp.replace(path)
        _apply(cfg, values)
