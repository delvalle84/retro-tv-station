"""The getting-started list on a new station's home page. Shown until it's put away; never on a station that was already running."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from station import db
from station.config import Config

log = logging.getLogger(__name__)

STEPS = ("name", "picture")          # ticked by hand; the rest show in the library and the AI connection


def _path(cfg: Config) -> Path:
    return cfg.data_dir / "welcome.json"


def _read(cfg: Config) -> dict | None:
    try:
        d = json.loads(_path(cfg).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def _save(cfg: Config, d: dict) -> None:
    tmp = _path(cfg).with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    tmp.replace(_path(cfg))


def at_startup(cfg: Config) -> None:
    """Decide once, the first time this station runs: it's new if it has never had a title."""
    if _read(cfg) is None:
        with db.session(cfg.db_path) as conn:
            new = conn.execute("SELECT 1 FROM media LIMIT 1").fetchone() is None
        _save(cfg, {"open": new, "done": []})


def state(cfg: Config) -> dict | None:
    d = _read(cfg)
    if not d or d.get("open") is not True:
        return None
    done = d.get("done")
    return {"done": [s for s in STEPS if isinstance(done, list) and s in done]}


def tick(cfg: Config, step: str) -> None:
    if step not in STEPS:
        raise ValueError("No such step")
    now = state(cfg)
    if now is not None:
        _save(cfg, {"open": True, "done": sorted({*now["done"], step})})


def close(cfg: Config) -> None:
    _save(cfg, {"open": False, "done": []})
