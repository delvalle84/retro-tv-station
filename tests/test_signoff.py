"""Going off the air at night: the hours, the schedule around them, and what the TV shows until morning."""

from __future__ import annotations

import re
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from station import db, settings
from station.config import Config, ScheduleConfig, StationConfig
from station.library.scanner import classify
from station.playout import night, picture
from station.playout import titlecard as tc
from station.playout.engine import PlayoutEngine
from station.playout.player import SimulatedPlayer
from station.scheduling import signoff, timeline
from station.scheduling.generator import ScheduleGenerator

HOUR = 3600


def at(day: int, hour: int, minute: int = 0) -> float:
    """A time in the week that starts on Monday, 7 December 2026 (day 7). No clock change is near it."""
    return datetime(2026, 12, day, hour, minute).timestamp()


def cfg(**kw) -> ScheduleConfig:
    return ScheduleConfig(**({"sign_off": True, "horizon_hours": 48} | kw))


class HoursTests(unittest.TestCase):
    def test_two_to_six(self):
        c = cfg()
        for t, back in ((at(8, 1, 59), None), (at(8, 2), at(8, 6)), (at(8, 5, 30), at(8, 6)), (at(8, 5, 50), None), (at(8, 6), None), (at(8, 20), None)):
            self.assertEqual(signoff.back_at(t, c), back, datetime.fromtimestamp(t))
        self.assertEqual(signoff.next_off(at(8, 1), c), at(8, 2))
        self.assertEqual(signoff.next_off(at(8, 3), c), at(9, 2))
        self.assertIsNone(signoff.back_at(at(8, 3), ScheduleConfig()))

    def test_weekend_nights_are_friday_and_saturday(self):
        c = cfg(sign_off_weekend_min=4 * 60)
        for day, off in ((11, False), (12, True), (13, True), (14, False)):          # the small hours of Fri, Sat, Sun, Mon
            self.assertEqual(signoff.back_at(at(day, 3), c) is None, off, day)

    def test_before_midnight(self):
        c = cfg(sign_off_min=23 * 60 + 30, sign_off_weekend_min=60)
        self.assertEqual(signoff.back_at(at(8, 23, 45), c), at(9, 6))
        self.assertEqual(signoff.back_at(at(9, 1), c), at(9, 6))
        self.assertIsNone(signoff.back_at(at(11, 23, 45), c))       # Friday goes on until 1:00
        self.assertEqual(signoff.back_at(at(12, 1), c), at(12, 6))

    def test_hours_that_make_no_sense_never_stop_the_station(self):
        self.assertIsNone(signoff.back_at(at(8, 12), cfg(sign_off_min=360, sign_off_weekend_min=360)))
        self.assertIsNone(signoff.back_at(at(8, 12), cfg(sign_off_min=420, sign_off_weekend_min=420)))

    def test_folders(self):
        self.assertEqual([signoff.role(p) for p in ("/mnt/x/SignOff/a.mp4", "E:\\x\\sign-on\\b.mp4", "/mnt/x/signoff.mp4")], ["off", "on", None])
        self.assertEqual(classify(("Sign-Off", "a.mp4"), 60), "bumper")


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        db.apply_schema(self.conn)

    def add(self, title, minutes, kind="program", folder="films"):
        return self.conn.execute("INSERT INTO media (path, root, title, kind, duration_s, added_at, last_seen_at) VALUES (?, '/m', ?, ?, ?, 1, 1)",
                                 (f"/m/{folder}/{title}.mkv", title, kind, minutes * 60)).lastrowid

    def plan(self, config, now=at(8, 20)):
        self.now = now
        self.gen = ScheduleGenerator(self.conn, config, clock=lambda: self.now)
        self.gen.ensure_horizon()
        return timeline.between(self.conn, now, now + 400 * HOUR)

    def library(self):
        for i in range(12):
            self.add(f"Show {i}", 25)
            self.add(f"Film {i}", 95)
        for i in range(6):
            self.add(f"Ad {i}", 1, "commercial")
        self.add("Ident", 0.2, "bumper")

    def test_nothing_airs_at_night_and_nothing_is_cut(self):
        self.library()
        rows = self.plan(cfg())
        for a, b in zip(rows, rows[1:]):
            self.assertAlmostEqual(a.end, b.start, places=2)         # no holes
        nights = [e for e in rows if e.kind == "off_air"]
        self.assertEqual([e.end for e in nights[:2]], [at(9, 6), at(10, 6)])
        for e in nights:
            hm = datetime.fromtimestamp(e.start)
            self.assertTrue(2 <= hm.hour + hm.minute / 60 <= 2.51, hm)     # a program that ran over a little comes first
            self.assertEqual((e.title, e.block, e.media_id), ("Off the Air", signoff.BLOCK, None))
        for e in rows:
            if e.kind == "program":
                self.assertAlmostEqual(e.end - e.start, e.media_duration, places=2)
        self.assertEqual(rows[rows.index(nights[0]) + 1].kind, "program")  # and at 6:00 there's one right away

    def test_off_by_default(self):
        self.library()
        self.assertNotIn("off_air", {e.kind for e in self.plan(ScheduleConfig())})

    def test_a_film_that_runs_until_morning(self):
        self.add("Very Long Film", 285)                    # 20:00, 00:45 and on to 5:30...
        rows = self.plan(cfg(sign_on_min=345))             # ...with sign-on at 5:45: too late to go off at all
        self.assertFalse([e for e in rows if e.kind == "off_air" and e.start < at(9, 6)])

    def test_films_for_signing_off_and_on(self):
        self.library()
        off, on = self.add("Anthem", 2, "bumper", "signoff"), self.add("Wake Up", 1, "bumper", "signon")
        rows = self.plan(cfg())
        self.assertEqual({signoff.BLOCK}, {e.block for e in rows if e.media_id in (off, on)})      # never in an ordinary break
        i = next(i for i, e in enumerate(rows) if e.kind == "off_air")
        self.assertEqual((rows[i - 1].media_id, rows[i + 1].media_id, rows[i + 1].end), (off, on, at(9, 6)))

    def test_something_put_in_by_hand_at_night_still_airs(self):
        self.library()
        self.plan(cfg())
        film = self.add("Special", 30)
        self.gen.place_override(film, at(9, 3))
        rows = [(e.kind, e.start, e.end) for e in timeline.between(self.conn, at(9, 2, 45), at(9, 6))]
        self.assertEqual([r[0] for r in rows], ["off_air", "program", "off_air"])
        self.assertEqual((rows[0][2], rows[1][1], rows[2][1], rows[2][2]), (at(9, 3), at(9, 3), at(9, 3, 30), at(9, 6)))

    def test_turning_it_off_in_the_middle_of_the_night(self):
        self.library()
        self.plan(cfg())
        self.now = at(9, 4)
        self.gen.rebuild()                                  # nothing changed: the night goes on
        self.assertEqual(timeline.entry_at(self.conn, self.now).end, at(9, 6))
        self.gen.cfg = ScheduleConfig()
        self.gen.rebuild()
        self.assertNotIn("off_air", {e.kind for e in timeline.between(self.conn, self.now, at(9, 12))})
        self.assertIsNotNone(timeline.entry_at(self.conn, self.now))

    def test_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = Config(data_dir=Path(tmp))
            settings.update(c, {"schedule": {"sign_off": True, "sign_off_min": 90}})
            self.assertEqual((c.schedule.sign_off, c.schedule.sign_off_min), (True, 90))
            self.assertTrue(settings.snapshot(c)["schedule"]["sign_off"])
            for bad in ({"sign_off": 1}, {"sign_on_min": 1440}, {"sign_on_min": 1.5}):
                with self.assertRaises(ValueError):
                    settings.update(c, {"schedule": bad})

    def test_the_director_is_told(self):
        self.assertIsNone(signoff.describe(ScheduleConfig()))
        self.assertIn("02:00 (04:00 on Friday and Saturday nights) and returns at 06:00", signoff.describe(cfg(sign_off_weekend_min=240)))


class DrawingTests(unittest.TestCase):
    def test_phases(self):
        p = lambda m, show="pattern_dark", **kw: night.phase(0, 4 * HOUR, m * 60, show, **kw)  # noqa: E731
        self.assertEqual([p(m) for m in (0, 0.4, 0.6, 30, 31, 239, 239.6)],
                         ["goodnight", "goodnight", "pattern", "pattern", "dark", "dark", "morning"])
        self.assertEqual([p(m, "static", opening=False, closing=False) for m in (0, 120, 239.9)], ["static"] * 3)

    def test_words_fit_and_stay_under_the_white_limit(self):
        for name, first in (("UHF 13", "Them!"), ("W" * 24, "W" * 200), ("{\\p1}m 0 0", "\\N{x}")):
            for card in (night.goodnight(at(9, 2), at(9, 6), first, name, 99), night.morning(at(9, 6), None, name, 99)):
                for style in picture.CHOICES["title_card_style"]:
                    ass = night.draw_card(style, card, 80)
                    self.check(ass, 80)
                    self.assertIn(card.headline.lower(), ass.lower())
            for style in night.PATTERNS:
                for minutes in (0, 7, 200):
                    self.check(night.draw_pattern(style, name, 99, 80, 1, minutes), 80, edge=night.DRIFT)

    def check(self, ass, white, edge=0.0):
        self.assertLessEqual(max(int(h, 16) for h in re.findall(r"\\1c&H(..)", ass)), round(255 * white / 100))
        for an, x, font, size, tags, s in re.findall(r"\\an(\d)\\pos\(([-\d.]+),[-\d.]+\)\\fn([^\\]+)\\fs([\d.]+)([^}]*)\}(.*)", ass):
            spacing = re.search(r"\\fsp([\d.]+)", tags)
            w = tc.text_width(s, float(size), font, float(spacing[1]) if spacing else 0)
            left = float(x) if an == "7" else float(x) - w if an == "9" else float(x) - w / 2
            self.assertTrue(tc.LEFT - edge - 1 <= left and left + w <= tc.RIGHT + edge + 1, (s, left, left + w))

    def test_a_pattern_is_never_still_or_bright_for_long(self):
        first, later, night_long = (night.draw_pattern("monoscope", "UHF 13", 13, minutes=m) for m in (1, 2, 60))
        self.assertNotEqual(first, later)
        self.assertEqual(len(night_long.splitlines()), len(first.splitlines()) + 1)      # one dark layer over it all


class Screen(SimulatedPlayer):
    def __init__(self):
        super().__init__()
        self.drawn, self.draws = None, 0

    def overlay(self, ass, width=0, height=0):
        self.drawn, self.draws = ass, self.draws + (ass is not None)

    @property
    def playing(self):
        return self._loaded and self._loaded[0]


class EngineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(data_dir=Path(tmp.name), schedule=cfg(), station=StationConfig(name="UHF 13", channel=13))
        db.init_db(self.cfg.db_path)
        self.conn = db.connect(self.cfg.db_path)
        self.addCleanup(self.conn.close)
        self.film = Path(tmp.name) / "film.mkv"
        self.film.write_bytes(b"x")
        self.conn.execute("INSERT INTO media (path, root, title, kind, duration_s, added_at, last_seen_at) VALUES (?, ?, 'Astro Boy', 'program', 1800, 1, 1)",
                          (str(self.film), tmp.name))
        self.conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, block, batch_id) VALUES (?, ?, NULL, 'off_air', ?, 'x')",
                          (at(9, 2), at(9, 6), signoff.BLOCK))
        self.conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, block, batch_id) VALUES (?, ?, 1, 'program', 'Early', 'x')",
                          (at(9, 6), at(9, 6, 30)))
        self.conn.commit()
        self.player = Screen()
        self.player.start()
        self.engine = PlayoutEngine(self.cfg, self.player)
        self.engine._player_ready = True
        self.gen = ScheduleGenerator(self.conn, self.cfg.schedule)

    def tick(self, t, times=1):
        with mock.patch("station.playout.engine.time.time", lambda: t):
            self.engine._last_horizon_check = t
            for _ in range(times):
                self.engine._tick(self.conn, self.gen)

    def test_a_whole_night(self):
        self.engine.set_picture({"leveller": 2})
        self.tick(at(9, 2), 3)
        self.assertEqual((self.engine.mode, "color=c=black" in self.player.playing, self.player.draws), ("off_air", True, 1))
        self.assertIn("6:00 AM with Astro Boy", self.player.drawn)
        self.assertEqual(self.player.picture["leveller"], 0)
        self.tick(at(9, 2, 1), 3)
        self.assertNotIn("Good Night", self.player.drawn)
        self.assertEqual(self.player.draws, 2)                       # drawn again only when something changes
        self.tick(at(9, 3), 3)
        self.assertEqual((self.player.drawn, self.engine.mode), (None, "off_air"))
        self.tick(at(9, 6) - 10)
        self.assertIn("Good Morning", self.player.drawn)
        self.tick(at(9, 6))
        self.assertEqual((self.engine.mode, self.player.playing, self.player.picture["leveller"]), ("on_air", str(self.film), 2))
        self.tick(at(9, 6) + 1)
        self.assertIsNone(self.player.drawn)
        self.assertIsNone(self.engine.last_error)

    def test_static_with_sound_and_changes_at_night(self):
        self.engine.set_picture({"night_show": "static", "night_sound": True})
        self.tick(at(9, 3), 2)
        self.assertIn("noise", self.player.playing)
        self.assertIn("anoisesrc", self.player.playing)
        self.assertIsNone(self.player.drawn)
        self.engine.set_picture({"night_show": "pattern", "night_sound": False})
        self.tick(at(9, 3), 2)
        self.assertNotIn("sine", self.player.playing)
        self.assertIn("color=c=black", self.player.playing)
        self.assertIn("UHF 13", self.player.drawn)

    def test_a_player_that_cant_make_static_goes_dark(self):
        self.engine.set_picture({"night_show": "static"})
        with mock.patch.object(self.player, "play", side_effect=RuntimeError("no lavfi")):
            self.tick(at(9, 3), 3)
        self.assertEqual((self.engine.mode, self.player.slate), ("off_air", ("", None)))

    def test_a_film_instead_of_the_card(self):
        self.conn.execute("UPDATE schedule_entry SET start_ts = start_ts + 120 WHERE kind = 'off_air'")
        self.conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, block, batch_id) VALUES (?, ?, 1, 'bumper', ?, 'x')",
                          (at(9, 2), at(9, 2, 2), signoff.BLOCK))
        self.conn.commit()
        self.tick(at(9, 2, 2))
        self.assertNotIn("Good Night", self.player.drawn)

    def test_seeing_it_now(self):
        self.tick(at(9, 6, 5))
        with mock.patch.object(tc, "BOARD_SAMPLE_S", 0.05), mock.patch.object(tc, "FADE_S", 0.01):
            for what in ("goodnight", "pattern"):
                self.engine.show_night_now(what)
                self.engine._card_thread.join(5)
                self.assertGreater(self.player.draws, 5)
                self.assertIsNone(self.player.drawn)
        with self.assertRaises(ValueError):
            self.engine.show_night_now("other")


if __name__ == "__main__":
    unittest.main()
