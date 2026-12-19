"""Tidy file names: what a messy name stands for, what gets suggested, and renaming with the database kept in step."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from station import db
from station.library import scanner, tidy


def fake_probe(path, _ffprobe):
    return SimpleNamespace(duration_s=5400.0, width=640, height=480, video_codec="h264", audio_codec="aac")


class GuessTests(unittest.TestCase):
    def test_names(self):
        cases = {
            "the.most.dangerous.game.1932.1080p.bluray.x264-bipolar": "The Most Dangerous Game (1932)",
            "Rashomon_1950": "Rashomon (1950)",
            "ScarletStreet1945": "Scarlet Street (1945)",
            "Santa_Fe_Trail_x264": "Santa Fe Trail",
            "1962-sanjuro-1080p": "Sanjuro (1962)",
            "Abbott.and.Costello.Meet.Frankenstein.1948.1080p.H264.AAC.5.1 [88]": "Abbott and Costello Meet Frankenstein (1948)",
            "The Hills Have Eyes 1977 720p (fiveofseven zombiRG)": "The Hills Have Eyes (1977)",
            "Deep Red (1975) - 1080p": "Deep Red (1975)",
            "The.Sword.of.Doom.1966.JAPANESE.1080p.BluRay.H264.AAC-VXT": "The Sword of Doom (1966)",
            # Already tidy: left as they are.
            "2001 A Space Odyssey (1968)": "2001 A Space Odyssey (1968)",
            "Hitch-Hiker": "Hitch-Hiker",
            "MonsterVision - The Birds": "MonsterVision - The Birds",
        }
        for stem, want in cases.items():
            with self.subTest(stem=stem):
                self.assertEqual(tidy.name_for(*tidy.guess(stem)), want)

    def test_colon_becomes_dash(self):
        self.assertEqual(tidy.name_for("Godzilla: King of the Monsters", 1956), "Godzilla - King of the Monsters (1956)")


class TidyLibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.lib = base / "drive"
        self.db_path = base / "t.db"
        db.init_db(self.db_path)
        for rel in ["Logans.Run.1976.720p.BluRay.x264.mkv", "Logans.Run.1976.720p.BluRay.x264.en.srt",
                    "Red Beard.mp4", "Rashomon (1950).mp4", "MonsterVision Vol 1/MonsterVision - The Fog.avi",
                    "Commercials/Spot_1975.mp4"]:
            p = self.lib / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
        with db.session(self.db_path) as conn, mock.patch.object(scanner, "probe", fake_probe):
            scanner.scan_library(conn, [self.lib])
        self.asked: list[tuple[str, int | None]] = []

    def tearDown(self):
        self.tmp.cleanup()

    def lookup(self, title, year):
        self.asked.append((title, year))
        return {"Logans Run": ("Logan's Run", 1976), "Red Beard": ("Red Beard", 1965)}.get(title)

    def plan(self):
        with db.session(self.db_path) as conn:
            return {r["old"]: r for r in tidy.propose(conn, self.lookup)}

    def test_suggestions(self):
        plan = self.plan()
        self.assertEqual(plan["Logans.Run.1976.720p.BluRay.x264.mkv"]["new"], "Logan's Run (1976).mkv")
        self.assertEqual(plan["Red Beard.mp4"]["new"], "Red Beard (1965).mp4")
        self.assertTrue(plan["Red Beard.mp4"]["year_found"])
        # Tidy already; in a collection folder; not a film.
        self.assertEqual(set(plan), {"Logans.Run.1976.720p.BluRay.x264.mkv", "Red Beard.mp4"})
        self.assertNotIn("MonsterVision - The Fog", [t for t, _ in self.asked])

    def test_apply_keeps_the_id_and_moves_subtitles(self):
        plan = self.plan()
        logan = plan["Logans.Run.1976.720p.BluRay.x264.mkv"]
        with db.session(self.db_path) as conn:
            out = tidy.apply(conn, [{"id": logan["id"], "new": logan["new"]}], Path(self.tmp.name) / "undo")
            path = conn.execute("SELECT path FROM media WHERE id = ?", (logan["id"],)).fetchone()[0]
        self.assertEqual(out["renamed"], [{"id": logan["id"], "name": "Logan's Run (1976).mkv"}])
        self.assertEqual(Path(path), self.lib / "Logan's Run (1976).mkv")
        self.assertTrue((self.lib / "Logan's Run (1976).en.srt").exists())
        self.assertFalse((self.lib / "Logans.Run.1976.720p.BluRay.x264.mkv").exists())
        self.assertTrue(Path(out["undo_file"]).exists())
        # The next scan finds the same film under its new name, not a new one.
        with db.session(self.db_path) as conn, mock.patch.object(scanner, "probe", fake_probe):
            report = scanner.scan_library(conn, [self.lib])
            title, year = conn.execute("SELECT title, year FROM media WHERE id = ?", (logan["id"],)).fetchone()
        self.assertEqual((report.added, report.marked_missing), (0, 0))
        self.assertEqual((title, year), ("Logan's Run", 1976))

    def test_name_typed_by_the_user(self):
        red = self.plan()["Red Beard.mp4"]
        with db.session(self.db_path) as conn:
            out = tidy.apply(conn, [{"id": red["id"], "new": "Red Beard: Akahige (1965)"}], Path(self.tmp.name) / "undo")
        self.assertEqual([r["name"] for r in out["renamed"]], ["Red Beard - Akahige (1965).mp4"])

    def test_never_overwrites(self):
        red = self.plan()["Red Beard.mp4"]
        (self.lib / "Red Beard (1965).mp4").write_bytes(b"other")
        with db.session(self.db_path) as conn:
            out = tidy.apply(conn, [{"id": red["id"], "new": red["new"]}], Path(self.tmp.name) / "undo")
        self.assertEqual(out["renamed"], [])
        self.assertIn("already there", out["skipped"][0])
        self.assertTrue((self.lib / "Red Beard.mp4").exists())

    def test_leaves_the_film_on_air(self):
        red = self.plan()["Red Beard.mp4"]
        now = time.time()
        with db.session(self.db_path) as conn:
            conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) VALUES (?, ?, ?, 'program', 'b')",
                         (now - 60, now + 600, red["id"]))
            out = tidy.apply(conn, [{"id": red["id"], "new": red["new"]}], Path(self.tmp.name) / "undo", now=now)
        self.assertEqual(out["renamed"], [])
        self.assertIn("on the air", out["skipped"][0])


if __name__ == "__main__":
    unittest.main()
