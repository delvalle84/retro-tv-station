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

    def test_auto_corrects_each_program_and_not_the_test_card(self):
        self.engine._player_ready = True
        self.engine.set_picture({"auto": True, "contrast": 5})
        dim = SimpleNamespace(title="Dim Film", luma_lo=40.0, luma_hi=170.0, luma_avg=70.0, height=480)
        self.engine._set_picture_entry(dim)
        got = self.engine.player.picture
        auto = picture.auto_adjust(40.0, 170.0, 70.0, 480)
        self.assertEqual(got["contrast"], 5 + auto["contrast"])   # the slider fine-tunes on top
        self.assertGreater(got["contrast"], 5)
        self.assertEqual(self.engine.picture_auto_now()["title"], "Dim Film")
        self.engine._set_picture_entry(None)                      # slate: shown as it is
        self.assertEqual(self.engine.player.picture["contrast"], 5)


class WhiteLimitTest(unittest.TestCase):
    def test_off_by_default_and_clamped(self):
        self.assertEqual(picture.DEFAULTS["white_limit"], 100)
        self.assertEqual(picture.clean({"white_limit": 20})["white_limit"], 70)
        self.assertEqual(picture.mpv_properties(picture.DEFAULTS | {"white_limit": 88})["white_limit"], 88)

    def test_mpv_loads_the_shader_only_when_the_level_changes(self):
        from station.playout import mpv
        player = mpv.MpvPlayer.__new__(mpv.MpvPlayer)
        player._white_limit = 100
        sent = []
        player.command = lambda *args: sent.append(args) or {"error": "success"}
        props = picture.mpv_properties(picture.DEFAULTS | {"white_limit": 90})
        player.apply_picture(props)
        player.apply_picture(props)                       # the next program: same level, no reload
        shaders = [a for a in sent if a[1] == "glsl-shaders"]
        self.assertEqual(len(shaders), 1)
        path = Path(shaders[0][2][0])
        text = path.read_text()
        self.assertIn("float white = 0.90;", text)
        self.assertNotIn("WHITE_LEVEL", text)
        self.assertFalse(any(a[1] == "white_limit" for a in sent))   # never sent to mpv as a property
        player.apply_picture(picture.mpv_properties(picture.DEFAULTS))
        self.assertEqual([a for a in sent if a[1] == "glsl-shaders"][-1][2], [])   # 100% = shader removed


class AutoAdjustTest(unittest.TestCase):
    def test_washed_out_dim_picture_is_stretched_and_lifted(self):
        a = picture.auto_adjust(40, 170, 70, 480)
        self.assertGreater(a["contrast"], 10)
        self.assertLess(a["brightness"], 0)    # raised blacks pulled down to black
        self.assertGreater(a["gamma"], 0)      # dark average lifted

    def test_well_exposed_picture_is_nearly_untouched(self):
        a = picture.auto_adjust(16, 235, 16 + 0.42 * 219, 480)
        for k in ("contrast", "brightness", "gamma"):
            self.assertLessEqual(abs(a[k]), 3, k)

    def test_flat_or_unmeasured_pictures_are_left_alone(self):
        for args in ((100, 120, 110, 480), (None, None, None, 480)):
            a = picture.auto_adjust(*args)
            self.assertEqual((a["contrast"], a["brightness"], a["gamma"]), (0, 0, 0))

    def test_corrections_stay_within_limits(self):
        a = picture.auto_adjust(120, 125.5 + 50, 121, 480)   # an extreme, very narrow picture
        lo, hi = picture.LIMITS["contrast"]
        self.assertTrue(lo <= a["contrast"] <= hi)

    def test_hd_gets_less_sharpening_only_with_auto_on(self):
        settings = picture.DEFAULTS | {"sharpen": 1.0}
        auto = picture.auto_adjust(None, None, None, 1080)
        self.assertEqual(picture.mpv_properties(settings, auto)["sharpen"], 1.0)
        self.assertEqual(picture.mpv_properties(settings | {"auto": True}, auto)["sharpen"], 0.35)


if __name__ == "__main__":
    unittest.main()
