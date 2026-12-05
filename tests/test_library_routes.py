"""Library list filters: offline and disabled items can each be hidden, with counts for their SHOW links."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from station import db
from station.api.library_routes import build_router
from station.library import scanner


def fake_probe(path, _ffprobe):
    return SimpleNamespace(duration_s=1500.0, width=640, height=480, video_codec="h264", audio_codec="aac")


class MediaListFilterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.db_path = base / "t.db"
        db.init_db(self.db_path)
        names = ["Alpha (1950).mp4", "Bravo (1951).mp4", "Charlie (1952).mp4", "Delta (1953).mp4"]
        for n in names:
            p = base / "programs" / n
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
        with db.session(self.db_path) as conn, mock.patch.object(scanner, "probe", fake_probe):
            scanner.scan_library(conn, [base / "programs"])
            # Alpha: plain. Bravo: disabled. Charlie: offline. Delta: offline and disabled.
            conn.execute("UPDATE media SET enabled = 0 WHERE title IN ('Bravo', 'Delta')")
            conn.execute("UPDATE media SET available = 0 WHERE title IN ('Charlie', 'Delta')")
        cfg = SimpleNamespace(db_path=self.db_path)
        route = next(rt for rt in build_router(cfg).routes if rt.path == "/api/media" and "GET" in rt.methods)
        self.list_media = route.endpoint

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, **kw):
        args = dict(q=None, kind=None, series_id=None, collection_id=None, status="all",
                    include_offline=True, include_disabled=True, sort="title", limit=100, offset=0)
        r = self.list_media(**(args | kw))
        return sorted(m["title"] for m in r["items"]), r

    def test_everything_shown_by_default(self):
        titles, r = self.call()
        self.assertEqual(titles, ["Alpha", "Bravo", "Charlie", "Delta"])
        self.assertEqual((r["hidden_offline"], r["hidden_disabled"]), (0, 0))

    def test_hiding_both_counts_what_each_link_would_add(self):
        titles, r = self.call(include_offline=False, include_disabled=False)
        self.assertEqual(titles, ["Alpha"])
        self.assertEqual(r["total"], 1)
        self.assertEqual(r["hidden_offline"], 1)    # Charlie (Delta stays hidden as disabled)
        self.assertEqual(r["hidden_disabled"], 1)   # Bravo (Delta stays hidden as offline)

    def test_hiding_disabled_only(self):
        titles, r = self.call(include_disabled=False)
        self.assertEqual(titles, ["Alpha", "Charlie"])
        self.assertEqual(r["hidden_disabled"], 2)

    def test_asking_for_disabled_always_shows_them(self):
        titles, r = self.call(status="disabled", include_offline=False, include_disabled=False)
        self.assertEqual(titles, ["Bravo"])
        self.assertEqual(r["hidden_disabled"], 0)


class FilmOrEpisodeTests(unittest.TestCase):
    """The kind filter can split programs into films and show episodes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.db_path = base / "t.db"
        db.init_db(self.db_path)
        for n in ["programs/Them! (1954).mp4", "programs/The Outer Limits - S01E01.mp4", "programs/The Outer Limits - S01E02.mp4"]:
            (base / n).parent.mkdir(parents=True, exist_ok=True)
            (base / n).write_bytes(b"x")
        with db.session(self.db_path) as conn, mock.patch.object(scanner, "probe", fake_probe):
            scanner.scan_library(conn, [base / "programs"])
        route = next(rt for rt in build_router(SimpleNamespace(db_path=self.db_path)).routes
                     if rt.path == "/api/media" and "GET" in rt.methods)
        self.list_media = route.endpoint

    def tearDown(self):
        self.tmp.cleanup()

    def count(self, kind):
        return self.list_media(q=None, kind=kind, series_id=None, collection_id=None, status="all", include_offline=True,
                               include_disabled=True, sort="title", limit=100, offset=0)["total"]

    def test_films_and_episodes(self):
        self.assertEqual((self.count("film"), self.count("episode"), self.count("program"), self.count(None)), (1, 2, 3, 3))


if __name__ == "__main__":
    unittest.main()
