"""SQLite schema and connection helpers.

The database is the only thing components share. Each thread opens its own connection.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 9

SCHEMA = """
CREATE TABLE IF NOT EXISTS media (
    id            INTEGER PRIMARY KEY,
    path          TEXT NOT NULL UNIQUE,
    root          TEXT NOT NULL,
    title         TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('program', 'short', 'commercial', 'bumper')),
    duration_s    REAL,
    width         INTEGER,
    height        INTEGER,
    video_codec   TEXT,
    audio_codec   TEXT,
    size_bytes    INTEGER,
    mtime         REAL,
    available     INTEGER NOT NULL DEFAULT 1,
    probe_error   TEXT,
    added_at      REAL NOT NULL,
    last_seen_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_kind ON media(kind, available);

-- The future broadcast log. Times are UTC epoch seconds. media_id NULL = slate ("please stand by").
CREATE TABLE IF NOT EXISTS schedule_entry (
    id          INTEGER PRIMARY KEY,
    start_ts    REAL NOT NULL,
    end_ts      REAL NOT NULL,
    media_id    INTEGER REFERENCES media(id),
    kind        TEXT NOT NULL,
    in_point_s  REAL NOT NULL DEFAULT 0,
    block       TEXT,
    batch_id    TEXT NOT NULL,
    note        TEXT
);
CREATE INDEX IF NOT EXISTS idx_schedule_start ON schedule_entry(start_ts);

-- What actually went out on air, including failures.
CREATE TABLE IF NOT EXISTS airing (
    id                 INTEGER PRIMARY KEY,
    schedule_entry_id  INTEGER,
    media_id           INTEGER,
    started_at         REAL NOT NULL,
    ended_at           REAL,
    join_offset_s      REAL NOT NULL DEFAULT 0,
    status             TEXT NOT NULL CHECK (status IN ('on_air', 'aired', 'failed')),
    detail             TEXT
);
CREATE INDEX IF NOT EXISTS idx_airing_media ON airing(media_id, started_at);
"""

# Each migration takes the database from version N-1 to N. Never edit one that has shipped.
MIGRATIONS: dict[int, str] = {
    2: """
    CREATE TABLE series (
        id          INTEGER PRIMARY KEY,
        title       TEXT NOT NULL UNIQUE COLLATE NOCASE,
        order_mode  TEXT NOT NULL DEFAULT 'sequential' CHECK (order_mode IN ('sequential', 'shuffle')),
        notes       TEXT
    );

    ALTER TABLE media ADD COLUMN series_id INTEGER REFERENCES series(id) ON DELETE SET NULL;
    ALTER TABLE media ADD COLUMN season INTEGER;
    ALTER TABLE media ADD COLUMN episode INTEGER;
    ALTER TABLE media ADD COLUMN year INTEGER;
    ALTER TABLE media ADD COLUMN tags TEXT NOT NULL DEFAULT '[]';        -- JSON array of lowercase strings
    ALTER TABLE media ADD COLUMN notes TEXT;
    ALTER TABLE media ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;     -- 0 = never schedule
    ALTER TABLE media ADD COLUMN hold_until REAL;                        -- "don't air before" (no-repeat rule)
    ALTER TABLE media ADD COLUMN user_edited INTEGER NOT NULL DEFAULT 0; -- scanner won't overwrite metadata
    CREATE INDEX idx_media_series ON media(series_id, season, episode);

    CREATE TABLE collection (
        id           INTEGER PRIMARY KEY,
        name         TEXT NOT NULL UNIQUE COLLATE NOCASE,
        description  TEXT
    );
    CREATE TABLE collection_item (
        collection_id  INTEGER NOT NULL REFERENCES collection(id) ON DELETE CASCADE,
        media_id       INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
        PRIMARY KEY (collection_id, media_id)
    );

    -- Recurring programming block, e.g. "Saturday Morning Cartoons, Sat 07:00-11:00".
    CREATE TABLE block_template (
        id         INTEGER PRIMARY KEY,
        name       TEXT NOT NULL,
        days       TEXT NOT NULL DEFAULT '[0,1,2,3,4,5,6]',  -- JSON, Monday = 0
        start_min  INTEGER NOT NULL,                          -- minutes after local midnight
        end_min    INTEGER NOT NULL,                          -- may be < start_min (crosses midnight)
        filters    TEXT NOT NULL DEFAULT '{}',                -- JSON: collections, series, tags, year_min, year_max
        priority   INTEGER NOT NULL DEFAULT 0,
        color      TEXT,
        enabled    INTEGER NOT NULL DEFAULT 1
    );

    ALTER TABLE schedule_entry ADD COLUMN locked INTEGER NOT NULL DEFAULT 0;  -- survives regeneration
    ALTER TABLE schedule_entry ADD COLUMN source TEXT NOT NULL DEFAULT 'generator';
    ALTER TABLE schedule_entry ADD COLUMN reason TEXT;                         -- why this is on
    CREATE INDEX idx_schedule_locked ON schedule_entry(locked, start_ts);
    """,
    3: """
    -- One-off / seasonal blocks ("tonight only", "Dec 20-26") and the reasoning behind a block.
    ALTER TABLE block_template ADD COLUMN start_date TEXT;   -- YYYY-MM-DD, local; NULL = no limit
    ALTER TABLE block_template ADD COLUMN end_date TEXT;
    ALTER TABLE block_template ADD COLUMN notes TEXT;
    ALTER TABLE block_template ADD COLUMN created_by TEXT NOT NULL DEFAULT 'user';

    -- Programming director conversations, stored exactly as exchanged with the model (append-only).
    CREATE TABLE director_message (
        id               INTEGER PRIMARY KEY,
        conversation_id  TEXT NOT NULL,
        role             TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
        content          TEXT NOT NULL,     -- JSON content blocks
        display          TEXT,              -- what the person typed (user turns only)
        usage            TEXT,              -- JSON token usage (assistant turns)
        created_at       REAL NOT NULL
    );
    CREATE INDEX idx_director_message ON director_message(conversation_id, id);

    -- Audit log of every change the director made.
    CREATE TABLE director_action (
        id               INTEGER PRIMARY KEY,
        conversation_id  TEXT NOT NULL,
        tool_use_id      TEXT NOT NULL,
        tool             TEXT NOT NULL,
        input            TEXT NOT NULL,
        summary          TEXT NOT NULL,
        ok               INTEGER NOT NULL,
        created_at       REAL NOT NULL
    );
    CREATE INDEX idx_director_action ON director_action(conversation_id, id);
    """,
    4: """
    -- A short write-up about each title (plot, director, cast), shown with what's playing.
    -- Written by tools/write_media_info.py; separate from the owner's own notes.
    ALTER TABLE media ADD COLUMN info TEXT;
    ALTER TABLE media ADD COLUMN info_source TEXT;   -- e.g. the model that wrote it, or 'user'
    """,
    5: """
    -- Picture levels measured from sample frames, for the CRT's automatic picture adjustment.
    -- Luma code values (16 = video black, 235 = video white). levels_at is set even when measuring
    -- failed (levels stay NULL), so a bad file isn't retried on every pass.
    ALTER TABLE media ADD COLUMN luma_lo REAL;    -- darkest 1% of the picture
    ALTER TABLE media ADD COLUMN luma_hi REAL;    -- brightest 1%
    ALTER TABLE media ADD COLUMN luma_avg REAL;
    ALTER TABLE media ADD COLUMN levels_at REAL;
    """,
    6: """
    -- How far a widescreen picture is enlarged to fill the 4:3 screen: 0 = all of it with bars, 1 = filled,
    -- sides cropped. NULL = the station's setting. A title's own value wins over its series'.
    ALTER TABLE media ADD COLUMN fill_screen REAL;
    ALTER TABLE series ADD COLUMN fill_screen REAL;
    """,
    7: """
    -- Black bars recorded into the video: what's left without them, as "640x480+160+0" (width x height + x + y), or NULL
    -- when there are none. bars_at is set once the file has been looked at.
    ALTER TABLE media ADD COLUMN bars TEXT;
    ALTER TABLE media ADD COLUMN bars_at REAL;
    """,
    8: """
    -- Director and cast as JSON (library/credits.py), from Wikipedia or Jellyfin. credits_at is set once it's been looked up.
    ALTER TABLE media ADD COLUMN credits TEXT;
    ALTER TABLE media ADD COLUMN credits_at REAL;
    """,
    9: """
    -- What an override pushed out of the schedule, as JSON rows with their original times, so removing it puts the
    -- normal programming back as if it had never been interrupted.
    ALTER TABLE schedule_entry ADD COLUMN displaced TEXT;
    """,
}


def connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


@contextmanager
def session(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    """Open a connection, commit on success, always close."""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def copy(src: Path, dst: Path) -> None:
    """A whole copy of the database, even while the station is writing to it."""
    dst.unlink(missing_ok=True)
    a, b = sqlite3.connect(src), sqlite3.connect(dst)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()


def apply_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    version = conn.execute("PRAGMA user_version").fetchone()[0] or 1
    for target in range(version + 1, SCHEMA_VERSION + 1):
        conn.executescript(f"BEGIN;\n{MIGRATIONS[target]}\nPRAGMA user_version = {target};\nCOMMIT;")
    if conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")  # readers never block the playout writer
        apply_schema(conn)
    finally:
        conn.close()
