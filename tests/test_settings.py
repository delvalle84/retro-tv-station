"""Dashboard settings: saved on top of station.toml, checked, applied live, and never fatal at startup."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from station import settings
from station.config import load_config


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.toml = self.base / "station.toml"
        (self.base / "movies").mkdir()
        self.toml.write_text(
            f'data_dir = "{(self.base / "data").as_posix()}"\n[station]\nname = "UHF 13"\nchannel = 13\n'
            f'[library]\npaths = ["{(self.base / "unplugged").as_posix()}"]\n', encoding="utf-8")
        self.cfg = load_config(self.toml)
        self.saved = self.base / "data" / "settings.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_change_applies_now_and_after_a_restart(self):
        schedule = self.cfg.schedule   # the engine holds on to this object
        settings.update(self.cfg, {"station": {"name": " WRTV "}, "schedule": {"slot_minutes": 15}})
        self.assertEqual(self.cfg.station.name, "WRTV")
        self.assertEqual(schedule.slot_s, 900)
        again = load_config(self.toml)
        self.assertEqual((again.station.name, again.station.channel, again.schedule.slot_minutes), ("WRTV", 13, 15))

    def test_only_changed_settings_are_saved(self):
        settings.update(self.cfg, {"station": {"name": "WRTV"}})
        settings.update(self.cfg, {"station": {"channel": 4}})
        self.assertEqual(json.loads(self.saved.read_text()), {"station": {"name": "WRTV", "channel": 4}})

    def test_bad_values_are_refused_and_nothing_changes(self):
        for bad in (
            {"station": {"name": "  "}}, {"station": {"name": "two\nlines"}}, {"station": {"channel": 0}},
            {"station": {"channel": 3.5}}, {"station": {"channel": True}}, {"schedule": {"slot_minutes": 45}},
            {"schedule": {"horizon_hours": float("nan")}}, {"schedule": {"program_cooldown_hours": "72"}},
            {"library": {"paths": []}}, {"library": {"paths": "movies"}}, {"library": {"scan_on_start": 1}},
            {"station": {"name": "Good", "channel": 500}}, ["station"], {"station": "x"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                settings.update(self.cfg, bad)
        self.assertEqual((self.cfg.station.name, self.cfg.station.channel), ("UHF 13", 13))
        self.assertFalse(self.saved.exists())

    def test_playback_network_and_storage_are_off_limits(self):
        for section, name in (("playout", "mpv_path"), ("playout", "extra_args"), ("web", "host"),
                              ("library", "ffprobe_path"), ("director", "base_url"), ("schedule", "slot_s")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                settings.update(self.cfg, {section: {name: "x"}})

    def test_new_folder_must_exist_but_an_unplugged_one_can_stay(self):
        unplugged, movies = str(self.base / "unplugged"), str(self.base / "movies")
        with self.assertRaisesRegex(ValueError, "Can't find the folder"):
            settings.update(self.cfg, {"library": {"paths": [unplugged, str(self.base / "typo")]}})
        settings.update(self.cfg, {"library": {"paths": [unplugged, movies, movies, ""]}})
        self.assertEqual(self.cfg.library.paths, [Path(unplugged), Path(movies)])
        self.assertEqual(load_config(self.toml).library.paths, [Path(unplugged), Path(movies)])

    def test_damaged_file_never_stops_the_station(self):
        self.saved.parent.mkdir()
        for text in ("{not json", "[]", '{"station": 5}', '{"web": {"port": 1}}'):
            self.saved.write_text(text)
            with self.subTest(text=text):
                self.assertEqual(load_config(self.toml).station.name, "UHF 13")
        self.saved.write_text('{"station": {"channel": 999, "name": "Kept"}}')
        cfg = load_config(self.toml)
        self.assertEqual((cfg.station.name, cfg.station.channel), ("Kept", 13))


if __name__ == "__main__":
    unittest.main()
