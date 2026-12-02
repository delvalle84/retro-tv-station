"""Jellyfin source: connecting, syncing, and covering for a server that's off. Uses a small fake server."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from station import db
from station.config import Config, ScheduleConfig
from station.library import jellyfin as jf
from station.library import scanner
from station.library.levels import next_unmeasured
from station.playout import engine as engine_mod
from station.playout.engine import PlayoutEngine
from station.playout.player import SimulatedPlayer
from station.scheduling import timeline
from station.scheduling.generator import ScheduleGenerator

KEY = "k" * 32
MOVIES, SHOWS = "a" * 32, "b" * 32


def movie(n, name, year=1960, minutes=20, **kw):
    return {"Id": f"{n:032x}", "Type": "Movie", "Name": name, "ProductionYear": year, "VideoType": "VideoFile",
            "LocationType": "FileSystem", "RunTimeTicks": minutes * 60 * 10_000_000} | kw


def episode(n, name, e, **kw):
    return movie(n, name) | {"Type": "Episode", "SeriesName": "The Show", "ParentIndexNumber": 1, "IndexNumber": e} | kw


class FakeJellyfin(BaseHTTPRequestHandler):
    def do_GET(self):
        srv = self.server
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        srv.requests.append((self.path, self.headers.get("Authorization", "")))
        if srv.redirect:
            self.send_response(302)
            self.send_header("Location", srv.redirect)
            return self.end_headers()
        if f'Token="{KEY}"' not in self.headers.get("Authorization", ""):
            return self.reply(401)
        if url.path == "/System/Info":
            return self.reply(200, {"ServerName": "Den PC", "Version": "12.4.0"})
        if url.path == "/Library/MediaFolders":
            return self.reply(200, {"Items": [{"Id": MOVIES, "Name": "Movies", "CollectionType": "movies"},
                                              {"Id": SHOWS, "Name": "Shows", "CollectionType": "tvshows"},
                                              {"Id": "c" * 32, "Name": "Music", "CollectionType": "music"}]})
        if url.path == "/Items":
            items = srv.items[q["parentId"]]
            at = int(q["startIndex"])
            return self.reply(200, {"Items": items[at:at + int(q["limit"])], "TotalRecordCount": len(items)})
        if url.path.startswith("/Videos/"):
            known = {i["Id"] for lib in srv.items.values() for i in lib}
            return self.reply(200 if url.path.split("/")[2] in known else 404)
        self.reply(404)

    do_HEAD = do_GET

    def reply(self, code, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def log_message(self, *args):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.cfg = Config(data_dir=self.dir / "data", schedule=ScheduleConfig(horizon_hours=4))
        db.init_db(self.cfg.db_path)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeJellyfin)
        self.server.items = {MOVIES: [movie(1, "The Blob"), movie(2, "The Fly")], SHOWS: [episode(3, "Pilot", 1)]}
        self.server.requests, self.server.redirect = [], None
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.running = True
        self.addCleanup(self.switch_off)
        self.source = jf.JellyfinSource(self.cfg)

    def switch_off(self):
        if self.running:
            self.running = False
            self.server.shutdown()
            self.server.server_close()

    def connect(self):
        self.source.connect(self.url, KEY)
        return self.source.choose_libraries([MOVIES, SHOWS])

    def rows(self, where="1=1"):
        with db.session(self.cfg.db_path) as conn:
            return [dict(r) for r in conn.execute(
                f"SELECT m.*, s.title AS series FROM media m LEFT JOIN series s ON s.id = m.series_id WHERE {where} ORDER BY m.id")]

    def local(self, *names, minutes=10, kind="program"):
        folder = self.dir / "local"
        folder.mkdir(exist_ok=True)
        with db.session(self.cfg.db_path) as conn:
            for n in names:
                (folder / f"{n}.mp4").write_bytes(b"x")
                conn.execute("INSERT INTO media (path, root, title, kind, duration_s, available, added_at, last_seen_at) "
                             "VALUES (?, ?, ?, ?, ?, 1, 0, 0)", (str(folder / f"{n}.mp4"), str(folder), n, kind, minutes * 60))


class ConnectTests(Base):
    def test_addresses_as_people_type_them(self):
        for given, want in (("192.168.1.20:8096", "http://192.168.1.20:8096"), (" http://nas:8096/ ", "http://nas:8096"),
                            ("https://tv.example/jellyfin/web/index.html#/home", "https://tv.example/jellyfin")):
            self.assertEqual(jf.clean_url(given), want)
        for bad in ("", "ftp://nas", "http://", "http://user:pw@nas", "nas:port", "file:///etc/passwd", "two words"):
            with self.subTest(bad=bad), self.assertRaises(jf.JellyfinError):
                jf.clean_url(bad)

    def test_wrong_key_or_address_is_not_saved(self):
        with self.assertRaisesRegex(jf.JellyfinError, "didn't accept"):
            self.source.connect(self.url, "x" * 32)
        with self.assertRaisesRegex(jf.JellyfinError, "Can't reach"):
            self.source.connect("http://127.0.0.1:9", KEY)
        with self.assertRaisesRegex(jf.JellyfinError, "API key"):
            self.source.connect(self.url, 'bad"\r\nX-Evil: 1')
        self.assertFalse(self.source.connected)

    def test_key_is_never_shown_or_forwarded(self):
        self.connect()
        self.assertNotIn(KEY, json.dumps(self.source.state()))
        self.assertTrue(all(KEY not in path for path, _ in self.server.requests))   # header only, never in an address
        other = ThreadingHTTPServer(("127.0.0.1", 0), FakeJellyfin)
        other.requests, other.redirect, other.items = [], None, {}
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        self.server.redirect = f"http://127.0.0.1:{other.server_port}/System/Info"
        with self.assertRaisesRegex(jf.JellyfinError, "forwards"):
            self.source.connect(self.url, KEY)
        self.assertEqual(other.requests, [])

    def test_only_video_libraries_are_offered(self):
        self.source.connect(self.url, KEY)
        self.assertEqual([x["name"] for x in self.source.client().libraries()], ["Movies", "Shows"])


class SyncTests(Base):
    def test_titles_arrive_with_their_details(self):
        self.server.items[MOVIES][0] |= {"Overview": "A <b>blob</b> eats\na town.", "Genres": ["Horror", "Sci-Fi"]}
        counts = self.connect()
        self.assertEqual((counts["total"], counts["added"]), (3, 3))
        blob, fly, pilot = self.rows()
        self.assertEqual((blob["title"], blob["year"], blob["duration_s"], blob["kind"]), ("The Blob", 1960, 1200, "program"))
        self.assertEqual((blob["info"], blob["info_source"]), ("A blob eats a town.", "jellyfin"))
        self.assertEqual(json.loads(blob["tags"]), ["horror", "sci-fi"])
        self.assertEqual((pilot["title"], pilot["series"], pilot["season"], pilot["episode"]),
                         ("The Show S01E01 Pilot", "The Show", 1, 1))

    def test_file_names_used_as_names_are_tidied(self):
        self.server.items = {MOVIES: [movie(1, "The Blob (1958)", 1958), movie(2, "1984 (1984)", 1984)],
                             SHOWS: [episode(3, "The Show - S01E01 - Pilot", 1)]}
        self.connect()
        self.assertEqual([r["title"] for r in self.rows()], ["The Blob", "1984", "The Show S01E01 Pilot"])

    def test_more_than_one_page(self):
        self.server.items[MOVIES] = [movie(n + 10, f"Film {n}") for n in range(7)]
        with mock.patch.object(jf, "PAGE", 3):
            self.assertEqual(self.connect()["total"], 8)

    def test_unplayable_and_unfinished_items_wait(self):
        self.server.items[MOVIES] += [movie(8, "Disc", VideoType="BluRay"), movie(9, "Missing", LocationType="Virtual"),
                                      movie(10, "Still reading", RunTimeTicks=None)]
        counts = self.connect()
        self.assertEqual((counts["total"], counts["skipped"], counts["pending"]), (3, 2, 1))
        self.server.items[MOVIES][0]["RunTimeTicks"] = None   # Jellyfin re-reads one we already have
        self.source.sync()
        self.assertTrue(self.rows("m.title = 'The Blob'")[0]["available"])

    def test_removed_titles_go_offline_and_come_back_as_they_were(self):
        self.connect()
        with db.session(self.cfg.db_path) as conn:
            conn.execute("UPDATE media SET title = 'My Blob', user_edited = 1, tags = '[\"fav\"]', info = 'Mine', "
                         "info_source = 'user' WHERE title = 'The Blob'")
        gone = self.server.items[MOVIES].pop(0)
        self.assertEqual(self.source.sync()["removed"], 1)
        self.assertFalse(self.rows("m.id = 1")[0]["available"])
        self.server.items[MOVIES].append(gone | {"Overview": "Theirs"})
        self.source.sync()
        r = self.rows("m.id = 1")[0]
        self.assertEqual((r["available"], r["title"], r["tags"], r["info"]), (1, "My Blob", '["fav"]', "Mine"))

    def test_server_off_changes_nothing(self):
        self.connect()
        self.switch_off()
        with self.assertRaises(jf.JellyfinError):
            self.source.sync()
        self.assertEqual([r["available"] for r in self.rows()], [1, 1, 1])
        self.assertIn("Can't reach", self.source.state()["error"])

    def test_local_scan_and_measuring_leave_jellyfin_alone(self):
        self.connect()
        (self.dir / "empty").mkdir()
        with db.session(self.cfg.db_path) as conn:
            report = scanner.scan_library(conn, [self.dir / "empty"])
            self.assertEqual(report.marked_missing, 0)
            self.assertIsNone(next_unmeasured(conn))
        self.assertEqual([r["available"] for r in self.rows()], [1, 1, 1])
        self.assertEqual(self.rows()[2]["series"], "The Show")

    def test_disconnect_takes_titles_off_and_forgets_the_key(self):
        self.connect()
        self.source.disconnect()
        self.assertEqual(self.source.state(), {"connected": False})
        self.assertEqual([r["available"] for r in self.rows()], [0, 0, 0])
        self.assertFalse(any(KEY in p.read_text(errors="ignore") for p in self.cfg.data_dir.glob("*.json")))
        self.connect()
        self.assertEqual([(r["id"], r["available"]) for r in self.rows()], [(1, 1), (2, 1), (3, 1)])


class StreamPlayer(SimulatedPlayer):
    stalled = False
    headers = None

    def play(self, path, start_s, headers=None):
        super().play(path, start_s, headers)
        self.headers = headers

    def is_stalled(self):
        return self.stalled


class PlayoutTests(Base):
    """The engine is ticked by hand, with one Jellyfin film on the schedule from a minute ago."""

    def start(self):
        self.connect()
        self.conn = db.connect(self.cfg.db_path)
        self.addCleanup(self.conn.close)
        self.generator = ScheduleGenerator(self.conn, self.cfg.schedule)
        self.began = time.time() - 60
        self.ends = self.began + 1200
        blob, self.fly = (self.rows(f"m.title = '{t}'")[0]["id"] for t in ("The Blob", "The Fly"))
        for start, end, media in ((self.began, self.ends, blob), (self.ends, self.ends + 1200, self.fly)):
            self.conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) "
                              "VALUES (?, ?, ?, 'program', 'test')", (start, end, media))
        self.conn.commit()
        self.player = StreamPlayer()
        self.player.start()
        self.engine = PlayoutEngine(self.cfg, self.player, self.source)
        self.engine._last_horizon_check = time.time()
        self.engine._current_key = engine_mod._UNSET

    def tick(self, n=1):
        for _ in range(n):
            self.engine._tick(self.conn, self.generator)

    def now_on(self):
        return timeline.entry_at(self.conn, time.time())

    def test_streams_from_the_right_place(self):
        self.start()
        self.tick()
        url, offset, _ = self.player._loaded
        self.assertEqual(url, f"{self.url}/Videos/{1:032x}/stream?static=true")
        self.assertAlmostEqual(offset, 60, delta=2)
        self.assertIn(KEY, self.player.headers["Authorization"])
        self.assertEqual(self.engine.mode, "on_air")

    def test_local_files_fill_in_when_the_server_is_off(self):
        self.local("Reel A", "Reel B", "Reel C")
        self.local("Ad", minutes=0.5, kind="commercial")
        self.start()
        self.switch_off()
        self.tick(2)
        on = self.now_on()
        self.assertTrue(on.title.startswith("Reel"), on.title)
        self.assertIn("Jellyfin", on.reason)
        self.assertIn("Can't reach", self.source.state()["error"])
        self.assertEqual(self.engine.mode, "on_air")
        rows = self.conn.execute("SELECT s.*, m.path FROM schedule_entry s LEFT JOIN media m ON m.id = s.media_id ORDER BY start_ts").fetchall()
        self.assertEqual((rows[-1]["media_id"], rows[-1]["start_ts"]), (self.fly, self.ends))   # what follows hasn't moved
        for a, b in zip(rows, rows[1:]):
            self.assertAlmostEqual(a["end_ts"], b["start_ts"], places=3)                 # no gaps, no overlaps
        self.assertFalse(any(jf.is_remote(r["path"]) for r in rows[1:-1]))

    def test_with_nothing_local_it_stands_by_and_returns(self):
        self.start()
        self.switch_off()
        self.tick(3)
        self.assertEqual(self.engine.mode, "slate")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM airing").fetchone()[0], 1)   # logged once, not per try
        self.engine._stream_retry_at = 0
        self.tick(2)
        self.assertEqual(self.engine.mode, "slate")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM airing").fetchone()[0], 1)
        with mock.patch.object(jf.Client, "stream", lambda c, p: ("http://back", {})):
            self.engine._stream_retry_at = 0
            self.tick()
        self.assertEqual((self.engine.mode, self.player._loaded[0]), ("on_air", "http://back"))

    def test_a_stream_that_dries_up_is_covered_but_a_hiccup_is_not(self):
        self.local("Reel A", "Reel B")
        self.start()
        self.tick()
        self.engine._switched_at -= 10
        self.player.stalled = True
        self.tick(2)
        self.assertEqual(self.now_on().title, "The Blob")
        self.player.stalled = False
        self.tick()
        self.assertIsNone(self.engine._stalled_since)
        self.player.stalled = True
        self.tick()
        self.engine._stalled_since -= engine_mod.STALL_LIMIT_S
        self.tick()
        self.player.stalled = False
        self.tick()
        self.assertTrue(self.now_on().title.startswith("Reel"))

    def test_unplugged_drive_is_not_used_to_fill_in(self):
        self.local("Reel A")
        with db.session(self.cfg.db_path) as conn:
            conn.execute("UPDATE media SET root = ? WHERE title = 'Reel A'", (str(self.dir / "unplugged"),))
        self.start()
        self.switch_off()
        self.tick(2)
        self.assertEqual(self.engine.mode, "slate")


if __name__ == "__main__":
    unittest.main()
