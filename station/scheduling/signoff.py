"""When the station is off the air. The hours are the owner's; the last program of the day always finishes first."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import PurePath

from station.config import ScheduleConfig

BLOCK = "Off the air"
KIND = "off_air"
MIN_OFF_S = 20 * 60          # a film that ran almost until sign-on isn't worth signing off after
MAX_FILM_S = 10 * 60         # longest sign-off or sign-on film
NOON = 12 * 60

FOLDERS = {"signoff": "off", "sign-off": "off", "sign off": "off", "signon": "on", "sign-on": "on", "sign on": "on"}


def role(path: str) -> str | None:
    """Whether a file is for signing "off" or "on", by the folder it's in. Those never fill ordinary breaks."""
    return next((FOLDERS[p.lower()] for p in PurePath(path.replace("\\", "/")).parts[:-1] if p.lower() in FOLDERS), None)


def _at(day: datetime, minute: int) -> datetime:
    """A wall-clock time on a day, so hours stay right across a clock change."""
    return day.replace(hour=minute // 60, minute=minute % 60)


def _nights(t: float, cfg: ScheduleConfig):
    """(off, on) for the nights around t, in order. A time after midnight belongs to the evening before it."""
    if not cfg.sign_off:
        return
    today = datetime.fromtimestamp(t).replace(hour=0, minute=0, second=0, microsecond=0)
    for i in (-2, -1, 0, 1):
        evening = today + timedelta(days=i)
        minute = cfg.sign_off_weekend_min if evening.weekday() in (4, 5) else cfg.sign_off_min
        if minute == cfg.sign_on_min:
            continue
        off = _at(evening if minute >= NOON else evening + timedelta(days=1), minute)
        on = _at(off.replace(hour=0, minute=0), cfg.sign_on_min)
        if on <= off:
            on = _at(on.replace(hour=0, minute=0) + timedelta(days=1), cfg.sign_on_min)
        if on - off <= timedelta(hours=18):          # mixed-up hours must not take the station off all day
            yield off.timestamp(), on.timestamp()


def back_at(t: float, cfg: ScheduleConfig) -> float | None:
    """If the station should be off the air at t, when it comes back."""
    return next((on for off, on in _nights(t, cfg) if off - 0.25 <= t < on - MIN_OFF_S), None)


def next_off(t: float, cfg: ScheduleConfig) -> float | None:
    return next((off for off, _ in _nights(t, cfg) if off > t), None)


def describe(cfg: ScheduleConfig) -> str | None:
    """For the director."""
    if not cfg.sign_off:
        return None
    hm = lambda m: f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
    weekend = f" ({hm(cfg.sign_off_weekend_min)} on Friday and Saturday nights)" if cfg.sign_off_weekend_min != cfg.sign_off_min else ""
    return f"The station signs off at {hm(cfg.sign_off_min)}{weekend} and returns at {hm(cfg.sign_on_min)}. Nothing is scheduled in between, whatever the blocks say."

