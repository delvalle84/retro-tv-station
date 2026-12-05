"""Library API: media metadata, series, collections, thumbnails."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from station import db
from station.config import Config
from station.library.credits import BY_NAME
from station.library.jellyfin import JellyfinError, JellyfinSource, is_remote
from station.library.scanner import series_id_for
from station.library.thumbs import ensure_thumbnail
from station.playout.picture import clean_fill

Kind = Literal["program", "short", "commercial", "bumper"]

_MEDIA_SELECT = """
SELECT m.id, m.title, m.kind, m.duration_s, m.year, m.series_id, s.title AS series_title, m.season, m.episode,
       m.tags, m.notes, m.enabled, m.available, m.hold_until, m.width, m.height, m.video_codec, m.audio_codec,
       m.probe_error, m.user_edited, m.added_at, m.path, m.fill_screen,
       (SELECT MAX(started_at) FROM airing a WHERE a.media_id = m.id AND a.status != 'failed') AS last_aired,
       (SELECT COUNT(*) FROM airing a WHERE a.media_id = m.id AND a.status != 'failed') AS airings,
       (SELECT MIN(start_ts) FROM schedule_entry e WHERE e.media_id = m.id AND e.start_ts > :now) AS next_scheduled,
       (SELECT json_group_array(collection_id) FROM collection_item ci WHERE ci.media_id = m.id) AS collections
FROM media m LEFT JOIN series s ON s.id = m.series_id
"""

_SORTS = {
    "title": "m.title COLLATE NOCASE",
    "added": "m.added_at DESC",
    "duration": "m.duration_s DESC",
    "last_aired": "last_aired DESC NULLS LAST",
    "series": "s.title COLLATE NOCASE, m.season, m.episode, m.title",
}


def _media_dict(r) -> dict:
    d = dict(r)
    d["tags"] = json.loads(d["tags"] or "[]")
    d["collections"] = [c for c in json.loads(d["collections"] or "[]") if c is not None]
    d["enabled"] = bool(d["enabled"])
    d["available"] = bool(d["available"])
    d["user_edited"] = bool(d["user_edited"])
    path = d.pop("path")
    d["filename"] = "From Jellyfin" if is_remote(path) else path.replace("\\", "/").rsplit("/", 1)[-1]
    return d


class MediaPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    kind: Kind | None = None
    year: int | None = Field(None, ge=1880, le=2100)
    series_title: str | None = None           # "" removes from series
    season: int | None = Field(None, ge=0, le=999)
    episode: int | None = Field(None, ge=0, le=9999)
    tags: list[str] | None = None
    notes: str | None = None
    enabled: bool | None = None
    hold_days: float | None = Field(None, ge=0, le=3650)  # "don't repeat for N days"; 0 clears
    collection_ids: list[int] | None = None
    fill_screen: float | None = Field(None, ge=0, le=1)  # null = as the series or station is set


class SeriesPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    order_mode: Literal["sequential", "shuffle"] | None = None
    notes: str | None = None


class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None


class CollectionItems(BaseModel):
    media_ids: list[int]
    action: Literal["add", "remove"] = "add"


def build_router(cfg: Config, jellyfin: JellyfinSource | None = None) -> APIRouter:
    r = APIRouter(prefix="/api")

    # ---- media --------------------------------------------------------------------------------

    @r.get("/media")
    def list_media(
        q: str | None = None,
        kind: Kind | Literal["film", "episode"] | None = None,
        series_id: int | None = None,
        collection_id: int | None = None,
        status: Literal["all", "available", "offline", "disabled", "held"] = "all",
        include_offline: bool = True,
        include_disabled: bool = True,
        sort: str = "title",
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ):
        now = time.time()
        where, params = ["1=1"], {"now": now}
        if q:
            where.append(f"(m.title LIKE :q OR s.title LIKE :q OR m.tags LIKE :q OR m.path LIKE :q OR {BY_NAME})")
            params["q"] = f"%{q}%"
        if kind == "film":          # a program that isn't part of a series
            where.append("m.kind = 'program' AND m.series_id IS NULL")
        elif kind == "episode":
            where.append("m.series_id IS NOT NULL")
        elif kind:
            where.append("m.kind = :kind"); params["kind"] = kind
        if series_id:
            where.append("m.series_id = :sid"); params["sid"] = series_id
        if collection_id:
            where.append("m.id IN (SELECT media_id FROM collection_item WHERE collection_id = :cid)")
            params["cid"] = collection_id
        where.append({
            "all": "1=1", "available": "m.available = 1", "offline": "m.available = 0",
            "disabled": "m.enabled = 0", "held": "m.hold_until > :now",
        }[status])
        # Files whose drive or folder is missing keep their row (and tags, collections, history) so they
        # come back intact; the dashboard hides them unless asked. Asking for "offline" always shows them.
        # Disabled items work the same way: hidden on request, always shown when asking for "disabled".
        hide_offline = not include_offline and status != "offline"
        hide_disabled = not include_disabled and status != "disabled"
        online, enabled = ["m.available = 1"] if hide_offline else [], ["m.enabled = 1"] if hide_disabled else []
        shown = [*where, *online, *enabled]
        count_sql = "SELECT COUNT(*) FROM media m LEFT JOIN series s ON s.id = m.series_id WHERE "
        order = _SORTS.get(sort, _SORTS["title"])
        sql_where = " WHERE " + " AND ".join(shown)
        with db.session(cfg.db_path) as conn:
            count = lambda clauses: conn.execute(count_sql + " AND ".join(clauses), params).fetchone()[0]
            total = count(shown)
            # Each hidden count is what its SHOW link would add, given the other filter as it stands.
            hidden_offline = count([*where, *enabled, "m.available = 0"]) if hide_offline else 0
            hidden_disabled = count([*where, *online, "m.enabled = 0"]) if hide_disabled else 0
            rows = conn.execute(
                _MEDIA_SELECT + sql_where + f" ORDER BY {order} LIMIT :limit OFFSET :offset",
                params | {"limit": limit, "offset": offset},
            ).fetchall()
        return {"total": total, "hidden_offline": hidden_offline, "hidden_disabled": hidden_disabled,
                "items": [_media_dict(x) for x in rows]}

    def _get(conn, media_id: int) -> dict:
        row = conn.execute(_MEDIA_SELECT + " WHERE m.id = :id", {"id": media_id, "now": time.time()}).fetchone()
        if not row:
            raise HTTPException(404, "No such media item")
        return _media_dict(row)

    @r.get("/media/{media_id}")
    def get_media(media_id: int):
        with db.session(cfg.db_path) as conn:
            item = _get(conn, media_id)
            item["history"] = [dict(h) for h in conn.execute(
                "SELECT started_at, ended_at, status, detail FROM airing WHERE media_id = ? "
                "ORDER BY started_at DESC LIMIT 20", (media_id,))]
        return item

    @r.patch("/media/{media_id}")
    def patch_media(media_id: int, body: MediaPatch):
        data = body.model_dump(exclude_unset=True)
        with db.session(cfg.db_path) as conn:
            _get(conn, media_id)
            sets: dict[str, object] = {}
            for k in ("title", "kind", "year", "season", "episode", "notes"):
                if k in data:
                    sets[k] = data[k]
            if "enabled" in data:
                sets["enabled"] = int(bool(data["enabled"]))
            if "fill_screen" in data:
                sets["fill_screen"] = None if data["fill_screen"] is None else clean_fill(data["fill_screen"])
            if "tags" in data:
                tags = sorted({t.strip().lower() for t in data["tags"] or [] if t.strip()})
                sets["tags"] = json.dumps(tags)
            if "series_title" in data:
                title = (data["series_title"] or "").strip()
                sets["series_id"] = series_id_for(conn, title, {}) if title else None
            if "hold_days" in data:
                days = data["hold_days"] or 0
                sets["hold_until"] = time.time() + days * 86400 if days > 0 else None
            if sets:
                metadata_keys = {"title", "kind", "year", "season", "episode", "series_id"}
                if metadata_keys & sets.keys():
                    sets["user_edited"] = 1  # rescans will no longer overwrite name-derived fields
                if {"title", "year", "season", "episode", "series_id"} & sets.keys():
                    sets["credits"] = sets["credits_at"] = None      # it may be another film now: looked up again
                cols = ", ".join(f"{k} = :{k}" for k in sets)
                conn.execute(f"UPDATE media SET {cols} WHERE id = :id", sets | {"id": media_id})
            if "collection_ids" in data:
                conn.execute("DELETE FROM collection_item WHERE media_id = ?", (media_id,))
                conn.executemany(
                    "INSERT OR IGNORE INTO collection_item (collection_id, media_id) "
                    "SELECT id, ? FROM collection WHERE id = ?",
                    [(media_id, cid) for cid in data["collection_ids"] or []],
                )
            conn.execute("DELETE FROM series WHERE id NOT IN "
                         "(SELECT DISTINCT series_id FROM media WHERE series_id IS NOT NULL)")
            conn.commit()
            return _get(conn, media_id)

    @r.post("/media/{media_id}/reset")
    def reset_media(media_id: int):
        """Forget manual metadata edits; the next scan re-derives them from the filename."""
        with db.session(cfg.db_path) as conn:
            conn.execute("UPDATE media SET user_edited = 0 WHERE id = ?", (media_id,))
        return {"ok": True}

    @r.get("/media/{media_id}/thumb")
    def thumb(media_id: int):
        with db.session(cfg.db_path) as conn:
            row = conn.execute("SELECT path, duration_s, available FROM media WHERE id = ?", (media_id,)).fetchone()
        if not row or not row["available"]:
            raise HTTPException(404)
        fetch = None
        if is_remote(row["path"]):
            if jellyfin is None:
                raise HTTPException(404)
            fetch = lambda: jellyfin.client().image(row["path"])
        try:
            path = ensure_thumbnail(cfg.thumb_dir, media_id, row["path"], row["duration_s"], cfg.library.ffmpeg_path, fetch)
        except JellyfinError:
            raise HTTPException(404)
        if not path:
            raise HTTPException(404)
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})

    @r.get("/standby")
    def standby_image():
        """The test card shown during "please stand by", so the dashboard's monitor matches the TV."""
        image = cfg.playout.standby_image
        if not image or not Path(image).is_file():
            raise HTTPException(404)
        return FileResponse(image, headers={"Cache-Control": "max-age=3600"})

    # ---- series -------------------------------------------------------------------------------

    @r.get("/series")
    def list_series():
        with db.session(cfg.db_path) as conn:
            rows = conn.execute(
                "SELECT s.id, s.title, s.order_mode, s.notes, COUNT(m.id) AS episodes, "
                "SUM(m.duration_s) AS total_s, MIN(m.id) AS cover_media_id "
                "FROM series s LEFT JOIN media m ON m.series_id = s.id GROUP BY s.id ORDER BY s.title COLLATE NOCASE"
            ).fetchall()
        return [dict(x) for x in rows]

    @r.patch("/series/{series_id}")
    def patch_series(series_id: int, body: SeriesPatch):
        data = body.model_dump(exclude_unset=True)
        if not data:
            raise HTTPException(400, "Nothing to change")
        with db.session(cfg.db_path) as conn:
            cols = ", ".join(f"{k} = :{k}" for k in data)
            if conn.execute(f"UPDATE series SET {cols} WHERE id = :id", data | {"id": series_id}).rowcount == 0:
                raise HTTPException(404, "No such series")
        return {"ok": True}

    # ---- collections --------------------------------------------------------------------------

    @r.get("/collections")
    def list_collections():
        with db.session(cfg.db_path) as conn:
            rows = conn.execute(
                "SELECT c.id, c.name, c.description, COUNT(ci.media_id) AS items FROM collection c "
                "LEFT JOIN collection_item ci ON ci.collection_id = c.id GROUP BY c.id ORDER BY c.name COLLATE NOCASE"
            ).fetchall()
        return [dict(x) for x in rows]

    @r.post("/collections", status_code=201)
    def create_collection(body: CollectionIn):
        with db.session(cfg.db_path) as conn:
            if conn.execute("SELECT 1 FROM collection WHERE name = ?", (body.name,)).fetchone():
                raise HTTPException(409, "A collection with that name exists")
            cid = conn.execute("INSERT INTO collection (name, description) VALUES (?, ?)",
                               (body.name.strip(), body.description)).lastrowid
        return {"id": cid}

    @r.patch("/collections/{cid}")
    def update_collection(cid: int, body: CollectionIn):
        with db.session(cfg.db_path) as conn:
            if conn.execute("UPDATE collection SET name = ?, description = ? WHERE id = ?",
                            (body.name.strip(), body.description, cid)).rowcount == 0:
                raise HTTPException(404, "No such collection")
        return {"ok": True}

    @r.delete("/collections/{cid}")
    def delete_collection(cid: int):
        with db.session(cfg.db_path) as conn:
            conn.execute("DELETE FROM collection WHERE id = ?", (cid,))
        return {"ok": True}

    @r.post("/collections/{cid}/items")
    def collection_items(cid: int, body: CollectionItems):
        with db.session(cfg.db_path) as conn:
            if not conn.execute("SELECT 1 FROM collection WHERE id = ?", (cid,)).fetchone():
                raise HTTPException(404, "No such collection")
            if body.action == "add":
                conn.executemany("INSERT OR IGNORE INTO collection_item (collection_id, media_id) VALUES (?, ?)",
                                 [(cid, m) for m in body.media_ids])
            else:
                conn.executemany("DELETE FROM collection_item WHERE collection_id = ? AND media_id = ?",
                                 [(cid, m) for m in body.media_ids])
        return {"ok": True}

    return r
