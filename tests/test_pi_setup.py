"""The installer's Python half: which drives it offers, how it mounts them, and the settings file it writes."""

import contextlib
import io
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from station import pi_setup
from station.config import load_config

GB = 10 ** 9


def part(name, fstype, label, uuid, size, *mounts):
    return {"name": name, "fstype": fstype, "label": label, "uuid": uuid, "size": size, "mountpoints": list(mounts)}


CARD = {"name": "mmcblk0", "fstype": None, "uuid": None, "size": 64 * GB, "mountpoints": [], "children": [
    part("mmcblk0p1", "vfat", "bootfs", "0398-3084", GB // 2, "/boot/firmware"), part("mmcblk0p2", "ext4", "rootfs", "02f61d5e-92cb", 63 * GB, "/")]}


def usb(*parts):
    return {"name": "sda", "fstype": None, "uuid": None, "size": 2000 * GB, "mountpoints": [], "children": list(parts)}


class DrivesTest(unittest.TestCase):
    def test_offers_media_drives_and_never_the_system(self):
        found = pi_setup.drives({"blockdevices": [CARD, usb(
            part("sda1", "ntfs", "RETRO_TV", "34D02B00D02AC7C6", 1023 * GB), part("sda2", "ntfs", None, "8CCCDC7FCCDC654C", GB // 2),
            part("sda3", "swap", None, "aa", 8 * GB))]})
        self.assertEqual([(d["uuid"], d["mount"], d["mounted"]) for d in found], [("34D02B00D02AC7C6", "/mnt/retro-tv", False)])

    def test_a_pi_that_runs_from_usb(self):
        self.assertEqual(pi_setup.drives({"blockdevices": [usb(part("sda1", "ext4", "rootfs", "aa", 500 * GB, "/"), part("sda2", "ext4", "x", "bb", 500 * GB))]}), [])

    def test_same_or_strange_names(self):
        found = pi_setup.drives({"blockdevices": [usb(
            part("sda1", "exfat", "My Films; rm -rf /", "AA-1", 9 * GB), part("sda2", "exfat", "My films rm rf", "AA-2", 9 * GB),
            part("sda3", "exfat", None, "AA-3", 9 * GB), part("sda4", "ext4", "ok", "bad uuid", 9 * GB))]})
        self.assertEqual([d["mount"] for d in found], ["/mnt/my-films-rm-rf", "/mnt/my-films-rm-rf-2", "/mnt/media"])

    def test_already_mounted_stays_where_it_is(self):
        found = pi_setup.drives({"blockdevices": [usb(part("sda1", "ntfs", "RETRO_TV", "34D0", 9 * GB, "/mnt/retro"))]})
        self.assertEqual((found[0]["mount"], found[0]["mounted"]), ("/mnt/retro", True))

    def test_fstab(self):
        self.assertEqual(pi_setup.fstab_line("34D0", "ntfs", "/mnt/retro-tv", 1000, 1000),
                         "UUID=34D0 /mnt/retro-tv ntfs3 ro,nofail,noatime,x-systemd.device-timeout=20s,uid=1000,gid=1000 0 0")
        self.assertNotIn("uid=", pi_setup.fstab_line("34D0", "ext4", "/mnt/a", 1000, 1000))
        for uuid, mount in (("a b", "/mnt/a"), ("ab", "/etc"), ("ab", "/mnt/a b")):
            with self.assertRaises(ValueError):
                pi_setup.fstab_line(uuid, "ext4", mount, 1, 1)

    def test_one_tab_separated_line_per_drive(self):
        out, data = io.StringIO(), {"blockdevices": [usb(part("sda1", "ntfs", "A\tB", "34D0", 1500 * GB))]}
        with mock.patch("sys.stdin", io.StringIO(json.dumps(data))), contextlib.redirect_stdout(out):
            pi_setup.main(["drives"])
        self.assertEqual(out.getvalue(), "34D0\tntfs\t/mnt/a-b\t0\tA?B, 1.5 TB, ntfs\n")


class ConfigTest(unittest.TestCase):
    def test_the_station_accepts_every_settings_file_it_writes(self):
        for output in ("hdmi", "crt", "composite"):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "station.toml"
                path.write_text(pi_setup.config(output, 8080, ["/mnt/My \"Films\""]), encoding="utf-8")
                cfg = load_config(path)
                self.assertEqual((cfg.playout.output, cfg.web.port), (output, 8080))
                self.assertEqual(tomllib.loads(path.read_text(encoding="utf-8"))["library"]["paths"], ["/mnt/My \"Films\"", "media"])

    def test_a_wrong_output_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "station.toml"
            path.write_text('[playout]\noutput = "vga"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "playout.output"):
                load_config(path)
