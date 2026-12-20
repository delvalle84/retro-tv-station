import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from station import db
from station.config import Config
from station.playout import picture
from station.playout.engine import PlayoutEngine
from station.playout.player import SimulatedPlayer
from station.scheduling import timeline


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
        dim = SimpleNamespace(title="Dim Film", luma_lo=40.0, luma_hi=170.0, luma_avg=70.0, height=480, width=640)
        self.engine._set_picture_entry(dim)
        got = self.engine.player.picture
        auto = picture.auto_adjust(40.0, 170.0, 70.0, 480)
        self.assertEqual(got["contrast"], 5 + auto["contrast"])   # the slider fine-tunes on top
        self.assertGreater(got["contrast"], 5)
        self.assertEqual(self.engine.picture_auto_now()["title"], "Dim Film")
        self.engine._set_picture_entry(None)                      # slate: shown as it is
        self.assertEqual(self.engine.player.picture["contrast"], 5)


class FillAndVolumeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(data_dir=Path(tmp.name))
        db.init_db(self.cfg.db_path)
        self.conn = db.connect(self.cfg.db_path)
        self.addCleanup(self.conn.close)
        self.conn.execute("INSERT INTO series (id, title) VALUES (1, 'The Show')")
        for mid, title, sid in ((1, "Film", None), (2, "Show E1", 1), (3, "Show E2", 1)):
            self.conn.execute("INSERT INTO media (id, path, root, title, kind, duration_s, series_id, added_at, last_seen_at) "
                              "VALUES (?, ?, '/r', ?, 'program', 600, ?, 0, 0)", (mid, f"/r/{mid}.mkv", title, sid))
            self.conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) VALUES (?, ?, ?, 'program', 't')",
                              (mid * 1000, mid * 1000 + 600, mid))
        self.conn.commit()
        self.engine = PlayoutEngine(self.cfg, SimulatedPlayer())
        self.engine._player_ready = True

    def air(self, mid):
        self.engine._set_picture_entry(timeline.entry_at(self.conn, mid * 1000 + 1))
        return self.engine.player.picture["panscan"]

    def test_settings_snap_to_the_choices(self):
        self.assertEqual(picture.clean({"fill": 0.6, "leveller": 5}), {"fill": 0.5, "leveller": 2})
        self.assertEqual((picture.DEFAULTS["fill"], picture.DEFAULTS["leveller"]), (0.0, 0))

    def test_station_setting_applies_without_auto_but_not_to_the_test_card(self):
        self.engine.set_picture({"fill": 1})
        self.assertEqual(self.air(1), 1.0)
        self.engine._set_picture_entry(None)
        self.assertEqual(self.engine.player.picture["panscan"], 0.0)

    def test_choice_for_a_film_applies_now_and_next_time(self):
        self.air(1)
        self.engine.set_program_fill(1)
        self.assertEqual(self.engine.player.picture["panscan"], 1)
        self.assertEqual(self.engine.program_fill(), {"title": "Film", "series": False, "fill": 1.0})
        self.assertEqual((self.air(2), self.air(1)), (0.0, 1.0))
        self.engine.set_picture({"fill": 0.5})
        self.assertEqual((self.air(2), self.air(1)), (0.5, 1.0))
        self.engine.set_program_fill(None)
        self.assertEqual(self.air(1), 0.5)

    def test_choice_for_a_show_covers_every_episode(self):
        self.air(2)
        self.engine.set_program_fill(0.5)
        self.assertEqual((self.air(3), self.air(1)), (0.5, 0.0))
        self.conn.execute("UPDATE media SET fill_screen = 1 WHERE id = 3")   # one episode set in the library
        self.conn.commit()
        self.assertEqual((self.air(3), self.air(2)), (1.0, 0.5))
        self.air(3)
        self.engine.set_program_fill(0)                                      # "every episode" includes this one
        self.assertEqual((self.air(3), self.air(2)), (0.0, 0.0))

    def test_edge_margin_is_split_over_the_sides_and_covers_the_test_card(self):
        self.engine._set_picture_entry(None)
        self.engine.set_picture({"margin": 10})
        sides = {k: v for k, v in self.engine.player.picture.items() if k.startswith("video-margin")}
        self.assertEqual((len(sides), set(sides.values())), (4, {0.05}))
        self.assertEqual(picture.clean({"margin": 80})["margin"], 10)

    def test_nothing_on_air(self):
        with self.assertRaises(ValueError):
            self.engine.set_program_fill(1)

    def test_mpv_swaps_the_audio_filter_only_on_change(self):
        from station.playout import mpv
        player = mpv.MpvPlayer.__new__(mpv.MpvPlayer)
        player._white_limit, player._leveller = 100, 0
        sent = []
        player.command = lambda *args: sent.append(args) or {"error": "success"}
        on = picture.mpv_properties(picture.DEFAULTS | {"leveller": 1, "fill": 0.5})
        player.apply_picture(on)
        player.apply_picture(on)
        player.apply_picture(picture.mpv_properties(picture.DEFAULTS))
        self.assertEqual([a[2] for a in sent if a[0] == "af"], [picture.LEVELLERS[1], ""])
        self.assertIn(("set_property", "panscan", 0.5), sent)
        self.assertFalse(any(a[1] == "leveller" for a in sent))


class WhiteLimitTest(unittest.TestCase):
    def test_off_by_default_and_clamped(self):
        self.assertEqual(picture.DEFAULTS["white_limit"], 100)
        self.assertEqual(picture.clean({"white_limit": 20})["white_limit"], 70)
        self.assertEqual(picture.mpv_properties(picture.DEFAULTS | {"white_limit": 88})["white_limit"], 88)

    def test_mpv_loads_the_shader_only_when_the_level_changes(self):
        from station.playout import mpv
        player = mpv.MpvPlayer.__new__(mpv.MpvPlayer)
        player._white_limit, player._leveller = 100, 0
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


class LightPictureTest(unittest.TestCase):
    def test_no_shader_and_no_sharpening(self):
        from station.playout import mpv
        player = mpv.MpvPlayer.__new__(mpv.MpvPlayer)
        player._white_limit, player._leveller, player._light = 100, 0, True
        sent = []
        player.command = lambda *args: sent.append(args) or {"error": "success"}
        player.apply_picture(picture.mpv_properties(picture.DEFAULTS | {"white_limit": 85, "sharpen": 1}))
        self.assertFalse([a for a in sent if a[1] == "glsl-shaders"])
        self.assertIn(("set_property", "sharpen", 0.0), sent)
        self.assertIn(("set_property", "contrast", -23), sent)      # 85% even for luma 255

    def test_white_never_passes_the_limit(self):
        # Every slider and Auto together: contrast -30..30 plus -15..45, brightness -30..30 plus -15..0, gamma -50..50.
        for white in (70, 85, 99):
            for contrast in (-45, -30, 0, 45, 75):
                for brightness in (-45, -15, 0, 15, 30):
                    for gamma in (-50, -20, 0, 20, 50):
                        p = picture.light_properties({"white_limit": white, "contrast": contrast, "brightness": brightness, "gamma": gamma})
                        c, b = 1 + p["contrast"] / 100, p["brightness"] / 100
                        top = max(0, c * picture.SUPER_WHITE + b) ** (1 / 8 ** (gamma / 100))
                        self.assertLessEqual(top, white / 100 + 1e-9, (white, contrast, brightness, gamma))
                        if c < (1 + contrast / 100) / 2 - 0.02:       # a dark limit can need that, but only once
                            self.assertLessEqual(p["brightness"], 0, "flattened to grey with the blacks still raised")

    def test_a_picture_dim_enough_already_is_left_alone(self):
        p = picture.light_properties({"white_limit": 85, "contrast": -30, "brightness": 0, "gamma": 0})
        self.assertEqual((p["contrast"], p["brightness"]), (-30, 0))

    def test_no_limit_leaves_contrast_alone(self):
        self.assertEqual(picture.light_properties({"white_limit": 100, "contrast": 12, "brightness": 0, "gamma": 0})["contrast"], 12)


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

    def test_hd_gets_less_sharpening_with_auto_and_full_hd_never_any(self):
        settings = picture.DEFAULTS | {"sharpen": 1.0}
        sharpen = lambda on, *size: picture.mpv_properties(settings | {"auto": on}, picture.auto_adjust(None, None, None, *size))["sharpen"]  # noqa: E731
        self.assertEqual((sharpen(True, 480, 640), sharpen(True, 688, 1280), sharpen(False, 688, 1280)), (1.0, 0.6, 1.0))
        for size in ((1080, 1920), (816, 1920), (696, 1920)):      # a wide film has fewer lines but is as much work
            self.assertEqual((sharpen(True, *size), sharpen(False, *size)), (0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
