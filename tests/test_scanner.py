"""Library scanner tests with ffprobe stubbed out (files are empty placeholders)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from station import db
from station.library import scanner


def fake_probe(path, _ffprobe):
    duration = 30.0 if "ad" in Path(path).stem.lower() else 1500.0
    return SimpleNamespace(duration_s=duration, width=640, height=480, video_codec="h264", audio_codec="aac")


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        db.init_db(self.base / "t.db")
        self.conn = db.connect(self.base / "t.db")
        for rel in ["media/commercials/Ad One.mp4", "media/programs/Old Test.mp4",
                    "drive/Show - S01E01 - Pilot.mp4", "drive/Movie (1959).mp4"]:
            p = self.base / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def scan(self, *roots):
        with mock.patch.object(scanner, "probe", fake_probe):
            return scanner.scan_library(self.conn, [self.base / r for r in roots])

    def rows(self):
        return {Path(r["path"]).name: r for r in self.conn.execute("SELECT path, kind, available, root FROM media")}

    def test_root_named_like_a_kind_folder_classifies_its_files(self):
        self.scan("media/commercials")
        self.assertEqual(self.rows()["Ad One.mp4"]["kind"], "commercial")

    def test_removing_a_root_from_config_takes_its_files_off_air(self):
        self.scan("media")
        self.assertTrue(self.rows()["Old Test.mp4"]["available"])
        # Narrow the config: real library plus only the ads folder.
        self.scan("drive", "media/commercials")
        rows = self.rows()
        self.assertFalse(rows["Old Test.mp4"]["available"])
        self.assertTrue(rows["Ad One.mp4"]["available"])
        self.assertEqual(rows["Ad One.mp4"]["kind"], "commercial")
        self.assertTrue(rows["Ad One.mp4"]["root"].endswith("commercials"))
        self.assertTrue(rows["Movie (1959).mp4"]["available"])

    def test_unreachable_root_is_not_treated_as_removed(self):
        self.scan("drive")
        self.scan("drive-unplugged", "drive")  # still configured, so nothing changes for 'drive'
        self.assertTrue(self.rows()["Movie (1959).mp4"]["available"])

    def test_trailers_folder_is_break_filler(self):
        p = self.base / "drive/Trailers/THEM! 1954 Trailer.mp4"  # long enough to pass for a program
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
        self.scan("drive")
        self.assertEqual(self.rows()["THEM! 1954 Trailer.mp4"]["kind"], "commercial")

    def series(self):
        return {r[0] for r in self.conn.execute("SELECT title FROM series")}

    def test_renamed_series_drops_the_old_empty_series(self):
        old = self.base / "drive/Show Season 01 Episode 02 - Two.mp4"
        old.write_bytes(b"x")
        self.scan("drive")
        self.assertIn("Show Season 01", self.series())
        old.rename(old.with_name("Show - S01E02 - Two.mp4"))
        self.scan("drive")
        self.assertEqual(self.series(), {"Show"})

    def test_empty_series_kept_when_a_block_uses_it_or_a_root_is_unreachable(self):
        self.scan("drive")
        sid = self.conn.execute("SELECT id FROM series WHERE title = 'Show'").fetchone()[0]
        (self.base / "drive/Show - S01E01 - Pilot.mp4").rename(self.base / "drive/elsewhere.bin")
        self.scan("drive-unplugged", "drive")
        self.assertIn("Show", self.series())  # a root was unreachable: leave series alone
        self.conn.execute("INSERT INTO block_template (name, start_min, end_min, filters) VALUES (?, 0, 60, ?)",
                          ("Show block", f'{{"series": [{sid}]}}'))
        self.scan("drive")
        self.assertIn("Show", self.series())  # a block plays from it
        self.conn.execute("DELETE FROM block_template")
        self.scan("drive")
        self.assertNotIn("Show", self.series())

    def test_recycle_bin_and_system_folders_are_skipped(self):
        for rel in ["drive/$RECYCLE.BIN/S-1-5-21/$RABC123.mp4", "drive/System Volume Information/x.mp4"]:
            p = self.base / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
        self.scan("drive")
        self.assertEqual(set(self.rows()), {"Show - S01E01 - Pilot.mp4", "Movie (1959).mp4"})


if __name__ == "__main__":
    unittest.main()
