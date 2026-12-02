"""The Settings folder picker: lists folders, never files, and can't leave the allowed places."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from station.library import folders


class BrowseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.root, self.outside = base / "drive", base / "private"
        for p in (self.root / "Movies" / "Horror", self.root / "ads", self.root / ".hidden",
                  self.root / "$RECYCLE.BIN", self.root / "System Volume Information", self.outside):
            p.mkdir(parents=True)
        for name in ("The Blob (1958).mp4", "The Fly (1958).MKV", "notes.txt", ".partial.mp4"):
            (self.root / "Movies" / name).write_bytes(b"x")
        patcher = mock.patch.object(folders, "places", lambda: [self.root])
        patcher.start()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patcher.stop)

    def test_starts_at_the_places(self):
        got = folders.browse(None)
        self.assertEqual([f["path"] for f in got["folders"]], [str(self.root)])
        self.assertIsNone(got["parent"])

    def test_lists_folders_without_system_ones(self):
        got = folders.browse(str(self.root))
        self.assertEqual([f["name"] for f in got["folders"]], ["ads", "Movies"])
        self.assertIsNone(got["parent"])   # back to the list of places, not above it

    def test_counts_videos_but_never_names_files(self):
        got = folders.browse(str(self.root / "Movies"))
        self.assertEqual([f["name"] for f in got["folders"]], ["Horror"])
        self.assertEqual((got["videos"], got["parent"]), (2, str(self.root)))
        self.assertNotIn("Blob", str(got))

    def test_cannot_leave_the_allowed_places(self):
        for path in (self.outside, self.root / ".." / "private", self.root.parent, "relative"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "can't be opened"):
                folders.browse(str(path))

    def test_missing_folder_is_a_clear_error(self):
        with self.assertRaisesRegex(ValueError, "drive connected"):
            folders.browse(str(self.root / "gone"))


if __name__ == "__main__":
    unittest.main()
