"""Recurring programming blocks ("Saturday Morning Cartoons, Sat 07:00–11:00").

A block constrains *which* programs are eligible during its window. The generator still does all
the timing. Blocks can cross midnight (e.g. 23:00–03:00): the day list refers to the day the block
*starts*.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


@dataclass(frozen=True)
class BlockFilters:
    collections: tuple[int, ...] = ()
    series: tuple[int, ...] = ()
    tags: tuple[str, ...] = ()
    year_min: int | None = None
    year_max: int | None = None

    @classmethod
    def from_json(cls, raw: str | dict | None) -> "BlockFilters":
        d = json.loads(raw) if isinstance(raw, str) else (raw or {})
        return cls(
            collections=tuple(int(x) for x in d.get("collections", [])),
            series=tuple(int(x) for x in d.get("series", [])),
            tags=tuple(str(t).strip().lower() for t in d.get("tags", []) if str(t).strip()),
            year_min=d.get("year_min"),
            year_max=d.get("year_max"),
        )

    def to_dict(self) -> dict:
        return {"collections": list(self.collections), "series": list(self.series), "tags": list(self.tags),
                "year_min": self.year_min, "year_max": self.year_max}

    @property
    def has_sources(self) -> bool:
        return bool(self.collections or self.series or self.tags)

    def describe(self, names: dict[str, dict[int, str]] | None = None) -> str:
        names = names or {}
        parts = []
        if self.collections:
            parts.append("collections " + ", ".join(names.get("collection", {}).get(i, f"#{i}") for i in self.collections))
        if self.series:
            parts.append("series " + ", ".join(names.get("series", {}).get(i, f"#{i}") for i in self.series))
        if self.tags:
            parts.append("tags " + ", ".join(self.tags))
        if self.year_min or self.year_max:
            parts.append(f"years {self.year_min or '…'}–{self.year_max or '…'}")
        return "; ".join(parts) or "any program"


@dataclass(frozen=True)
class BlockTemplate:
    id: int
    name: str
    days: tuple[int, ...]
    start_min: int
    end_min: int
    filters: BlockFilters = field(default_factory=BlockFilters)
    priority: int = 0
    color: str | None = None
    enabled: bool = True
    start_date: str | None = None  # YYYY-MM-DD: first day an occurrence may start (one-off/seasonal)
    end_date: str | None = None    # YYYY-MM-DD: last day an occurrence may start
    notes: str | None = None
    created_by: str = "user"

    @property
    def crosses_midnight(self) -> bool:
        return self.end_min <= self.start_min

    def window_containing(self, ts: float) -> tuple[float, float] | None:
        """If the block is on air at ts, return (start_ts, end_ts) of that occurrence."""
        dt = datetime.fromtimestamp(ts)
        midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        minute = dt.hour * 60 + dt.minute + dt.second / 60
        candidates = [(midnight, dt.weekday())]
        if self.crosses_midnight:
            candidates.append((midnight - timedelta(days=1), (dt.weekday() - 1) % 7))
        for day_start, weekday in candidates:
            if weekday not in self.days:
                continue
            day = day_start.strftime("%Y-%m-%d")
            if (self.start_date and day < self.start_date) or (self.end_date and day > self.end_date):
                continue
            start = day_start + timedelta(minutes=self.start_min)
            end = day_start + timedelta(minutes=self.end_min + (1440 if self.crosses_midnight else 0))
            if start.timestamp() <= ts < end.timestamp():
                return start.timestamp(), end.timestamp()
        return None

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "days": list(self.days), "start_min": self.start_min,
                "end_min": self.end_min, "filters": self.filters.to_dict(), "priority": self.priority,
                "color": self.color, "enabled": self.enabled, "start_date": self.start_date,
                "end_date": self.end_date, "notes": self.notes, "created_by": self.created_by}


def load_blocks(conn: sqlite3.Connection, include_disabled: bool = False) -> list[BlockTemplate]:
    rows = conn.execute("SELECT * FROM block_template ORDER BY priority DESC, id DESC")
    out = []
    for r in rows:
        if not r["enabled"] and not include_disabled:
            continue
        out.append(BlockTemplate(
            id=r["id"], name=r["name"], days=tuple(json.loads(r["days"])), start_min=r["start_min"],
            end_min=r["end_min"], filters=BlockFilters.from_json(r["filters"]), priority=r["priority"],
            color=r["color"], enabled=bool(r["enabled"]), start_date=r["start_date"], end_date=r["end_date"],
            notes=r["notes"], created_by=r["created_by"],
        ))
    return out


def save_block(conn: sqlite3.Connection, data: dict, block_id: int | None = None, created_by: str = "user") -> int:
    """Validate and insert (returns new id) or update (returns rows changed) a block. Shared by API and director."""
    name = str(data.get("name") or "").strip()
    days = sorted({int(d) for d in data.get("days") or []})
    start_min, end_min = int(data["start_min"]), int(data["end_min"]) % 1440
    if not name:
        raise ValueError("A block needs a name")
    if not days or any(d < 0 or d > 6 for d in days):
        raise ValueError("days must be a non-empty list of 0 (Monday) to 6 (Sunday)")
    if not (0 <= start_min < 1440):
        raise ValueError("start must be between 00:00 and 23:59")
    if start_min == end_min:
        raise ValueError("A block can't start and end at the same time")
    sd, ed = data.get("start_date"), data.get("end_date")
    for d in (sd, ed):
        if d is not None:
            datetime.strptime(d, "%Y-%m-%d")  # raises ValueError on a bad date
    if sd and ed and ed < sd:
        raise ValueError("end_date is before start_date")
    values = (name, json.dumps(days), start_min, end_min, json.dumps(BlockFilters.from_json(data.get("filters")).to_dict()),
              int(data.get("priority") or 0), data.get("color"), int(bool(data.get("enabled", True))), sd, ed,
              data.get("notes"))
    if block_id is None:
        return conn.execute(
            "INSERT INTO block_template (name, days, start_min, end_min, filters, priority, color, enabled, "
            "start_date, end_date, notes, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values + (created_by,)).lastrowid
    return conn.execute(
        "UPDATE block_template SET name = ?, days = ?, start_min = ?, end_min = ?, filters = ?, priority = ?, "
        "color = ?, enabled = ?, start_date = ?, end_date = ?, notes = ? WHERE id = ?", values + (block_id,)).rowcount


def prune_expired(conn: sqlite3.Connection, today: str) -> int:
    """Delete one-off blocks whose last day has passed (and is a day behind, so overnight blocks finish)."""
    return conn.execute(
        "DELETE FROM block_template WHERE end_date IS NOT NULL AND end_date < date(?, '-1 day')", (today,)
    ).rowcount


def active_block(blocks: list[BlockTemplate], ts: float) -> tuple[BlockTemplate, float] | None:
    """The highest-priority block on air at ts, and when that occurrence ends."""
    for b in blocks:  # already sorted by priority
        window = b.window_containing(ts)
        if window:
            return b, window[1]
    return None
