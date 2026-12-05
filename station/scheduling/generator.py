"""Deterministic schedule generator.

Turns the media catalog into a contiguous, non-overlapping list of schedule entries:

    [program][commercials...][stand-by slate?][station ID] | [program]...
                                                           ^ slot boundary (:00 / :30)

Rules (in priority order):
  * Locked entries (manual overrides) are fixed points; everything else is planned around them.
  * Programs start on slot boundaries.
  * During a programming block, programs come from the block's sources (collections, series, tags,
    years). Programs that finish inside the block are preferred.
  * Sequential series air in episode order, one "unit" competing with standalone programs. Very short
    episodes (7-minute cartoons) stack back to back to fill the slot, leaving a normal break.
  * Items inside their repeat cooldown, on hold ("don't repeat for 30 days") or disabled are skipped.
    If everything is cooling down, the least-recently aired rotate in.
  * Breaks: a short (if the gap is long), then commercials, then a station ID landing exactly on the
    boundary. Whatever can't be filled becomes a slate entry.
  * Every entry records a human-readable reason. The AI director (M3) will write the same field.
  * The RNG is seeded from the start time, so the same library and history yield the same schedule.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable, Sequence

from station.config import ScheduleConfig
from station.library import duplicates
from station.scheduling import signoff
from station.scheduling.blocks import BlockTemplate, active_block, load_blocks
from station.scheduling.clock import EPSILON, daypart, floor_to_slot, is_on_boundary, next_boundary

log = logging.getLogger(__name__)

LONG_GAP_S = 300  # breaks at least this long try to fit a short or a small program first
MIN_BREAK_S = 240  # short episodes stack back to back while this much break remains before the boundary
_write_lock = threading.RLock()  # the engine and the API can both write the schedule


class ScheduleConflict(ValueError):
    pass


@dataclass(frozen=True)
class Candidate:
    id: int
    kind: str
    title: str
    duration: float
    series_id: int | None = None
    season: int | None = None
    episode: int | None = None
    year: int | None = None
    tags: frozenset[str] = frozenset()
    collections: frozenset[int] = frozenset()
    hold_until: float | None = None

    def held_at(self, t: float) -> bool:
        return self.hold_until is not None and self.hold_until > t

    @property
    def episode_label(self) -> str:
        if self.episode is None:
            return ""
        return f"S{self.season or 1:02d}E{self.episode:02d}"


@dataclass(frozen=True)
class PlannedEntry:
    start: float
    end: float
    media_id: int | None
    kind: str
    block: str
    reason: str = ""
    in_point: float = 0.0        # where in the file it starts


@dataclass
class _Context:
    """Everything one planning run needs, loaded once."""
    library: list[Candidate]
    programs: list[Candidate]
    blocks: list[BlockTemplate]
    sequential_series: dict[int, list[Candidate]]  # series_id -> episodes in order
    series_names: dict[int, str]
    collection_names: dict[int, str]
    last: dict[int, float]                        # media_id -> last aired/scheduled
    locked: list[tuple[float, float]] = field(default_factory=list)
    sign_off: list[Candidate] = field(default_factory=list)      # films for signing off and on
    sign_on: list[Candidate] = field(default_factory=list)

    def series_last(self, sid: int) -> float:
        return max((self.last.get(e.id, -math.inf) for e in self.sequential_series.get(sid, [])), default=-math.inf)


class ScheduleGenerator:
    def __init__(self, conn: sqlite3.Connection, cfg: ScheduleConfig, clock: Callable[[], float] = time.time):
        self.conn = conn
        self.cfg = cfg
        self.clock = clock

    # ---- public API ---------------------------------------------------------------------------

    def coverage_end(self) -> float | None:
        """End of the generated (unlocked) schedule. Locked entries ahead of it are planned around."""
        return self.conn.execute("SELECT MAX(end_ts) FROM schedule_entry WHERE locked = 0").fetchone()[0]

    def ensure_horizon(self) -> int:
        """Keep the schedule filled to `horizon_hours` ahead. Cheap no-op when already covered."""
        target = self.clock() + self.cfg.horizon_hours * 3600
        end = self.coverage_end()
        if end is not None and end >= target - 3600:
            return 0
        return self.extend(target)

    def extend(self, until: float) -> int:
        with _write_lock:
            now = self.clock()
            end = self.coverage_end()
            slot_start = floor_to_slot(now, self.cfg.slot_s)
            # If the station was off past the end of its schedule, restart at the current slot,
            # so a viewer still tunes into something "already in progress".
            start = end if end is not None and end >= slot_start else slot_start
            if start >= until:
                return 0
            entries = self.plan(start, until)
            self._insert(entries)
            log.info("Scheduled %d entries through %s", len(entries),
                     time.strftime("%a %H:%M", time.localtime(until)))
            return len(entries)

    def regenerate_from(self, ts: float) -> int:
        """Throw away every unlocked entry starting at or after ts and rebuild to the horizon."""
        with _write_lock:
            self.conn.execute("DELETE FROM schedule_entry WHERE start_ts >= ? AND locked = 0", (ts,))
            self.conn.commit()
            return self.extend(self.clock() + self.cfg.horizon_hours * 3600)

    def replace_stand_by(self) -> int:
        """When there are programs to show but only "please stand by" ahead, as after the first films are added, schedule
        them from the current half hour on, so the first one is on at once. Returns how many entries were added."""
        with _write_lock:
            now = self.clock()
            ready = self.conn.execute("SELECT 1 FROM media WHERE kind = 'program' AND available = 1 AND enabled = 1 AND duration_s > 0 LIMIT 1").fetchone()
            ahead = {r[0] for r in self.conn.execute("SELECT DISTINCT kind FROM schedule_entry WHERE end_ts > ?", (now,))}
            if not ready or "slate" not in ahead or "program" in ahead:
                return 0
            self.conn.execute("DELETE FROM schedule_entry WHERE locked = 0 AND end_ts > ?", (floor_to_slot(now, self.cfg.slot_s),))
            self.conn.commit()
            return self.extend(now + self.cfg.horizon_hours * 3600)

    def rebuild(self) -> int:
        """Plan everything after the current program again. Off-air time isn't a program: it's planned again from now."""
        with _write_lock:
            now = self.clock()
            row = self.conn.execute("SELECT id, kind, end_ts FROM schedule_entry WHERE start_ts <= ? AND end_ts > ? ORDER BY start_ts DESC LIMIT 1",
                                    (now, now)).fetchone()
            if row is None:
                return self.regenerate_from(now)
            if row["kind"] != signoff.KIND:
                return self.regenerate_from(row["end_ts"])
            if signoff.back_at(now, self.cfg) == row["end_ts"]:
                return self.regenerate_from(row["end_ts"])       # the same night: leave it as it is
            self.conn.execute("UPDATE schedule_entry SET end_ts = ? WHERE id = ?", (now, row["id"]))
            return self.regenerate_from(now)

    def place_override(self, media_id: int, start: float, reason: str = "Manual override",
                       source: str = "manual") -> int:
        """Schedule media at an exact time as a locked entry and re-plan around it. Returns the entry id."""
        with _write_lock:
            now = self.clock()
            row = self.conn.execute("SELECT duration_s, title FROM media WHERE id = ?", (media_id,)).fetchone()
            if not row or not row["duration_s"]:
                raise ScheduleConflict("That media item has no known duration")
            start = max(start, now)
            end = start + row["duration_s"]
            displaced = None
            # Something put in by hand that's on air right now gives way to this one, which also takes over the
            # programming it had pushed out: removing the new one goes back to the normal schedule.
            on_now = self.conn.execute("SELECT id, start_ts, displaced FROM schedule_entry WHERE locked = 1 AND start_ts <= ? AND end_ts > ?",
                                       (start, start)).fetchone() if start - now < 1 else None
            if on_now:
                displaced = json.loads(on_now["displaced"]) if on_now["displaced"] else None
                if start - on_now["start_ts"] < 1:
                    self.conn.execute("DELETE FROM schedule_entry WHERE id = ?", (on_now["id"],))
                else:
                    self.conn.execute("UPDATE schedule_entry SET end_ts = ?, displaced = NULL WHERE id = ?", (start, on_now["id"]))
            clash = self.conn.execute(
                "SELECT e.start_ts, COALESCE(m.title, 'a program') AS title FROM schedule_entry e LEFT JOIN media m ON m.id = e.media_id "
                "WHERE e.locked = 1 AND e.start_ts < ? AND e.end_ts > ? ORDER BY e.start_ts LIMIT 1", (end, start)
            ).fetchone()
            if clash:
                self.conn.rollback()
                at = time.strftime("%H:%M", time.localtime(clash["start_ts"]))
                raise ScheduleConflict(f"That would run into {clash['title']} at {at}, which was also put in by hand. "
                                       "Remove that one from the Guide first")

            containing = self.conn.execute(
                "SELECT id, start_ts FROM schedule_entry WHERE locked = 0 AND start_ts <= ? AND end_ts > ?",
                (start, start),
            ).fetchone()
            cut = start
            if containing and containing["start_ts"] > now:
                cut = containing["start_ts"]  # future: re-plan that slot so the lead-in fits
            if displaced is None:
                displaced = [dict(r) for r in self.conn.execute(
                    "SELECT id, start_ts, end_ts, media_id, kind, in_point_s, block, batch_id, reason FROM schedule_entry "
                    "WHERE locked = 0 AND (start_ts >= ? OR id = ?) ORDER BY start_ts", (cut, containing["id"] if containing else -1))]
            if containing and containing["start_ts"] <= now:
                # On air now: cut it short at the override's start.
                self.conn.execute("UPDATE schedule_entry SET end_ts = ? WHERE id = ?", (start, containing["id"]))
                self.conn.execute("DELETE FROM schedule_entry WHERE id = ? AND end_ts - start_ts < 0.25",
                                  (containing["id"],))
            self.conn.execute("DELETE FROM schedule_entry WHERE locked = 0 AND start_ts >= ?", (cut,))
            entry_id = self.conn.execute(
                "INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, block, batch_id, locked, source, reason, displaced) "
                "SELECT ?, ?, id, kind, ?, ?, 1, ?, ?, ? FROM media WHERE id = ?",
                (start, end, "Director's Pick" if source == "director" else "Manual Override", source, source,
                 reason, json.dumps(displaced), media_id),
            ).lastrowid
            self.conn.commit()
            self.extend(self.clock() + self.cfg.horizon_hours * 3600)
            return entry_id

    def cover(self, entry_id: int, now: float, usable: Callable[[str], bool] = os.path.isdir) -> int:
        """A streamed program can't play: fill the rest of its time from local files, leaving everything after
        it where it was. Returns how many entries were added; 0 (and no change) when there's nothing local to show.
        `usable` says whether a library folder is there, so an unplugged drive isn't chosen."""
        with _write_lock:
            row = self.conn.execute("SELECT start_ts, end_ts, media_id, block, in_point_s FROM schedule_entry WHERE id = ?", (entry_id,)).fetchone()
            if row is None or row["end_ts"] - now < 1:
                return 0
            end = row["end_ts"]
            roots = {r[0] for r in self.conn.execute(
                "SELECT DISTINCT root FROM media WHERE path NOT LIKE 'jellyfin://%' AND available = 1") if usable(r[0])}
            local = {r["id"] for r in self.conn.execute(
                "SELECT id, root FROM media WHERE path NOT LIKE 'jellyfin://%'") if r["root"] in roots}
            ctx = self._load_context(now, every_copy=True)
            ctx.library = [c for c in ctx.library if c.id in local]
            ctx.programs = [c for c in ctx.programs if c.id in local]
            rng = random.Random(f"cover:{int(now)}")
            out: list[PlannedEntry] = []
            t = now
            at = row["in_point_s"] + now - row["start_ts"]        # the station may have the same title itself: carry on with that
            twins = {i for i, remote in duplicates.pairs(duplicates.load(self.conn)).items() if row["media_id"] in remote}
            twin = next((c for c in ctx.programs if c.id in twins and c.duration - at > 30), None)
            if twin:
                t = min(end, now + twin.duration - at)
                out.append(PlannedEntry(now, t, twin.id, twin.kind, row["block"], "Jellyfin can't be reached, so this is the station's own copy", at))
                ctx.last[twin.id] = now
            while (picked := self._choose_program(t, ctx, rng, room=end - t)) is not None:
                program, label, reason = picked
                out.append(PlannedEntry(t, t + program.duration, program.id, program.kind, label,
                                        f"Filling in while Jellyfin can't be reached. {reason}"))
                ctx.last[program.id] = t
                t += program.duration
            if end - t > EPSILON:
                out += self._fill_break(t, end, ctx, rng)
            if not any(e.media_id for e in out):
                return 0
            if now - row["start_ts"] < 10:   # it never got going
                self.conn.execute("DELETE FROM schedule_entry WHERE id = ?", (entry_id,))
            else:
                self.conn.execute("UPDATE schedule_entry SET end_ts = ? WHERE id = ?", (now, entry_id))
            self._insert(out)
            return len(out)

    def remove_entry(self, entry_id: int) -> int:
        """Delete an entry and re-plan from where it started. An override puts back what it pushed out, at the times it had,
        so the station returns to its normal programming (joining whatever would be on by now)."""
        with _write_lock:
            row = self.conn.execute("SELECT start_ts, displaced FROM schedule_entry WHERE id = ?", (entry_id,)).fetchone()
            if not row:
                raise ScheduleConflict("No such schedule entry")
            self.conn.execute("DELETE FROM schedule_entry WHERE id = ?", (entry_id,))
            if not row["displaced"]:
                self.conn.commit()
                return self.regenerate_from(row["start_ts"])
            now, old = self.clock(), json.loads(row["displaced"])
            ids = [e["id"] for e in old]
            self.conn.execute(f"DELETE FROM schedule_entry WHERE locked = 0 AND (start_ts >= ? OR id IN ({','.join('?' * len(ids)) or 'NULL'}))",
                              (row["start_ts"], *ids))
            fixed = [(r[0], r[1]) for r in self.conn.execute("SELECT start_ts, end_ts FROM schedule_entry WHERE locked = 1 AND end_ts > ?", (now,))]
            back = []
            for e in old:                       # up to the first one that something else put in by hand has taken the place of
                if e["end_ts"] <= now:
                    continue
                if any(s < e["end_ts"] - EPSILON and f > e["start_ts"] + EPSILON for s, f in fixed):
                    break
                back.append(e)
            self.conn.executemany(
                "INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, in_point_s, block, batch_id, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(e["start_ts"], e["end_ts"], e["media_id"], e["kind"], e["in_point_s"], e["block"], e["batch_id"], e["reason"]) for e in back])
            self.conn.commit()
            return len(back) + self.extend(now + self.cfg.horizon_hours * 3600)

    def set_locked(self, entry_id: int, locked: bool) -> None:
        with _write_lock:
            self.conn.execute("UPDATE schedule_entry SET locked = ? WHERE id = ?", (int(locked), entry_id))
            self.conn.commit()

    def plan(self, start: float, until: float) -> list[PlannedEntry]:
        slot = self.cfg.slot_s
        rng = random.Random(f"retrotv:{int(start)}")
        ctx = self._load_context(start)
        out: list[PlannedEntry] = []
        t = start

        while t < until - EPSILON:
            nxt_locked = next(((s, e) for s, e in ctx.locked if e > t + EPSILON), None)
            if nxt_locked and t >= nxt_locked[0] - EPSILON:
                t = max(t, nxt_locked[1])  # step over the fixed entry
                continue
            limit = nxt_locked[0] if nxt_locked else math.inf

            back = signoff.back_at(t, self.cfg)
            if back is not None:
                out += self._off_air(t, min(back, limit), back, resumed=bool(out) and out[-1].kind == signoff.KIND, ctx=ctx, rng=rng)
                t = min(back, limit)
                continue

            if not is_on_boundary(t, slot):
                boundary = min(next_boundary(t, slot), limit)
                out += self._fill_break(t, boundary, ctx, rng)
                t = boundary
                continue

            picked = self._choose_program(t, ctx, rng, room=limit - t)
            if picked is None:
                end = min(t + slot, limit)
                out += self._fill_break(t, end, ctx, rng)
                t = end
                continue

            program, label, reason = picked
            out.append(PlannedEntry(t, t + program.duration, program.id, program.kind, label, reason))
            ctx.last[program.id] = t
            t += program.duration
            t = self._stack_short_episodes(program, t, min(next_boundary(t - EPSILON, slot), limit), label, ctx, out)

        return out

    def _off_air(self, start: float, end: float, back: float, resumed: bool, ctx: _Context, rng: random.Random) -> list[PlannedEntry]:
        """The night: a sign-off film if there is one, the off-air time itself, and a sign-on film. `end` comes before `back`
        when something was put in by hand; then the night goes on after it, without signing off again."""
        fits = lambda films: [c for c in films if c.duration <= min(signoff.MAX_FILM_S, (end - start) / 4) and not c.held_at(start)]  # noqa: E731
        first = None if resumed else self._pick(fits(ctx.sign_off), start, ctx.last, 0, rng)
        last = self._pick(fits(ctx.sign_on), start, ctx.last, 0, rng) if end == back else None
        a, b = start + (first.duration if first else 0), end - (last.duration if last else 0)
        out = [PlannedEntry(a, b, None, signoff.KIND, signoff.BLOCK, "The broadcast day is over")]
        if first:
            out.insert(0, PlannedEntry(start, a, first.id, first.kind, signoff.BLOCK, "Signing off"))
            ctx.last[first.id] = start
        if last:
            out.append(PlannedEntry(b, end, last.id, last.kind, signoff.BLOCK, "Signing on"))
            ctx.last[last.id] = b
        return out

    def _stack_short_episodes(self, first: Candidate, t: float, boundary: float, label: str,
                              ctx: _Context, out: list[PlannedEntry]) -> float:
        """A series with very short episodes (a 7-minute cartoon) airs several back to back, the way
        such shows were packaged, instead of one episode and a long run of ads. Episodes keep their
        order and at least MIN_BREAK_S is left for the break before the next slot."""
        if first.series_id not in ctx.sequential_series:
            return t
        n = 1
        episode_ids = {e.id for e in ctx.sequential_series[first.series_id]}
        while True:
            nxt = self._next_episode(first.series_id, t, ctx, allowed=episode_ids)
            if nxt is None or nxt.id == first.id or t + nxt.duration > boundary - MIN_BREAK_S + EPSILON:
                return t
            n += 1
            name = ctx.series_names.get(first.series_id, "series")
            out.append(PlannedEntry(t, t + nxt.duration, nxt.id, nxt.kind, label,
                                    f"{label}: {name} ({nxt.episode_label}), short episodes air back to back ({n} in this slot)"))
            ctx.last[nxt.id] = t
            t += nxt.duration

    # ---- program selection --------------------------------------------------------------------

    def _choose_program(self, t: float, ctx: _Context, rng: random.Random, room: float):
        """Pick the program for a slot. Returns (candidate, block label, reason) or None."""
        found = active_block(ctx.blocks, t)
        notes: list[str] = []
        if found:
            block, block_end = found
            label = block.name
            pool = [c for c in ctx.programs if self._matches(c, block)]
            source = f"from {block.filters.describe({'collection': ctx.collection_names, 'series': ctx.series_names})}"
            if not [c for c in pool if not c.held_at(t)]:
                pool, source = ctx.programs, "general rotation"
                notes.append("nothing eligible in this block")
        else:
            block, block_end, label = None, math.inf, daypart(t)
            pool, source = ctx.programs, "general rotation"

        # Build pickable units: standalone programs, and one unit per sequential series.
        units: list[tuple[str, Candidate, float]] = []  # (description, item to air, last aired)
        seen_series: set[int] = set()
        for c in pool:
            if c.series_id in ctx.sequential_series:
                if c.series_id in seen_series:
                    continue
                seen_series.add(c.series_id)
                ep = self._next_episode(c.series_id, t, ctx, allowed={p.id for p in pool})
                if ep:
                    units.append(("series", ep, ctx.series_last(c.series_id)))
            elif not c.held_at(t):
                units.append(("program", c, ctx.last.get(c.id, -math.inf)))

        units = [u for u in units if u[1].duration <= room + EPSILON]
        if not units:
            return None
        # Prefer programs that finish inside the block, and before the station signs off (half a slot of grace).
        off = signoff.next_off(t, self.cfg)
        cut = "the block ended"
        if off is not None and off < block_end:
            block_end, cut = off, "signing off"
        if block_end != math.inf:
            fits = [u for u in units if t + u[1].duration <= block_end + self.cfg.slot_s / 2]
            if not fits:
                # Nothing fits before the block ends: run over as little as possible, so a 2-hour film
                # at 05:30 doesn't eat the first two hours of the 06:00 block.
                shortest = min(u[1].duration for u in units)
                fits = [u for u in units if u[1].duration <= shortest + self.cfg.slot_s / 2]
                notes.append(f"nothing fit before {cut}; shortest picked")
            units = fits

        def cooldown(u):
            if u[0] == "series":
                # A block that asks for a series is asking for a marathon: no spacing between episodes.
                return 0 if block is not None else self.cfg.series_cooldown_hours * 3600
            return self.cfg.program_cooldown_hours * 3600

        rested = [u for u in units if t - u[2] >= cooldown(u)]
        if rested:
            kind, item, _ = rng.choice(rested)
        else:
            oldest = sorted(units, key=lambda u: u[2])
            kind, item, _ = rng.choice(oldest[: max(1, len(oldest) // 2)])
            notes.append("everything eligible aired recently; least-recent picked")

        if kind == "series":
            what = f"next episode of {ctx.series_names.get(item.series_id, 'series')} ({item.episode_label})"
        else:
            what = source
        reason = f"{label}: {what}" + (f" ({'; '.join(notes)})" if notes else "")
        return item, label, reason

    @staticmethod
    def _matches(c: Candidate, block: BlockTemplate) -> bool:
        f = block.filters
        if f.year_min and (c.year is None or c.year < f.year_min):
            return False
        if f.year_max and (c.year is None or c.year > f.year_max):
            return False
        if not f.has_sources:
            return True
        return bool(
            (f.collections and c.collections.intersection(f.collections))
            or (f.series and c.series_id in f.series)
            or (f.tags and c.tags.intersection(f.tags))
        )

    @staticmethod
    def _next_episode(sid: int, t: float, ctx: _Context, allowed: set[int]) -> Candidate | None:
        episodes = ctx.sequential_series.get(sid, [])
        if not episodes:
            return None
        aired = [(ctx.last.get(e.id, -math.inf), i) for i, e in enumerate(episodes)]
        last_ts, last_idx = max(aired)
        start = 0 if last_ts == -math.inf else last_idx + 1
        for k in range(len(episodes)):
            ep = episodes[(start + k) % len(episodes)]
            if ep.id in allowed and not ep.held_at(t):
                return ep
        return None

    # ---- breaks -------------------------------------------------------------------------------

    def _fill_break(self, start: float, end: float, ctx: _Context, rng: random.Random) -> list[PlannedEntry]:
        filler_cd = self.cfg.filler_cooldown_minutes * 60
        program_cd = self.cfg.program_cooldown_hours * 3600
        found = active_block(ctx.blocks, start)
        block = found[0].name if found else daypart(start)
        library = [c for c in ctx.library if not c.held_at(start)]
        entries: list[PlannedEntry] = []
        t, remaining = start, end - start
        boundary_label = datetime.fromtimestamp(end).strftime(":%M")

        # 1. Reserve a station ID to land exactly on the boundary.
        ident = self._pick([c for c in library if c.kind == "bumper" and c.duration <= remaining],
                           t, ctx.last, filler_cd, rng)
        if ident:
            remaining -= ident.duration

        def place(c: Candidate, reason: str) -> None:
            nonlocal t, remaining
            entries.append(PlannedEntry(t, t + c.duration, c.id, c.kind, block, reason))
            ctx.last[c.id] = t
            t += c.duration
            remaining -= c.duration

        # 2. Long gap: try a short (or a small standalone program) first.
        while remaining >= LONG_GAP_S:
            shorts = [c for c in library if c.kind == "short" and c.duration <= remaining]
            smalls = [c for c in library if c.kind == "program" and c.duration <= remaining
                      and c.series_id not in ctx.sequential_series  # never break episode order
                      and (not found or self._matches(c, found[0]))]  # stay on-theme inside a block
            pick = self._pick(shorts, t, ctx.last, filler_cd, rng, strict=True) \
                or self._pick(smalls, t, ctx.last, program_cd, rng, strict=True)
            if not pick:
                break
            place(pick, "Fills a long break")

        # 3. Commercials (and shorts) until nothing else fits. No item twice in one break.
        used: set[int] = set()
        while remaining > EPSILON:
            pool = [c for c in library if c.kind in ("commercial", "short")
                    and c.duration <= remaining and c.id not in used]
            pick = self._pick(pool, t, ctx.last, filler_cd, rng)
            if not pick:
                break
            used.add(pick.id)
            place(pick, "Commercial break" if pick.kind == "commercial" else "Short subject between programs")

        # 4. Dead air -> "please stand by" slate, then the station ID on the boundary.
        if remaining > EPSILON:
            entries.append(PlannedEntry(t, t + remaining, None, "slate", block, "Unfilled break time"))
            t += remaining
        if ident:
            entries.append(PlannedEntry(t, end, ident.id, ident.kind, block, f"Station identification before {boundary_label}"))
            ctx.last[ident.id] = t
        if entries:  # pin the final edge exactly, absorbing float error
            e = entries[-1]
            entries[-1] = PlannedEntry(e.start, end, e.media_id, e.kind, e.block, e.reason)
        return entries

    @staticmethod
    def _pick(pool: Sequence[Candidate], t: float, last: dict[int, float], cooldown: float,
              rng: random.Random, strict: bool = False) -> Candidate | None:
        """Random choice among items outside their cooldown; otherwise the least-recently used.

        strict=True returns None instead of falling back to items still in cooldown.
        """
        if not pool:
            return None
        rested = [c for c in pool if t - last.get(c.id, -math.inf) >= cooldown]
        if rested:
            return rng.choice(rested)
        if strict:
            return None
        oldest = sorted(pool, key=lambda c: last.get(c.id, -math.inf))
        return rng.choice(oldest[: max(1, len(oldest) // 2)])  # older half, so small pools don't loop in order

    # ---- loading ------------------------------------------------------------------------------

    def _load_context(self, start: float, every_copy: bool = False) -> _Context:
        memberships: dict[int, set[int]] = {}
        for r in self.conn.execute("SELECT collection_id, media_id FROM collection_item"):
            memberships.setdefault(r[1], set()).add(r[0])

        library: list[Candidate] = []
        signing: dict[str, list[Candidate]] = {"off": [], "on": []}
        for r in self.conn.execute(
            "SELECT id, path, kind, title, duration_s, series_id, season, episode, year, tags, hold_until FROM media "
            "WHERE available = 1 AND enabled = 1 AND duration_s IS NOT NULL AND duration_s > 1 ORDER BY id"
        ):
            try:
                tags = frozenset(str(x).lower() for x in json.loads(r["tags"] or "[]"))
            except ValueError:
                tags = frozenset()
            (signing.get(signoff.role(r["path"]) or "", library)).append(Candidate(
                id=r["id"], kind=r["kind"], title=r["title"], duration=r["duration_s"], series_id=r["series_id"],
                season=r["season"], episode=r["episode"], year=r["year"], tags=tags,
                collections=frozenset(memberships.get(r["id"], ())), hold_until=r["hold_until"],
            ))
        last = self._last_aired()
        if self.cfg.duplicates != "both" and not every_copy:
            library = self._one_of_each(library, last)
        programs = [c for c in library if c.kind == "program"]

        series_rows = self.conn.execute("SELECT id, title, order_mode FROM series").fetchall()
        sequential_ids = {r["id"] for r in series_rows if r["order_mode"] == "sequential"}
        sequential: dict[int, list[Candidate]] = {}
        for c in programs:
            if c.series_id in sequential_ids:
                sequential.setdefault(c.series_id, []).append(c)
        for eps in sequential.values():
            eps.sort(key=lambda c: (c.season or 0, c.episode if c.episode is not None else 10**6, c.title))

        locked = [(r[0], r[1]) for r in self.conn.execute(
            "SELECT start_ts, end_ts FROM schedule_entry WHERE locked = 1 AND end_ts > ? ORDER BY start_ts", (start,))]

        return _Context(
            library=library, programs=programs, blocks=load_blocks(self.conn),
            sequential_series=sequential, series_names={r["id"]: r["title"] for r in series_rows},
            collection_names={r[0]: r[1] for r in self.conn.execute("SELECT id, name FROM collection")},
            last=last, locked=locked, sign_off=signing["off"], sign_on=signing["on"],
        )

    def _one_of_each(self, library: list[Candidate], last: dict[int, float]) -> list[Candidate]:
        """Leave out the copy that isn't wanted of every title that's both on the drive and in Jellyfin. The one that stays
        takes over the other's collections, tags, hold and air history, so blocks keep finding it."""
        by_id = {c.id: c for c in library}
        drop: set[int] = set()
        for local, remote in duplicates.pairs(duplicates.load(self.conn)).items():
            copies = [i for i in (local, *remote) if i in by_id]
            keep = [i for i in copies if (i != local) == (self.cfg.duplicates == "jellyfin")]
            if not keep or len(copies) < 2:
                continue
            others = [by_id[i] for i in copies]
            aired = max((last[i] for i in copies if i in last), default=None)
            by_id[keep[0]] = replace(by_id[keep[0]], tags=frozenset().union(*(c.tags for c in others)),
                                     collections=frozenset().union(*(c.collections for c in others)),
                                     hold_until=max((c.hold_until for c in others if c.hold_until), default=None))
            if aired is not None:
                last[keep[0]] = aired
            drop.update(i for i in copies if i != keep[0])
        return [by_id[c.id] for c in library if c.id not in drop]

    def _last_aired(self) -> dict[int, float]:
        rows = self.conn.execute(
            """
            SELECT media_id, MAX(ts) FROM (
                SELECT media_id, started_at AS ts FROM airing
                UNION ALL
                SELECT media_id, start_ts AS ts FROM schedule_entry
            ) WHERE media_id IS NOT NULL GROUP BY media_id
            """
        )
        return {r[0]: r[1] for r in rows}

    def _insert(self, entries: list[PlannedEntry]) -> None:
        batch = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        self.conn.executemany(
            "INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, block, batch_id, reason, in_point_s) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(e.start, e.end, e.media_id, e.kind, e.block, batch, e.reason, e.in_point) for e in entries],
        )
        self.conn.commit()
