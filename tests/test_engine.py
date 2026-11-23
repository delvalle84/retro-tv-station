"""Playout engine tests (simulated player)."""

from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from station import db
from station.config import Config, ScheduleConfig
from station.playout import engine as engine_mod
from station.playout.engine import PlayoutEngine
from station.scheduling.generator import ScheduleGenerator
from station.playout.player import SimulatedPlayer
from tests.test_scheduling import add_media


class EngineTests(unittest.TestCase):
    def test_engine_never_holds_the_write_lock_between_ticks(self):
        """Regression: the hourly block clean-up left a write transaction open and locked out
        the dashboard, director and scanner."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp), schedule=ScheduleConfig(horizon_hours=4))
            db.init_db(cfg.db_path)
            conn = db.connect(cfg.db_path)
            add_media(conn, "Feature", "program", 3600)
            for i in range(3):
                add_media(conn, f"Ad {i}", "commercial", 30)
            conn.commit()
            # A full guide means the horizon check adds nothing (and so commits nothing) - the case
            # that leaked in production.
            ScheduleGenerator(conn, cfg.schedule).ensure_horizon()
            conn.close()

            engine = PlayoutEngine(cfg, SimulatedPlayer())
            mock.patch.object(engine_mod, "HORIZON_CHECK_EVERY_S", 0).start()
            self.addCleanup(mock.patch.stopall)
            engine.start()
            try:
                time.sleep(1.5)  # a few ticks, including the first horizon check and prune
                other = sqlite3.connect(str(cfg.db_path), timeout=0.5)
                other.execute("UPDATE media SET notes = 'written while on air' WHERE id = 1")
                other.commit()  # raises "database is locked" if the engine kept a transaction open
                other.close()
            finally:
                engine.stop()

    def test_replaced_entry_with_reused_id_is_retuned(self):
        """Regression: after a rebuild SQLite can hand the new on-air entry the old entry's id;
        the engine must notice the content changed and play the new program."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp), schedule=ScheduleConfig(horizon_hours=4))
            db.init_db(cfg.db_path)
            conn = db.connect(cfg.db_path)
            paths = {}
            for title in ("First", "Second"):
                mid = add_media(conn, title, "program", 7200)
                p = Path(tmp) / f"{title}.mp4"
                p.write_bytes(b"x")
                conn.execute("UPDATE media SET path = ? WHERE id = ?", (str(p), mid))
                paths[mid] = str(p)
            conn.commit()
            ScheduleGenerator(conn, cfg.schedule).ensure_horizon()

            player = SimulatedPlayer()
            engine = PlayoutEngine(cfg, player)
            engine.start()
            try:
                time.sleep(1.0)
                self.assertIsNotNone(player._loaded)
                playing = player._loaded[0]
                other = next(m for m, p in paths.items() if p != playing)
                entry_id = engine.snapshot()["current_entry_id"]
                conn.execute("UPDATE schedule_entry SET media_id = ? WHERE id = ?", (other, entry_id))
                conn.commit()
                time.sleep(1.0)
                self.assertEqual(player._loaded[0], paths[other])
            finally:
                engine.stop()
                conn.close()

    def test_standby_uses_the_test_card_when_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            card = Path(tmp) / "standby.png"
            card.write_bytes(b"png")
            cfg = Config(data_dir=Path(tmp))
            player = SimulatedPlayer()
            engine = PlayoutEngine(cfg, player)

            engine._slate("Technical difficulties")  # no image configured: text on black
            self.assertIn("PLEASE STAND BY", player.slate[0])
            self.assertIsNone(player.slate[1])

            cfg.playout.standby_image = str(card)
            engine._slate("Technical difficulties")  # the card is shown clean, with no caption
            self.assertEqual(player.slate, ("", str(card)))
            engine._slate(None)
            self.assertEqual(player.slate, ("", str(card)))

            cfg.playout.standby_image = str(Path(tmp) / "missing.png")
            engine._slate(None)  # a missing file falls back to text rather than a black screen
            self.assertIsNone(player.slate[1])


if __name__ == "__main__":
    unittest.main()
