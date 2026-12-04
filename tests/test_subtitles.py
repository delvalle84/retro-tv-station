"""Subtitle styles: what the player is told, and the sample that shows them on the TV."""
import unittest

from station.playout import picture, subtitles
from station.playout.mpv import MpvPlayer
from station.playout.titlecard import FILES


class SubtitleSettingsTest(unittest.TestCase):
    def test_saved_values_are_checked(self):
        self.assertEqual([picture.DEFAULTS[k] for k in ("subtitle_style", "subtitle_size", "subtitle_height")], ["outline", 100, 6])
        self.assertEqual(picture.clean({"subtitle_size": 500, "subtitle_height": -3}), {"subtitle_size": 160, "subtitle_height": 0})
        with self.assertRaises(ValueError):
            picture.clean({"subtitle_style": "comic"})

    def test_size_and_height(self):
        props = picture.mpv_properties(picture.DEFAULTS | {"subtitle_size": 150, "subtitle_height": 20})
        self.assertEqual((props["sub-scale"], props["sub-pos"]), (1.8, 80))

    def test_white_stays_below_the_limit(self):
        color = lambda limit: picture.mpv_properties(picture.DEFAULTS | {"white_limit": limit})["sub-color"]  # noqa: E731
        self.assertEqual((color(100), color(80)), ("#FFE6E6E6", "#FFCCCCCC"))

    def test_every_style_sets_the_same_things(self):
        # otherwise something of the last style would stay behind when another is picked
        sets = [set(subtitles.mpv_properties(s, 100, 6)) for s in subtitles.STYLES]
        self.assertTrue(all(s == sets[0] for s in sets))
        self.assertTrue(all(s["sub-font"] in FILES for s in subtitles.STYLES.values()))
        self.assertTrue(subtitles.SAMPLE.is_file())


class FakeMpv(MpvPlayer):
    def __init__(self, *tracks):
        self._white_limit, self._leveller = 100, 0
        self.tracks, self.sent = list(tracks), []

    def command(self, *args):
        self.sent.append(args)
        if args[0] == "get_property":
            return {"error": "success", "data": self.tracks}
        if args[0] == "sub-add":
            for t in self.tracks:
                t["selected"] = False
            self.tracks.append({"id": 9, "type": "sub", "external-filename": args[1], "selected": True})
        if args[:2] == ("set_property", "sub-border-style"):
            return {"error": "property not found"}
        return {"error": "success"}

    def set(self, prop, value):
        self.command("set_property", prop, value)


class SampleTest(unittest.TestCase):
    def test_the_programs_own_subtitles_come_back(self):
        for tracks, own in (([{"id": 2, "type": "sub", "selected": True}], 2), ([{"id": 2, "type": "sub", "selected": False}], "no"), ([], "no")):
            player = FakeMpv(*tracks)
            self.assertTrue(player.subtitle_sample("/s.srt", True))
            self.assertTrue(player.subtitle_sample("/s.srt", True))      # pressed again while it's up
            self.assertEqual(sum(a[0] == "sub-add" for a in player.sent), 1)
            player.subtitle_sample("/s.srt", False)
            self.assertEqual(player.sent[-2:], [("sub-remove", 9), ("set_property", "sid", own)])

    def test_nothing_is_touched_once_another_program_is_on(self):
        player = FakeMpv({"id": 1, "type": "sub", "selected": True})
        player.subtitle_sample("/s.srt", False)
        self.assertEqual([a[0] for a in player.sent], ["get_property"])

    def test_an_older_player_is_asked_once(self):
        player = FakeMpv()
        props = picture.mpv_properties(picture.DEFAULTS)
        with self.assertLogs("station.playout.mpv", "WARNING"):
            player.apply_picture(props)
        player.apply_picture(props)
        self.assertEqual(sum(a[1] == "sub-border-style" for a in player.sent), 1)
        self.assertEqual(sum(a[1] == "sub-font" for a in player.sent), 2)


if __name__ == "__main__":
    unittest.main()
