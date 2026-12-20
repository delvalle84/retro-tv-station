"""Drive mpv over its JSON IPC (named pipe on Windows, Unix socket on the Pi).

Design notes:
  * Strictly request/response from a single thread. Windows synchronous pipe handles serialize reads
    and writes, so a background reader thread would deadlock against our writes. Async events that
    mpv emits between requests are collected while we wait for each reply.
  * A watchdog timer kills mpv if a reply takes too long. That turns a hung player into a dead one,
    which the engine already knows how to recover from.
  * Version-independent: we set the `start` property and then `loadfile`, rather than relying on
    loadfile's per-file options argument, whose position changed in mpv 0.38.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from station.config import PlayoutConfig
from station.playout import screen
from station.playout.picture import LEVELLERS, light_properties
from station.playout.player import Player, PlayerDied, PlayerUnavailable
from station.playout.titlecard import FONT_DIR

log = logging.getLogger(__name__)

COMMAND_TIMEOUT_S = 5.0
CONNECT_TIMEOUT_S = 10.0
OVERLAY_ID = 13             # the title card's own layer, apart from mpv's messages
SLATE_DURATION_MS = 24 * 3600 * 1000


def default_ipc_path() -> str:
    return r"\\.\pipe\retrotv-mpv" if os.name == "nt" else "/tmp/retrotv-mpv.sock"


WHITE_LIMIT_TEMPLATE = Path(__file__).with_name("white_limit.glsl")


def _white_limit_shader(percent: int) -> str:
    """Write white_limit.glsl with the level filled in (mpv's gpu output can't take shader
    parameters) and return its path. One file per level, so a change is always a new path to mpv."""
    path = Path(tempfile.gettempdir()) / f"retrotv-white-limit-{percent}.glsl"
    path.write_text(WHITE_LIMIT_TEMPLATE.read_text().replace("WHITE_LEVEL", f"{percent / 100:.2f}"))
    return str(path)


class MpvPlayer(Player):
    name = "mpv"

    _unknown: frozenset = frozenset()      # properties this mpv turned out not to have, such as video-crop before 0.36
    _light = False                         # a Zero 2: no shader or sharpening (see screen.is_light)
    _own_subtitle: object = False          # the program's own subtitle track, while a sample is in its place

    def __init__(self, cfg: PlayoutConfig, title: str, log_dir: Path):
        self.cfg = cfg
        self.title = title
        self.log_dir = log_dir
        self.ipc_path = cfg.ipc_path or default_ipc_path()
        self._proc: subprocess.Popen | None = None
        self._io = None
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._events: deque[dict] = deque(maxlen=100)
        self._last_file_error: str | None = None
        self._white_limit = 100   # what the running mpv has loaded; a fresh mpv has no shader
        self._leveller = 0        # likewise: a fresh mpv has no audio filter
        self._light = screen.is_light()      # also when station.toml sets the TV options by hand

    # ---- lifecycle ----------------------------------------------------------------------------

    def _executable(self) -> str:
        exe = shutil.which(self.cfg.mpv_path)
        if exe:
            gui_exe = Path(exe).with_suffix(".exe")
            if exe.lower().endswith(".com") and gui_exe.is_file():
                return str(gui_exe)  # mpv.com is a console shim; killing it would orphan mpv.exe
            return exe
        if Path(self.cfg.mpv_path).is_file():
            return self.cfg.mpv_path
        raise PlayerUnavailable(
            f"mpv not found ({self.cfg.mpv_path!r}). Install mpv, set playout.mpv_path, "
            "or run with --simulate."
        )

    def _args(self, exe: str) -> list[str]:
        args = [
            exe,
            "--idle=yes", "--force-window=yes",           # keep a window (the "screen") open between files
            f"--input-ipc-server={self.ipc_path}",
            "--input-terminal=no", "--input-default-bindings=no", "--input-vo-keyboard=no",
            "--osc=no", "--osd-bar=no", "--osd-on-seek=no",
            "--hr-seek=yes",                               # frame-accurate joins mid-program
            "--keep-open=no", "--cursor-autohide=always",
            "--hwdec=auto-safe",
            "--cscale=bilinear",                           # mpv's finer way of enlarging color takes a Pi 4 half of each HD frame's time
            "--image-display-duration=inf",
            f"--title={self.title}",
            "--osd-font-size=42", "--osd-color=#FFB238", "--osd-border-size=2",
            "--osd-align-x=center", "--osd-align-y=center",
            "--msg-level=all=warn", "--msg-color=no",
        ]
        args.append("--fullscreen" if self.cfg.fullscreen else "--geometry=960x720")  # 4:3 like the CRT
        if self.cfg.output:
            args += screen.mpv_args(self.cfg.output)
        return args + list(self.cfg.extra_args)   # last, so anything set by hand wins

    def start(self) -> None:
        exe = self._executable()
        self.stop()
        self._white_limit = 100
        self._leveller = 0
        self._unknown = frozenset()
        if os.name != "nt":
            try:
                os.unlink(self.ipc_path)
            except FileNotFoundError:
                pass

        self.log_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.log_dir / "mpv.log"
        if log_path.exists() and log_path.stat().st_size > 5_000_000:
            log_path.unlink()
        with open(log_path, "ab") as log_file:
            self._proc = subprocess.Popen(
                self._args(exe), stdin=subprocess.DEVNULL, stdout=log_file, stderr=log_file
            )

        deadline = time.monotonic() + CONNECT_TIMEOUT_S
        while True:
            if self._proc.poll() is not None:
                raise PlayerDied(f"mpv exited during startup (code {self._proc.returncode}); see {log_path}")
            try:
                self._connect()
                break
            except OSError:
                if time.monotonic() > deadline:
                    self.stop()
                    raise PlayerDied(f"could not connect to mpv IPC at {self.ipc_path}")
                time.sleep(0.1)
        log.info("mpv started (pid %s)", self._proc.pid)
        # Set here rather than as an argument: an mpv too old to know it would refuse to start.
        for prop, what in (("osd-fonts-dir", "title cards"), ("sub-fonts-dir", "subtitles")):
            if self.command("set_property", prop, str(FONT_DIR)).get("error") != "success":
                log.warning("This mpv can't load the station's own fonts; %s use the system's", what)

    def _connect(self) -> None:
        if os.name == "nt":
            self._io = open(self.ipc_path, "r+b", buffering=0)
        else:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.connect(self.ipc_path)
            self._sock = sock
            self._io = sock.makefile("rwb", buffering=0)

    def stop(self) -> None:
        for closer in (self._io, self._sock):
            try:
                if closer:
                    closer.close()
            except OSError:
                pass
        self._io = self._sock = None
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._io is not None

    # ---- IPC ----------------------------------------------------------------------------------

    def _kill_hung(self) -> None:
        log.error("mpv did not answer within %.0fs; killing it", COMMAND_TIMEOUT_S)
        if self._proc:
            self._proc.kill()

    def command(self, *args) -> dict:
        if self._io is None:
            raise PlayerDied("mpv is not connected")
        with self._lock:
            request_id = next(self._ids)
            payload = (json.dumps({"command": list(args), "request_id": request_id}) + "\n").encode()
            watchdog = threading.Timer(COMMAND_TIMEOUT_S, self._kill_hung)
            watchdog.daemon = True
            watchdog.start()
            try:
                self._io.write(payload)
                while True:
                    line = self._io.readline()
                    if not line:
                        raise PlayerDied("mpv closed the IPC connection")
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if "event" in msg:
                        self._on_event(msg)
                    elif msg.get("request_id") == request_id:
                        return msg
            except OSError as e:
                raise PlayerDied(f"mpv IPC error: {e}") from e
            finally:
                watchdog.cancel()

    def _on_event(self, msg: dict) -> None:
        self._events.append(msg)
        if msg.get("event") == "end-file" and msg.get("reason") == "error":
            self._last_file_error = msg.get("file_error") or "unknown playback error"

    def get(self, prop: str):
        reply = self.command("get_property", prop)
        return reply.get("data") if reply.get("error") == "success" else None

    def set(self, prop: str, value) -> None:
        self.command("set_property", prop, value)

    # ---- Player interface ---------------------------------------------------------------------

    def apply_picture(self, properties: dict) -> None:
        properties = light_properties(properties) if self._light else dict(properties)
        white = properties.pop("white_limit", 100)
        if white != self._white_limit:
            # Loading a shader makes mpv rebuild its render pipeline (a brief hitch), so only on change.
            reply = self.command("set_property", "glsl-shaders", [] if white >= 100 else [_white_limit_shader(white)])
            if reply.get("error") in (None, "success"):
                self._white_limit = white
            else:
                log.warning("mpv rejected the white limit shader: %s", reply.get("error"))
        leveller = properties.pop("leveller", 0)
        if leveller != self._leveller:   # only on change: swapping the filter interrupts the sound for a moment
            reply = self.command("af", "set", LEVELLERS[leveller])
            if reply.get("error") in (None, "success"):
                self._leveller = leveller
            else:
                log.warning("mpv rejected the volume leveller: %s", reply.get("error"))
        for prop, value in properties.items():
            if prop in self._unknown:
                continue
            reply = self.command("set_property", prop, value)
            if reply.get("error") not in (None, "success"):
                log.warning("mpv rejected %s=%s: %s", prop, value, reply.get("error"))
                if reply.get("error") == "property not found":
                    self._unknown |= {prop}      # said once is enough

    def overlay(self, ass: str | None, width: int = 0, height: int = 0) -> None:
        if ass is None:
            self.command("osd-overlay", OVERLAY_ID, "none", "")
        else:
            self.command("osd-overlay", OVERLAY_ID, "ass-events", ass, width, height, 10, False, False)

    def subtitle_sample(self, path: str, show: bool) -> bool:
        tracks = self.command("get_property", "track-list").get("data") or []
        mine = [t["id"] for t in tracks if t.get("type") == "sub" and t.get("external-filename") == path]
        if show:
            if mine:
                return True
            own = next((t["id"] for t in tracks if t.get("type") == "sub" and t.get("selected")), "no")
            if self.command("sub-add", path, "select").get("error") != "success":
                return False
            self._own_subtitle = own
        elif mine:       # otherwise another program has started since, and took the sample away
            for i in mine:
                self.command("sub-remove", i)
            self.set("sid", self._own_subtitle)
        return True

    def snapshot(self, path: str) -> bool:
        # "video": the decoded frame alone, without subtitles or on-screen text, at the video's size.
        reply = self.command("screenshot-to-file", path, "video")
        return reply.get("error") == "success"

    def play(self, path: str, start_s: float, headers: dict[str, str] | None = None) -> None:
        self._last_file_error = None
        # Over IPC rather than in the address or on the command line, so a key never reaches a log or `ps`.
        self.set("http-header-fields", [f"{k}: {v}" for k, v in (headers or {}).items()])
        self.set("start", f"{max(0.0, start_s):.3f}")
        reply = self.command("loadfile", path, "replace")
        if reply.get("error") != "success":
            raise RuntimeError(f"mpv refused to load file: {reply.get('error')}")
        self.set("pause", False)
        self.command("show-text", "", 1)

    def show_slate(self, text: str, image: str | None = None) -> None:
        if image:
            # Show the test card as a still (image-display-duration=inf keeps it up). Reset `start`,
            # which still holds the last program's join offset, or the image would be skipped past.
            self.set("start", "0")
            reply = self.command("loadfile", image, "replace")
            if reply.get("error") == "success":
                self.set("pause", False)
                self.set("osd-align-y", "bottom")
                self.command("show-text", text, SLATE_DURATION_MS if text else 1)
                return
            log.warning("could not show stand-by image %s: %s", image, reply.get("error"))
        self.command("stop")
        self.set("osd-align-y", "center")
        self.command("show-text", text, SLATE_DURATION_MS)

    def position(self) -> float | None:
        pos = self.get("time-pos")
        return float(pos) if isinstance(pos, (int, float)) else None

    def is_idle(self) -> bool:
        return bool(self.get("idle-active"))

    def is_stalled(self) -> bool:
        return bool(self.get("paused-for-cache")) or (self.position() is None and not self.is_idle())

    def seek(self, position_s: float) -> None:
        self.command("seek", f"{max(0.0, position_s):.3f}", "absolute+exact")

    def ensure_playing(self) -> None:
        if self.get("pause"):
            self.set("pause", False)

    def last_error(self) -> str | None:
        return self._last_file_error
