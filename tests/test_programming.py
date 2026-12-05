"""Milestone 2 tests: blocks, series order, overrides, holds, filename parsing."""

from __future__ import annotations

import json
import time
import unittest
from datetime import datetime, timedelta

from station.config import ScheduleConfig
from station.library.metadata import parse_name
from station.scheduling import timeline
from station.scheduling.blocks import BlockFilters, BlockTemplate
from station.scheduling.clock import floor_to_slot
from station.scheduling.generator import ScheduleConflict, ScheduleGenerator
from tests.test_scheduling import FixedClock, add_media, make_conn, stock_library

HOUR = 3600.0


def add_series(conn, title, episodes, minutes=22, order="sequential"):
    sid = conn.execute("INSERT INTO series (title, order_mode) VALUES (?, ?)", (title, order)).lastrowid
    ids = []
    for n in range(1, episodes + 1):
        mid = add_media(conn, f"{title} S01E{n:02d}", "program", minutes * 60)
        conn.execute("UPDATE media SET series_id = ?, season = 1, episode = ? WHERE id = ?", (sid, n, mid))
        ids.append(mid)
    conn.commit()
    return sid, ids


class ProgrammingTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_conn()
        self.cfg = ScheduleConfig(slot_minutes=30, horizon_hours=24, program_cooldown_hours=6, series_cooldown_hours=0)
        self.clock = FixedClock(floor_to_slot(time.time(), 1800) + 60)
        self.gen = ScheduleGenerator(self.conn, self.cfg, clock=self.clock)

    def programs(self):
        return self.conn.execute(
            "SELECT * FROM schedule_entry WHERE kind = 'program' ORDER BY start_ts").fetchall()

    def test_sequential_series_airs_in_order(self):
        sid, ids = add_series(self.conn, "Orbital Frontier", 5)
        self.gen.ensure_horizon()
        aired = [r["media_id"] for r in self.programs()]
        self.assertGreaterEqual(len(aired), 10)
        expected = (ids * 20)[: len(aired)]
        self.assertEqual(aired, expected)

    def test_series_block_runs_as_marathon(self):
        self.cfg.series_cooldown_hours = 20
        sid, ids = add_series(self.conn, "Space Cadets", 4, minutes=11)
        self.conn.execute(
            "INSERT INTO block_template (name, days, start_min, end_min, filters) VALUES (?, ?, 0, 1439, ?)",
            ("Cartoons", json.dumps(list(range(7))), json.dumps({"series": [sid]})))
        self.conn.commit()
        self.gen.ensure_horizon()
        progs = self.programs()[:4]
        self.assertEqual([r["media_id"] for r in progs], ids)
        self.assertTrue(all("recently" not in r["reason"] for r in progs))

    def test_short_episodes_stack_to_fill_the_slot(self):
        sid, ids = add_series(self.conn, "Space Ghost", 10, minutes=7)
        self.conn.execute(
            "INSERT INTO block_template (name, days, start_min, end_min, filters) VALUES (?, ?, 0, 1439, ?)",
            ("Cartoons", json.dumps(list(range(7))), json.dumps({"series": [sid]})))
        self.conn.commit()
        self.gen.ensure_horizon()
        progs = self.programs()
        first_slot = [r for r in progs if r["start_ts"] < progs[0]["start_ts"] + 1800]
        # 3 x 7 min = 21 min, leaving 9 min of break; a 4th (28 min) would leave less than 4.
        self.assertEqual([r["media_id"] for r in first_slot], ids[:3])
        for a, b in zip(first_slot, first_slot[1:]):
            self.assertAlmostEqual(a["end_ts"], b["start_ts"], delta=1e-6)  # back to back
        self.assertEqual([r["media_id"] for r in progs[:9]], ids[:9])  # order kept across slots
        self.assertIn("back to back", first_slot[1]["reason"])

    def test_block_end_overrun_is_kept_small(self):
        long_ = add_media(self.conn, "Long Film", "program", 137 * 60)
        short = add_media(self.conn, "Short Film", "program", 63 * 60)
        cid = self.conn.execute("INSERT INTO collection (name) VALUES ('Late')").lastrowid
        self.conn.executemany("INSERT INTO collection_item VALUES (?, ?)", [(cid, long_), (cid, short)])
        start = datetime.fromtimestamp(self.clock()).hour * 60 + datetime.fromtimestamp(self.clock()).minute
        if start + 58 >= 1440:
            self.skipTest("too close to midnight for a same-day block")
        # The clock is 1 minute into a slot, so the first program starts 29 minutes from now and the
        # block has 29 minutes left then: neither film fits, so the shorter one must be picked.
        self.conn.execute(
            "INSERT INTO block_template (name, days, start_min, end_min, filters) VALUES (?, ?, ?, ?, ?)",
            ("Late", json.dumps(list(range(7))), max(0, start - 60), start + 58,
             json.dumps({"collections": [cid]})))
        self.conn.commit()
        self.gen.ensure_horizon()
        self.assertEqual(self.programs()[0]["media_id"], short)

    def test_half_hour_episodes_do_not_stack(self):
        sid, ids = add_series(self.conn, "Munsters", 6, minutes=25)
        self.gen.ensure_horizon()
        progs = self.programs()
        self.assertTrue(all(abs(r["start_ts"] % 1800) < 1e-6 for r in progs[:6]))

    def test_block_restricts_program_pool(self):
        stock_library(self.conn)
        cartoon = add_media(self.conn, "Space Cadets", "program", 22 * 60)
        cid = self.conn.execute("INSERT INTO collection (name) VALUES ('Cartoons')").lastrowid
        self.conn.execute("INSERT INTO collection_item VALUES (?, ?)", (cid, cartoon))
        self.conn.execute(
            "INSERT INTO block_template (name, days, start_min, end_min, filters) VALUES (?, ?, ?, ?, ?)",
            ("Cartoon Hour", json.dumps(list(range(7))), 0, 1440 - 1,
             json.dumps({"collections": [cid]})),
        )
        self.conn.commit()
        self.gen.ensure_horizon()
        progs = self.programs()
        self.assertTrue(progs)
        self.assertTrue(all(r["media_id"] == cartoon for r in progs))
        self.assertTrue(all(r["block"] == "Cartoon Hour" for r in progs))
        self.assertIn("Cartoons", progs[0]["reason"])

    def test_override_is_kept_through_regeneration(self):
        stock_library(self.conn)
        movie = add_media(self.conn, "The 8 O'Clock Movie", "program", 95 * 60)
        self.gen.ensure_horizon()
        at = floor_to_slot(self.clock.ts, 1800) + 5 * HOUR
        eid = self.gen.place_override(movie, at)
        self.gen.regenerate_from(self.clock.ts)
        e = timeline.entry_by_id(self.conn, eid)
        self.assertIsNotNone(e)
        self.assertTrue(e.locked)
        self.assertAlmostEqual(timeline.entry_at(self.conn, at + 60).id, eid)
        rows = self.conn.execute("SELECT * FROM schedule_entry ORDER BY start_ts").fetchall()
        for a, b in zip(rows, rows[1:]):
            self.assertAlmostEqual(a["end_ts"], b["start_ts"], delta=1e-6)

    def test_play_now_cuts_current_program(self):
        stock_library(self.conn)
        movie = add_media(self.conn, "Breaking News", "program", 10 * 60)
        self.gen.ensure_horizon()
        eid = self.gen.place_override(movie, self.clock.ts)
        self.assertEqual(timeline.entry_at(self.conn, self.clock.ts + 1).id, eid)

    def test_overlapping_overrides_rejected(self):
        stock_library(self.conn)
        a = add_media(self.conn, "Feature A", "program", 90 * 60)
        at = self.clock.ts + 2 * HOUR
        self.gen.place_override(a, at)
        with self.assertRaises(ScheduleConflict):
            self.gen.place_override(a, at + 30 * 60)

    def test_remove_override_replans(self):
        stock_library(self.conn)
        a = add_media(self.conn, "Feature A", "program", 90 * 60)
        eid = self.gen.place_override(a, self.clock.ts + 3 * HOUR)
        self.gen.remove_entry(eid)
        self.assertIsNone(timeline.entry_by_id(self.conn, eid))
        self.assertIsNotNone(timeline.entry_at(self.conn, self.clock.ts + 3 * HOUR + 60))

    def schedule_now(self):
        return [(r["start_ts"], r["end_ts"], r["media_id"]) for r in self.conn.execute(
            "SELECT * FROM schedule_entry WHERE end_ts > ? ORDER BY start_ts", (self.clock.ts,))]

    def test_removing_an_override_brings_the_schedule_back(self):
        stock_library(self.conn)
        movie = add_media(self.conn, "Breaking News", "program", 50 * 60)
        self.gen.ensure_horizon()
        before = self.schedule_now()
        eid = self.gen.place_override(movie, self.clock.ts)
        self.clock.ts += 20 * 60                                   # it's been on a while
        self.gen.remove_entry(eid)
        after = self.schedule_now()
        self.assertEqual(after[:10], [e for e in before if e[1] > self.clock.ts][:10])   # joined where it would be by now
        rows = self.conn.execute("SELECT * FROM schedule_entry ORDER BY start_ts").fetchall()
        for a, b in zip(rows, rows[1:]):
            self.assertLessEqual(a["end_ts"], b["start_ts"] + 1e-6)

    def test_removing_a_future_override_brings_the_schedule_back(self):
        stock_library(self.conn)
        movie = add_media(self.conn, "Late Movie", "program", 95 * 60)
        self.gen.ensure_horizon()
        before = self.schedule_now()
        eid = self.gen.place_override(movie, self.clock.ts + 4 * HOUR)
        self.gen.remove_entry(eid)
        self.assertEqual(self.schedule_now()[:20], before[:20])

    def test_on_air_now_replaces_a_manual_pick_on_air(self):
        stock_library(self.conn)
        first = add_media(self.conn, "First Pick", "program", 90 * 60)
        second = add_media(self.conn, "Second Pick", "program", 80 * 60)
        self.gen.ensure_horizon()
        before = self.schedule_now()
        a = self.gen.place_override(first, self.clock.ts)
        self.clock.ts += 5 * 60
        b = self.gen.place_override(second, self.clock.ts)
        self.assertEqual(timeline.entry_at(self.conn, self.clock.ts + 1).id, b)
        self.assertEqual(timeline.entry_by_id(self.conn, a).end, self.clock.ts)   # stays in the log as cut short
        self.gen.remove_entry(b)                                    # back to the normal programming, not the first pick
        self.assertEqual(self.schedule_now()[:10], [e for e in before if e[1] > self.clock.ts][:10])

    def test_on_air_now_still_refuses_to_run_into_a_later_pick(self):
        stock_library(self.conn)
        later = add_media(self.conn, "Later Pick", "program", 30 * 60)
        long_ = add_media(self.conn, "Long One", "program", 120 * 60)
        self.gen.ensure_horizon()
        self.gen.place_override(later, self.clock.ts + HOUR)
        before = self.schedule_now()
        with self.assertRaisesRegex(ScheduleConflict, "Later Pick"):
            self.gen.place_override(long_, self.clock.ts)
        self.assertEqual(self.schedule_now(), before)

    def test_held_media_not_scheduled(self):
        stock_library(self.conn)
        held = add_media(self.conn, "Seen It", "program", 30 * 60)
        self.conn.execute("UPDATE media SET hold_until = ? WHERE id = ?", (self.clock.ts + 30 * 86400, held))
        self.conn.commit()
        self.gen.ensure_horizon()
        self.assertFalse([r for r in self.programs() if r["media_id"] == held])

    def test_every_entry_has_a_reason(self):
        stock_library(self.conn)
        self.gen.ensure_horizon()
        missing = self.conn.execute("SELECT COUNT(*) FROM schedule_entry WHERE reason IS NULL OR reason = ''")
        self.assertEqual(missing.fetchone()[0], 0)


class BlockWindowTests(unittest.TestCase):
    def test_block_crossing_midnight(self):
        # Friday 23:00 -> Saturday 03:00
        b = BlockTemplate(1, "Late Horror", days=(4,), start_min=23 * 60, end_min=3 * 60)
        friday = datetime(2026, 11, 13, 0, 0)  # a Friday
        self.assertEqual(friday.weekday(), 4)
        self.assertIsNotNone(b.window_containing((friday + timedelta(hours=23, minutes=30)).timestamp()))
        self.assertIsNotNone(b.window_containing((friday + timedelta(days=1, hours=2)).timestamp()))
        self.assertIsNone(b.window_containing((friday + timedelta(days=1, hours=4)).timestamp()))
        self.assertIsNone(b.window_containing((friday + timedelta(hours=2)).timestamp()))  # Fri 02:00 belongs to Thu

    def test_filters_round_trip(self):
        f = BlockFilters.from_json({"collections": [1], "tags": [" Horror "], "year_min": 1970})
        self.assertEqual(f.tags, ("horror",))
        self.assertEqual(BlockFilters.from_json(f.to_dict()), f)


class MetadataTests(unittest.TestCase):
    def test_patterns(self):
        p = parse_name(("Orbital Frontier - S02E05 - The Long Dark.mkv",), "Orbital Frontier - S02E05 - The Long Dark")
        self.assertEqual((p.series, p.season, p.episode), ("Orbital Frontier", 2, 5))
        p = parse_name(("x",), "Orbital Frontier - Episode 3")
        self.assertEqual((p.series, p.season, p.episode), ("Orbital Frontier", 1, 3))
        p = parse_name(("x",), "Star Patrol 1x04")
        self.assertEqual((p.series, p.season, p.episode), ("Star Patrol", 1, 4))
        p = parse_name(("x",), "Phase IV (1974) [720p BluRay]")
        self.assertEqual((p.title, p.year, p.series), ("Phase IV", 1974, None))
        p = parse_name(("series", "Moon Base", "Season 2", "pilot.mp4"), "pilot")
        self.assertEqual((p.series, p.season), ("Moon Base", 2))


if __name__ == "__main__":
    unittest.main()
