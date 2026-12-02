"""A new station: the getting-started list, and films going on the air as they're found instead of days of stand-by."""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from station import db, welcome
from station.api.app import create_app
from station.config import load_config
from station.library import scan_job, scanner
from station.library.probe import ProbeResult, ProbeToolMissing
from station.scheduling import timeline
from station.scheduling.generator import ScheduleGenerator


class FirstRunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        (self.base / "films").mkdir()
        toml = self.base / "station.toml"
        toml.write_text(f'data_dir = "{(self.base / "data").as_posix()}"\n[library]\npaths = ["{(self.base / "films").as_posix()}"]\n', encoding="utf-8")
        self.cfg = load_config(toml)
        db.init_db(self.cfg.db_path)
        with db.session(self.cfg.db_path) as conn:         # the engine fills days ahead with stand-by
            ScheduleGenerator(conn, self.cfg.schedule).ensure_horizon()
        self.info = ProbeResult(duration_s=1500, width=640, height=480, video_codec="h264", audio_codec="aac")
        self.probe = mock.patch.object(scanner, "probe", lambda p, x: self.info)
        self.probe.start()
        self.addCleanup(self.probe.stop)

    def films(self, n, start=0):
        for i in range(start, start + n):
            (self.base / "films" / f"Film {i:02d} (1960).mkv").write_bytes(b"x")

    def now_on(self):
        with db.session(self.cfg.db_path) as conn:
            return timeline.entry_at(conn, time.time())

    def scheduled(self):
        with db.session(self.cfg.db_path) as conn:
            return {r[0] for r in conn.execute("SELECT DISTINCT media_id FROM schedule_entry WHERE end_ts > ? AND kind = 'program'", (time.time(),))}

    def test_first_films_go_on_at_once(self):
        self.assertTrue(self.now_on().is_slate)
        self.films(3)
        scan_job.LibraryScan(self.cfg).run()
        self.assertEqual(len(self.scheduled()), 3)
        now = time.time()
        with db.session(self.cfg.db_path) as conn:          # something from this half hour on, not from the next one
            first = conn.execute("SELECT MIN(start_ts) FROM schedule_entry WHERE kind = 'program'").fetchone()[0]
        self.assertLessEqual(first, now)

    def test_a_running_schedule_is_left_alone(self):
        self.films(3)
        scan = scan_job.LibraryScan(self.cfg)
        scan.run()
        with db.session(self.cfg.db_path) as conn:
            before = conn.execute("SELECT id, start_ts FROM schedule_entry").fetchall()
        self.films(1, start=3)
        scan.run()
        with db.session(self.cfg.db_path) as conn:
            self.assertEqual([tuple(r) for r in conn.execute("SELECT id, start_ts FROM schedule_entry")], [tuple(r) for r in before])

    def test_on_the_air_before_a_long_scan_ends_and_the_rest_joins_in(self):
        self.films(40)
        seen = []

        def probe(path, _):
            seen.append(len(self.scheduled()))
            return self.info
        with mock.patch.object(scanner, "probe", probe):
            scan_job.LibraryScan(self.cfg).run()
        self.assertEqual(seen[:scan_job.ENOUGH_TO_START], [0] * scan_job.ENOUGH_TO_START)
        self.assertGreaterEqual(seen[-1], 8)
        self.assertGreater(len(self.scheduled()), seen[-1])

    def test_others_can_write_while_a_file_is_read(self):
        self.films(4)

        def probe(path, _):
            conn = sqlite3.connect(self.cfg.db_path, timeout=0.1)
            conn.execute("INSERT INTO airing (started_at, status) VALUES (1, 'aired')")       # what the player does all day
            conn.commit()
            conn.close()
            return self.info
        with mock.patch.object(scanner, "probe", probe):
            self.assertEqual(scan_job.LibraryScan(self.cfg).run()["errors"], [])

    def test_one_scan_at_a_time_with_progress(self):
        self.films(2)
        gate, reading = threading.Event(), threading.Event()

        def probe(path, _):
            reading.set()
            gate.wait(5)
            return self.info
        with mock.patch.object(scanner, "probe", probe), TestClient(create_app(self.cfg)) as web:
            web.post("/api/library/scan/start")
            self.assertTrue(reading.wait(5))
            scan = web.get("/api/status").json()["scan"]
            self.assertEqual((scan["running"], scan["read"]), (True, 1))
            self.assertEqual(web.post("/api/library/scan").status_code, 409)
            self.assertEqual(web.post("/api/library/scan/start").status_code, 202)
            gate.set()
            end = time.time() + 5
            while web.get("/api/status").json()["scan"]["running"] and time.time() < end:
                time.sleep(0.02)
            self.assertEqual(web.get("/api/status").json()["library"]["counts"], {"program": 2})

    def test_a_missing_tool_is_said(self):
        self.films(1)
        scan = scan_job.LibraryScan(self.cfg)
        with mock.patch.object(scanner, "probe", side_effect=ProbeToolMissing("ffprobe not found")), self.assertRaises(ProbeToolMissing):
            scan.run()
        self.assertEqual((scan.state()["running"], scan.state()["error"]), (False, "ffprobe not found"))

    def test_the_list_is_for_new_stations_until_its_put_away(self):
        welcome.at_startup(self.cfg)
        with TestClient(create_app(self.cfg)) as web:
            self.assertEqual(web.get("/api/status").json()["welcome"], {"done": []})
            web.put("/api/welcome", json={"done": "name"})
            self.assertEqual(web.put("/api/welcome", json={"done": "other"}).status_code, 422)
            self.assertEqual(web.get("/api/status").json()["welcome"], {"done": ["name"]})
            self.films(1)
            scan_job.LibraryScan(self.cfg).run()
            welcome.at_startup(self.cfg)                       # a restart halfway through doesn't hide it
            self.assertIsNotNone(welcome.state(self.cfg))
            web.put("/api/welcome", json={"open": False})
            welcome.at_startup(self.cfg)
            self.assertIsNone(web.get("/api/status").json()["welcome"])

    def test_a_station_from_before_the_list_never_sees_it(self):
        self.films(1)
        scan_job.LibraryScan(self.cfg).run()
        welcome.at_startup(self.cfg)
        self.assertIsNone(welcome.state(self.cfg))
