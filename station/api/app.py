"""REST API for the dashboard. Reads the database; asks the engine only for live player state."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from station import __version__, db, welcome
from station import settings as saved_settings
from station.api import backup_routes, director_routes, jellyfin_routes, library_routes, programming_routes
from station.director.agent import Director, DirectorUnavailable
from station.director.media_info import InfoWriter
from station.director.meetings import Meetings
from station.api.programming_routes import tz_offset
from station.config import Config
from station.library import folders
from station.library import jellyfin as jf
from station.library.levels import LOCAL
from station.library.probe import ProbeToolMissing
from station.library.scan_job import LibraryScan, ScanBusy
from station.library import tidy
from station.library.wiki import CastFinder
from station.library.wiki import fetch as wiki_fetch
from station.playout import picture
from station.playout.engine import PlayoutEngine
from station.scheduling import timeline
from station.scheduling.generator import ScheduleGenerator
from station.updates import UpdateError, Updater

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
NEW_NOTES_CAP = 100   # most titles a single scan will write program notes for automatically
LATER_HOURS = 6       # the On Air guide reaches to midnight, and always at least this far ahead
LATER_MAX = 24        # most programs it lists


def guide_until(now: float) -> float:
    """End of the On Air guide window: the next local midnight, or LATER_HOURS ahead if that's later."""
    midnight = (datetime.fromtimestamp(now) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(midnight.timestamp(), now + LATER_HOURS * 3600)


def create_app(cfg: Config, engine: PlayoutEngine | None = None, director: Director | None = None,
               meetings: Meetings | None = None, jellyfin: jf.JellyfinSource | None = None,
               updater: Updater | None = None, library_scan: LibraryScan | None = None,
               cast: CastFinder | None = None) -> FastAPI:
    app = FastAPI(title=f"{cfg.station.name} Station API", version=__version__)
    jellyfin = jellyfin or jf.JellyfinSource(cfg)
    updater = updater or Updater(cfg)
    library_scan = library_scan or LibraryScan(cfg, jellyfin)
    app.include_router(library_routes.build_router(cfg, jellyfin))
    app.include_router(jellyfin_routes.build_router(jellyfin))
    cast = cast or CastFinder(cfg)
    app.include_router(programming_routes.build_router(cfg))
    app.include_router(backup_routes.build_router(cfg))
    director = director or Director(cfg)
    notes_writer = InfoWriter(cfg.db_path, director._client_or_raise, lambda: director.ai.choice().notes_model)
    app.include_router(director_routes.build_router(cfg, director, notes_writer, meetings))

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.get("/api/status")
    def status():
        now = time.time()
        with db.session(cfg.db_path) as conn:
            current = timeline.entry_at(conn, now)
            after = current.end if current else now
            nxt = timeline.programs_after(conn, after, limit=1)
            later = timeline.programs_after(conn, nxt[0].end, guide_until(now), limit=LATER_MAX) if nxt else []
            library = {r["kind"]: r["n"] for r in conn.execute(
                "SELECT kind, COUNT(*) AS n FROM media WHERE available = 1 AND duration_s IS NOT NULL GROUP BY kind")}
            unavailable = conn.execute("SELECT COUNT(*) FROM media WHERE available = 0").fetchone()[0]
            coverage_end = conn.execute("SELECT MAX(end_ts) FROM schedule_entry").fetchone()[0]

        on_air = current.to_dict() | {"position": now - current.start} if current else None
        # Only real programs: a short clip used to plug a gap in a break isn't "the next program".
        next_program = nxt[0].to_dict() if nxt else None
        return {
            "station": {"name": cfg.station.name, "channel": cfg.station.channel, "tagline": cfg.station.tagline},
            "server_time": now,
            "tz_offset_s": tz_offset(now),
            "on_air": on_air,
            "next_program": next_program,
            # The rest of today's programs after the next one; notes left out to keep this small.
            "later": [e.to_dict() | {"info": None, "credits": None} for e in later],
            "engine": engine.snapshot() if engine else None,
            "library": {"counts": library, "unavailable": unavailable},
            "schedule": {"coverage_end": coverage_end},
            "update": updater.available,
            "scan": library_scan.state(),
            "welcome": welcome.state(cfg),
        }

    def write_notes(added: int) -> int | None:
        """New downloads get program notes in the background (a cent or so each). Capped so a scan
        that finds a whole new drive doesn't start a big bill on its own."""
        if notes_writer.state.get("running"):
            return None
        try:
            return notes_writer.start(limit=min(added + 5, NEW_NOTES_CAP))["total"]
        except (DirectorUnavailable, RuntimeError):
            return None

    library_scan.on_added = write_notes

    @app.post("/api/library/scan")
    def scan():
        """Look for new files and answer when it's done."""
        try:
            return library_scan.run()
        except ScanBusy as e:
            raise HTTPException(status_code=409, detail=str(e))
        except ProbeToolMissing as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.post("/api/library/tidy/plan")
    def tidy_plan():
        """Look for new files, then suggest tidier names for films. Changes nothing on the drive."""
        try:
            library_scan.run()
        except ScanBusy:
            pass                         # one is running: suggest from what's known
        except ProbeToolMissing as e:
            raise HTTPException(status_code=500, detail=str(e))
        titles = tidy.Titles(cfg.data_dir / "tidy-titles.json", wiki_fetch if cfg.library.look_up_cast else None)
        with db.session(cfg.db_path) as conn:
            renames = tidy.propose(conn, titles)
        titles.save()
        return {"renames": renames, "looked_up": cfg.library.look_up_cast}

    @app.post("/api/library/tidy/apply")
    def tidy_apply(renames: list[dict] = Body(..., embed=True)):
        """Rename the files chosen from the plan, each to the name given ([{id, new}])."""
        try:
            with library_scan.paused(), db.session(cfg.db_path) as conn:
                result = tidy.apply(conn, renames, cfg.data_dir / "renames")
        except ScanBusy as e:
            raise HTTPException(status_code=409, detail=str(e))
        except tidy.TidyError as e:
            raise HTTPException(status_code=400, detail=str(e))
        try:
            library_scan.run()           # the new names give new titles and years
        except (ScanBusy, ProbeToolMissing):
            pass
        return result

    @app.post("/api/library/scan/start", status_code=202)
    def start_scan():
        """The same in the background; /api/status has its progress. Fine to call while one is running."""
        try:
            library_scan.start()
        except ScanBusy:
            pass
        return library_scan.state()

    @app.put("/api/welcome")
    def change_welcome(done: str | None = Body(None), open: bool | None = Body(None)):
        """Tick a step of the getting-started list, or put the list away."""
        try:
            if done is not None:
                welcome.tick(cfg, done)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        if open is False:
            welcome.close(cfg)
        return {"welcome": welcome.state(cfg)}

    @app.get("/api/onair/frame")
    def onair_frame():
        """The picture on air a few seconds ago, for the dashboard; 404 when there's no live picture."""
        frame = engine.live_frame() if engine else None
        if frame is None:
            raise HTTPException(status_code=404, detail="No live picture right now")
        path, entry_id = frame
        return FileResponse(path, media_type="image/jpeg",
                            headers={"Cache-Control": "no-store", "X-Entry-Id": str(entry_id)})

    @app.post("/api/playout/restart")
    def restart_player():
        if engine is None:
            raise HTTPException(status_code=409, detail="Playout engine is not running")
        engine.request_restart()
        return {"ok": True}

    def picture_state(settings: dict) -> dict:
        with db.session(cfg.db_path) as conn:
            done, total = conn.execute(
                "SELECT COUNT(levels_at), COUNT(*) FROM media m WHERE available = 1 AND duration_s > 0 "
                f"AND {LOCAL}").fetchone()
            looked, trimmed = conn.execute("SELECT COUNT(bars_at), COUNT(bars) FROM media m WHERE available = 1 AND duration_s > 0 "
                                           f"AND {LOCAL}").fetchone()
        return {"settings": settings, "defaults": picture.DEFAULTS, "live": engine is not None,
                "bars": {"done": looked, "total": total, "found": trimmed},
                "auto_now": engine.picture_auto_now() if engine else None,
                "program": engine.program_fill() if engine else None,
                "measured": {"done": done, "total": total}}

    @app.get("/api/picture")
    def get_picture():
        """CRT picture adjustments; changes apply live to the feed."""
        return picture_state(engine.picture_settings() if engine else picture.load(cfg.data_dir / "picture.json"))

    @app.post("/api/picture/title-card")
    def show_title_card(board: bool = Body(False, embed=True)):
        """Show the title card for the program on air, or the coming-up board, on the TV now in the chosen style."""
        if engine is None:
            raise HTTPException(status_code=409, detail="The station isn't running")
        try:
            engine.show_card_now(board)
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"ok": True}

    @app.post("/api/picture/subtitles")
    def show_subtitles():
        """Show a sample subtitle on the TV for a few seconds."""
        if engine is None:
            raise HTTPException(status_code=409, detail="The station isn't running")
        try:
            engine.show_subtitles_now()
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"ok": True}

    @app.post("/api/picture/night")
    def show_night(what: str = Body(..., embed=True)):
        """Show the goodnight card or the test pattern on the TV for a few seconds."""
        if engine is None:
            raise HTTPException(status_code=409, detail="The station isn't running")
        try:
            engine.show_night_now(what)
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"ok": True}

    @app.put("/api/picture/program")
    def put_program_fill(fill: float | None = Body(None, embed=True, ge=0, le=1)):
        """How the program on air fits the screen, remembered for it (or its whole series). null = the station's setting."""
        if engine is None:
            raise HTTPException(status_code=409, detail="The station isn't running")
        try:
            engine.set_program_fill(fill)
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return picture_state(engine.picture_settings())

    @app.put("/api/picture")
    def put_picture(body: dict = Body(...)):
        if engine is None:
            raise HTTPException(status_code=409, detail="Playout engine is not running")
        try:
            return picture_state(engine.set_picture(body))
        except (ValueError, TypeError) as e:
            raise HTTPException(status_code=422, detail=str(e))

    @app.get("/api/settings")
    def settings():
        """The running configuration. Station, library and schedule can be changed with PUT."""
        db_size = cfg.db_path.stat().st_size if cfg.db_path.exists() else 0
        return {
            "version": __version__,
            "station": vars(cfg.station),
            "library": {"paths": [str(p) for p in cfg.library.paths],
                        "missing": [str(p) for p in cfg.library.paths if not p.is_dir()],
                        "scan_on_start": cfg.library.scan_on_start, "look_up_cast": cfg.library.look_up_cast, "cast": cast.state()},
            "schedule": vars(cfg.schedule),
            "playout": {"backend": engine.player.name if engine else cfg.playout.backend,
                        "fullscreen": cfg.playout.fullscreen, "drift_tolerance_s": cfg.playout.drift_tolerance_s,
                        "mpv_path": cfg.playout.mpv_path},
            "web": vars(cfg.web),
            "storage": {"data_dir": str(cfg.data_dir), "db_bytes": db_size},
        }

    @app.get("/api/updates")
    def updates():
        return updater.state()

    @app.post("/api/updates/check")
    def check_for_updates():
        if not updater.checked or time.time() - updater.checked > 10:   # GitHub allows 60 an hour
            updater.check()
        return updater.state()

    @app.post("/api/updates/install")
    def install_update(version: str = Body(..., embed=True)):
        """Installs the newest official release, which has to be the `version` the person was shown."""
        try:
            updater.install(version)
        except UpdateError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return updater.state()

    @app.get("/api/folders")
    def browse_folders(path: str | None = None):
        """Folders on the station's computer, for picking library folders."""
        try:
            return folders.browse(path)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))

    @app.put("/api/settings")
    def change_settings(changes: dict = Body(...)):
        """Partial update, {section: {name: value}}. Applies at once; what's already scheduled stays."""
        try:
            saved_settings.update(cfg, changes)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        return settings()

    @app.middleware("http")
    async def fresh_dashboard(request, call_next):
        """The page must be re-checked after an update, or a browser keeps running the old dashboard.
        Its scripts and styles have content hashes in their names, so those can be cached."""
        response = await call_next(request)
        if request.url.path in ("/", "/index.html", "/alt", "/alt/", "/board", "/board/", "/classic", "/classic/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    if (WEB_DIR / "index.html").exists():
        # One page, several looks; it picks from its path. / is the Block Board (also at /board for old links),
        # /classic the original console, /alt the console in the portfolio theme.
        @app.get("/alt", include_in_schema=False)
        @app.get("/alt/", include_in_schema=False)
        @app.get("/board", include_in_schema=False)
        @app.get("/board/", include_in_schema=False)
        @app.get("/classic", include_in_schema=False)
        @app.get("/classic/", include_in_schema=False)
        def dashboard_variant():
            return FileResponse(WEB_DIR / "index.html")

        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="dashboard")
    else:
        @app.get("/", response_class=HTMLResponse)
        def no_dashboard():
            return ("<p style='font-family:monospace'>Dashboard not built. Run <code>npm run build</code> in "
                    "<code>dashboard/</code>. The API is live at <a href='/docs'>/docs</a>.</p>")

    return app
