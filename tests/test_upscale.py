"""tools/upscale.py: the pure parts (sizes, paths, ffmpeg arguments, relinking). No GPU or torch needed."""

from __future__ import annotations

import sqlite3
import sys
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import upscale  # noqa: E402


def source(w=320, h=240, sar=Fraction(1), audio=("aac",), subs=()):
    return upscale.Source(width=w, height=h, sar=sar, fps="30000/1001", field="", duration=60.0,
                          audio=list(audio), subs=list(subs))


class SizesAndPaths(unittest.TestCase):
    def test_square_pixel_480(self):
        self.assertEqual(upscale.output_size(source(320, 240), 480), (640, 480))
        # Anamorphic DVD frame (720x480, 4:3 display) comes out square-pixel 4:3.
        self.assertEqual(upscale.output_size(source(720, 480, Fraction(8, 9)), 480), (640, 480))
        self.assertEqual(upscale.output_size(source(640, 336), 480), (914, 480))

    def test_hd_is_shrunk_before_the_ai(self):
        self.assertEqual(upscale.decode_size(source(1920, 1080), 480), (854, 480))
        self.assertEqual(upscale.decode_size(source(640, 272), 480), (640, 272))
        cmd = upscale.decode_cmd(Path("a.mp4"), source(1920, 1080), None, None, (854, 480))
        self.assertIn("scale=854:480:flags=area", cmd[cmd.index("-vf") + 1])

    def test_rate(self):
        self.assertEqual(upscale.parse_rate("0/0", "24000/1001"), "24000/1001")
        self.assertEqual(upscale.parse_rate("1000/1", None), "30000/1001")

    def test_suffix_and_staging(self):
        work = Path("W:/work")
        self.assertEqual(upscale.output_suffix(Path("a.avi")), ".mkv")
        self.assertEqual(upscale.output_suffix(Path("a.MP4")), ".MP4")
        self.assertEqual(upscale.staged_path(work, Path("E:/Show/ep.avi")), work / "restored" / "E" / "Show" / "ep.mkv")
        self.assertEqual(upscale.backup_path(work, Path("E:/Show/ep.avi")), work / "originals" / "E" / "Show" / "ep.avi")


class FfmpegArgs(unittest.TestCase):
    def test_mp4_converts_odd_audio_and_text_subs(self):
        cmd = upscale.encode_cmd(Path("in.mp4"), Path("out.mp4"), source(audio=("aac", "pcm_s16le"),
                                 subs=("subrip", "dvd_subtitle")), (640, 480), upscale.Settings(), None, None)
        self.assertIn("-c:a:1", cmd)
        self.assertIn("1:s:0", cmd)
        self.assertNotIn("1:s:1", cmd)          # bitmap subtitles can't go in mp4
        self.assertIn("hvc1", cmd)

    def test_clip_reencodes_audio(self):
        cmd = upscale.encode_cmd(Path("in.mkv"), Path("out.mkv"), source(), (640, 480), upscale.Settings(), 10, 20)
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")

    def test_filters(self):
        s = upscale.Settings(sharpen=0, stabilize=0)
        cmd = upscale.encode_cmd(Path("i.avi"), Path("o.mkv"), source(), (640, 480), s, None, None)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertNotIn("cas", vf)
        self.assertNotIn("hqdn3d", vf)


class TapeEdges(unittest.TestCase):
    def frames(self, bars=(0, 0), torn=0, top=0, picture=120.0):
        import numpy as np
        rng = np.random.default_rng(1)
        n, h, w = 24, 240, 320
        f = np.empty((n, h, w), np.float32)
        # Smooth picture with a slowly varying brightness per frame, so neighbouring rows are alike.
        f[:] = picture + 20 * np.sin(np.linspace(0, 3, w))[None, None, :] + rng.normal(0, 4, (n, 1, 1))
        f += np.linspace(0, 10, h)[None, :, None]
        if torn:
            f[:, h - torn:] = rng.uniform(0, 255, (n, torn, w))   # head-switching noise
        if top:
            f[:, :top] = rng.uniform(0, 255, (n, top, w))
        if bars[0]:
            f[:, :, :bars[0]] = rng.uniform(0, 6, (n, h, bars[0]))
        if bars[1]:
            f[:, :, w - bars[1]:] = rng.uniform(0, 6, (n, h, bars[1]))
        return f

    def test_clean_picture_is_left_alone(self):
        self.assertEqual(upscale.edges_from_frames(self.frames()), (0, 0, 0, 0))

    def test_dark_film_is_not_a_bar(self):
        self.assertEqual(upscale.edges_from_frames(self.frames(picture=8.0))[:2], (0, 0))

    def test_vhs_junk(self):
        l, r, t, b = upscale.edges_from_frames(self.frames(bars=(12, 7), torn=5, top=3))
        self.assertEqual((l, r), (14, 9))          # bar plus two pixels for its ragged edge
        self.assertTrue(5 <= b <= 7, b)
        self.assertTrue(3 <= t <= 5, t)

    def test_limits(self):
        l, r, t, b = upscale.edges_from_frames(self.frames(bars=(100, 0), torn=60))
        self.assertEqual(l, int(320 * upscale.EDGE_COLS))
        self.assertLessEqual(b, int(240 * upscale.EDGE_ROWS))

    def test_mask_goes_first_in_decode(self):
        info = source(640, 480)
        info.edges, info.field = (20, 16, 8, 6), "tff"
        vf = upscale.decode_cmd(Path("a.avi"), info, None, None)
        vf = vf[vf.index("-vf") + 1]
        self.assertTrue(vf.startswith("fillborders=left=20:right=16:top=8:bottom=6:mode=fixed"), vf)
        self.assertNotIn("fillborders", upscale.decode_cmd(Path("a.avi"), source(), None, None))


class FocusGuard(unittest.TestCase):
    def setUp(self):
        try:
            import torch
            import torch.nn.functional as F
        except ImportError:
            self.skipTest("torch not installed")
        self.torch = torch
        self.r = upscale.Restorer.__new__(upscale.Restorer)   # the guard only, on the CPU; no model
        self.r.torch, self.r.F = torch, F

    def test_leaves_faithful_result_alone(self):
        x = self.torch.rand(1, 3, 64, 64)
        y = self.r.guard(x, x.clone(), 1.0)
        self.assertTrue(self.torch.allclose(x, y))

    def test_softens_invented_blobs_only_where_invented(self):
        torch = self.torch
        x = torch.full((1, 3, 64, 128), 0.5)
        x[..., :, 64:] += 0.3 * (torch.arange(64) % 8 < 4).float()       # real stripes on the right
        y = x.clone()
        y[..., 16:48, 16:48] = 0.1                                         # a blob the AI painted on the left
        out = self.r.guard(x, y, 1.0)
        edge = lambda img: (img[..., :, 1:64] - img[..., :, :63]).abs().max()   # hardest step on the left
        self.assertLess(edge(out), edge(y) * 0.5)
        self.assertTrue(torch.allclose(out[..., 8:-8, 80:-8], y[..., 8:-8, 80:-8], atol=1e-3))


class AutoPreset(unittest.TestCase):
    def test_pick(self):
        import upscale_ui
        pick = upscale_ui.pick_preset
        self.assertEqual(pick({"w": 640, "h": 480, "block": 6.9, "rough": True}), "rough")
        self.assertEqual(pick({"w": 640, "h": 480, "block": 2.9, "rough": True}), "recommended")
        self.assertEqual(pick({"w": 1920, "h": 1080, "block": None, "rough": False}), "light")
        self.assertEqual(pick({"w": 1920, "h": 1080, "block": None, "rough": True}), "recommended")
        self.assertEqual(pick({"w": 640, "h": 480, "block": 1.8, "rough": False}), "recommended")
        self.assertEqual(pick({"error": "unreadable"}), "recommended")
        for p in upscale_ui.PRESETS.values():
            upscale.Settings(**p)


class Config(unittest.TestCase):
    def test_reads_config_with_bom(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config").mkdir()
            (Path(tmp) / "config" / "station.toml").write_text(
                '\ufeffdata_dir = "data"\n[upscale]\nwork_dir = "D:/w"\n', encoding="utf-8")
            old, upscale.ROOT = upscale.ROOT, Path(tmp)
            try:
                self.assertEqual(upscale.work_dir(None), Path("D:/w"))
                self.assertEqual(upscale.db_path(None), Path(tmp) / "data" / "station.db")
            finally:
                upscale.ROOT = old


class UiPaths(unittest.TestCase):
    def test_stays_inside_the_library(self):
        import upscale_ui
        app = upscale_ui.App.__new__(upscale_ui.App)
        app.library = Path("L:/lib")
        self.assertEqual(app.resolve("Show/Season 1"), Path("L:/lib/Show/Season 1"))
        with self.assertRaises(RuntimeError):
            app.resolve("../secrets")
        with self.assertRaises(RuntimeError):
            app.inside("C:/Windows/notepad.exe")
        self.assertEqual(app.inside("L:/lib/Show/a.avi"), Path("L:/lib/Show/a.avi"))


class Relink(unittest.TestCase):
    def test_relink_keeps_row(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT UNIQUE)")
        conn.executemany("INSERT INTO media(path) VALUES (?)", [("E:/a.avi",), ("E:/b.mkv",)])
        self.assertEqual(upscale.relink(conn, "E:/a.avi", "E:/a.mkv"), "")
        self.assertEqual(conn.execute("SELECT id FROM media WHERE path='E:/a.mkv'").fetchone(), (1,))
        self.assertIn("already", upscale.relink(conn, "E:/a.mkv", "E:/b.mkv"))


if __name__ == "__main__":
    unittest.main()
