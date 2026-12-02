"""Title cards: the right words, always inside the screen, never brighter than allowed, and gone when they should be."""

from __future__ import annotations

import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from station import db
from station.config import Config
from station.playout import picture, titlecard as tc
from station.playout.engine import PlayoutEngine
from station.playout.player import SimulatedPlayer
from station.scheduling import timeline
from station.scheduling.generator import ScheduleGenerator

LONG = "Godzilla, Mothra and King Ghidorah - Giant Monsters All-Out Attack"
CARD = tc.Card(title="The Blob", detail="1958", next_title="The Fly", next_time="1:00", start_time="11:00", greeting="Tonight",
               genre="Horror", is_series=False, brand="UHF", channel=13)


def texts(ass):
    """(x, alignment, font, size, spacing, words) of every line of text."""
    out = []
    for line in ass.splitlines():
        m = re.match(r"\{\\an(\d)\\pos\(([\d.]+),[\d.]+\)\\fn([^\\]+)\\fs([\d.]+)(.*?)\}(.*)$", line)
        if m:
            sp = re.search(r"\\fsp([\d.]+)", m[5])
            out.append((float(m[2]), int(m[1]), m[3], float(m[4]), float(sp[1]) if sp else 0, m[6]))
    return out


class DrawTests(unittest.TestCase):
    def test_every_font_is_shipped_and_readable(self):
        for font, name in tc.FILES.items():
            self.assertTrue((tc.FONT_DIR / f"{name}.ttf").is_file(), name)
            self.assertGreater(tc.text_width("W", 100, font), tc.text_width("i", 100, font))
        self.assertGreater(tc.text_width("日本", 50, tc.SERIF), 0)   # not in the font: estimated, not an error

    def test_text_stays_inside_the_safe_area_however_long(self):
        for words in (LONG, "W" * 200, "A"):
            card = tc.Card(words, words, words, "12:30", "12:30", "This afternoon", "Science Fiction", True, words[:24], 99)
            for style in tc.STYLES:
                for x, an, font, size, spacing, s in texts(tc.draw(style, card)):
                    w = tc.text_width(s, size, font, spacing)
                    left = x if an == 7 else x - w if an == 9 else x - w / 2
                    with self.subTest(style=style, words=words[:10], text=s[:20]):
                        self.assertGreaterEqual(left, tc.LEFT - 1)
                        self.assertLessEqual(left + w, tc.RIGHT + 1)

    def test_styles_show_the_title_and_whats_next(self):
        for style in tc.STYLES:
            said = " ".join(t[-1] for t in texts(tc.draw(style, CARD))).lower()
            for word in ("the blob", "1958", "the fly", "1:00"):
                self.assertIn(word, said, style)

    def test_nothing_is_brighter_than_the_white_limit(self):
        for style in tc.STYLES:
            for limit in (100, 80):
                levels = [int(h, 16) for h in re.findall(r"\\1c&H(..)", tc.draw(style, CARD, limit))]
                self.assertLessEqual(max(levels), round(255 * limit / 100))

    def test_fade(self):
        alphas = lambda f: [int(h, 16) for h in re.findall(r"\\1a&H(..)", tc.draw("feature", CARD, 100, f))]  # noqa: E731
        self.assertEqual(set(alphas(0)), {255})
        self.assertTrue(all(a > b for a, b in zip(alphas(0.5), alphas(1))))

    def test_titles_cannot_draw(self):
        evil = "{\\p1}m 0 0 l 960 0\nBad\\N{\\fs999}"
        ass = tc.draw("listing", tc.Card(evil, evil, evil, "1:00", "1:00", "Tonight", None, False, "UHF", 13))
        self.assertNotIn("999}", ass)
        self.assertEqual(len(ass.splitlines()), len(tc.draw("listing", CARD).splitlines()))


class BoardTests(unittest.TestCase):
    def test_boards_fill_the_screen_and_fit_whatever_is_on_them(self):
        for rows in ((("12:30", LONG, LONG),) * tc.BOARD_ROWS, (("1:00", "Them!", ""),)):
            board = tc.Board(rows, "Wednesday afternoon", "Monster Vision", 99)
            for style in tc.STYLES:
                ass = tc.draw(style, board)
                self.assertIn(f"l {tc.W} 0 {tc.W} {tc.H} 0 {tc.H}", ass.splitlines()[0])   # covers everything, solid
                self.assertIn("\\1a&H00&", ass.splitlines()[0])
                for x, an, font, size, spacing, s in texts(ass):
                    w = tc.text_width(s, size, font, spacing)
                    left = x if an == 7 else x - w if an == 9 else x - w / 2
                    with self.subTest(style=style, text=s[:20]):
                        self.assertTrue(tc.LEFT - 1 <= left and left + w <= tc.RIGHT + 1, (left, left + w))
                bottoms = [float(y) + (float(fs) if an == "7" else 0) for an, y, fs in
                           re.findall(r"\\an(\d)\\pos\([\d.]+,([\d.]+)\)\\fn[^\\]+\\fs([\d.]+)", ass)]
                self.assertLess(max(bottoms), tc.BOTTOM + 14, style)


class StationTests(unittest.TestCase):
    """The engine ticked by hand: a film that began just now, an ad, then an episode."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(data_dir=Path(tmp.name))
        self.cfg.station.name, self.cfg.station.channel = "UHF 13", 13
        db.init_db(self.cfg.db_path)
        self.conn = db.connect(self.cfg.db_path)
        self.addCleanup(self.conn.close)
        self.file = Path(tmp.name) / "x.mkv"
        self.file.write_bytes(b"x")
        self.conn.execute("INSERT INTO series (id, title) VALUES (1, 'The Outer Limits')")
        for mid, title, kind, sid, year, tags in ((1, "The Blob", "program", None, 1958, '["1950s", "sci-fi"]'), (2, "Cola", "commercial", None, None, "[]"),
                                                  (3, "The Outer Limits S01E02 The Hundred Days", "program", 1, 1963, "[]")):
            self.conn.execute("INSERT INTO media (id, path, root, title, kind, duration_s, series_id, year, tags, added_at, last_seen_at) "
                              "VALUES (?, ?, '/r', ?, ?, 600, ?, ?, ?, 0, 0)", (mid, f"{self.file}{'' if mid == 1 else mid}", title, kind, sid, year, tags))
        Path(f"{self.file}2").write_bytes(b"x")
        self.began = time.time()
        for mid, at, length, kind in ((1, 0, 600, "program"), (2, 600, 30, "commercial"), (3, 630, 600, "program")):
            self.conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) VALUES (?, ?, ?, ?, 't')",
                              (self.began + at, self.began + at + length, mid, kind))
        self.conn.commit()
        self.shown: list[str | None] = []
        self.player = SimulatedPlayer()
        self.player.start()
        self.player.overlay = lambda ass, w=0, h=0: self.shown.append(ass)
        self.engine = PlayoutEngine(self.cfg, self.player)
        self.engine._player_ready = True
        self.addCleanup(self.engine._hide_card)
        self.generator = ScheduleGenerator(self.conn, self.cfg.schedule)
        for name, value in (("HOLD_S", 30.0), ("FADE_S", 0.02)):
            p = mock.patch.object(tc, name, value)
            p.start()
            self.addCleanup(p.stop)

    def tick(self, seconds_in):
        self.engine._last_horizon_check = self.began + seconds_in
        with mock.patch("station.playout.engine.time.time", lambda: self.began + seconds_in):
            self.engine._tick(self.conn, self.generator)

    def settle(self):
        for _ in range(200):
            if self.shown and self.shown[-1] and "\\1a&H00&" in self.shown[-1]:
                return
            time.sleep(0.01)

    def test_off_by_default(self):
        for t in (0.1, 4, 6, 8):
            self.tick(t)
        self.assertFalse(picture.DEFAULTS["title_card"])
        self.assertEqual((picture.DEFAULTS["title_card_style"], self.shown), ("feature", []))

    def test_appears_five_seconds_in_and_goes_with_the_program(self):
        self.engine.set_picture({"title_card": True})
        for t in (0.1, 4):
            self.tick(t)
        self.assertEqual(self.shown, [])
        self.tick(5.2)
        self.settle()
        self.assertIn("The Blob", self.shown[-1])
        n = len(self.shown)
        self.tick(7)
        self.assertEqual(len(self.shown), n)       # once
        self.tick(600.5)                           # the ad: the card must not hang over it
        self.assertIsNone(self.shown[-1])
        n = len(self.shown)
        for t in (604, 606, 608):
            self.tick(t)
        self.assertEqual(len(self.shown), n)       # and ads get none

    def test_not_after_joining_in_the_middle(self):
        self.engine.set_picture({"title_card": True})
        for t in (200, 206, 210):
            self.tick(t)
        self.assertEqual(self.shown, [])

    def test_fades_away_by_itself(self):
        self.engine.set_picture({"title_card": True})
        with mock.patch.object(tc, "HOLD_S", 0.02):
            for t in (0.1, 5.2):
                self.tick(t)
            self.engine._card_thread.join(5)
        self.assertIsNone(self.shown[-1])

    def test_show_now_works_while_off_but_only_over_a_program(self):
        with self.assertRaises(ValueError):
            self.engine.show_card_now()
        self.tick(300)
        self.engine.set_picture({"title_card_style": "pattern"})
        self.engine.show_card_now()
        self.settle()
        self.assertIn("THE BLOB", self.shown[-1])
        self.tick(600.5)
        with self.assertRaises(ValueError):
            self.engine.show_card_now()

    def test_words(self):
        film = tc.describe(self.conn, timeline.entry_at(self.conn, self.began + 1), "UHF 13", 13)
        self.assertEqual((film.title, film.detail, film.genre, film.next_title, film.brand), ("The Blob", "1958", "Science Fiction", "The Outer Limits", "UHF"))
        show = tc.describe(self.conn, timeline.entry_at(self.conn, self.began + 700), "UHF 13", 13)
        self.assertEqual((show.title, show.detail, show.next_title), ("The Outer Limits", "The Hundred Days", None))
        at = lambda h, m=0: time.mktime((2026, 12, 2, h, m, 0, 0, 0, -1))  # noqa: E731
        self.assertEqual([tc._clock(at(*t)) for t in ((0, 30), (9,), (12, 5), (23,))], ["12:30", "9:00", "12:05", "11:00"])
        self.assertEqual([tc._greeting(at(h)) for h in (2, 9, 14, 20)], ["Late night", "This morning", "This afternoon", "Tonight"])

    def gap(self, seconds=30):
        """The break ends with a gap that nothing fills."""
        self.conn.execute("UPDATE schedule_entry SET media_id = NULL, kind = 'slate', end_ts = start_ts + ? WHERE media_id = 2", (seconds,))
        self.conn.execute("UPDATE schedule_entry SET start_ts = ?, end_ts = ? WHERE media_id = 3",
                          (self.began + 600 + seconds, self.began + 1200 + seconds))
        Path(f"{self.file}3").write_bytes(b"x")
        self.conn.commit()

    def test_board_takes_the_place_of_stand_by_and_goes_when_the_next_thing_is_up(self):
        self.engine.set_picture({"coming_up": 2})
        self.gap()
        self.tick(0.1)
        self.assertEqual(self.shown, [])
        self.tick(600.5)
        self.assertEqual((self.engine.mode, len(self.shown)), ("on_air", 1))
        self.assertIn("The Outer Limits", self.shown[0])
        self.assertIsNone(self.engine.live_frame())
        for t in (604, 612, 620):
            self.tick(t)                            # nothing is playing, and that's as it should be
        self.assertEqual((self.engine.mode, len(self.shown), self.engine.last_error), ("on_air", 1, None))
        self.tick(630.2)
        self.assertEqual(len(self.shown), 1)        # still covering while the next file loads
        self.tick(630.8)
        self.assertEqual(self.shown[1:], [None])

    def test_board_off_or_no_time_means_stand_by(self):
        self.gap()
        self.tick(600.5)
        self.assertEqual((self.engine.mode, self.shown), ("slate", []))
        self.engine.set_picture({"coming_up": 2})
        self.engine._current_key = None
        self.tick(627)                              # three seconds left
        self.assertEqual((self.engine.mode, self.shown), ("slate", []))

    def test_most_breaks_leaves_stand_by_its_turn(self):
        gaps = [self.began + 1800 * i + 17 * (i % 7) for i in range(400)]
        share = sum(tc.board_turn(1, g) for g in gaps) / len(gaps)
        self.assertTrue(0.68 < share < 0.82, share)
        self.assertEqual([tc.board_turn(1, g) for g in gaps], [tc.board_turn(1, g + 0.4 - g % 1) for g in gaps])   # the same after a restart
        self.assertTrue(all(tc.board_turn(2, g) for g in gaps) and not any(tc.board_turn(0, g) for g in gaps))
        self.engine.set_picture({"coming_up": 1})
        self.gap()
        for turn, mode in ((False, "slate"), (True, "on_air")):
            with mock.patch.object(tc, "board_turn", lambda m, s: turn):
                self.engine._current_key = None
                self.tick(601)
            self.assertEqual(self.engine.mode, mode)

    def test_board_gives_way_to_a_fault(self):
        self.engine.set_picture({"coming_up": 2})
        self.gap()
        Path(f"{self.file}3").unlink()
        for t in (600.5, 630.2):
            self.tick(t)
        self.assertEqual((self.engine.mode, self.shown[-1]), ("slate", None))

    def test_back_to_back_episodes_are_one_line(self):
        for i in range(3):
            self.conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) VALUES (?, ?, ?, 'program', 't')",
                              (self.began + 1300 + 600 * i, self.began + 1900 + 600 * i, 3 if i < 2 else 1))
        self.conn.commit()
        board = tc.coming_up(self.conn, self.began + 610, "UHF 13", 13)
        self.assertEqual([r[1:] for r in board.rows], [("The Outer Limits", ""), ("The Blob", "1958")])
        self.assertIsNone(tc.coming_up(self.conn, self.began + 9999, "UHF 13", 13))

    def test_when(self):
        at = lambda d, h: time.mktime((2026, 12, d, h, 0, 0, 0, 0, -1))  # noqa: E731
        self.assertEqual([tc._when(at(2, h)) for h in (9, 14, 19, 22)],
                         ["Wednesday morning", "Wednesday afternoon", "Wednesday evening", "Wednesday night"])
        self.assertEqual(tc._when(at(3, 1)), "Wednesday night")

    def test_show_board_now_works_over_a_program(self):
        self.tick(300)
        self.engine.show_card_now(board=True)
        self.settle()
        self.assertIn("Coming Up", self.shown[-1])

    def test_unknown_style_is_refused(self):
        with self.assertRaises(ValueError):
            self.engine.set_picture({"title_card_style": "neon"})


if __name__ == "__main__":
    unittest.main()
