"""The player interface the playout engine drives, plus a simulated player for headless testing."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod


class PlayerDied(Exception):
    """The player process exited or stopped responding. The engine restarts it."""


class PlayerUnavailable(Exception):
    """The player can't be started at all (e.g. mpv not installed)."""


class Player(ABC):
    name: str = "player"

    @abstractmethod
    def start(self) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def is_alive(self) -> bool: ...

    @abstractmethod
    def play(self, path: str, start_s: float, headers: dict[str, str] | None = None) -> None:
        """Load a file and begin playback at start_s seconds. A streamed title is an address plus the
        request headers it needs."""

    @abstractmethod
    def show_slate(self, text: str, image: str | None = None) -> None:
        """Stop playback and display a stand-by card: the image (a test card) if given, else text on black.
        With an image, `text` is a short caption (may be empty)."""

    @abstractmethod
    def position(self) -> float | None:
        """Current playback position in seconds, or None if not playing."""

    @abstractmethod
    def is_idle(self) -> bool:
        """True when nothing is loaded (file ended, failed, or slate showing)."""

    @abstractmethod
    def seek(self, position_s: float) -> None: ...

    def is_stalled(self) -> bool:
        """True while a stream has run dry and is waiting for the network. Optional."""
        return False

    def ensure_playing(self) -> None:
        """Undo an accidental pause. Optional."""

    def last_error(self) -> str | None:
        """Most recent file error reported by the player, if any."""
        return None

    def apply_picture(self, properties: dict) -> None:
        """Set picture properties (saturation, sharpen, contrast...) live. Optional."""
        self.picture = dict(properties)

    def overlay(self, ass: str | None, width: int = 0, height: int = 0) -> None:
        """Draw ASS events, laid out for a width x height screen, over the video; None takes them away. Optional."""

    def subtitle_sample(self, path: str, show: bool) -> bool:
        """Put the subtitle file `path` on screen in place of the program's own subtitles, or give those back. Optional."""
        return False

    def snapshot(self, path: str) -> bool:
        """Save the video frame on screen as an image at `path` (format from its extension).
        Optional: False when the player can't, and the dashboard shows the poster still instead."""
        return False


class SimulatedPlayer(Player):
    """Pretends to play by following the clock. Lets you test scheduling and the dashboard with no video."""

    name = "simulate"

    def __init__(self) -> None:
        self._alive = False
        self._loaded: tuple[str, float, float] | None = None  # path, start offset, monotonic load time
        self.slate: tuple[str, str | None] | None = None  # last stand-by card shown (text, image)

    def start(self) -> None:
        self._alive = True

    def stop(self) -> None:
        self._alive = False
        self._loaded = None

    def is_alive(self) -> bool:
        return self._alive

    def play(self, path: str, start_s: float, headers: dict[str, str] | None = None) -> None:
        self._loaded = (path, start_s, time.monotonic())

    def show_slate(self, text: str, image: str | None = None) -> None:
        self._loaded = None
        self.slate = (text, image)

    def position(self) -> float | None:
        if not self._loaded:
            return None
        _, start, loaded_at = self._loaded
        return start + (time.monotonic() - loaded_at)

    def is_idle(self) -> bool:
        return self._loaded is None

    def seek(self, position_s: float) -> None:
        if self._loaded:
            self._loaded = (self._loaded[0], position_s, time.monotonic())
