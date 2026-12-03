"""Incremental media library scanner.

- Only probes files that are new or whose size/mtime changed, so rescanning a 20 TB library is cheap.
- Never deletes rows: files that disappear are marked unavailable, keeping their broadcast history.
- A library root that is missing (unplugged drive) marks its media unavailable instead of erroring.
- Name-derived metadata (title, kind, series, episode, year) is refreshed on every scan unless the
  item has been edited by hand (`user_edited`), so manual edits always win.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from station.library.metadata import ParsedName, parse_name
from station.library.probe import ProbeError, ProbeToolMissing, probe

log = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mkv", ".avi", ".mov", ".mpg", ".mpeg", ".ts", ".m2ts", ".webm",
    ".wmv", ".flv", ".vob", ".ogv", ".3gp", ".divx",
}

KIND_BY_FOLDER = {
    "commercials": "commercial", "commercial": "commercial", "ads": "commercial",
    # Trailers and promos fill breaks the way ads do.
    "trailers": "commercial", "trailer": "commercial", "promos": "commercial", "promo": "commercial",
    "bumpers": "bumper", "bumper": "bumper", "idents": "bumper", "station-ids": "bumper",
    "interstitials": "bumper",
    # Shown only as the station goes off the air and comes back (scheduling/signoff.py).
    "signoff": "bumper", "sign-off": "bumper", "sign off": "bumper", "signon": "bumper", "sign-on": "bumper", "sign on": "bumper",
    "shorts": "short", "short": "short",
}

SKIP_FOLDERS = {"system volume information", "lost+found", "recycler", "recycled"}

SHORT_THRESHOLD_S = 180  # an unfiled clip under 3 minutes is treated as a short


@dataclass
class ScanReport:
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    marked_missing: int = 0
    failed: int = 0
    roots_missing: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    elapsed_s: float = 0.0

    def summary(self) -> str:
        s = (f"{self.added} added, {self.updated} updated, {self.unchanged} unchanged, "
             f"{self.marked_missing} missing, {self.failed} failed in {self.elapsed_s:.1f}s")
        if self.roots_missing:
            s += f"; unreachable roots: {', '.join(self.roots_missing)}"
        return s


def classify(relative_parts: tuple[str, ...], duration_s: float | None) -> str:
    for part in relative_parts[:-1]:
        kind = KIND_BY_FOLDER.get(part.lower())
        if kind:
            return kind
    if duration_s is not None and duration_s < SHORT_THRESHOLD_S:
        return "short"
    return "program"


def _iter_video_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        # Skip hidden folders and system folders such as $RECYCLE.BIN and System Volume Information:
        # files deleted on Windows sit in the Recycle Bin and must not air.
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith((".", "$")) and d.lower() not in SKIP_FOLDERS)
        for name in sorted(filenames):
            if name.startswith(".") or Path(name).suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            yield Path(dirpath) / name


def series_id_for(conn: sqlite3.Connection, title: str | None, cache: dict[str, int]) -> int | None:
    if not title:
        return None
    key = title.lower()
    if key not in cache:
        row = conn.execute("SELECT id FROM series WHERE title = ?", (title,)).fetchone()
        cache[key] = row[0] if row else conn.execute("INSERT INTO series (title) VALUES (?)", (title,)).lastrowid
    return cache[key]


def _apply_name_metadata(conn, media_id: int, parsed: ParsedName, kind: str, series_cache: dict) -> None:
    # Series only make sense for programs; a commercial named "Ad 1x02" is still a commercial.
    sid = series_id_for(conn, parsed.series, series_cache) if kind == "program" else None
    conn.execute(
        "UPDATE media SET title = ?, kind = ?, series_id = ?, season = ?, episode = ?, year = ? "
        "WHERE id = ? AND user_edited = 0",
        (parsed.title, kind, sid, parsed.season if sid else None, parsed.episode if sid else None,
         parsed.year, media_id),
    )


def scan_library(
    conn: sqlite3.Connection,
    roots: list[Path],
    ffprobe: str = "ffprobe",
    on_progress: Callable[[str], None] | None = None,
) -> ScanReport:
    started = time.monotonic()
    now = time.time()
    report = ScanReport()
    existing = {
        row["path"]: row
        for row in conn.execute(
            "SELECT id, path, root, size_bytes, mtime, available, probe_error, duration_s FROM media "
            "WHERE path NOT LIKE 'jellyfin://%'")   # those are jellyfin.py's
    }
    seen: set[str] = set()
    scanned_roots: set[str] = set()
    series_cache: dict[str, int] = {}
    pending = 0

    for root in roots:
        root_key = os.path.normpath(str(root))
        if not root.is_dir():
            report.roots_missing.append(root_key)
            n = conn.execute(
                "UPDATE media SET available = 0 WHERE root = ? AND available = 1", (root_key,)
            ).rowcount
            report.marked_missing += n
            log.warning("Library root unreachable: %s (%d items marked unavailable)", root_key, n)
            continue
        scanned_roots.add(root_key)

        for path in _iter_video_files(root):
            key = os.path.normpath(str(path))
            seen.add(key)
            try:
                st = path.stat()
            except OSError as e:
                report.failed += 1
                report.errors.append(f"{key}: {e}")
                continue

            rel_parts = path.relative_to(root).parts
            parsed = parse_name(rel_parts, path.stem)
            # The root's own name counts for classification: a root of "media/commercials" holds commercials.
            kind_parts = (root.resolve().name, *rel_parts)
            row = existing.get(key)

            if row and row["size_bytes"] == st.st_size and row["mtime"] == st.st_mtime and not row["probe_error"]:
                conn.execute("UPDATE media SET available = 1, root = ?, last_seen_at = ? WHERE id = ?",
                             (root_key, now, row["id"]))
                _apply_name_metadata(conn, row["id"], parsed, classify(kind_parts, row["duration_s"]), series_cache)
                report.unchanged += 1
                continue

            # Reading a file can take a second. Nothing else could write to the database meanwhile if this were left open.
            if conn.in_transaction:
                conn.commit()
                pending = 0
            if on_progress:
                on_progress(key)
            try:
                info = probe(path, ffprobe)
                error = None
            except ProbeToolMissing:
                conn.commit()
                raise  # misconfiguration, not a bad file: stop the scan
            except ProbeError as e:
                info, error = None, str(e)
                report.failed += 1
                report.errors.append(f"{key}: {e}")
                log.warning("Probe failed for %s: %s", key, e)

            duration = info.duration_s if info else None
            kind = classify(kind_parts, duration)
            media_id = conn.execute(
                """
                INSERT INTO media (path, root, title, kind, duration_s, width, height, video_codec,
                                   audio_codec, size_bytes, mtime, available, probe_error, added_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    duration_s = excluded.duration_s, width = excluded.width, height = excluded.height,
                    video_codec = excluded.video_codec, audio_codec = excluded.audio_codec,
                    size_bytes = excluded.size_bytes, mtime = excluded.mtime, available = 1, root = excluded.root,
                    probe_error = excluded.probe_error, last_seen_at = excluded.last_seen_at,
                    levels_at = NULL, bars = NULL, bars_at = NULL   -- a changed file gets its picture measured again
                RETURNING id
                """,
                (
                    key, root_key, parsed.title, kind, duration,
                    info and info.width, info and info.height, info and info.video_codec,
                    info and info.audio_codec, st.st_size, st.st_mtime, error, now, now,
                ),
            ).fetchone()[0]
            _apply_name_metadata(conn, media_id, parsed, kind, series_cache)
            if row is None:
                report.added += 1
            elif error is None:
                report.updated += 1

            pending += 1
            if pending >= 50:  # commit in batches so huge scans don't hold the write lock
                conn.commit()
                pending = 0

    # Unseen files go off air if their root was scanned, or if their root was removed from the config.
    # (A configured root that is merely unreachable was handled above.)
    configured = {os.path.normpath(str(r)) for r in roots}
    for key, row in existing.items():
        if key in seen or not row["available"]:
            continue
        if row["root"] in scanned_roots or row["root"] not in configured:
            conn.execute("UPDATE media SET available = 0 WHERE id = ?", (row["id"],))
            report.marked_missing += 1

    # Series with no episodes on disk (e.g. after renames) are removed; user notes go with them.
    # Skipped when a root is unreachable (an unplugged drive must not wipe series settings), and a
    # series a block plays from is always kept. Missing episodes are detached first; if one comes
    # back, the next scan re-derives its series from the file name.
    if not report.roots_missing:
        used: set[int] = set()
        for (filters,) in conn.execute("SELECT filters FROM block_template"):
            try:
                used.update(int(s) for s in json.loads(filters or "{}").get("series", []))
            except (ValueError, TypeError):
                pass
        empty = [sid for (sid,) in conn.execute(
            "SELECT id FROM series WHERE id NOT IN "
            "(SELECT DISTINCT series_id FROM media WHERE series_id IS NOT NULL "
            " AND (available = 1 OR path LIKE 'jellyfin://%'))")
            if sid not in used]
        for sid in empty:
            conn.execute("UPDATE media SET series_id = NULL WHERE series_id = ?", (sid,))
            conn.execute("DELETE FROM series WHERE id = ?", (sid,))
    conn.commit()
    report.elapsed_s = time.monotonic() - started
    log.info("Library scan: %s", report.summary())
    return report
