"""Updates: which release is offered, what a download may contain, and putting the old version back when the new one fails."""

from __future__ import annotations

import io
import json
import sqlite3
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from station import SETUP, __version__, db, update_guard, updates
from station.config import Config

NEW = "99.1"


def archive(files: dict[str, str], prefix="retro-tv-station-99.1/") -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text in files.items():
            m = tarfile.TarInfo(prefix + name)
            m.size = len(text.encode())
            tar.addfile(m, io.BytesIO(text.encode()))
    return out.getvalue()


def release(version=NEW, setup=SETUP, requirements="fastapi\n"):
    return archive({"station/__init__.py": f'__version__ = "{version}"\nSETUP = {setup}   # note\n', "station/cli.py": "new",
                    "requirements.txt": requirements, "README.md": "new readme"})


class UpdateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "station").mkdir()
        (self.root / "station/cli.py").write_text("old")
        (self.root / "requirements.txt").write_text("fastapi\n")
        (self.root / ".venv").mkdir()
        (self.root / ".venv/which").write_text("old")
        self.cfg = Config(data_dir=self.root / "data")
        db.init_db(self.cfg.db_path)
        self.up = updates.Updater(self.cfg, self.root)
        self.ran: list[list[str]] = []

        def run(args, cwd, timeout, problem):
            self.ran.append([str(a) for a in args])
            if args[0] == "cp":
                Path(args[3]).mkdir()
                (Path(args[3]) / "which").write_text("new")
        for patch in (mock.patch.object(updates, "_run", run), mock.patch.object(updates.service, "restart"),
                      mock.patch.object(self.up, "blocked", lambda: None)):
            patch.start()
            self.addCleanup(patch.stop)

    def offer(self, tag="v" + NEW, data=None, **extra):
        answer = json.dumps({"tag_name": tag, "body": "What's new", **extra}).encode()
        patch = mock.patch.object(updates, "_get", lambda url, *a: answer if url == updates.LATEST else data or release())
        patch.start()
        self.addCleanup(patch.stop)
        self.up.check()

    def install(self):
        self.up._lock.acquire()
        self.up._install(dict(self.up.latest))

    def text(self, name):
        return (self.root / name).read_text()

    # ---- which version ----

    def test_versions(self):
        for new, old, want in (("v0.2", "0.1.9", True), ("0.10.0", "0.9", True), ("1.0.0", "1.0", False), ("0.1", "0.2", False),
                               ("v1.0-beta", "0.1", False), ("main", "0.1", False)):
            self.assertEqual(updates.is_newer(new, old), want, (new, old))

    def test_notice(self):
        self.assertIsNone(self.up.state()["available"])
        self.offer()
        self.assertEqual((self.up.state()["available"], self.up.state()["notes"]), (NEW, "What's new"))
        self.offer("v" + __version__)
        self.assertIsNone(self.up.available)

    def test_nothing_released_or_no_internet(self):
        for problem, said in ((urllib.error.HTTPError("", 404, "", None, None), False), (urllib.error.URLError("x"), True),
                              (urllib.error.HTTPError("", 403, "", None, None), True)):
            with mock.patch.object(updates, "_get", side_effect=problem):
                self.up.check()
            self.assertIsNone(self.up.available)
            self.assertEqual(bool(self.up.error), said)

    def test_only_the_version_that_was_shown(self):
        self.offer()
        with self.assertRaises(updates.UpdateError):
            self.up.install("99.0")

    def test_one_at_a_time(self):
        self.offer()
        self.up._lock.acquire()
        with self.assertRaisesRegex(updates.UpdateError, "already"):
            self.up.install(NEW)

    # ---- installing ----

    def test_installs_and_keeps_the_old_one(self):
        self.offer()
        self.install()
        self.assertIsNone(self.up.install_error)
        self.assertEqual((self.text("station/cli.py"), self.text("station.previous/cli.py"), self.text("README.md")), ("new", "old", "new readme"))
        self.assertEqual(self.text(".venv/which"), "old")       # same packages, so they're left alone
        self.assertEqual([a[3] for a in self.ran], ["check"])
        self.assertEqual(update_guard.read(self.root)["state"], "trying")
        self.assertFalse((self.root / ".update").exists())
        updates.service.restart.assert_called_once()

    def test_different_packages_get_their_own_copy(self):
        self.offer(data=release(requirements="fastapi\nnewthing\n"))
        self.install()
        self.assertEqual((self.text(".venv/which"), self.text(".venv.previous/which")), ("new", "old"))
        self.assertTrue(all("venv" in a[0] for a in self.ran[1:]))     # both pip and the test run use the copy

    def refused(self, message):
        self.install()
        self.assertRegex(self.up.install_error or "", message)
        self.assertEqual((self.text("station/cli.py"), self.up.step, update_guard.read(self.root)), ("old", None, {}))
        self.assertFalse((self.root / ".update").exists())
        updates.service.restart.assert_not_called()
        self.assertTrue(self.up._lock.acquire(blocking=False))          # it can be tried again

    def test_a_version_that_fails_its_test_changes_nothing(self):
        self.offer()
        with mock.patch.object(updates, "_run", side_effect=updates.UpdateError("didn't pass")):
            self.refused("didn't pass")

    def test_bad_downloads(self):
        for data, message in ((b"not an archive", "damaged"), (release("98.0"), "isn't the version"), (release(setup=SETUP + 1), "installer's line"),
                              (archive({"../../evil": "x"}), "expected"), (release()[:200], "damaged")):
            with self.subTest(message):
                self.offer(data=data)
                self.refused(message)
                self.up._lock.release()

    def test_a_zero_2_only_takes_a_version_that_knows_it(self):
        with mock.patch.object(updates.screen, "is_light", lambda: True):
            self.offer()
            self.refused("Zero 2")
            self.up._lock.release()
            files = {"station/__init__.py": f'__version__ = "{NEW}"\nSETUP = {SETUP}\n', "station/cli.py": "new",
                     "station/playout/screen.py": "def is_light(root):\n", "requirements.txt": "fastapi\n"}
            self.offer(data=archive(files))
            self.up.install_error = None             # install() does this; the helper goes straight to _install
            self.install()
            self.assertIsNone(self.up.install_error)
            self.assertEqual(self.text("station/cli.py"), "new")

    # ---- the trial after a restart ----

    def start(self, version_works=False):
        with mock.patch.object(update_guard.os, "execv") as execv, mock.patch.object(update_guard.threading, "Thread"):
            update_guard.on_start(self.root)
        return execv.called

    def test_old_version_comes_back_after_three_failed_starts(self):
        self.offer(data=release(requirements="newthing\n"))
        self.install()
        self.assertEqual([self.start() for _ in range(4)], [False, False, False, True])
        self.assertEqual((self.text("station/cli.py"), self.text("requirements.txt"), self.text(".venv/which")), ("old", "fastapi\n", "old"))
        self.assertFalse(list(self.root.glob("*.failed")))
        self.assertEqual(self.up.state()["last"]["state"], "failed")
        self.assertFalse(self.start())                                  # and it stays back

    def test_confirmed_version_stays(self):
        self.offer(data=release(requirements="newthing\n"))
        self.install()
        self.start()
        self.assertTrue(update_guard.confirm(self.root))
        self.assertFalse(update_guard.confirm(self.root))
        self.assertFalse(any(self.start() for _ in range(6)))
        self.assertEqual(self.text("station/cli.py"), "new")
        self.assertFalse((self.root / ".venv.previous").exists())

    def test_database_goes_back_only_if_the_new_version_changed_its_shape(self):
        def write(sql):
            conn = sqlite3.connect(self.cfg.db_path)
            conn.executescript(sql)
            conn.close()

        def tables():
            conn = sqlite3.connect(self.cfg.db_path)
            try:
                return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'since%'")}
            finally:
                conn.close()
        for sql, kept in (("CREATE TABLE since1 (a);", {"since1"}), ("CREATE TABLE since2 (a); PRAGMA user_version = 99;", {"since1"})):
            self.offer()
            self.install()
            write(sql)
            for _ in range(4):
                self.start()
            self.assertEqual(tables(), kept)
            self.up._lock.release()

    def test_a_failed_swap_is_undone(self):
        self.offer()
        (self.root / "new").mkdir()
        with self.assertRaises(OSError):
            update_guard.swap({"station": self.root / "new", "requirements.txt": self.root / "missing"}, "1", "2",
                              self.cfg.db_path, self.cfg.db_path, self.root)
        self.assertEqual((self.text("station/cli.py"), self.text("requirements.txt")), ("old", "fastapi\n"))


class BlockedTest(unittest.TestCase):
    def test_a_copy_not_set_up_by_the_installer_only_gets_the_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            up = updates.Updater(Config(data_dir=Path(tmp)), Path(tmp))
            self.assertIn("installer", up.blocked())
            (Path(tmp) / ".git").write_text("")
            self.assertIn("git pull", up.blocked())
            with self.assertRaises(updates.UpdateError):
                up.install("1")
