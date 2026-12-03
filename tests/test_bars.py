"""Black bars recorded into a video: found only when they're really there, and cut off when it plays."""

from __future__ import annotations

import random
import unittest
from types import SimpleNamespace
from unittest import mock

from station import db
from station.config import PlayoutConfig
from station.library import bars, levels
from station.playout import picture
from station.playout.mpv import MpvPlayer


def frame(w=480, h=270, top=0, bottom=0, left=0, right=0, level=110, noise=0, seed=0, marks=()):
    """A grey picture with detail in it, and black bars around it."""
    rng = random.Random(seed)
    rows = [bytearray(16 + (rng.randrange(noise) if noise else 0) for _ in range(w)) for _ in range(h)]
    for y in range(top, h - bottom):
        for x in range(left, w - right):
            rows[y][x] = max(0, min(235, level + (x * 7 + y * 13 + seed * 5) % 40 - 20))
    for x, y in marks:
        rows[y][x] = 220
    return bars.Frame(w, h, b"".join(rows))


def find(make, n=10, width=1920, height=1080):
    return bars.find([make(i) for i in range(n)], width, height)


class FindTests(unittest.TestCase):
    def test_old_show_in_a_widescreen_file(self):
        w, h, x, y = find(lambda i: frame(left=60, right=60, noise=14, seed=i))
        self.assertEqual((h, y), (1080, 0))
        self.assertAlmostEqual(w / h, 4 / 3, delta=0.02)
        self.assertTrue(240 <= x <= 246 and x + w <= 1920 - 240 and w % 2 == x % 2 == 0)

    def test_widescreen_film_in_an_old_shape_file(self):
        w, h, x, y = find(lambda i: frame(480, 360, top=45, bottom=45, seed=i), width=640, height=480)
        self.assertEqual((w, x), (640, 0))
        self.assertTrue(60 <= y <= 64 and 352 <= h <= 360)

    def test_bars_on_all_sides(self):
        w, h, x, y = find(lambda i: frame(left=60, right=60, top=30, bottom=30, seed=i))
        self.assertTrue(x >= 240 and y >= 120 and w < 1440 and h < 840)

    def test_nothing_to_trim(self):
        cases = {
            "no bars": lambda i: frame(seed=i),
            "a hair's width": lambda i: frame(left=4, right=4, seed=i),
            "one side only": lambda i: frame(left=60, seed=i),
            "dark scenes with the light in the middle": lambda i: frame(left=20 + i * 9, right=24 + i * 8, top=i * 5, bottom=i * 4, level=140, seed=i),
            "one frame uses the whole screen": lambda i: frame(seed=i) if i == 3 else frame(left=60, right=60, seed=i),
            "subtitles in the bars": lambda i: frame(top=33, bottom=33, seed=i, marks=[(x, 255) for x in range(200, 280)] if i % 3 == 0 else ()),
            "almost nothing but bar": lambda i: frame(left=170, right=170, seed=i, level=200),
            "too dark to tell": lambda i: frame(left=60, right=60, level=36, seed=i),
        }
        for name, make in cases.items():
            with self.subTest(name):
                self.assertIsNone(find(make))
        self.assertIsNone(bars.find([], 640, 480))

    def test_dark_frames_dont_count_but_dont_spoil_it_either(self):
        self.assertIsNotNone(find(lambda i: frame(level=20, seed=i) if i < 4 else frame(left=60, right=60, seed=i)))

    def test_sampling(self):
        asked = []

        def read(source, at, w, h, ffmpeg):
            asked.append((at, w, h))
            return frame(w, h, left=60, right=60, seed=len(asked))
        with mock.patch.object(bars, "read_frame", read):
            self.assertRegex(bars.measure("x", 1000, 1920, 1080), r"^14\d\dx1080\+24\d\+0$")
            self.assertEqual({a[1:] for a in asked}, {(480, 270)})
            self.assertTrue(asked[0][0] == 60 and 939 < asked[-1][0] < 941)
            asked.clear()
            bars.measure("x", 1000, 320, 240)
            self.assertEqual(asked[0][1:], (320, 240))        # never enlarged


class WorkerTests(unittest.TestCase):
    def test_looks_after_the_levels_and_remembers(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        db.apply_schema(conn)
        conn.execute("INSERT INTO media (path, root, title, kind, duration_s, width, height, added_at, last_seen_at, levels_at) VALUES ('/a', '/', 'A', 'program', 99, 640, 480, 1, 1, 5)")
        self.assertIsNone(levels.next_unmeasured(conn))
        row = levels.next_unmeasured(conn, column="bars_at")
        self.assertEqual(row["path"], "/a")
        worker = levels.LevelsWorker("x")
        session = mock.MagicMock()
        session.return_value.__enter__.return_value = conn
        with mock.patch.object(levels.db, "session", session), mock.patch.object(bars, "measure", return_value="480x480+80+0"):
            worker._find_bars(row)
        self.assertEqual(conn.execute("SELECT bars FROM media").fetchone()[0], "480x480+80+0")
        self.assertIsNone(levels.next_unmeasured(conn, column="bars_at"))


class PlayTests(unittest.TestCase):
    def test_trimmed_unless_turned_off(self):
        crop = lambda on, b: picture.mpv_properties(picture.DEFAULTS | {"trim_bars": on}, None, None, b)["video-crop"]  # noqa: E731
        self.assertEqual((crop(True, "480x480+80+0"), crop(False, "480x480+80+0"), crop(True, None)), ("480x480+80+0", "", ""))
        self.assertIs(picture.DEFAULTS["trim_bars"], True)

    def test_a_player_too_old_to_trim_says_so_once(self):
        player = MpvPlayer(PlayoutConfig(), "x", SimpleNamespace())
        sent = []

        def command(*args):
            sent.append(args)
            return {"error": "property not found" if "video-crop" in args else "success"}
        props = picture.mpv_properties(picture.DEFAULTS, bars="480x480+80+0")
        with mock.patch.object(player, "command", command), self.assertLogs("station.playout.mpv", "WARNING") as logs:
            player.apply_picture(props)
            player.apply_picture(props)
        self.assertEqual((sum("video-crop" in a for a in sent), len(logs.output)), (1, 1))


if __name__ == "__main__":
    unittest.main()
