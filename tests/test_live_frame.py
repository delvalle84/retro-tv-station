"""The dashboard's live frame: grabbed from the player sparingly, and only while a program is on air."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from station.config import Config
from station.playout import engine as engine_mod
from station.playout.engine import PlayoutEngine
from station.playout.player import SimulatedPlayer


class SnappingPlayer(SimulatedPlayer):
    def __init__(self):
        super().__init__()
        self.shots = 0
        self.fail = False

    def snapshot(self, path: str) -> bool:
        if self.fail:
            return False
        self.shots += 1
        Path(path).write_bytes(b"jpeg %d" % self.shots)
        return True


class LiveFrameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.player = SnappingPlayer()
        self.engine = PlayoutEngine(Config(data_dir=Path(self.tmp.name)), self.player)
        self.engine.frame_path = Path(self.tmp.name) / "frame.jpg"
        self.clock = 1000.0
        patcher = mock.patch.object(engine_mod.time, "monotonic", lambda: self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def on_air(self, entry_id: int):
        self.engine._current = SimpleNamespace(id=entry_id, is_slate=False)
        self.engine.mode = "on_air"

    def test_nothing_when_not_on_air(self):
        self.engine.mode = "slate"
        self.engine._current = SimpleNamespace(id=1, is_slate=False)
        self.assertIsNone(self.engine.live_frame())
        self.assertEqual(self.player.shots, 0)

    def test_grabs_at_most_every_refresh_interval(self):
        self.on_air(7)
        path, entry = self.engine.live_frame()
        self.assertEqual((entry, path.read_bytes()), (7, b"jpeg 1"))
        self.clock += engine_mod.FRAME_REFRESH_S - 1
        self.engine.live_frame()
        self.assertEqual(self.player.shots, 1)          # still fresh: served from the last grab
        self.clock += 2
        self.engine.live_frame()
        self.assertEqual(self.player.shots, 2)

    def test_new_program_grabs_at_once(self):
        self.on_air(7)
        self.engine.live_frame()
        self.on_air(8)
        path, entry = self.engine.live_frame()
        self.assertEqual((entry, self.player.shots), (8, 2))

    def test_failed_grab_keeps_the_last_frame_of_the_same_program(self):
        self.on_air(7)
        self.engine.live_frame()
        self.player.fail = True
        self.clock += engine_mod.FRAME_REFRESH_S + 1
        path, entry = self.engine.live_frame()
        self.assertEqual((entry, path.read_bytes()), (7, b"jpeg 1"))
        self.on_air(8)                                   # but never a frame from the previous program
        self.assertIsNone(self.engine.live_frame())

    def test_simulated_player_has_no_frames(self):
        engine = PlayoutEngine(Config(data_dir=Path(self.tmp.name)), SimulatedPlayer())
        engine.frame_path = Path(self.tmp.name) / "sim.jpg"
        engine._current, engine.mode = SimpleNamespace(id=1, is_slate=False), "on_air"
        self.assertIsNone(engine.live_frame())


if __name__ == "__main__":
    unittest.main()
