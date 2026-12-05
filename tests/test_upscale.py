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
    return upscale.Source(width=w, height=h, sar=sar, fps="30000/1001", interlaced=False, duration=60.0,
                          audio=list(audio), subs=list(subs))


class SizesAndPaths(unittest.TestCase):
    def test_square_pixel_480(self):
        self.assertEqual(upscale.output_size(source(320, 240), 480), (640, 480))
        # Anamorphic DVD frame (720x480, 4:3 display) comes out square-pixel 4:3.
        self.assertEqual(upscale.output_size(source(720, 480, Fraction(8, 9)), 480), (640, 480))
        self.assertEqual(upscale.output_size(source(640, 336), 480), (914, 480))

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
