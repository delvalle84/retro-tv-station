"""mpv's options on a Raspberry Pi, worked out from made-up /sys and /proc folders."""

import tempfile
import unittest
from pathlib import Path

from station.config import PlayoutConfig
from station.playout import screen
from station.playout.mpv import MpvPlayer

CONVERTER = "1920x1080\n1280x720\n720x480\n720x480\n640x480\n"


class ScreenTest(unittest.TestCase):
    def pi(self, model, outputs, sound=()):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "proc/device-tree").mkdir(parents=True)
        (root / "proc/device-tree/model").write_bytes(model.encode() + b"\0")
        (root / "sys/class/drm/card0").mkdir(parents=True)
        for name, (status, modes) in outputs.items():
            d = root / "sys/class/drm" / name
            d.mkdir()
            (d / "status").write_text(status + "\n")
            (d / "modes").write_text(modes)
        for card in sound:
            (root / "proc/asound" / card).mkdir(parents=True)
        return root

    def test_pi_4_through_a_converter(self):
        root = self.pi("Raspberry Pi 4 Model B Rev 1.5",
                       {"card1-HDMI-A-1": ("connected", CONVERTER), "card1-HDMI-A-2": ("disconnected", ""), "card1-Writeback-1": ("unknown", "")},
                       ("Headphones", "vc4hdmi0", "vc4hdmi1"))
        self.assertEqual(screen.mpv_args("crt", root), [
            "--vo=gpu", "--gpu-context=drm", "--monitoraspect=4:3", "--hwdec=v4l2m2m-copy", "--drm-device=/dev/dri/card1",
            "--drm-connector=HDMI-A-1", "--drm-mode=720x480@60", "--audio-device=alsa/hdmi:CARD=vc4hdmi0,DEV=0"])

    def test_pi_5_second_port(self):
        root = self.pi("Raspberry Pi 5 Model B Rev 1.0",
                       {"card2-HDMI-A-1": ("disconnected", ""), "card2-HDMI-A-2": ("connected", CONVERTER)}, ("vc4hdmi0", "vc4hdmi1"))
        args = screen.mpv_args("crt", root)
        for a in ("--hwdec=no", "--drm-device=/dev/dri/card2", "--drm-connector=HDMI-A-2", "--audio-device=alsa/hdmi:CARD=vc4hdmi1,DEV=0"):
            self.assertIn(a, args)

    def test_flat_screen_is_never_driven_at_4k(self):
        outputs = {"card1-HDMI-A-1": ("connected", "3840x2160\n1920x1080\n1280x720\n")}
        for model, mode in (("Raspberry Pi 4 Model B Rev 1.5", "1280x720"), ("Raspberry Pi 5 Model B Rev 1.0", "1920x1080")):
            args = screen.mpv_args("hdmi", self.pi(model, outputs))
            self.assertIn(f"--drm-mode={mode}", args)
            self.assertNotIn("--monitoraspect=4:3", args)

    def test_a_mode_the_screen_lacks_is_never_asked_for(self):
        root = self.pi("Raspberry Pi 4 Model B Rev 1.5", {"card1-HDMI-A-1": ("connected", "1024x768\n")})
        self.assertFalse([a for a in screen.mpv_args("crt", root) if "drm-mode" in a or "audio-device" in a])

    def test_composite_keeps_the_kernels_mode_and_uses_the_jack(self):
        root = self.pi("Raspberry Pi 4 Model B Rev 1.5", {"card1-Composite-1": ("unknown", "720x480i\n720x576i\n")}, ("Headphones",))
        args = screen.mpv_args("composite", root)
        for a in ("--monitoraspect=4:3", "--drm-connector=Composite-1", "--audio-device=alsa/plughw:CARD=Headphones,DEV=0"):
            self.assertIn(a, args)
        self.assertFalse([a for a in args if "drm-mode" in a])

    def test_generations(self):
        for model, gen in (("Raspberry Pi 400 Rev 1.0", 4), ("Raspberry Pi 500 Rev 1.0", 5), ("Raspberry Pi Compute Module 5 Rev 1.0", 5),
                           ("Raspberry Pi 3 Model B Rev 1.2", None), ("Some PC", None)):
            self.assertEqual(screen.pi_generation(self.pi(model, {})), gen, model)

    def test_nothing_found_still_gives_usable_options(self):
        self.assertIn("--gpu-context=drm", screen.mpv_args("crt", self.pi("Raspberry Pi 5 Model B Rev 1.0", {})))

    def test_options_set_by_hand_come_last_and_no_output_means_none(self):
        player = MpvPlayer.__new__(MpvPlayer)
        player.ipc_path, player.title = "x", "x"
        player.cfg = PlayoutConfig(output="crt", extra_args=["--drm-mode=720x576@50"])
        self.assertEqual(player._args("mpv")[-1], "--drm-mode=720x576@50")
        self.assertIn("--gpu-context=drm", player._args("mpv"))
        player.cfg = PlayoutConfig()
        self.assertNotIn("--gpu-context=drm", player._args("mpv"))
