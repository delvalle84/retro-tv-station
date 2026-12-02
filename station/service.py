"""Restarting the whole station, when something is there to start it again."""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading

log = logging.getLogger(__name__)


def can_restart() -> bool:
    """systemd marks what it runs with INVOCATION_ID, and the installer's service starts the station again whenever it ends."""
    return sys.platform == "linux" and bool(os.environ.get("INVOCATION_ID"))


def restart(delay: float = 0) -> None:
    log.info("Restarting the station")
    last_resort = threading.Timer(delay + 20, os._exit, [0])      # in case a browser holds a connection open
    last_resort.daemon = True
    last_resort.start()
    threading.Timer(delay, os.kill, [os.getpid(), signal.SIGTERM]).start()      # an ordinary shutdown
