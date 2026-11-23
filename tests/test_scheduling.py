"""Scheduler and timeline tests. Run with: python -m unittest -v"""

from __future__ import annotations

import sqlite3
import time
import unittest

from station import db
from station.config import ScheduleConfig
from station.scheduling import timeline
from station.scheduling.clock import EPSILON, floor_to_slot, is_on_boundary
from station.scheduling.generator import ScheduleGenerator

HOUR = 3600.0


def make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.apply_schema(conn)
    return conn


def add_media(conn, title, kind, duration, available=1):
    now = time.time()
    cur = conn.execute(
        "INSERT INTO media (path, root, title, kind, duration_s, available, added_at, last_seen_at) "
        "VALUES (?, '/lib', ?, ?, ?, ?, ?, ?)",
        (f"/lib/{kind}/{title}.mp4", title, kind, duration, available, now, now),
    )
    conn.commit()
    return cur.lastrowid


def stock_library(conn, programs=8):
    for i in range(programs):
        add_media(conn, f"Program {i}", "program", 60 * (19 + i * 3))  # 19..40 min
    for i in range(6):
        add_media(conn, f"Ad {i}", "commercial", [15, 30, 60][i % 3])
    add_media(conn, "Short A", "short", 210)
    add_media(conn, "Station ID", "bumper", 9)
    add_media(conn, "Station ID 2", "bumper", 6)


class FixedClock:
    def __init__(self, ts):
        self.ts = ts

    def __call__(self):
        return self.ts


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_conn()
        self.cfg = ScheduleConfig(slot_minutes=30, horizon_hours=24, program_cooldown_hours=6)
        # A fixed, deliberately mid-slot moment.
        self.clock = FixedClock(floor_to_slot(time.time(), 1800) + 600)
        self.gen = ScheduleGenerator(self.conn, self.cfg, clock=self.clock)

    def entries(self):
        return self.conn.execute("SELECT * FROM schedule_entry ORDER BY start_ts").fetchall()

    def assert_contiguous(self, rows):
        for a, b in zip(rows, rows[1:]):
            self.assertAlmostEqual(a["end_ts"], b["start_ts"], delta=1e-6,
                                   msg=f"gap/overlap between entries {a['id']} and {b['id']}")
        for r in rows:
            self.assertGreater(r["end_ts"] - r["start_ts"], 0)

    def test_full_day_is_contiguous_and_slot_aligned(self):
        stock_library(self.conn)
        n = self.gen.ensure_horizon()
        rows = self.entries()
        self.assertEqual(n, len(rows))
        self.assert_contiguous(rows)
        self.assertLessEqual(rows[0]["start_ts"], self.clock.ts)
        self.assertGreaterEqual(rows[-1]["end_ts"], self.clock.ts + 24 * HOUR - EPSILON)
        for r in rows:
            if r["kind"] == "program" and r["media_id"] is not None:
                prev = [x for x in rows if abs(x["end_ts"] - r["start_ts"]) < 1e-6]
                # After commercials / IDs / slate, a program must start on the grid. Small programs may
                # follow another program or short subject inside a long gap.
                if not prev or prev[0]["kind"] not in ("program", "short"):
                    self.assertTrue(is_on_boundary(r["start_ts"], 1800), f"program {r['id']} off-grid")

    def test_breaks_end_with_station_id_on_boundary(self):
        stock_library(self.conn)
        self.gen.ensure_horizon()
        rows = self.entries()
        idents = [r for r in rows if r["kind"] == "bumper"]
        self.assertTrue(idents)
        for r in idents:
            self.assertTrue(is_on_boundary(r["end_ts"], 1800))

    def test_program_cooldown_respected_when_library_is_large_enough(self):
        stock_library(self.conn, programs=20)
        self.gen.ensure_horizon()
        progs = [r for r in self.entries() if r["kind"] == "program"]
        last: dict[int, float] = {}
        for r in progs:
            if r["media_id"] in last:
                self.assertGreaterEqual(r["start_ts"] - last[r["media_id"]], 6 * HOUR - 1)
            last[r["media_id"]] = r["start_ts"]

    def test_empty_library_produces_slate_not_crash(self):
        self.gen.ensure_horizon()
        rows = self.entries()
        self.assertTrue(rows)
        self.assertTrue(all(r["kind"] == "slate" for r in rows))
        self.assert_contiguous(rows)

    def test_unavailable_media_is_never_scheduled(self):
        stock_library(self.conn)
        gone = add_media(self.conn, "Missing Movie", "program", 5400, available=0)
        self.gen.ensure_horizon()
        self.assertFalse([r for r in self.entries() if r["media_id"] == gone])

    def test_extend_continues_from_existing_schedule(self):
        stock_library(self.conn)
        self.gen.ensure_horizon()
        end = self.gen.coverage_end()
        self.clock.ts += 12 * HOUR  # half a day later the horizon needs topping up
        self.gen.ensure_horizon()
        rows = self.entries()
        self.assert_contiguous(rows)
        self.assertTrue(any(abs(r["start_ts"] - end) < 1e-6 for r in rows))

    def test_restart_after_long_outage_starts_at_current_slot(self):
        stock_library(self.conn)
        self.gen.ensure_horizon()
        self.clock.ts += 72 * HOUR  # station was off for three days
        self.gen.ensure_horizon()
        on_air = timeline.entry_at(self.conn, self.clock.ts)
        self.assertIsNotNone(on_air)

    def test_regenerate_keeps_current_entry(self):
        stock_library(self.conn)
        self.gen.ensure_horizon()
        current = timeline.entry_at(self.conn, self.clock.ts)
        self.gen.regenerate_from(current.end)
        self.assertEqual(timeline.entry_at(self.conn, self.clock.ts).id, current.id)
        self.assert_contiguous(self.entries())

    def test_deterministic_for_same_inputs(self):
        stock_library(self.conn)
        a = [(e.start, e.media_id) for e in self.gen.plan(self.clock.ts, self.clock.ts + 6 * HOUR)]
        b = [(e.start, e.media_id) for e in self.gen.plan(self.clock.ts, self.clock.ts + 6 * HOUR)]
        self.assertEqual(a, b)


class TimelineTests(unittest.TestCase):
    def test_tuning_in_mid_program_gives_correct_offset(self):
        conn = make_conn()
        mid = add_media(conn, "The 8 O'Clock Movie", "program", 5400)
        start = 1_700_000_000.0
        conn.execute(
            "INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) VALUES (?, ?, ?, 'program', 't')",
            (start, start + 5400, mid),
        )
        conn.commit()
        e = timeline.entry_at(conn, start + 45 * 60)  # tune in at 8:45
        self.assertEqual(e.media_id, mid)
        self.assertAlmostEqual(e.offset_at(start + 45 * 60), 2700)
        self.assertIsNone(timeline.entry_at(conn, start + 5400))  # end is exclusive

    def test_programs_after_skips_break_items_and_stops_at_the_window(self):
        conn = make_conn()
        film = add_media(conn, "Film", "program", 3600)
        ad = add_media(conn, "Ad", "commercial", 30)
        t = 1_700_000_000.0
        rows = [(t, 3600, film, "program"), (t + 3600, 30, ad, "commercial"), (t + 3630, 3600, film, "program"),
                (t + 7230, 3600, film, "program")]
        for start, length, mid, kind in rows:
            conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) VALUES (?, ?, ?, ?, 't')",
                         (start, start + length, mid, kind))
        conn.commit()
        starts = [e.start for e in timeline.programs_after(conn, t + 1, t + 7230)]
        self.assertEqual(starts, [t + 3630])  # the ad is skipped; the program at the window's end is not included
        self.assertEqual(len(timeline.programs_after(conn, t, limit=2)), 2)


if __name__ == "__main__":
    unittest.main()
