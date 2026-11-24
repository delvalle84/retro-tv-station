import unittest

from station.library import levels
from station.library.levels import H, W


def frame(value_at) -> bytes:
    """A W x H luma frame; value_at(x, y) gives each pixel."""
    return bytes(value_at(x, y) for y in range(H) for x in range(W))


class LevelsTest(unittest.TestCase):
    def test_letterbox_bars_and_black_frames_are_ignored(self):
        # A picture ramping from 60 to 200, with black bars top and bottom.
        boxed = frame(lambda x, y: 16 if y < 12 or y >= H - 12 else 60 + x * 140 // (W - 1))
        black = frame(lambda x, y: 16)
        got = levels.stats([boxed, black, boxed])
        self.assertGreaterEqual(got["lo"], 60)      # the bars didn't count as the picture's blacks
        self.assertLessEqual(got["hi"], 200)
        self.assertAlmostEqual(got["avg"], 130, delta=3)

    def test_pillarbox_bars_are_cropped(self):
        side = frame(lambda x, y: 16 if x < 20 or x >= W - 20 else 120)
        self.assertEqual(levels.stats([side])["lo"], 120)

    def test_nothing_measurable_gives_none(self):
        self.assertIsNone(levels.stats([frame(lambda x, y: 16)]))
        self.assertIsNone(levels.stats([]))


if __name__ == "__main__":
    unittest.main()
