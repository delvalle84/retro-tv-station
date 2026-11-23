"""Programming API: the guide, manual overrides, and recurring programming blocks."""

from __future__ import annotations

import json
import time
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from station import db
from station.config import Config
from station.scheduling import timeline
from station.scheduling.blocks import load_blocks, save_block
from station.scheduling.generator import ScheduleConflict, ScheduleGenerator


def tz_offset(ts: float) -> float:
    return datetime.fromtimestamp(ts).astimezone().utcoffset().total_seconds()


class OverrideIn(BaseModel):
    media_id: int
    start_ts: float | None = None  # None = right now


class LockIn(BaseModel):
    locked: bool


class FiltersIn(BaseModel):
    collections: list[int] = []
    series: list[int] = []
    tags: list[str] = []
    year_min: int | None = Field(None, ge=1880, le=2100)
    year_max: int | None = Field(None, ge=1880, le=2100)


class BlockIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    days: list[int] = Field(min_length=1)
    start_min: int = Field(ge=0, lt=1440)
    end_min: int = Field(ge=0, le=1440)
    filters: FiltersIn = FiltersIn()
    priority: int = 0
    color: str | None = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")
    enabled: bool = True
    start_date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    notes: str | None = Field(None, max_length=1000)

    @field_validator("days")
    @classmethod
    def _days(cls, v):
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("days are 0 (Monday) to 6 (Sunday)")
        return sorted(set(v))


def build_router(cfg: Config) -> APIRouter:
    r = APIRouter(prefix="/api")

    def generator(conn) -> ScheduleGenerator:
        return ScheduleGenerator(conn, cfg.schedule)

    # ---- guide --------------------------------------------------------------------------------

    @r.get("/guide")
    def guide(start: float | None = None, hours: float = Query(24, gt=0, le=24 * 14)):
        now = time.time()
        start = start if start is not None else now
        with db.session(cfg.db_path) as conn:
            entries = timeline.between(conn, start, start + hours * 3600)
            blocks = load_blocks(conn, include_disabled=True)
            coverage = conn.execute("SELECT MAX(end_ts) FROM schedule_entry").fetchone()[0]
        return {
            "server_time": now, "tz_offset_s": tz_offset(now), "coverage_end": coverage,
            "entries": [e.to_dict() for e in entries],
            "block_colors": {b.name: b.color for b in blocks if b.color},
        }

    @r.get("/schedule/entries/{entry_id}")
    def get_entry(entry_id: int):
        with db.session(cfg.db_path) as conn:
            e = timeline.entry_by_id(conn, entry_id)
        if not e:
            raise HTTPException(404, "No such schedule entry")
        return e.to_dict()

    # ---- schedule changes ---------------------------------------------------------------------

    @r.post("/schedule/regenerate")
    def regenerate():
        """Rebuild everything after the current program; what's on air and overrides are left alone."""
        now = time.time()
        with db.session(cfg.db_path) as conn:
            current = timeline.entry_at(conn, now)
            count = generator(conn).regenerate_from(current.end if current else now)
        return {"scheduled": count}

    @r.post("/schedule/override", status_code=201)
    def override(body: OverrideIn):
        with db.session(cfg.db_path) as conn:
            try:
                entry_id = generator(conn).place_override(body.media_id, body.start_ts or time.time())
            except ScheduleConflict as e:
                raise HTTPException(409, str(e))
            return timeline.entry_by_id(conn, entry_id).to_dict()

    @r.post("/schedule/entries/{entry_id}/lock")
    def lock(entry_id: int, body: LockIn):
        with db.session(cfg.db_path) as conn:
            generator(conn).set_locked(entry_id, body.locked)
        return {"ok": True}

    @r.delete("/schedule/entries/{entry_id}")
    def remove(entry_id: int):
        with db.session(cfg.db_path) as conn:
            try:
                count = generator(conn).remove_entry(entry_id)
            except ScheduleConflict as e:
                raise HTTPException(404, str(e))
        return {"scheduled": count}

    # ---- blocks -------------------------------------------------------------------------------

    @r.get("/blocks")
    def list_blocks():
        with db.session(cfg.db_path) as conn:
            return [b.to_dict() for b in load_blocks(conn, include_disabled=True)]

    @r.post("/blocks", status_code=201)
    def create_block(body: BlockIn):
        with db.session(cfg.db_path) as conn:
            try:
                bid = save_block(conn, body.model_dump(), created_by="user")
            except ValueError as e:
                raise HTTPException(422, str(e))
        return {"id": bid}

    @r.put("/blocks/{block_id}")
    def update_block(block_id: int, body: BlockIn):
        with db.session(cfg.db_path) as conn:
            try:
                n = save_block(conn, body.model_dump(), block_id=block_id)
            except ValueError as e:
                raise HTTPException(422, str(e))
        if not n:
            raise HTTPException(404, "No such block")
        return {"ok": True}

    @r.delete("/blocks/{block_id}")
    def delete_block(block_id: int):
        with db.session(cfg.db_path) as conn:
            conn.execute("DELETE FROM block_template WHERE id = ?", (block_id,))
        return {"ok": True}

    return r
