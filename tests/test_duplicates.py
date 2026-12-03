"""The same title on the station's drive and in Jellyfin: told apart from lookalikes, and scheduled once."""

from __future__ import annotations

import unittest
from datetime import datetime

from station import db
from station.config import ScheduleConfig
from station.library import duplicates
from station.library.duplicates import Title, plain
from station.scheduling import timeline
from station.scheduling.generator import ScheduleGenerator


def film(i, title, year=None, minutes=90.0, remote=False):
    return Title(i, f"jellyfin://{i}" if remote else f"/m/{i}.mkv", title, year, None, None, None, minutes * 60)


class MatchTests(unittest.TestCase):
    def same(self, a, b):
        return bool(duplicates.pairs([a, b]))

    def test_titles(self):
        for a, b in (("The Thing from Another World!", "Thing From Another World, The"), ("Abbott & Costello Meet Frankenstein", "Abbott and Costello Meet Frankenstein"),
                     ("It's Alive", "Its Alive"), ("Les Yeux sans visage: Éden", "Les yeux sans visage - Eden")):
            self.assertEqual(plain(a), plain(b))
        self.assertNotEqual(plain("The Thing"), plain("The Thing from Another World"))
        self.assertNotEqual(plain("ゴジラ"), plain("七人の侍"))

    def test_films(self):
        for a, b, want in (
                (film(1, "The Blob", 1958), film(2, "Blob, The", 1958, 82, remote=True), True),        # another cut of the same film
                (film(1, "The Blob", 1958), film(2, "The Blob", 1988, remote=True), False),            # a remake
                (film(1, "The Blob", 1958), film(2, "The Blob", 1959, 91, remote=True), True),         # years counted differently
                (film(1, "The Blob"), film(2, "The Blob", 1958, 91, remote=True), True),
                (film(1, "The Blob"), film(2, "The Blob", 1958, 120, remote=True), False),
                (film(1, "The Blob", 1958), film(2, "The Blob", 1958), False)):                        # both on the drive
            self.assertEqual(self.same(a, b), want, (a, b))

    def test_episodes(self):
        ep = lambda i, sid, s, e, remote: Title(i, "jellyfin://x" if remote else "/x", "any", None, sid, s, e, 1500)  # noqa: E731
        self.assertTrue(self.same(ep(1, 7, 1, 3, False), ep(2, 7, 1, 3, True)))
        self.assertFalse(self.same(ep(1, 7, 1, 3, False), ep(2, 7, 2, 3, True)))
        self.assertFalse(self.same(ep(1, 7, 1, 3, False), ep(2, 8, 1, 3, True)))
        self.assertFalse(self.same(ep(1, 7, None, None, False), ep(2, 7, None, None, True)))


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        db.apply_schema(self.conn)
        self.now = datetime(2026, 12, 8, 20).timestamp()
        self.local = self.add("The Blob", 1958, "/m/blob.mkv")
        self.remote = self.add("The Blob", 1958, "jellyfin://b1")
        self.only_local = self.add("The Fly", 1958, "/m/fly.mkv")
        self.only_remote = self.add("Them!", 1954, "jellyfin://t1")

    def add(self, title, year, path, minutes=85, **more):
        return self.conn.execute("INSERT INTO media (path, root, title, kind, duration_s, year, tags, added_at, last_seen_at) VALUES (?, ?, ?, 'program', ?, ?, ?, 1, 1)",
                                 (path, "/m" if path[0] == "/" else "jellyfin://lib", title, minutes * 60, year, more.get("tags", "[]"))).lastrowid

    def aired(self, choice):
        gen = self.gen = ScheduleGenerator(self.conn, ScheduleConfig(duplicates=choice, horizon_hours=48, program_cooldown_hours=1), clock=lambda: self.now)
        gen.regenerate_from(0)
        return {e.media_id for e in timeline.between(self.conn, self.now, self.now + 48 * 3600) if e.media_id}

    def test_whose_copy(self):
        self.assertEqual(ScheduleConfig().duplicates, "jellyfin")
        self.assertEqual(self.aired("jellyfin"), {self.remote, self.only_local, self.only_remote})
        self.assertEqual(self.aired("station"), {self.local, self.only_local, self.only_remote})
        self.assertEqual(self.aired("both"), {self.local, self.remote, self.only_local, self.only_remote})

    def test_a_copy_thats_gone_or_turned_off_leaves_the_other(self):
        for column in ("available", "enabled"):
            self.conn.execute(f"UPDATE media SET {column} = 0 WHERE id = ?", (self.remote,))
            self.assertIn(self.local, self.aired("jellyfin"))
            self.conn.execute(f"UPDATE media SET {column} = 1 WHERE id = ?", (self.remote,))

    def test_blocks_and_history_follow_the_copy_that_stays(self):
        self.conn.execute("INSERT INTO collection (id, name) VALUES (1, 'Monsters')")
        self.conn.execute("INSERT INTO collection_item VALUES (1, ?)", (self.local,))
        self.conn.execute("UPDATE media SET tags = '[\"late\"]', hold_until = ? WHERE id = ?", (self.now + 5, self.local))
        self.conn.execute("INSERT INTO airing (media_id, started_at, status) VALUES (?, ?, 'aired')", (self.local, self.now - 99))
        self.aired("jellyfin")
        self.conn.execute("DELETE FROM schedule_entry")
        ctx = self.gen._load_context(self.now)
        kept = next(c for c in ctx.programs if c.id == self.remote)
        self.assertEqual((kept.collections, kept.tags, kept.hold_until, ctx.last[self.remote]), ({1}, {"late"}, self.now + 5, self.now - 99))

    def test_own_copy_carries_on_when_jellyfin_goes_off(self):
        self.aired("jellyfin")
        self.conn.execute("DELETE FROM schedule_entry")
        entry = self.conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, block, batch_id) VALUES (?, ?, ?, 'program', 'Late', 'x')",
                                  (self.now - 1200, self.now + 3900, self.remote)).lastrowid
        self.assertGreater(self.gen.cover(entry, self.now, usable=lambda root: True), 0)
        on = timeline.entry_at(self.conn, self.now + 1)
        self.assertEqual((on.media_id, on.offset_at(self.now), on.end, on.block), (self.local, 1200, self.now + 3900, "Late"))

    def test_other_films_fill_in_when_theres_no_copy(self):
        self.aired("jellyfin")
        self.conn.execute("DELETE FROM schedule_entry")
        self.add("Short Film", 1950, "/m/s.mkv", minutes=20)
        entry = self.conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, block, batch_id) VALUES (?, ?, ?, 'program', 'Late', 'x')",
                                  (self.now - 60, self.now + 5400, self.only_remote)).lastrowid
        self.gen.cover(entry, self.now, usable=lambda root: True)
        on = timeline.entry_at(self.conn, self.now + 1)
        self.assertEqual((on.path[0], on.in_point), ("/", 0))


if __name__ == "__main__":
    unittest.main()
