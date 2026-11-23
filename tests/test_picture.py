import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from station.playout import picture
from station.playout.engine import PlayoutEngine
from station.playout.player import SimulatedPlayer


class PictureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = PlayoutEngine(SimpleNamespace(data_dir=Path(self.tmp.name)), SimulatedPlayer())

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults_when_nothing_saved(self):
        self.assertEqual(self.engine.picture_settings(), picture.DEFAULTS)

    def test_change_is_saved_clamped_and_applied_live(self):
        self.engine._player_ready = True
        s = self.engine.set_picture({"black_and_white": True, "contrast": 99})
        self.assertEqual((s["black_and_white"], s["contrast"], s["sharpen"]), (True, 30, 0.0))
        self.assertEqual(self.engine.player.picture["saturation"], -100)
        self.assertEqual(self.engine.player.picture["contrast"], 30)
        # A second partial change keeps the first one.
        s = self.engine.set_picture({"sharpen": 0.6})
        self.assertEqual((s["black_and_white"], s["sharpen"]), (True, 0.6))
        self.assertEqual(picture.load(Path(self.tmp.name) / "picture.json"), s)

    def test_saved_settings_reapplied_when_player_starts(self):
        self.engine.set_picture({"black_and_white": True})   # player not running yet: saved only
        self.assertFalse(hasattr(self.engine.player, "picture"))
        self.engine._start_player()
        self.assertEqual(self.engine.player.picture["saturation"], -100)

    def test_unknown_setting_rejected(self):
        with self.assertRaises(ValueError):
            self.engine.set_picture({"hue": 10})


if __name__ == "__main__":
    unittest.main()
