"""Looks for new releases on GitHub once a day, and installs one when asked to on the dashboard.

Only the latest official release of this project can be installed: the dashboard has no login, so nothing about where
the code comes from can be chosen there. A new version is downloaded, gets its own copy of the Python packages if it needs
different ones, and has to run against a copy of the database before it replaces anything. update_guard.py then
swaps it in and, if it still doesn't come up, puts the old one back.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

from station import SETUP, __version__, update_guard
from station.config import PROJECT_ROOT, Config

log = logging.getLogger(__name__)

REPO = "delvalle84/retro-tv-station"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD = f"https://codeload.github.com/{REPO}/tar.gz/refs/tags/"
CHECK_EVERY_S = 24 * 3600
FIRST_CHECK_S = 120              # after starting, so going on air comes first
MAX_DOWNLOAD = 100_000_000
NEEDS_FREE = 600_000_000         # room for the download, a second set of Python packages and a copy of the database
CONFIRM_AFTER_S = 30             # how long the dashboard has to keep answering before an update counts as working
EXTRAS = ("docs", "tools", "deploy", "README.md", "LICENSE", "install.sh", "config/station.example.toml")


class UpdateError(Exception):
    """A message for the user."""


def parse_version(v: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"v?(\d{1,5}(?:\.\d{1,5}){1,3})", v.strip())
    if not m:
        return None
    numbers = [int(x) for x in m[1].split(".")]
    while numbers[-1] == 0 and len(numbers) > 1:
        numbers.pop()             # 1.2.0 is 1.2
    return tuple(numbers)


def is_newer(v: str, than: str = __version__) -> bool:
    a, b = parse_version(v), parse_version(than)
    return a is not None and b is not None and a > b


def _get(url: str, limit: int, accept: str = "*/*") -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "retro-tv-station", "Accept": accept})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise UpdateError("The download is larger than expected")
    return data


def unpack(archive: Path, into: Path) -> None:
    """Plain files and folders only, and only inside `into`. GitHub puts everything in one folder, which is dropped."""
    with tarfile.open(archive) as tar:
        for m in tar:
            parts = PurePosixPath(m.name).parts[1:]
            if not m.isfile() or not parts:
                continue
            if ".." in parts or any("\\" in p or ":" in p for p in parts):
                raise UpdateError("The download isn't what was expected")
            target = into.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(m) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _constant(src: Path, name: str) -> str | None:
    m = re.search(rf'^{name} = "?([^"\n#]+?)"?\s*(?:#.*)?$', (src / "station/__init__.py").read_text(encoding="utf-8"), re.M)
    return m[1] if m else None


def _run(args: list, cwd: Path, timeout: float, problem: str) -> None:
    """Run a long job out of the way of the player. INVOCATION_ID would make a trial run think it's the real service."""
    env = {k: v for k, v in os.environ.items() if k not in ("INVOCATION_ID", "PYTHONPATH")}
    nice = [] if os.name == "nt" else ["nice", "-n", "19"]
    try:
        r = subprocess.run([*nice, *map(str, args)], cwd=cwd, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    except subprocess.TimeoutExpired:
        raise UpdateError(f"{problem} (it took too long)") from None
    if r.returncode:
        log.error("%s:\n%s", problem, r.stdout[-4000:])
        raise UpdateError(problem)


def _copy_db(src: Path, dst: Path) -> None:
    dst.unlink(missing_ok=True)
    a, b = sqlite3.connect(src), sqlite3.connect(dst)
    try:
        a.backup(b)               # a whole copy, even while the station is writing
    finally:
        a.close()
        b.close()


class Updater:
    def __init__(self, cfg: Config, root: Path = PROJECT_ROOT):
        self.cfg, self.root = cfg, root
        self.latest: dict | None = None        # {"version", "notes", "url", "published"}, also when it isn't newer
        self.checked: float | None = None
        self.error: str | None = None
        self.step: str | None = None           # what an install is doing now
        self.install_error: str | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # ---- looking ----

    def start(self) -> None:
        threading.Thread(target=self._confirm, name="update-confirm", daemon=True).start()
        if self.cfg.updates.check:
            threading.Thread(target=self._watch, name="updates", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _watch(self) -> None:
        wait = FIRST_CHECK_S
        while not self._stop.wait(wait):
            self.check()
            wait = CHECK_EVERY_S

    def check(self) -> None:
        self.checked = time.time()
        try:
            d = json.loads(_get(LATEST, 1_000_000, "application/vnd.github+json"))
            tag = str(d["tag_name"])
            self.latest = {"version": tag.lstrip("v"), "tag": tag, "notes": str(d.get("body") or "")[:5000].replace("\r", ""),
                           "url": f"https://github.com/{REPO}/releases", "published": d.get("published_at")} if parse_version(tag) else None
            self.error = None
        except urllib.error.HTTPError as e:
            if e.code == 404:                   # nothing released yet
                self.latest, self.error = None, None
            else:
                self.error = "GitHub is busy. Try again later." if e.code in (403, 429) else f"GitHub answered with an error ({e.code})."
        except (OSError, ValueError, KeyError, UpdateError):
            self.error = "Couldn't reach GitHub. Is the station online?"

    @property
    def available(self) -> str | None:
        return self.latest["version"] if self.latest and is_newer(self.latest["version"]) else None

    def blocked(self) -> str | None:
        """Why this copy can't update itself, or None."""
        if (self.root / ".git").exists():
            return "This copy came from git. Update it with: git pull"
        if sys.platform != "linux" or not os.environ.get("INVOCATION_ID"):
            return "This copy wasn't set up by the Raspberry Pi installer, so update it the way you installed it."
        if not os.access(self.root, os.W_OK) or Path(sys.prefix).resolve() != (self.root / ".venv").resolve():
            return "The station can't change its own files. Run the installer's line again instead."
        return None

    def state(self) -> dict:
        last = update_guard.read(self.root)
        new = self.available
        return {
            "version": __version__, "available": new, "notes": self.latest["notes"] if new else None, "url": self.latest["url"] if new else None,
            "checked": self.checked, "error": self.error, "blocked": self.blocked(), "step": self.step, "install_error": self.install_error,
            "last": {k: last.get(k) for k in ("state", "from", "to", "at")} if last else None,
        }

    # ---- installing ----

    def install(self, version: str) -> None:
        """Start installing in the background. `version` is what the person saw when they said yes."""
        problem = self.blocked()
        if problem:
            raise UpdateError(problem)
        if not self.available or version != self.available:
            raise UpdateError("That isn't the latest version any more. Check for updates again.")
        if not self._lock.acquire(blocking=False):
            raise UpdateError("An update is already being installed")
        self.step, self.install_error = "Starting", None
        threading.Thread(target=self._install, args=(dict(self.latest),), name="update-install", daemon=True).start()

    def _install(self, release: dict) -> None:
        try:
            self._replace(release)
            self.step = "Restarting"
            self._restart()               # the lock stays taken: this process is done
            return
        except UpdateError as e:
            self.install_error = str(e)
        except urllib.error.URLError:
            self.install_error = "The download failed. Is the station online?"
        except Exception:                 # whatever it is, the station keeps broadcasting with the version it has
            log.exception("Update to %s failed", release["version"])
            self.install_error = "Something went wrong. Details are in the station's log."
        log.error("Update to %s not installed: %s", release["version"], self.install_error)
        self.step = None
        shutil.rmtree(self.root / ".update", ignore_errors=True)
        self._lock.release()

    def _replace(self, release: dict) -> None:
        version, work = release["version"], self.root / ".update"
        log.info("Installing version %s", version)
        shutil.rmtree(work, ignore_errors=True)
        if shutil.disk_usage(self.root).free < NEEDS_FREE:
            raise UpdateError("There isn't enough free space on the SD card")
        src = work / "src"
        src.mkdir(parents=True)

        self.step = "Downloading"
        (work / "new.tar.gz").write_bytes(_get(DOWNLOAD + release["tag"], MAX_DOWNLOAD))
        try:
            unpack(work / "new.tar.gz", src)
            if not is_newer(_constant(src, "__version__") or "") or parse_version(_constant(src, "__version__")) != parse_version(version):
                raise UpdateError("The download isn't the version it says it is")
            if int(_constant(src, "SETUP") or 0) > SETUP:
                raise UpdateError("This version also changes the Pi itself. Install it by running the installer's line again on the Pi.")
        except (OSError, tarfile.TarError, EOFError):
            raise UpdateError("The download is damaged. Try again.") from None

        new = {"station": src / "station", "requirements.txt": src / "requirements.txt"}
        python = Path(sys.executable)
        if (src / "requirements.txt").read_text().split() != (self.root / "requirements.txt").read_text().split():
            self.step = "Getting Python packages"
            venv = work / "venv"
            _run(["cp", "-a", self.root / ".venv", venv], self.root, 600, "Couldn't copy the Python packages")
            python = venv / "bin" / "python"
            _run([python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", src / "requirements.txt"], src, 1800,
                 "Couldn't install the Python packages it needs")
            new[".venv"] = venv

        self.step = "Trying it out"
        trial = work / "trial"
        trial.mkdir()
        _copy_db(self.cfg.db_path, trial / "station.db")
        _run([python, "-m", "station", *(["--config", self.cfg.path] if self.cfg.path else []), "check", "--data", trial], src, 600,
             "The new version didn't pass its test on this station, so nothing was changed")

        self.step = "Installing"
        backup = self.cfg.data_dir / "station-before-update.db"
        _copy_db(self.cfg.db_path, backup)
        update_guard.swap(new, __version__, version, self.cfg.db_path, backup, self.root)
        for name in EXTRAS:               # not needed to run, so not worth failing for
            try:
                if (src / name).is_dir():
                    shutil.copytree(src / name, self.root / name, dirs_exist_ok=True)
                elif (src / name).is_file():
                    shutil.copyfile(src / name, self.root / name)
            except OSError as e:
                log.warning("Couldn't update %s: %s", name, e)
        shutil.rmtree(work, ignore_errors=True)

    def _restart(self) -> None:
        log.info("Restarting into the new version")
        threading.Timer(20, os._exit, [0]).start()      # in case a browser holds a connection open
        os.kill(os.getpid(), signal.SIGTERM)            # an ordinary shutdown; systemd starts the station again

    # ---- after a restart ----

    def _confirm(self) -> None:
        """Tell the guard this version works, once the dashboard has answered twice, half a minute apart."""
        if update_guard.read(self.root).get("state") != "trying":
            return
        host = self.cfg.web.host if self.cfg.web.host not in ("0.0.0.0", "::") else "127.0.0.1"
        url, good = f"http://{f'[{host}]' if ':' in host else host}:{self.cfg.web.port}/api/status", 0
        while good < 2 and not self._stop.wait(CONFIRM_AFTER_S if good else 2):
            try:
                good = good + 1 if json.loads(_get(url, 10_000_000)).get("station") else 0
            except (OSError, ValueError, UpdateError):
                good = 0
        if good >= 2 and update_guard.confirm(self.root):
            log.info("Version %s is working", __version__)
