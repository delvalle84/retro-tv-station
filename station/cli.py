"""Command line entry point: `python -m station <command>`."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import time
from pathlib import Path

from station import db
from station.config import Config, load_config

log = logging.getLogger("station")


def setup_logging(cfg: Config, verbose: bool = False) -> None:
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    file = logging.handlers.RotatingFileHandler(
        cfg.log_dir / "station.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    file.setFormatter(fmt)
    root = logging.getLogger()
    root.handlers[:] = [console, file]
    root.setLevel(logging.DEBUG if verbose else logging.INFO)


def _fmt_time(ts: float) -> str:
    return time.strftime("%a %H:%M:%S", time.localtime(ts))


def _hms(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def cmd_scan(cfg: Config, args) -> int:
    from station.library.probe import ProbeToolMissing
    from station.library.scanner import scan_library

    with db.session(cfg.db_path) as conn:
        try:
            report = scan_library(conn, cfg.library.paths, cfg.library.ffprobe_path,
                                  on_progress=lambda p: print(f"  probing {p}"))
        except ProbeToolMissing as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    print(report.summary())
    for err in report.errors[:20]:
        print(f"  ! {err}")
    return 0


def cmd_schedule(cfg: Config, args) -> int:
    from station.scheduling import timeline
    from station.scheduling.generator import ScheduleGenerator

    with db.session(cfg.db_path) as conn:
        gen = ScheduleGenerator(conn, cfg.schedule)
        if args.regenerate:
            now = time.time()
            current = timeline.entry_at(conn, now)
            n = gen.regenerate_from(current.end if current else now)
        else:
            n = gen.ensure_horizon()
        print(f"{n} entries added; schedule covers until {_fmt_time(gen.coverage_end() or time.time())}")

        if args.show:
            now = time.time()
            for e in timeline.between(conn, now, now + args.show * 3600):
                print(f"  {_fmt_time(e.start)}  {_hms(e.end - e.start):>8}  {e.kind:<10} {e.title}")
    return 0


def cmd_now(cfg: Config, args) -> int:
    from station.scheduling import timeline

    now = time.time()
    with db.session(cfg.db_path) as conn:
        e = timeline.entry_at(conn, now)
        if not e:
            print("Nothing scheduled right now. Run `python -m station schedule`.")
            return 1
        print(f"ON AIR   {e.title}  [{e.kind}, {e.block}]")
        print(f"         {_fmt_time(e.start)} → {_fmt_time(e.end)}   position {_hms(e.offset_at(now))} "
              f"of {_hms(e.end - e.start)}")
        for n in timeline.upcoming(conn, e.end, limit=args.next):
            print(f"  next   {_fmt_time(n.start)}  {n.kind:<10} {n.title}")
    return 0


def cmd_run(cfg: Config, args) -> int:
    import uvicorn

    from station.api.app import create_app
    from station.director.agent import Director
    from station.director.meetings import Meetings
    from station.library.jellyfin import JellyfinSource
    from station.library.levels import LevelsWorker
    from station.library.probe import ProbeToolMissing
    from station.library.scanner import scan_library
    from station.playout.engine import PlayoutEngine
    from station.playout.mpv import MpvPlayer
    from station.playout.player import SimulatedPlayer
    from station.scheduling.generator import ScheduleGenerator

    with db.session(cfg.db_path) as conn:
        if cfg.library.scan_on_start and not args.no_scan:
            try:
                scan_library(conn, cfg.library.paths, cfg.library.ffprobe_path)
            except ProbeToolMissing as e:
                log.error("%s. Continuing with the existing catalog.", e)
        ScheduleGenerator(conn, cfg.schedule).ensure_horizon()

    simulate = args.simulate or cfg.playout.backend == "simulate"
    player = SimulatedPlayer() if simulate else MpvPlayer(
        cfg.playout, f"{cfg.station.name} · Channel {cfg.station.channel}", cfg.log_dir)
    jellyfin = JellyfinSource(cfg)
    engine = PlayoutEngine(cfg, player, jellyfin)
    engine.start()
    jellyfin.start()   # syncs in the background, so a server that's off can't hold up going on air
    levels = LevelsWorker(cfg.db_path, cfg.library.ffmpeg_path)   # measures picture levels for Auto
    levels.start()
    director = Director(cfg)
    meetings = Meetings(cfg, director)
    if not simulate:   # a simulated test station never holds meetings on its own (they're billed)
        meetings.start()

    host = cfg.web.host = args.host or cfg.web.host   # so Settings shows what is really in use
    port = cfg.web.port = args.port or cfg.web.port
    log.info("Dashboard: http://localhost:%d", port)
    try:
        uvicorn.run(create_app(cfg, engine, director, meetings, jellyfin), host=host, port=port, log_level="warning")
    finally:
        log.info("Signing off.")
        meetings.stop()
        levels.stop()
        jellyfin.stop()
        engine.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="station", description="Retro TV Station")
    parser.add_argument("--config", type=Path, help="path to station.toml (default: config/station.toml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("scan", help="index the media library")

    p = sub.add_parser("schedule", help="extend (or rebuild) the broadcast schedule")
    p.add_argument("--regenerate", action="store_true", help="rebuild everything after the current program")
    p.add_argument("--show", type=float, metavar="HOURS", help="print the next N hours")

    p = sub.add_parser("now", help="show what is on air")
    p.add_argument("--next", type=int, default=6)

    p = sub.add_parser("run", help="run the station: playout + dashboard")
    p.add_argument("--simulate", action="store_true", help="no video output; follow the clock only")
    p.add_argument("--no-scan", action="store_true", help="skip the startup library scan")
    p.add_argument("--host")
    p.add_argument("--port", type=int)

    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except (ValueError, OSError) as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    setup_logging(cfg, args.verbose)
    db.init_db(cfg.db_path)
    handler = {"scan": cmd_scan, "schedule": cmd_schedule, "now": cmd_now, "run": cmd_run}[args.command]
    return handler(cfg, args)
