"""The director's tools: the only way it can read or change the station.

Each handler validates its input, does the work against the database, and returns
(result for the model, one-line summary for the audit log / dashboard).
"""

from __future__ import annotations

import difflib
import json
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from station.config import Config
from station.scheduling import timeline
from station.scheduling.blocks import DAY_NAMES, load_blocks, save_block
from station.scheduling.generator import ScheduleConflict, ScheduleGenerator


class ToolError(Exception):
    """A problem the model should see and correct (bad id, invalid time...)."""


@dataclass
class ToolContext:
    conn: sqlite3.Connection
    cfg: Config
    needs_rebuild: bool = False          # set by changes that only take effect after a rebuild
    changed: list[str] = field(default_factory=list)

    @property
    def generator(self) -> ScheduleGenerator:
        return ScheduleGenerator(self.conn, self.cfg.schedule)


# ---- helpers ----------------------------------------------------------------------------------

def _local(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts).strftime("%a %Y-%m-%d %H:%M") if ts else None


def _parse_time(value: str) -> float:
    if value.strip().lower() == "now":
        return time.time()
    try:
        return datetime.fromisoformat(value.strip()).timestamp()
    except ValueError:
        raise ToolError(f"Can't read time {value!r}; use station-local 'YYYY-MM-DDTHH:MM' or 'now'")


def _hhmm(value: str) -> int:
    try:
        h, m = value.strip().split(":")
        minutes = int(h) * 60 + int(m)
    except ValueError:
        raise ToolError(f"Can't read {value!r}; use 24-hour 'HH:MM'")
    if not 0 <= minutes <= 1440:
        raise ToolError(f"{value!r} is not a time of day")
    return minutes % 1440


def _days(value: Any) -> list[int]:
    names = {n.lower(): i for i, n in enumerate(DAY_NAMES)}
    out = []
    for d in value or []:
        if isinstance(d, int) and 0 <= d <= 6:
            out.append(d)
        elif isinstance(d, str) and d[:3].lower() in names:
            out.append(names[d[:3].lower()])
        else:
            raise ToolError(f"Unknown day {d!r}; use Mon..Sun")
    if not out:
        raise ToolError("days must list at least one day")
    return sorted(set(out))


def _media_rows(conn, where: str, params: dict, limit: int) -> list[dict]:
    rows = conn.execute(
        f"""
        SELECT m.id, m.title, m.kind, m.duration_s, m.year, m.tags, m.enabled, m.available, m.hold_until,
               s.title AS series, m.season, m.episode,
               (SELECT MAX(started_at) FROM airing a WHERE a.media_id = m.id AND a.status != 'failed') AS last_aired,
               (SELECT COUNT(*) FROM airing a WHERE a.media_id = m.id AND a.status != 'failed') AS airings,
               (SELECT group_concat(c.name, ', ') FROM collection_item ci JOIN collection c ON c.id = ci.collection_id
                 WHERE ci.media_id = m.id) AS collections
        FROM media m LEFT JOIN series s ON s.id = m.series_id
        WHERE {where} ORDER BY m.title COLLATE NOCASE LIMIT :limit
        """, params | {"limit": limit}).fetchall()
    out = []
    for r in rows:
        d = {"id": r["id"], "title": r["title"], "kind": r["kind"], "minutes": round((r["duration_s"] or 0) / 60, 1)}
        for k in ("year", "series", "season", "episode", "collections"):
            if r[k] is not None:
                d[k] = r[k]
        tags = json.loads(r["tags"] or "[]")
        if tags:
            d["tags"] = tags
        d["airings"] = r["airings"]
        if r["last_aired"]:
            d["last_aired"] = _local(r["last_aired"])
        if not r["available"]:
            d["offline"] = True
        if not r["enabled"]:
            d["disabled"] = True
        if r["hold_until"] and r["hold_until"] > time.time():
            d["on_hold_until"] = _local(r["hold_until"])
        out.append(d)
    return out


def _collection_id(conn, ref: Any, create: bool = False) -> int:
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        row = conn.execute("SELECT id FROM collection WHERE id = ?", (int(ref),)).fetchone()
    else:
        row = conn.execute("SELECT id FROM collection WHERE name = ?", (str(ref).strip(),)).fetchone()
    if row:
        return row[0]
    if create and isinstance(ref, str) and ref.strip():
        return conn.execute("INSERT INTO collection (name) VALUES (?)", (ref.strip(),)).lastrowid
    raise ToolError(f"No collection {ref!r}; list_collections shows what exists")


def _series_id(conn, ref: Any) -> int:
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        row = conn.execute("SELECT id FROM series WHERE id = ?", (int(ref),)).fetchone()
    else:
        row = conn.execute("SELECT id FROM series WHERE title = ?", (str(ref).strip(),)).fetchone()
    if not row:
        raise ToolError(f"No series {ref!r}; catalog_overview lists them")
    return row[0]


def _check_media(conn, ids: list[int]) -> list[int]:
    ids = [int(i) for i in ids]
    found = {r[0] for r in conn.execute(f"SELECT id FROM media WHERE id IN ({','.join('?' * len(ids))})", ids)} if ids else set()
    missing = [i for i in ids if i not in found]
    if missing:
        raise ToolError(f"Unknown media ids: {missing}")
    return ids


def _block_desc(b) -> str:
    days = "daily" if len(b.days) == 7 else " ".join(DAY_NAMES[d] for d in b.days)
    dates = ""
    if b.start_date or b.end_date:
        dates = f", {b.start_date or '…'} to {b.end_date or '…'}"
    return f"{days} {b.start_min // 60:02d}:{b.start_min % 60:02d}-{b.end_min // 60:02d}:{b.end_min % 60:02d}{dates}"


# ---- read tools -------------------------------------------------------------------------------

def catalog_overview(ctx: ToolContext, _: dict):
    c = ctx.conn
    kinds = {r[0]: {"count": r[1], "hours": round((r[2] or 0) / 3600, 1)} for r in c.execute(
        "SELECT kind, COUNT(*), SUM(duration_s) FROM media WHERE available = 1 AND enabled = 1 GROUP BY kind")}
    tags = Counter()
    decades = Counter()
    for r in c.execute("SELECT tags, year FROM media WHERE available = 1"):
        tags.update(json.loads(r[0] or "[]"))
        if r[1]:
            decades[f"{r[1] // 10 * 10}s"] += 1
    series = [{"id": r[0], "title": r[1], "episodes": r[2], "order": r[3]} for r in c.execute(
        "SELECT s.id, s.title, COUNT(m.id), s.order_mode FROM series s JOIN media m ON m.series_id = s.id "
        "GROUP BY s.id ORDER BY s.title")]
    collections = [{"id": r[0], "name": r[1], "items": r[2]} for r in c.execute(
        "SELECT c.id, c.name, COUNT(ci.media_id) FROM collection c LEFT JOIN collection_item ci "
        "ON ci.collection_id = c.id GROUP BY c.id ORDER BY c.name")]
    untagged = c.execute("SELECT COUNT(*) FROM media WHERE available = 1 AND kind = 'program' AND tags = '[]'").fetchone()[0]
    return {
        "by_kind": kinds, "top_tags": dict(tags.most_common(40)), "decades": dict(sorted(decades.items())),
        "series": series, "collections": collections,
        "blocks": [{"id": b.id, "name": b.name, "when": _block_desc(b)} for b in load_blocks(c, include_disabled=True)],
        "untagged_programs": untagged,
    }, "Reviewed the catalog"


def search_media(ctx: ToolContext, inp: dict):
    where, params = ["1=1"], {}
    if inp.get("query"):
        where.append("(m.title LIKE :q OR s.title LIKE :q OR m.tags LIKE :q OR m.notes LIKE :q OR m.path LIKE :q)")
        params["q"] = f"%{inp['query']}%"
    if inp.get("kind"):
        where.append("m.kind = :kind"); params["kind"] = inp["kind"]
    for i, tag in enumerate(inp.get("tags") or []):
        where.append(f"m.tags LIKE :t{i}"); params[f"t{i}"] = f'%"{str(tag).lower()}"%'
    if inp.get("year_min"):
        where.append("m.year >= :ymin"); params["ymin"] = inp["year_min"]
    if inp.get("year_max"):
        where.append("m.year <= :ymax"); params["ymax"] = inp["year_max"]
    if inp.get("series"):
        where.append("m.series_id = :sid"); params["sid"] = _series_id(ctx.conn, inp["series"])
    if inp.get("collection"):
        where.append("m.id IN (SELECT media_id FROM collection_item WHERE collection_id = :cid)")
        params["cid"] = _collection_id(ctx.conn, inp["collection"])
    if not inp.get("include_offline"):
        where.append("m.available = 1")
    limit = max(1, min(int(inp.get("limit") or 25), 100))
    rows = _media_rows(ctx.conn, " AND ".join(where), params, limit)
    return {"count": len(rows), "items": rows,
            "note": "Showing the first results only; narrow the search for more." if len(rows) == limit else None}, \
        f"Searched the library ({len(rows)} results)"


_YEAR_IN_TITLE = re.compile(r"[\(\[]\s*(1[89]\d\d|20\d\d)\s*[\)\]]")


def _norm_title(title: str) -> str:
    """Reduce a title to a comparable form: 'The War-Games (1983)' -> 'wargames'."""
    t = _YEAR_IN_TITLE.sub(" ", title or "").lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9 ]+", "", t)
    words = t.split()
    if words and words[0] in ("the", "a", "an"):
        words = words[1:]
    return "".join(words)


def check_library(ctx: ToolContext, inp: dict):
    wanted = inp.get("titles") or []
    if not wanted:
        raise ToolError("titles must list at least one title")
    if len(wanted) > 50:
        raise ToolError("Check at most 50 titles at a time")
    # Everything on the drive counts, including hidden and offline items: a hidden copy is still a copy.
    rows = ctx.conn.execute(
        "SELECT m.id, m.title, m.kind, m.year, m.enabled, m.available, s.title AS series "
        "FROM media m LEFT JOIN series s ON s.id = m.series_id").fetchall()
    films = [(r, _norm_title(r["title"])) for r in rows if r["kind"] == "program" and r["series"] is None]
    series = {}
    for r in rows:
        if r["series"]:
            series.setdefault(_norm_title(r["series"]), r["series"])

    def describe(r) -> dict:
        d = {"id": r["id"], "title": r["title"]}
        if r["year"]:
            d["year"] = r["year"]
        if not r["enabled"]:
            d["hidden"] = True
        if not r["available"]:
            d["offline"] = True
        return d

    results, missing = [], 0
    for w in wanted:
        title = str(w.get("title") or "").strip() if isinstance(w, dict) else str(w).strip()
        year = w.get("year") if isinstance(w, dict) else None
        if not title:
            continue
        key = _norm_title(title)
        out = {"title": title, **({"year": year} if year else {})}
        def year_ok(r) -> bool:
            return not year or not r["year"] or abs(r["year"] - int(year)) <= 1

        exact = [r for r, k in films if k == key and year_ok(r)]
        if not exact and len(key) >= 5:
            # Fresh downloads keep their release names ("Some.Film.1943.720p.x264-GROUP"),
            # so also accept a title that contains the wanted one, as long as the year agrees.
            # The release name must *start* with the title (after an optional leading year, as in
            # "1962 - Sanjuro"), so "Inside The X-Files" doesn't count as owning "The X Files".
            exact = [r for r, k in films if re.sub(r"^(1[89]|20)\d\d", "", k).startswith(key) and year_ok(r)
                     and (not year or str(year) in (r["title"] or "") or r["year"])]
        if key in series:
            out["status"] = "owned"
            out["matches"] = [{"series": series[key]}]
        elif exact:
            out["status"] = "owned"
            out["matches"] = [describe(r) for r in exact[:3]]
        else:
            close = sorted(((difflib.SequenceMatcher(None, key, k).ratio(), r) for r, k in films
                            if k and abs(len(k) - len(key)) <= max(4, len(key) // 3)),
                           key=lambda x: -x[0])
            close = [r for score, r in close[:3] if score >= 0.85]
            if close:
                out["status"] = "maybe_owned"
                out["matches"] = [describe(r) for r in close]
            else:
                out["status"] = "not_in_library"
                missing += 1
        results.append(out)
    return {"results": results,
            "note": "'maybe_owned' means a similar title is on the drive; check the year before recommending it."}, \
        f"Checked {len(results)} titles against the library ({missing} not on the drive)"


def get_schedule(ctx: ToolContext, inp: dict):
    start = _parse_time(inp["start"]) if inp.get("start") else time.time()
    hours = max(0.5, min(float(inp.get("hours") or 12), 96))
    entries = timeline.between(ctx.conn, start, start + hours * 3600)
    out, breaks = [], 0
    for e in entries:
        if e.kind in ("program", "short"):
            item = {"entry_id": e.id, "start": _local(e.start), "end": _local(e.end), "title": e.title,
                    "media_id": e.media_id, "kind": e.kind, "block": e.block, "why": e.reason}
            if e.series_title:
                item["series"] = f"{e.series_title} S{e.season or 1}E{e.episode}"
            if e.locked:
                item["locked"] = True
            if breaks:
                item["breaks_before"] = breaks
                breaks = 0
            out.append(item)
        else:
            breaks += 1
    return {"from": _local(start), "hours": hours, "programs": out}, f"Read the guide ({len(out)} programs, {hours:g}h)"


def list_blocks(ctx: ToolContext, _: dict):
    names = {"collection": {r[0]: r[1] for r in ctx.conn.execute("SELECT id, name FROM collection")},
             "series": {r[0]: r[1] for r in ctx.conn.execute("SELECT id, title FROM series")}}
    blocks = [{"id": b.id, "name": b.name, "when": _block_desc(b), "sources": b.filters.describe(names),
               "priority": b.priority, "enabled": b.enabled, "notes": b.notes, "created_by": b.created_by}
              for b in load_blocks(ctx.conn, include_disabled=True)]
    return {"blocks": blocks}, f"Listed {len(blocks)} blocks"


def list_collections(ctx: ToolContext, _: dict):
    rows = [{"id": r[0], "name": r[1], "description": r[2], "items": r[3]} for r in ctx.conn.execute(
        "SELECT c.id, c.name, c.description, COUNT(ci.media_id) FROM collection c LEFT JOIN collection_item ci "
        "ON ci.collection_id = c.id GROUP BY c.id ORDER BY c.name")]
    return {"collections": rows}, f"Listed {len(rows)} collections"


# ---- write tools ------------------------------------------------------------------------------

def _block_data(ctx: ToolContext, inp: dict, base: dict | None = None) -> dict:
    data = dict(base or {})
    if "name" in inp:
        data["name"] = inp["name"]
    if "days" in inp:
        data["days"] = _days(inp["days"])
    if "start" in inp:
        data["start_min"] = _hhmm(inp["start"])
    if "end" in inp:
        data["end_min"] = _hhmm(inp["end"])
    for k in ("start_date", "end_date", "notes", "priority", "color", "enabled"):
        if k in inp:
            data[k] = inp[k]
    filters = dict(data.get("filters") or {})
    if "collections" in inp:
        filters["collections"] = [_collection_id(ctx.conn, c) for c in inp["collections"] or []]
    if "series" in inp:
        filters["series"] = [_series_id(ctx.conn, s) for s in inp["series"] or []]
    if "tags" in inp:
        filters["tags"] = inp["tags"] or []
    for k in ("year_min", "year_max"):
        if k in inp:
            filters[k] = inp[k]
    data["filters"] = filters
    return data


def create_block(ctx: ToolContext, inp: dict):
    data = _block_data(ctx, inp)
    for req in ("name", "days", "start_min", "end_min"):
        if req not in data:
            raise ToolError(f"create_block needs {req.replace('_min', '')}")
    try:
        bid = save_block(ctx.conn, data, created_by="director")
    except ValueError as e:
        raise ToolError(str(e))
    ctx.needs_rebuild = True
    b = next(x for x in load_blocks(ctx.conn, include_disabled=True) if x.id == bid)
    return {"block_id": bid, "when": _block_desc(b)}, f"Created block “{b.name}” ({_block_desc(b)})"


def update_block(ctx: ToolContext, inp: dict):
    bid = int(inp["block_id"])
    current = next((b for b in load_blocks(ctx.conn, include_disabled=True) if b.id == bid), None)
    if not current:
        raise ToolError(f"No block {bid}")
    base = current.to_dict()
    data = _block_data(ctx, inp, base)
    try:
        save_block(ctx.conn, data, block_id=bid)
    except ValueError as e:
        raise ToolError(str(e))
    ctx.needs_rebuild = True
    return {"ok": True}, f"Updated block “{data['name']}”"


def delete_block(ctx: ToolContext, inp: dict):
    row = ctx.conn.execute("SELECT name FROM block_template WHERE id = ?", (int(inp["block_id"]),)).fetchone()
    if not row:
        raise ToolError(f"No block {inp['block_id']}")
    ctx.conn.execute("DELETE FROM block_template WHERE id = ?", (int(inp["block_id"]),))
    ctx.needs_rebuild = True
    return {"ok": True}, f"Deleted block “{row[0]}”"


def create_collection(ctx: ToolContext, inp: dict):
    name = str(inp.get("name") or "").strip()
    if not name:
        raise ToolError("A collection needs a name")
    if ctx.conn.execute("SELECT 1 FROM collection WHERE name = ?", (name,)).fetchone():
        raise ToolError(f"A collection named {name!r} exists; use edit_collection")
    ids = _check_media(ctx.conn, inp.get("media_ids") or [])
    cid = ctx.conn.execute("INSERT INTO collection (name, description) VALUES (?, ?)",
                           (name, inp.get("description"))).lastrowid
    ctx.conn.executemany("INSERT OR IGNORE INTO collection_item VALUES (?, ?)", [(cid, m) for m in ids])
    ctx.needs_rebuild = True
    return {"collection_id": cid, "items": len(ids)}, f"Created collection “{name}” with {len(ids)} items"


def edit_collection(ctx: ToolContext, inp: dict):
    cid = _collection_id(ctx.conn, inp["collection"])
    add = _check_media(ctx.conn, inp.get("add_media_ids") or [])
    remove = [int(i) for i in inp.get("remove_media_ids") or []]
    ctx.conn.executemany("INSERT OR IGNORE INTO collection_item VALUES (?, ?)", [(cid, m) for m in add])
    ctx.conn.executemany("DELETE FROM collection_item WHERE collection_id = ? AND media_id = ?", [(cid, m) for m in remove])
    ctx.needs_rebuild = True
    name = ctx.conn.execute("SELECT name FROM collection WHERE id = ?", (cid,)).fetchone()[0]
    return {"ok": True}, f"Collection “{name}”: +{len(add)} / −{len(remove)}"


def update_media(ctx: ToolContext, inp: dict):
    ids = _check_media(ctx.conn, inp.get("media_ids") or []) if inp.get("media_ids") else []
    series_ids = [int(s) for s in inp.get("series_ids") or []]
    if series_ids:  # every episode of these series, so a whole show is one call
        q = f"SELECT id FROM media WHERE series_id IN ({','.join('?' * len(series_ids))})"
        found = [r[0] for r in ctx.conn.execute(q, series_ids)]
        if not found:
            raise ToolError(f"No episodes found for series {series_ids}")
        ids = sorted(set(ids) | set(found))
    if not ids:
        raise ToolError("Give media_ids or series_ids")
    add = {str(t).strip().lower() for t in inp.get("add_tags") or [] if str(t).strip()}
    remove = {str(t).strip().lower() for t in inp.get("remove_tags") or []}
    parts = []
    for mid in ids:
        tags = set(json.loads(ctx.conn.execute("SELECT tags FROM media WHERE id = ?", (mid,)).fetchone()[0] or "[]"))
        ctx.conn.execute("UPDATE media SET tags = ? WHERE id = ?", (json.dumps(sorted((tags | add) - remove)), mid))
    if add or remove:
        parts.append(f"tags +{sorted(add)} −{sorted(remove)}" if remove else f"tagged {', '.join(sorted(add))}")
    if "hold_days" in inp and inp["hold_days"] is not None:
        days = float(inp["hold_days"])
        until = time.time() + days * 86400 if days > 0 else None
        ctx.conn.executemany("UPDATE media SET hold_until = ? WHERE id = ?", [(until, m) for m in ids])
        parts.append(f"held {days:g} days" if days > 0 else "hold cleared")
    if "enabled" in inp and inp["enabled"] is not None:
        ctx.conn.executemany("UPDATE media SET enabled = ? WHERE id = ?", [(int(bool(inp["enabled"])), m) for m in ids])
        parts.append("enabled" if inp["enabled"] else "disabled")
    if "year" in inp and inp["year"] is not None:
        ctx.conn.executemany("UPDATE media SET year = ?, user_edited = 1 WHERE id = ?", [(int(inp["year"]), m) for m in ids])
        parts.append(f"year {inp['year']}")
    if not parts:
        raise ToolError("Nothing to change: give add_tags, remove_tags, hold_days, enabled or year")
    ctx.needs_rebuild = True
    titles = [r[0] for r in ctx.conn.execute(f"SELECT title FROM media WHERE id IN ({','.join('?' * len(ids))})", ids)]
    label = titles[0] if len(titles) == 1 else f"{len(titles)} items"
    return {"ok": True, "updated": len(ids)}, f"{label}: {'; '.join(parts)}"


def schedule_program(ctx: ToolContext, inp: dict):
    media_id = _check_media(ctx.conn, [inp["media_id"]])[0]
    start = _parse_time(inp["start"])
    reason = str(inp.get("reason") or "").strip()
    if not reason:
        raise ToolError("Give a short reason; it is shown to viewers of the guide")
    ctx.conn.commit()  # the generator manages its own transaction
    try:
        eid = ctx.generator.place_override(media_id, start, reason=f"Director: {reason}", source="director")
    except ScheduleConflict as e:
        raise ToolError(str(e))
    e = timeline.entry_by_id(ctx.conn, eid)
    return {"entry_id": eid, "start": _local(e.start), "end": _local(e.end)}, \
        f"Scheduled “{e.title}” at {_local(e.start)}"


def remove_schedule_entry(ctx: ToolContext, inp: dict):
    e = timeline.entry_by_id(ctx.conn, int(inp["entry_id"]))
    if not e:
        raise ToolError(f"No schedule entry {inp['entry_id']}")
    if e.end <= time.time():
        raise ToolError("That entry already aired")
    ctx.conn.commit()
    ctx.generator.remove_entry(e.id)
    return {"ok": True}, f"Removed “{e.title}” at {_local(e.start)} and re-planned"


def rebuild_schedule(ctx: ToolContext, _: dict):
    ctx.conn.commit()
    now = time.time()
    current = timeline.entry_at(ctx.conn, now)
    n = ctx.generator.regenerate_from(current.end if current else now)
    ctx.needs_rebuild = False
    return {"entries_scheduled": n, "note": "Everything after the current program was re-planned; locked entries kept."}, \
        f"Rebuilt the schedule ({n} entries)"


# ---- registry ---------------------------------------------------------------------------------

_DAYS = {"type": "array", "items": {"type": "string", "enum": DAY_NAMES}, "description": "Days the block starts on."}
_TIME = {"type": "string", "description": "24-hour HH:MM, station local time."}
_DATE = {"type": "string", "description": "YYYY-MM-DD station local date."}
_SOURCES = {
    "collections": {"type": "array", "items": {"type": ["string", "integer"]}, "description": "Collection names or ids."},
    "series": {"type": "array", "items": {"type": ["string", "integer"]}, "description": "Series titles or ids."},
    "tags": {"type": "array", "items": {"type": "string"}},
    "year_min": {"type": "integer"},
    "year_max": {"type": "integer"},
}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict
    handler: Callable[[ToolContext, dict], tuple[Any, str]]
    writes: bool = False

    def definition(self) -> dict:
        return {"name": self.name, "description": self.description,
                "input_schema": {"type": "object", "additionalProperties": False, **self.schema}}


TOOLS: list[Tool] = [
    Tool("catalog_overview",
         "Summary of the whole library: counts and hours by kind, top tags, decades, series, collections, blocks, "
         "and how many programs are untagged. Start here before programming anything.",
         {"properties": {}}, catalog_overview),
    Tool("search_media",
         "Find media items. All filters are optional and combine with AND. Returns ids you can use with other tools.",
         {"properties": {
             "query": {"type": "string", "description": "Matches title, series, tags, notes or filename."},
             "kind": {"type": "string", "enum": ["program", "short", "commercial", "bumper"]},
             "tags": {"type": "array", "items": {"type": "string"}, "description": "Items must have all of these."},
             "year_min": {"type": "integer"}, "year_max": {"type": "integer"},
             "series": {"type": ["string", "integer"]}, "collection": {"type": ["string", "integer"]},
             "include_offline": {"type": "boolean"},
             "limit": {"type": "integer", "description": "Default 25, max 100."}}},
         search_media),
    Tool("check_library",
         "Check whether films or shows are already on the drive, matching titles loosely (punctuation, a leading "
         "'The', and a year off by one are ignored). Use it before recommending anything to acquire, and only "
         "recommend titles it reports as not_in_library. Hidden copies count as owned.",
         {"properties": {"titles": {"type": "array", "maxItems": 50, "items": {
             "type": "object", "additionalProperties": False,
             "properties": {"title": {"type": "string"}, "year": {"type": "integer"}},
             "required": ["title"]}}},
          "required": ["titles"]},
         check_library),
    Tool("get_schedule",
         "Read the broadcast guide: programs (commercial breaks are counted, not listed) with entry ids, block, and "
         "the stored reason each is on air.",
         {"properties": {"start": {"type": "string", "description": "Station-local 'YYYY-MM-DDTHH:MM'. Default: now."},
                         "hours": {"type": "number", "description": "Default 12, max 96."}}},
         get_schedule),
    Tool("list_blocks", "List programming blocks with their windows, sources and notes.", {"properties": {}}, list_blocks),
    Tool("list_collections", "List collections and their sizes.", {"properties": {}}, list_collections),
    Tool("create_block",
         "Create a programming block: a time window during which programs come only from the given sources (any "
         "collection OR series OR tag; year range narrows further). Recurs weekly on `days`; give start_date/end_date "
         "for one-off or seasonal blocks (e.g. tonight only: start_date = end_date = today). Blocks may cross "
         "midnight (start 23:00, end 03:00). Higher priority wins when blocks overlap. Takes effect after "
         "rebuild_schedule.",
         {"properties": {"name": {"type": "string"}, "days": _DAYS, "start": _TIME, "end": _TIME,
                         "start_date": _DATE, "end_date": _DATE, **_SOURCES,
                         "priority": {"type": "integer", "description": "Default 0. Use 5+ for one-off events."},
                         "notes": {"type": "string", "description": "Why this block exists; shown to the owner."}},
          "required": ["name", "days", "start", "end", "notes"]},
         create_block, writes=True),
    Tool("update_block",
         "Change fields of an existing block. Only the fields you pass change. Source lists replace the old list.",
         {"properties": {"block_id": {"type": "integer"}, "name": {"type": "string"}, "days": _DAYS, "start": _TIME,
                         "end": _TIME, "start_date": {"type": ["string", "null"]}, "end_date": {"type": ["string", "null"]},
                         **_SOURCES, "priority": {"type": "integer"}, "enabled": {"type": "boolean"},
                         "notes": {"type": "string"}},
          "required": ["block_id"]},
         update_block, writes=True),
    Tool("delete_block", "Delete a programming block.", {"properties": {"block_id": {"type": "integer"}},
                                                        "required": ["block_id"]}, delete_block, writes=True),
    Tool("create_collection", "Create a named collection, optionally with initial media.",
         {"properties": {"name": {"type": "string"}, "description": {"type": "string"},
                         "media_ids": {"type": "array", "items": {"type": "integer"}}},
          "required": ["name"]}, create_collection, writes=True),
    Tool("edit_collection", "Add and/or remove media from a collection.",
         {"properties": {"collection": {"type": ["string", "integer"]},
                         "add_media_ids": {"type": "array", "items": {"type": "integer"}},
                         "remove_media_ids": {"type": "array", "items": {"type": "integer"}}},
          "required": ["collection"]}, edit_collection, writes=True),
    Tool("update_media",
         "Change scheduling metadata on one or more items: add/remove tags, put on hold ('don't repeat for N days'; "
         "0 clears), enable/disable for scheduling, or set the year. Never changes media files. "
         "series_ids applies the change to every episode of those series (use it to tag a whole show).",
         {"properties": {"media_ids": {"type": "array", "items": {"type": "integer"}},
                         "series_ids": {"type": "array", "items": {"type": "integer"}},
                         "add_tags": {"type": "array", "items": {"type": "string"}},
                         "remove_tags": {"type": "array", "items": {"type": "string"}},
                         "hold_days": {"type": "number"}, "enabled": {"type": "boolean"}, "year": {"type": "integer"}},
          "required": []}, update_media, writes=True),
    Tool("schedule_program",
         "Place one specific item at an exact time as a locked entry (it survives rebuilds); the schedule is "
         "re-planned around it. 'now' interrupts what's on air. Prefer blocks for anything recurring or longer "
         "than one or two programs.",
         {"properties": {"media_id": {"type": "integer"},
                         "start": {"type": "string", "description": "'now' or station-local 'YYYY-MM-DDTHH:MM'."},
                         "reason": {"type": "string", "description": "One sentence shown in the guide."}},
          "required": ["media_id", "start", "reason"]}, schedule_program, writes=True),
    Tool("remove_schedule_entry", "Remove a future schedule entry (e.g. an override) and re-plan that time.",
         {"properties": {"entry_id": {"type": "integer"}}, "required": ["entry_id"]},
         remove_schedule_entry, writes=True),
    Tool("rebuild_schedule",
         "Re-plan everything after the program on air now, applying current blocks, tags, collections and holds. "
         "Call once after a batch of block/collection/tag changes, then check the result with get_schedule.",
         {"properties": {}}, rebuild_schedule, writes=True),
]

TOOLS_BY_NAME = {t.name: t for t in TOOLS}


def run_tool(ctx: ToolContext, name: str, inp: dict) -> tuple[str, str, bool]:
    """Execute a tool. Returns (JSON result for the model, summary for humans, ok)."""
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        return json.dumps({"error": f"Unknown tool {name}"}), f"Unknown tool {name}", False
    try:
        result, summary = tool.handler(ctx, inp or {})
        ctx.conn.commit()
        if tool.writes:
            ctx.changed.append(summary)
        return json.dumps(result, default=str), summary, True
    except (ToolError, KeyError, TypeError, ValueError) as e:
        ctx.conn.rollback()
        msg = f"missing field {e}" if isinstance(e, KeyError) else str(e)
        return json.dumps({"error": msg}), f"{name} failed: {msg}", False
