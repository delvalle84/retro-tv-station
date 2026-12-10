"""The playout engine: makes the screen match the schedule, continuously.

Every tick it asks "what should be on air right now, and where in the file?" and corrects the
player if reality differs. There is no playlist state to lose, so crashes and restarts land in
the right place automatically.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Callable

from station import db
from station.config import Config
from station.library.jellyfin import JellyfinError, JellyfinSource, is_remote
from station.playout import night, picture, subtitles, titlecard
from station.playout.player import Player, PlayerDied, PlayerUnavailable
from station.scheduling import signoff, timeline
from station.scheduling.blocks import prune_expired
from station.scheduling.generator import ScheduleGenerator
from station.scheduling.timeline import TimelineEntry

log = logging.getLogger(__name__)

TICK_S = 0.5
DRIFT_CHECK_EVERY_S = 5.0
SETTLE_GRACE_S = 3.0      # let a freshly loaded file start before judging it
EARLY_END_ALLOWANCE_S = 3.0
STALL_LIMIT_S = 15.0      # a stream stuck this long is given up on and covered from local files
BOARD_LINGER_S = 0.4      # the coming-up board stays until the next item has had time to appear
STREAM_RETRY_S = 30.0     # with nothing local to show, how often to see if Jellyfin is back
HORIZON_CHECK_EVERY_S = 60.0
FRAME_REFRESH_S = 15.0    # the dashboard's live frame is grabbed from the player at most this often
_UNSET = object()


def _frame_dir() -> Path:
    """Live frames are rewritten every few seconds while someone watches the dashboard: keep them in
    memory (/dev/shm on the Pi) rather than wearing the SD card."""
    shm = Path("/dev/shm")
    return shm if shm.is_dir() and os.access(shm, os.W_OK) else Path(tempfile.gettempdir())


def _entry_key(entry: TimelineEntry | None) -> object:
    """Identity of what should be on air. Not the row id alone: SQLite reuses ids after a rebuild
    deletes the newest rows, so a replaced entry can come back with the same id and new content."""
    if entry is None:
        return None
    return (entry.id, entry.media_id, entry.start, entry.in_point)


class PlayoutEngine:
    def __init__(self, cfg: Config, player: Player, jellyfin: JellyfinSource | None = None):
        self.cfg = cfg
        self.jellyfin = jellyfin or JellyfinSource(cfg)
        self._generator: ScheduleGenerator | None = None
        self._stalled_since: float | None = None
        self._waiting_for: object = None      # the streamed entry the slate is standing in for
        self._stream_retry_at = 0.0
        self._card_due: float | None = None   # when what's on air gets its title card, or the coming-up board
        self._board_up = False                # the coming-up board is covering the screen
        self._card_stop = threading.Event()   # set to take down the one showing now
        self._card_thread: threading.Thread | None = None
        self._night_cards = (True, True)      # whether this night opens and closes with a card
        self._night_key: object = None        # what's drawn now, so it's only drawn again when that changes
        self._night_source: object = _UNSET
        self.player = player
        self._stop = threading.Event()
        self._restart = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()

        self._player_ready = False
        self._current: TimelineEntry | None = None
        self._subtitle_timer: threading.Timer | None = None
        self._picture_entry: TimelineEntry | None = None   # the program the picture is corrected for
        self._current_key: object = _UNSET
        self._airing_id: int | None = None
        self._switched_at = 0.0
        self._retried = False
        self._last_drift_check = 0.0
        self._last_horizon_check = 0.0
        self._backoff = 1.0

        self._frame_lock = threading.Lock()
        self._frame: tuple[float, int] | None = None    # (monotonic time grabbed, entry id)
        self.frame_path = _frame_dir() / "retrotv-live-frame.jpg"

        self.mode = "starting"  # starting | on_air | slate | off_air (signed off for the night) | recovering | offline
        self.started_at = time.time()
        self.player_restarts = 0
        self.drift_corrections = 0
        self.last_error: dict | None = None
        self.log_lines: deque[dict] = deque(maxlen=40)

    # ---- control ------------------------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="playout", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._hide_card()
        self.player.stop()

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def request_restart(self) -> None:
        self._note("info", "Player restart requested")
        self._restart.set()

    # ---- picture adjustments ------------------------------------------------------------------

    @property
    def _picture_path(self):
        return self.cfg.data_dir / "picture.json"

    def picture_settings(self) -> dict:
        return picture.load(self._picture_path)

    def set_picture(self, update: dict) -> dict:
        """Save a (partial) change and apply it to the running player at once. No restart needed."""
        settings = self.picture_settings() | picture.clean(update)
        picture.save(self._picture_path, settings)
        if self._player_ready:
            self._apply_picture(settings)
        self._note("info", "Picture: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in picture.clean(update).items()))
        return settings

    def picture_auto_now(self) -> dict | None:
        """The automatic correction for what's on air: title, whether it's measured yet, and the amounts."""
        with self._state_lock:
            entry = self._picture_entry
        if entry is None:
            return None
        measured = entry.luma_avg is not None
        return {"title": entry.title, "measured": measured, **self._auto_for(entry)}

    def program_fill(self) -> dict | None:
        """The program on air and the screen fill chosen for it (None = the station's setting)."""
        with self._state_lock:
            entry = self._picture_entry
        if entry is None or getattr(entry, "kind", None) != "program":
            return None
        return {"title": entry.series_title or entry.title, "series": entry.series_id is not None, "fill": entry.fill}

    def set_program_fill(self, fill: float | None) -> None:
        """Remember a screen fill for the program on air (for a show, all its episodes) and apply it now."""
        fill = None if fill is None else picture.clean_fill(fill)
        with self._state_lock:
            entry = self._picture_entry
            if entry is None or entry.kind != "program":
                raise ValueError("No program is on right now")
            self._picture_entry = replace(entry, fill=fill)
        with db.session(self.cfg.db_path) as conn:
            if entry.series_id is not None:
                conn.execute("UPDATE series SET fill_screen = ? WHERE id = ?", (fill, entry.series_id))
            conn.execute("UPDATE media SET fill_screen = ? WHERE id = ?",
                         (None if entry.series_id is not None else fill, entry.media_id))
        if self._player_ready:
            self._apply_picture()

    @staticmethod
    def _auto_for(entry: TimelineEntry | None) -> dict | None:
        if entry is None:
            return None
        return picture.auto_adjust(entry.luma_lo, entry.luma_hi, entry.luma_avg, entry.height, entry.width)

    def _apply_picture(self, settings: dict | None = None) -> None:
        with self._state_lock:
            entry = self._picture_entry
        try:
            # The test card is drawn for a 4:3 screen, so it's never enlarged.
            fill = getattr(entry, "fill", None) if entry else 0.0
            settings = settings or self.picture_settings()
            if self._current is not None and self._current.kind == signoff.KIND:
                settings = settings | {"leveller": 0, "margin": 0}      # the leveller would turn a quiet tone into a loud one
            self.player.apply_picture(picture.mpv_properties(settings, self._auto_for(entry), fill, getattr(entry, "bars", None)))
        except PlayerDied:
            raise
        except Exception as e:  # a picture setting must never take the station off the air
            log.warning("Couldn't apply picture settings: %s", e)

    def live_frame(self) -> tuple[Path, int] | None:
        """A recent frame of the program on air, for the dashboard: (image path, entry id), or None
        when nothing is playing or the player can't take one. However many browsers ask, the player
        is asked at most every FRAME_REFRESH_S, and at once when the program changes."""
        with self._state_lock:
            entry = self._current if self.mode == "on_air" else None
        if entry is None or entry.is_slate:     # the coming-up board is drawn over the video, not in it
            return None
        with self._frame_lock:
            have = self._frame is not None and self._frame[1] == entry.id and self.frame_path.exists()
            if have and time.monotonic() - self._frame[0] < FRAME_REFRESH_S:
                return self.frame_path, entry.id
            tmp = self.frame_path.with_name(self.frame_path.stem + ".tmp.jpg")
            try:
                ok = self.player.snapshot(str(tmp)) and tmp.exists()
            except Exception as e:  # incl. a dead player: the playout loop notices and restarts it
                log.debug("Live frame not taken: %s", e)
                ok = False
            if ok:
                os.replace(tmp, self.frame_path)
                self._frame = (time.monotonic(), entry.id)
                return self.frame_path, entry.id
            return (self.frame_path, entry.id) if have else None

    def snapshot(self) -> dict:
        with self._state_lock:
            return {
                "mode": self.mode,
                "backend": self.player.name,
                "player_alive": self.player.is_alive(),
                "current_entry_id": self._current.id if self._current else None,
                "uptime_s": time.time() - self.started_at,
                "player_restarts": self.player_restarts,
                "drift_corrections": self.drift_corrections,
                "last_error": self.last_error,
                "log": list(self.log_lines)[::-1],
            }

    # ---- loop ---------------------------------------------------------------------------------

    def _run(self) -> None:
        conn = db.connect(self.cfg.db_path)
        generator = ScheduleGenerator(conn, self.cfg.schedule)
        self._note("info", f"Playout engine online ({self.player.name})")
        try:
            while not self._stop.is_set():
                try:
                    if self._restart.is_set() or not self._player_ready:
                        self._start_player()
                    self._tick(conn, generator)
                    self._backoff = 1.0
                except PlayerDied as e:
                    self._recover(str(e))
                except PlayerUnavailable as e:
                    self._set_mode("offline")
                    self._error(str(e))
                    self._stop.wait(15)
                except Exception as e:  # never let one bad tick take the station off the air
                    log.exception("Playout tick failed")
                    if conn.in_transaction:
                        conn.rollback()
                    self._error(f"{type(e).__name__}: {e}")
                    self._stop.wait(1)
                if conn.in_transaction:  # never hold a write lock between ticks, whatever happened
                    conn.commit()
                self._stop.wait(TICK_S)
        finally:
            self._close_airing(conn, time.time(), "aired")
            conn.close()

    def _start_player(self) -> None:
        if self._restart.is_set():
            self.player_restarts += 1
        self._restart.clear()
        self._player_ready = False
        self._board_up = False
        self.player.start()
        self._apply_picture()
        self._player_ready = True
        self._current_key = _UNSET  # force a re-tune at the correct position

    def _recover(self, reason: str) -> None:
        self._error(f"Player failure: {reason}; restarting in {self._backoff:.0f}s")
        self._set_mode("recovering")
        self._player_ready = False
        self.player_restarts += 1
        self._stop.wait(self._backoff)
        self._backoff = min(self._backoff * 2, 30.0)

    def _tick(self, conn, generator: ScheduleGenerator) -> None:
        self._generator = generator
        now = time.time()
        if now - self._last_horizon_check >= HORIZON_CHECK_EVERY_S:
            self._last_horizon_check = now
            pruned = prune_expired(conn, time.strftime("%Y-%m-%d"))
            # Always commit: sqlite3 opens a write transaction for a DELETE even when it matches
            # nothing, and an uncommitted one would lock every other writer out of the database.
            conn.commit()
            if pruned:
                self._note("info", "Removed expired one-off programming blocks")
            added = generator.ensure_horizon()
            if added:
                self._note("info", f"Schedule extended by {added} entries")

        if not self.player.is_alive():
            raise PlayerDied("player process exited")

        entry = timeline.entry_at(conn, now)
        if _entry_key(entry) != self._current_key:
            self._switch(conn, entry, now)
        elif self.mode == "on_air" and entry and not entry.is_slate:
            if self._board_up and now - self._switched_at >= BOARD_LINGER_S:
                self._board_up = False          # what comes after it has a picture by now
                self.player.overlay(None)
            if now - self._switched_at >= SETTLE_GRACE_S:
                self._supervise(conn, entry, now)
            if self._card_due is not None and now >= self._card_due and self.mode == "on_air":
                self._card_due = None
                card = self._title_card(conn, entry)
                if card:
                    self._show_card(card, titlecard.HOLD_S)
        elif entry is not None and entry.kind == signoff.KIND:
            self._night(conn, entry, now)
        elif self._waiting_for is not None and self._waiting_for == self._current_key and now >= self._stream_retry_at:
            self._switch(conn, entry, now)   # nothing local could fill in: is Jellyfin back?

    # ---- title card and coming-up board -------------------------------------------------------

    def show_card_now(self, board: bool = False) -> None:
        """Show the title card, or the coming-up board, whether or not they're turned on: to see a style on the set."""
        with self._state_lock:
            entry = self._current if self.mode == "on_air" else None
        if entry is None or entry.is_slate or not self._player_ready:
            raise ValueError("Nothing is playing right now")
        if entry.kind != "program" and not board:
            raise ValueError("Title cards show over a program, and a break is on right now")
        with db.session(self.cfg.db_path) as conn:
            card = self._board(conn, time.time()) if board else self._title_card(conn, entry)
        if card:
            self._show_card(card, titlecard.BOARD_SAMPLE_S if board else titlecard.HOLD_S)

    def _title_card(self, conn, entry: TimelineEntry) -> Callable[[float], str] | None:
        station = self.cfg.station
        return self._drawing(lambda: titlecard.describe(conn, entry, station.name, station.channel))

    def _board(self, conn, now: float) -> Callable[[float], str] | None:
        station = self.cfg.station
        return self._drawing(lambda: titlecard.coming_up(conn, now, station.name, station.channel))

    def _drawing(self, words) -> Callable[[float], str] | None:
        """The card at any stage of its fade, or None if there's nothing to say. Never an error: a card must not
        take the station off the air."""
        try:
            s, card = self.picture_settings(), words()
            if card is None:
                return None
            at = lambda fade: titlecard.draw(s["title_card_style"], card, s["white_limit"], fade)  # noqa: E731
            at(1.0)
            return at
        except Exception as e:
            log.warning("Couldn't draw the card: %s", e)
            return None

    def _show_card(self, at: Callable[[float], str], hold: float) -> None:
        self._hide_card()
        stop = self._card_stop = threading.Event()
        self._card_thread = threading.Thread(target=self._run_card, args=(at, hold, stop), name="title-card", daemon=True)
        self._card_thread.start()

    def _show_board(self, conn, entry: TimelineEntry, now: float) -> bool:
        """Fill a gap in a break with the coming-up board instead of the stand-by card. False if there's none to show."""
        if entry.end - now < titlecard.BOARD_MIN_S or not titlecard.board_turn(self.picture_settings()["coming_up"], entry.start):
            return False
        at = self._board(conn, now)
        if at is None:
            return False
        self.player.overlay(at(1.0), titlecard.W, titlecard.H)   # first, so the card underneath is never seen
        self._board_up = True
        self._slate(None)
        self._set_mode("on_air")
        self._note("info", "ON AIR: Coming up")
        return True

    def _run_card(self, at, hold: float, stop: threading.Event) -> None:
        steps, pause = titlecard.FADE_STEPS, titlecard.FADE_S / titlecard.FADE_STEPS
        try:
            for i in range(1, steps + 1):
                self.player.overlay(at(i / steps), titlecard.W, titlecard.H)
                if stop.wait(pause):
                    return
            if stop.wait(hold):
                return
            for i in range(steps - 1, 0, -1):
                self.player.overlay(at(i / steps), titlecard.W, titlecard.H)
                if stop.wait(pause):
                    return
        except Exception as e:   # incl. a dead player: the playout loop notices and restarts it
            log.debug("Title card interrupted: %s", e)
        finally:
            try:
                self.player.overlay(None)
            except Exception:
                pass

    def _hide_card(self) -> None:
        self._card_stop.set()
        if self._card_thread is not None and self._card_thread is not threading.current_thread():
            self._card_thread.join(timeout=2)
        self._card_thread = None

    def _drop_board(self) -> None:
        if self._board_up:
            self._board_up = False
            self.player.overlay(None)

    # ---- off the air --------------------------------------------------------------------------

    def _sign_off(self, conn, entry: TimelineEntry, now: float) -> None:
        # No card where a film signs the station off or on, or where the night only changed its hours.
        block = lambda sql, at: (conn.execute(sql, (at - 1, at + 1)).fetchone() or ("",))[0]  # noqa: E731
        self._night_cards = (block("SELECT block FROM schedule_entry WHERE end_ts BETWEEN ? AND ? LIMIT 1", entry.start) != signoff.BLOCK,
                             block("SELECT block FROM schedule_entry WHERE start_ts BETWEEN ? AND ? LIMIT 1", entry.end) != signoff.BLOCK
                             and signoff.back_at(entry.start, self.cfg.schedule) in (None, entry.end))
        self._night_key, self._night_source = None, _UNSET
        self._set_picture_entry(None)
        self._apply_picture()
        self._set_mode("off_air")
        self._note("info", f"OFF THE AIR until {time.strftime('%H:%M', time.localtime(entry.end))}")
        self._night(conn, entry, now)

    def _night(self, conn, entry: TimelineEntry, now: float) -> None:
        s = self.picture_settings()
        phase = night.phase(entry.start, entry.end, now, s["night_show"], *self._night_cards)
        minutes = int((now - entry.start) // 60) if phase == "pattern" else 0
        key = (phase, minutes, s["title_card_style"], s["night_pattern"], s["night_sound"], s["white_limit"])
        if key == self._night_key or self._card_showing():
            return
        self._night_key = key
        drawing = self._night_drawing(conn, entry, phase, minutes, s)
        if drawing:
            self.player.overlay(drawing, titlecard.W, titlecard.H)      # before the player changes, so nothing shows in between
            self._board_up = True
        source = night.source(phase, s["night_sound"])
        if source != self._night_source:
            self._night_source = source
            try:
                self.player.play(source, 0)
            except PlayerDied:
                raise
            except Exception as e:       # no static on this player: a dark screen will do
                log.warning("Couldn't show %s: %s", phase, e)
                self.player.show_slate("")
        if not drawing:
            self._drop_board()

    def _night_drawing(self, conn, entry: TimelineEntry, phase: str, minutes: int, s: dict, fade: float = 1.0) -> str | None:
        station = self.cfg.station
        try:
            if phase == "pattern":
                return night.draw_pattern(s["night_pattern"], station.name, station.channel, s["white_limit"], fade, minutes)
            if phase in ("goodnight", "morning"):
                back = signoff.back_at(entry.start, self.cfg.schedule) or entry.end
                first = timeline.programs_after(conn, back, limit=1)
                title = (first[0].series_title or first[0].title) if first else None
                card = night.goodnight(entry.start, back, title, station.name, station.channel) if phase == "goodnight" \
                    else night.morning(back, title, station.name, station.channel)
                return night.draw_card(s["title_card_style"], card, s["white_limit"], fade)
        except Exception as e:           # a card must not take the station down
            log.warning("Couldn't draw the %s card: %s", phase, e)
        return None

    def _card_showing(self) -> bool:
        return self._card_thread is not None and self._card_thread.is_alive()

    def show_night_now(self, what: str) -> None:
        """Show the goodnight card or the test pattern on the TV for a moment, to see it on the set."""
        if what not in ("goodnight", "pattern"):
            raise ValueError("There's nothing like that to show")
        if not self._player_ready:
            raise ValueError("The player isn't running right now")
        now, s = time.time(), self.picture_settings()
        with db.session(self.cfg.db_path) as conn:
            schedule = replace(self.cfg.schedule, sign_off=True)
            off = signoff.next_off(now, schedule) or now
            back = signoff.back_at(off, schedule) or now + 4 * 3600
            sample = TimelineEntry(id=0, start=off, end=back, kind=signoff.KIND, media_id=None, in_point=0, block=None, title="", path=None,
                                   media_duration=None, available=True)
            full = self._night_drawing(conn, sample, what, 0, s)
            if full is None:
                raise ValueError("It couldn't be drawn. Details are in the station's log.")
            frames = {i: self._night_drawing(conn, sample, what, 0, s, i / titlecard.FADE_STEPS) for i in range(1, titlecard.FADE_STEPS + 1)}
        self._night_key = None           # if it's night now, what was there is drawn again afterwards
        self._show_card(lambda fade: frames[max(1, round(fade * titlecard.FADE_STEPS))] or full, titlecard.BOARD_SAMPLE_S)

    def show_subtitles_now(self) -> None:
        """Show a made-up subtitle on the TV for a moment, so the style can be judged when nothing on air has any."""
        with self._state_lock:
            entry = self._current if self.mode == "on_air" else None
        if entry is None or entry.is_slate or not self._player_ready:
            raise ValueError("Subtitles show over a program, and nothing is playing right now")
        if self._subtitle_timer:
            self._subtitle_timer.cancel()
        if not self.player.subtitle_sample(str(subtitles.SAMPLE), True):
            raise ValueError("The player couldn't show it")
        self._subtitle_timer = threading.Timer(subtitles.SAMPLE_S, self._end_subtitle_sample)
        self._subtitle_timer.daemon = True
        self._subtitle_timer.start()

    def _end_subtitle_sample(self) -> None:
        try:
            self.player.subtitle_sample(str(subtitles.SAMPLE), False)
        except Exception as e:       # the player has gone, and the sample with it
            log.debug("Couldn't take the subtitle sample away: %s", e)

    # ---- transitions --------------------------------------------------------------------------

    def _switch(self, conn, entry: TimelineEntry | None, now: float) -> None:
        self._hide_card()
        self._card_due = None
        self._close_airing(conn, now, "aired")
        with self._state_lock:
            self._current = entry
        self._current_key = _entry_key(entry)
        self._switched_at = now
        self._retried = False
        self._stalled_since = None

        if entry is None:
            self._drop_board()
            self._slate("Nothing scheduled")
            return
        if entry.kind == signoff.KIND:
            self._sign_off(conn, entry, now)
            return
        if entry.is_slate:
            if not self._show_board(conn, entry, now):
                self._drop_board()
                self._slate(None)
            return
        if is_remote(entry.path):
            try:
                stream = self.jellyfin.stream(entry.path)
            except JellyfinError as e:
                self._stream_failed(conn, entry, now, str(e))
                return
            self._waiting_for = None
            now = time.time()   # asking took a moment; join where the clock is now
        elif not entry.available or not entry.path or not os.path.exists(entry.path):
            self._fail(conn, entry, now, "media file not found (drive disconnected?)")
            return
        else:
            stream = None

        offset = entry.offset_at(now)
        self._set_picture_entry(entry)   # before play, so the first frame already has its correction
        self._play(entry, offset, stream)
        self._set_mode("on_air")
        cur = conn.execute(
            "INSERT INTO airing (schedule_entry_id, media_id, started_at, join_offset_s, status) "
            "VALUES (?, ?, ?, ?, 'on_air')",
            (entry.id, entry.media_id, now, offset),
        )
        conn.commit()
        self._airing_id = cur.lastrowid
        joined = f" (joined {_hms(offset)} in)" if offset > 2 else ""
        self._note("info", f"ON AIR: {entry.title}{joined}")
        # Only as a program begins: after a restart halfway through, a card would be an interruption.
        if entry.kind == "program" and offset < titlecard.START_S and self.picture_settings()["title_card"]:
            self._card_due = entry.start + titlecard.START_S

    def _play(self, entry: TimelineEntry, offset: float, stream: tuple[str, dict[str, str]] | None) -> None:
        if stream:
            self.player.play(stream[0], offset, headers=stream[1])
        else:
            self.player.play(entry.path, offset)

    def _supervise(self, conn, entry: TimelineEntry, now: float) -> None:
        expected = entry.offset_at(now)
        remote = is_remote(entry.path)

        if remote and self.player.is_stalled():
            # Leave it alone while it catches up: a seek would throw away what has arrived so far.
            self._stalled_since = self._stalled_since or now
            if now - self._stalled_since >= STALL_LIMIT_S:
                self._stream_failed(conn, entry, now, "the stream from Jellyfin stopped")
            return
        self._stalled_since = None

        if self.player.is_idle():
            if entry.end - now <= EARLY_END_ALLOWANCE_S:
                return  # file ran a hair short of its probed duration; next entry is imminent
            reason = self.player.last_error() or "playback stopped unexpectedly"
            if not self._retried:
                self._retried = True
                self._note("warn", f"Playback stopped ({reason}); retrying {entry.title}")
                try:
                    stream = self.jellyfin.stream(entry.path) if remote else None
                except JellyfinError as e:
                    self._stream_failed(conn, entry, now, str(e))
                    return
                self._play(entry, expected, stream)
                self._switched_at = now
                return
            (self._stream_failed if remote else self._fail)(conn, entry, now, reason)
            return

        if now - self._last_drift_check >= DRIFT_CHECK_EVERY_S:
            self._last_drift_check = now
            self.player.ensure_playing()
            pos = self.player.position()
            if pos is not None and abs(pos - expected) > self.cfg.playout.drift_tolerance_s:
                self.player.seek(expected)
                self.drift_corrections += 1
                self._note("warn", f"Drift {pos - expected:+.1f}s corrected on {entry.title}")

    def _stream_failed(self, conn, entry: TimelineEntry, now: float, reason: str) -> None:
        """A title from Jellyfin can't be shown. Local files take over for the rest of its time; only when there
        are none does the stand-by card go up, and then the stream is tried again every so often."""
        self._stream_retry_at = now + STREAM_RETRY_S
        if self._waiting_for == self._current_key:
            return   # still waiting; it's in the log already
        covered = self._generator.cover(entry.id, now) if self._generator else 0
        if covered:
            self._record_failure(conn, entry, now, reason)
            self._note("info", f"Filling in from local files until {time.strftime('%H:%M', time.localtime(entry.end))}")
            self._current_key = _UNSET   # the next tick tunes to the replacement
        else:
            self._fail(conn, entry, now, reason)
            self._waiting_for = self._current_key

    def _fail(self, conn, entry: TimelineEntry, now: float, reason: str) -> None:
        self._record_failure(conn, entry, now, reason)
        self._drop_board()
        self._slate("Technical difficulties")

    def _record_failure(self, conn, entry: TimelineEntry, now: float, reason: str) -> None:
        self._error(f"{entry.title}: {reason}")
        if self._airing_id is not None:
            self._close_airing(conn, now, "failed", reason)
        else:
            conn.execute(
                "INSERT INTO airing (schedule_entry_id, media_id, started_at, ended_at, status, detail) "
                "VALUES (?, ?, ?, ?, 'failed', ?)",
                (entry.id, entry.media_id, now, now, reason),
            )
            conn.commit()

    def _set_picture_entry(self, entry: TimelineEntry | None) -> None:
        """Re-apply the picture for a new program (or the slate, with entry None)."""
        with self._state_lock:
            changed = self._picture_entry != entry
            self._picture_entry = entry
        if changed:
            self._apply_picture()

    def _slate(self, subtitle: str | None) -> None:
        if not self._board_up:
            self._hide_card()
        self._set_picture_entry(None)   # the test card is shown as it is
        image = self.cfg.playout.standby_image
        if image and os.path.isfile(image):
            # The test card speaks for itself: no caption. The reason is in the transmitter log.
            self.player.show_slate("", image)
        else:
            text = f"{self.cfg.station.name}  ·  CHANNEL {self.cfg.station.channel}\n\nPLEASE STAND BY"
            if subtitle:
                text += f"\n\n{subtitle.upper()}"
            self.player.show_slate(text)
        self._set_mode("slate")

    def _close_airing(self, conn, now: float, status: str, detail: str | None = None) -> None:
        if self._airing_id is None:
            return
        conn.execute(
            "UPDATE airing SET ended_at = ?, status = ?, detail = ? WHERE id = ?",
            (now, status, detail, self._airing_id),
        )
        conn.commit()
        self._airing_id = None

    # ---- bookkeeping --------------------------------------------------------------------------

    def _set_mode(self, mode: str) -> None:
        with self._state_lock:
            self.mode = mode

    def _note(self, level: str, msg: str) -> None:
        getattr(log, "warning" if level == "warn" else level)(msg)
        with self._state_lock:
            self.log_lines.append({"ts": time.time(), "level": level, "msg": msg})

    def _error(self, msg: str) -> None:
        self._note("error", msg)
        with self._state_lock:
            self.last_error = {"ts": time.time(), "msg": msg}


def _hms(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
