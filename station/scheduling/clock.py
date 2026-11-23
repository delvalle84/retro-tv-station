"""Broadcast-clock helpers. Slots are aligned to *local* midnight so programs start at :00 / :30."""

from __future__ import annotations

from datetime import datetime

EPSILON = 0.25  # seconds; gaps smaller than this are treated as zero


def local_midnight(ts: float) -> float:
    dt = datetime.fromtimestamp(ts)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def floor_to_slot(ts: float, slot_s: float) -> float:
    midnight = local_midnight(ts)
    return midnight + ((ts - midnight) // slot_s) * slot_s


def is_on_boundary(ts: float, slot_s: float) -> bool:
    return abs(ts - floor_to_slot(ts + EPSILON, slot_s)) < EPSILON


def next_boundary(ts: float, slot_s: float) -> float:
    """The first slot boundary strictly after ts (allowing for float error)."""
    return floor_to_slot(ts + EPSILON, slot_s) + slot_s


def daypart(ts: float) -> str:
    """A human programming-block name for a moment. Real blocks/templates arrive in Milestone 2."""
    dt = datetime.fromtimestamp(ts)
    h = dt.hour
    if dt.weekday() == 5 and 7 <= h < 12:
        return "Saturday Morning"
    if 5 <= h < 9:
        return "Early Morning"
    if 9 <= h < 17:
        return "Daytime"
    if 17 <= h < 20:
        return "Early Evening"
    if 20 <= h < 23:
        return "Prime Time"
    if h >= 23 or h < 2:
        return "Late Night"
    return "Overnight"
