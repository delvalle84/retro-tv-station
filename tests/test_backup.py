"""Backups: everything comes back, also on a station whose drive has another name, and a bad file changes nothing."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from station import backup, db, settings
from station.api.app import create_app
from station.backup import BackupError
from station.config import load_config


class BackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        # Only this test's folders are ever searched for the films.
        patch = mock.patch.object(backup.folders, "places", lambda: [self.base / "drives"])
        patch.start()
        self.addCleanup(patch.stop)
        self.old = self.station("old", "retro")

    def station(self, name, drive, films=("a/One.mkv", "a/Two.mkv", "b/Three.mkv")):
        root = self.base / "drives" / drive
        for f in films:
            (root / f).parent.mkdir(parents=True, exist_ok=True)
            (root / f).write_bytes(b"x")
        toml = self.base / name / "station.toml"
        toml.parent.mkdir()
        toml.write_text(f'data_dir = "{(self.base / name / "data").as_posix()}"\n[library]\npaths = ["{root.as_posix()}"]\n', encoding="utf-8")
        cfg = load_config(toml)
        db.init_db(cfg.db_path)
        with db.session(cfg.db_path) as conn:
            for f in films:
                conn.execute("INSERT INTO media (path, root, title, kind, duration_s, added_at, last_seen_at) VALUES (?, ?, ?, 'program', 1500, 1, 1)",
                             (str(root / f), str(root), Path(f).stem))
        return cfg

    def fill(self, cfg):
        settings.update(cfg, {"station": {"name": "WRTV"}})
        (cfg.data_dir / "picture.json").write_text('{"contrast": 7}')
        (cfg.data_dir / "ai.json").write_text('{"api_key": "SECRET"}')
        with db.session(cfg.db_path) as conn:
            conn.execute("INSERT INTO block_template (name, start_min, end_min) VALUES ('Cartoons', 420, 660)")
            conn.execute("INSERT INTO collection (name) VALUES ('Monsters')")
            conn.execute("INSERT INTO collection_item SELECT 1, id FROM media WHERE title = 'One'")

    def rows(self, cfg, sql):
        with db.session(cfg.db_path) as conn:
            return [tuple(r) for r in conn.execute(sql)]

    def copy_to(self, src, dst):
        backup.create(src, backup.folder(dst) / backup.UPLOADED)

    def restore(self, cfg, name=backup.UPLOADED):
        backup.request(cfg, name)
        ok = backup.apply_pending(cfg)
        self.assertFalse(backup.apply_pending(cfg))      # only ever once
        return load_config(cfg.path) if ok else None

    def test_undo_a_mistake_on_the_same_station(self):
        self.fill(self.old)
        saved = backup.keep_copy(self.old, "auto").name
        settings.update(self.old, {"station": {"name": "Oops"}})
        (self.old.data_dir / "picture.json").unlink()
        with db.session(self.old.db_path) as conn:
            conn.execute("DELETE FROM block_template")
        cfg = self.restore(self.old, saved)
        self.assertEqual(cfg.station.name, "WRTV")
        self.assertEqual(cfg.library.paths, self.old.library.paths)
        self.assertEqual(self.rows(cfg, "SELECT name FROM block_template"), [("Cartoons",)])
        self.assertEqual(json.loads((cfg.data_dir / "picture.json").read_text()), {"contrast": 7})
        self.assertIn("SECRET", (cfg.data_dir / "ai.json").read_text())      # this station's own key stays
        self.assertTrue(backup.result(cfg)["ok"])
        # And the restore can be undone too.
        before = next(c["name"] for c in backup.copies(cfg) if c["kind"] == "before-restore")
        self.assertEqual(self.restore(cfg, before).station.name, "Oops")

    def test_new_card_where_the_drive_has_another_name(self):
        self.fill(self.old)
        new = self.station("new", "my-films")
        (self.base / "drives/retro").rename(self.base / "gone")
        self.copy_to(self.old, new)
        s = backup.summary(new, backup.UPLOADED)
        self.assertEqual((s["station"], s["titles"], s["blocks"], s["collections"], s["missing"]), ("WRTV", 3, 1, 1, []))
        cfg = self.restore(new)
        films = self.base / "drives/my-films"
        self.assertEqual(cfg.library.paths, [films])
        self.assertEqual(self.rows(cfg, "SELECT m.path, m.root FROM collection_item c JOIN media m ON m.id = c.media_id"),
                         [(str(films / "a/One.mkv").replace("/", str(Path("/"))[-1]), str(films))])
        self.assertFalse((cfg.data_dir / "ai.json").exists())

    def test_films_that_arent_there(self):
        self.fill(self.old)
        new = self.station("new", "other", films=("Else.mkv",))
        now = time.time()
        with db.session(self.old.db_path) as conn:
            conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) VALUES (?, ?, 1, 'program', 'x')", (now - 60, now + 900))
        self.copy_to(self.old, new)
        (self.base / "drives/retro").rename(self.base / "gone")
        self.assertEqual(backup.summary(new, backup.UPLOADED)["missing"], [str(self.base / "drives/retro")])
        cfg = self.restore(new)
        self.assertEqual(cfg.library.paths, new.library.paths)           # what this station already had
        self.assertEqual(self.rows(cfg, "SELECT COUNT(*) FROM media WHERE available = 1"), [(0,)])
        self.assertEqual(self.rows(cfg, "SELECT COUNT(*) FROM schedule_entry WHERE media_id = 1"), [(0,)])
        self.assertEqual(len(backup.result(cfg)["missing"]), 1)

    def test_an_unplugged_drive_keeps_its_folder(self):
        self.fill(self.old)
        name = backup.keep_copy(self.old, "auto").name
        (self.base / "drives/retro").rename(self.base / "gone")
        self.assertEqual(self.restore(self.old, name).library.paths, self.old.library.paths)

    def test_from_windows_to_a_pi(self):
        self.assertEqual(backup._relative("E:\\Films\\a\\One.mkv", "E:\\"), ("Films", "a", "One.mkv"))
        self.assertEqual(backup._relative("/mnt/retro/a.mkv", "/mnt/retro"), ("a.mkv",))
        self.assertIsNone(backup._relative("/mnt/retro2/a.mkv", "/mnt/retro"))

    def test_an_old_backup_doesnt_start_a_meeting(self):
        (self.old.data_dir / "meetings.json").write_text('{"hour": 5, "last_run": 100}')
        name = backup.keep_copy(self.old, "auto").name
        (self.old.data_dir / "meetings.json").write_text('{"hour": 4, "last_run": 900}')
        self.restore(self.old, name)
        self.assertEqual(json.loads((self.old.data_dir / "meetings.json").read_text()), {"hour": 5, "last_run": 900})

    def test_no_keys_inside(self):
        self.fill(self.old)
        (self.old.data_dir / "jellyfin.json").write_text('{"api_key": "SECRET"}')
        p = self.base / "b.zip"
        backup.create(self.old, p)
        with zipfile.ZipFile(p) as z:
            self.assertEqual(set(z.namelist()), {"manifest.json", "station.db", "picture.json"})
            self.assertFalse(any(b"SECRET" in z.read(n) for n in z.namelist()))

    def test_bad_files_change_nothing(self):
        self.fill(self.old)
        good = self.base / "good.zip"
        backup.create(self.old, good)
        with zipfile.ZipFile(good) as z:
            parts = {n: z.read(n) for n in z.namelist()}

        def database(sql):
            p = self.base / "edit.db"
            p.write_bytes(parts["station.db"])
            conn = sqlite3.connect(p)
            conn.executescript(sql)
            conn.close()
            return {"station.db": p.read_bytes()}

        manifest = json.loads(parts["manifest.json"])
        backup.folder(self.old).mkdir()
        for change, message in (
                ({"station.db": b"junk" * 2000}, "damaged"), ({"station.db": None}, "damaged"), ({"picture.json": b"[]"}, "damaged"),
                ({"manifest.json": json.dumps(manifest | {"app": "else"}).encode()}, "damaged"),
                ({"manifest.json": json.dumps(manifest | {"settings": {"web": {"port": 1}}}).encode()}, "damaged"),
                ({"manifest.json": json.dumps(manifest | {"format": 99}).encode()}, "newer version"),
                (database("PRAGMA user_version = 99;"), "newer version"),
                (database("CREATE TRIGGER t AFTER UPDATE ON media BEGIN DELETE FROM media; END;"), "damaged"),
                (database("UPDATE media SET path = 'http://192.168.1.1/x' WHERE id = 1;"), "damaged"),
                (database("UPDATE media SET path = '/mnt/../etc/x' WHERE id = 1;"), "damaged")):
            with zipfile.ZipFile(backup.folder(self.old) / backup.UPLOADED, "w") as z:
                for n, data in (parts | change).items():
                    if data is not None:
                        z.writestr(n, data)
            with self.subTest(change=str(change)[:80]), self.assertRaisesRegex(BackupError, message):
                backup.request(self.old, backup.UPLOADED)
            self.assertFalse(backup._pending(self.old).exists())

    def test_a_pending_file_that_went_bad_is_dropped(self):
        self.fill(self.old)
        backup._pending(self.old).write_bytes(b"cut off")
        self.assertFalse(backup.apply_pending(self.old))
        self.assertFalse(backup._pending(self.old).exists())
        self.assertEqual((backup.result(self.old)["ok"], self.rows(self.old, "SELECT COUNT(*) FROM block_template")), (False, [(1,)]))

    def test_a_week_of_daily_copies(self):
        daily = backup.Daily(self.old)
        self.assertTrue(daily.make_if_due())
        self.assertFalse(daily.make_if_due())
        for i in range(10):
            with mock.patch.object(backup.time, "strftime", return_value=f"202601{i + 10}-000000"):
                backup.keep_copy(self.old, "auto")
        self.assertEqual(len(backup.copies(self.old)), 7)
        self.assertFalse([p for p in backup.folder(self.old).iterdir() if p.name.startswith(".")])

    def test_dashboard_round_trip(self):
        self.fill(self.old)
        with TestClient(create_app(self.old)) as web:
            r = web.get("/api/backup")
            self.assertIn("wrtv-backup-", r.headers["content-disposition"])
            self.assertEqual(web.post("/api/backups/upload", content=r.content).status_code, 415)
            s = web.post("/api/backups/upload", content=r.content, headers={"Content-Type": "application/zip"}).json()
            self.assertEqual((s["station"], s["blocks"]), ("WRTV", 1))
            bad = web.post("/api/backups/upload", content=io.BytesIO(b"nope").read(), headers={"Content-Type": "application/zip"})
            self.assertEqual(bad.status_code, 422)
            web.post("/api/backups/upload", content=r.content, headers={"Content-Type": "application/zip"})
            self.assertEqual(web.post("/api/backups/restore", json={"name": "../station.db"}).status_code, 422)
            with mock.patch("station.api.backup_routes.service") as service:
                service.can_restart.return_value = True
                self.assertEqual(web.post("/api/backups/restore", json={"name": s["name"]}).json(), {"restarting": True})
                service.restart.assert_called_once()
        self.assertTrue(backup._pending(self.old).exists())
