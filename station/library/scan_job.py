"""Looking for new files, one scan at a time, with progress for the dashboard, and getting a new library on the air.

A station with nothing to show has "please stand by" scheduled for days ahead. So the first time there are programs, the
schedule is made again: once as soon as there are a few, and once more at the end, when there's everything to choose from.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Callable, Iterator

from station import db
from station.config import Config
from station.library.probe import ProbeToolMissing
from station.library.scanner import ScanReport, scan_library
from station.scheduling.generator import ScheduleGenerator

if TYPE_CHECKING:
    from station.library.jellyfin import JellyfinSource

log = logging.getLogger(__name__)

ENOUGH_TO_START = 10         # programs


class ScanBusy(Exception):
    """A scan is already running."""


def has_programs(conn) -> bool:
    return conn.execute("SELECT 1 FROM media WHERE kind = 'program' AND available = 1 AND duration_s > 0 LIMIT 1").fetchone() is not None


class LibraryScan:
    def __init__(self, cfg: Config, jellyfin: JellyfinSource | None = None):
        self.cfg, self.jellyfin = cfg, jellyfin
        self.on_added: Callable[[int], int | None] = lambda added: None      # told how many files are new; returns notes being written
        self._busy = threading.Lock()
        self.running = False
        self.read = 0                # new or changed files read so far
        self.error: str | None = None
        self.finished: float | None = None

    def state(self) -> dict:
        return {"running": self.running, "read": self.read, "error": self.error, "finished": self.finished}

    @contextmanager
    def paused(self) -> Iterator[None]:
        """Keep scans out while files are renamed, so none is seen as gone. Raises ScanBusy if one is running."""
        if not self._busy.acquire(blocking=False):
            raise ScanBusy("The station is looking for new files. Try again in a moment.")
        try:
            yield
        finally:
            self._busy.release()

    def start(self) -> None:
        """Scan in the background. Raises ScanBusy if one is running."""
        self._begin()
        threading.Thread(target=self._background, name="library-scan", daemon=True).start()

    def run(self) -> dict:
        """Scan now and wait for it. Raises ScanBusy, or ProbeToolMissing."""
        self._begin()
        return self._finish()

    def _begin(self) -> None:
        if not self._busy.acquire(blocking=False):
            raise ScanBusy("The station is already looking for new files")
        self.running, self.read, self.error = True, 0, None

    def _background(self) -> None:
        try:
            self._finish()
        except ProbeToolMissing:
            pass                     # in self.error
        except Exception:
            log.exception("Library scan")

    def _finish(self) -> dict:
        try:
            return self._scan()
        except ProbeToolMissing as e:
            self.error = str(e)
            raise
        except Exception:
            self.error = "Looking for files failed. Details are in the station's log."
            raise
        finally:
            self.running, self.finished = False, time.time()
            self._busy.release()

    def _scan(self) -> dict:
        from station.library import jellyfin as jf

        with db.session(self.cfg.db_path) as conn:
            new_library = not has_programs(conn)
        on_air = False

        def progress(_path: str) -> None:
            nonlocal on_air
            self.read += 1
            if new_library and not on_air and self.read % 5 == 0:
                with db.session(self.cfg.db_path) as other:
                    n = other.execute("SELECT COUNT(*) FROM media WHERE kind = 'program' AND available = 1 AND duration_s > 0").fetchone()[0]
                    if n >= ENOUGH_TO_START:
                        on_air = ScheduleGenerator(other, self.cfg.schedule).replace_stand_by() > 0

        with db.session(self.cfg.db_path) as conn:
            report: ScanReport = scan_library(conn, self.cfg.library.paths, self.cfg.library.ffprobe_path, on_progress=progress)
        summary, errors = report.summary(), report.errors[:20]
        if self.jellyfin is not None and self.jellyfin.connected:   # no database connection open: the server may be slow or off
            try:
                summary += "; " + jf.summary(self.jellyfin.sync())
            except jf.JellyfinError as e:
                summary += f"; Jellyfin: {e}"
                errors.append(f"Jellyfin: {e}")
        with db.session(self.cfg.db_path) as conn:
            generator = ScheduleGenerator(conn, self.cfg.schedule)
            if on_air:               # it was scheduled from the first few; what's on now stays
                added = generator.rebuild()
            else:
                added = generator.replace_stand_by() or generator.ensure_horizon()
        counts = {"added": report.added, "updated": report.updated, "unchanged": report.unchanged,
                  "missing": report.marked_missing, "failed": report.failed, "unreachable": report.roots_missing}
        return {"summary": summary, "counts": counts, "scheduled": added, "errors": errors, "writing_notes_for": self.on_added(report.added) if report.added else None}
