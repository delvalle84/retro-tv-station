"""The web page for tools/upscale.py: browse the library, preview before/after, queue files, swap them in.

    python tools/upscale.py ui           # opens http://localhost:8765 in your browser

It runs on the PC with the GPU and only listens on this PC. The library can be anywhere this PC can read,
including the Pi's network share (set [upscale] library in config/station.toml, e.g. "//RETROTV/retrotv").
After swapping a file in, it asks the station to rescan so the new file is picked up.

Files that keep their name (.mp4, .mkv) can be swapped in from here. An .avi becomes .mkv, and the station
would then treat it as a new title; those wait for a station update that can follow the rename.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import traceback
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import upscale as U

PAGE = Path(__file__).with_name("upscale_ui.html")
ROUGH_BPP = 0.08  # video bits per pixel per frame below which MPEG-4/Xvid looks smeary and blocky
# ffmpeg blockdetect score, judged on standard-definition files only: the MonsterVision VHS-to-Xvid copies
# measure 2.9-12, clean SD transfers 1.5-1.8. On HD files film grain reads as blocks, and whatever blocks
# there are mostly vanish on the way down to 480 lines.
BLOCKY = 2.5
INFO_VERSION = 3  # bump to re-measure cached files when quick_info changes
# The page's preset buttons, and what "Auto" picks from per file (pick_preset).
PRESETS = {
    "recommended": {"denoise": 0.5, "sharpen": 0.3, "cq": 32, "model": "fast"},
    "rough": {"denoise": 0.85, "sharpen": 0.2, "cq": 32, "model": "fast"},
    "light": {"denoise": 0.2, "sharpen": 0.35, "cq": 30, "model": "fast"},
}
VERY_BLOCKY = 4.0  # blockdetect: the worst MonsterVision tapes (4-23) against the merely rough ones (2.5-4)


def pick_preset(i: dict) -> str:
    """Very rough for badly blocky SD tapes, light touch for HD files that look fine (more cleanup would only
    wipe out film grain), the recommended middle for the rest."""
    if (i.get("block") or 0) >= VERY_BLOCKY:
        return "rough"
    if not i.get("rough") and not i.get("error") and (i.get("h") or 0) >= 720:
        return "light"
    return "recommended"


def blockiness(path: Path, duration: float) -> float | None:
    """How visible the compression blocks are, from a few frames at the file's own resolution."""
    import re
    scores = []
    for at in (0.25, 0.5, 0.75):
        proc = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-ss", f"{duration * at:.1f}", "-i", str(path),
                               "-frames:v", "6", "-map", "0:v:0", "-vf", "format=gray,blockdetect", "-f", "null", "-"],
                              capture_output=True, timeout=120)
        found = re.findall(rb"block mean: ([\d.]+)", proc.stderr)
        if found:
            scores.append(float(found[-1]))
    return round(sorted(scores)[len(scores) // 2], 2) if scores else None


def _json_load(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def _json_save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    tmp.replace(path)


def quick_info(path: Path) -> dict:
    """What the file list shows. One fast ffprobe; no interlace check (that runs when a file is restored)."""
    proc = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=width,height,codec_name,bit_rate,avg_frame_rate:format=duration,bit_rate",
                           "-of", "json", str(path)], capture_output=True, timeout=60)
    if proc.returncode:
        return {"error": (proc.stderr.decode("utf-8", "replace").strip().splitlines() or ["unreadable"])[-1]}
    d = json.loads(proc.stdout)
    v = (d.get("streams") or [{}])[0]
    fmt = d.get("format", {})
    w, h = v.get("width") or 0, v.get("height") or 0
    dur = float(fmt.get("duration") or 0)
    fps = float(U.Fraction(U.parse_rate(v.get("avg_frame_rate"))))
    vbr = int(v.get("bit_rate") or 0) or max(int(fmt.get("bit_rate") or 0) - 160_000, 0)
    bpp = vbr / (w * h * fps) if w and h and fps else 0
    block = blockiness(path, dur) if dur and h and h <= 576 else None
    reasons = []
    if h and h < 480:
        reasons.append(f"{h} lines")
    if bpp and bpp < ROUGH_BPP:
        reasons.append("starved bitrate")
    if block and block >= BLOCKY:
        reasons.append("blocky")
    return {"w": w, "h": h, "codec": v.get("codec_name"), "minutes": round(dur / 60, 1), "kbps": round(vbr / 1000),
            "bpp": round(bpp, 3), "block": block, "rough": bool(reasons), "reason": ", ".join(reasons),
            "v": INFO_VERSION}


class App:
    def __init__(self, work: Path, library: str | None, pi: str | None):
        self.work = work
        self.library = Path(library) if library else None
        self.pi = pi.rstrip("/") if pi else None
        self.lock = threading.RLock()
        self.queue: list[dict] = _json_load(work / "queue.json", [])
        self.running = False
        self.job: dict | None = None
        self.preview: dict | None = None
        self.previews: dict[str, dict] = _json_load(work / "previews.json", {})
        self.notice = ""
        self.cancel = threading.Event()
        self.preview_cancel = threading.Event()
        self.wake = threading.Event()
        self.cache: dict[str, dict] = _json_load(work / "probe-cache.json", {})
        self.pool = ThreadPoolExecutor(8)
        self.ais: dict[tuple, U.Restorer] = {}
        threading.Thread(target=self._worker, daemon=True).start()

    # ---------------------------------------------------------------------------------------- helpers

    def ai(self, s: U.Settings) -> U.Restorer:
        key = (threading.current_thread().name, s.model, round(s.denoise, 2))
        if key not in self.ais:
            self.ais[key] = U.Restorer(s)
        return self.ais[key]

    def resolve(self, rel: str) -> Path:
        if self.library is None:
            raise RuntimeError("choose a library folder first")
        parts = [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".")]
        if ".." in parts:
            raise RuntimeError("bad path")
        return self.library.joinpath(*parts)

    def inside(self, path: str) -> Path:
        p = Path(path)
        if self.library is None or not os.path.normcase(str(p)).startswith(os.path.normcase(str(self.library))):
            raise RuntimeError("that file isn't in the library folder")
        return p

    def save_queue(self) -> None:
        _json_save(self.work / "queue.json", self.queue)

    def station(self, method: str, path: str, timeout: float = 5):
        if not self.pi:
            return None
        req = urllib.request.Request(self.pi + path, method=method, data=b"" if method == "POST" else None)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"null")

    def on_air_name(self) -> str | None:
        try:
            st = self.station("GET", "/api/status")
            mid = (st or {}).get("on_air", {}).get("media_id")
            return mid and self.station("GET", f"/api/media/{mid}").get("filename")
        except Exception:  # noqa: BLE001 - the station being unreachable shouldn't block anything
            return None

    def rescan(self) -> str:
        try:
            self.station("POST", "/api/library/scan/start")
            return " The station is rescanning to pick it up."
        except Exception:  # noqa: BLE001
            return " Couldn't reach the station to rescan; it will notice at its next scan."

    # ---------------------------------------------------------------------------------------- browsing

    def info(self, path: Path) -> dict:
        try:
            st = path.stat()
        except OSError:
            return {"error": "missing"}
        key = str(path)
        c = self.cache.get(key)
        if c and c.get("size") == st.st_size and c.get("mtime") == st.st_mtime and c.get("v") == INFO_VERSION:
            return c
        try:
            c = {**quick_info(path), "size": st.st_size, "mtime": st.st_mtime}
        except Exception as e:  # noqa: BLE001
            c = {"error": str(e), "size": st.st_size, "mtime": st.st_mtime}
        self.cache[key] = c
        return c

    def listing(self, rel: str) -> dict:
        folder = self.resolve(rel)
        if not folder.is_dir():
            raise RuntimeError(f"not a folder: {folder}")
        folders, videos = [], []
        for entry in sorted(os.scandir(folder), key=lambda e: e.name.lower()):
            if entry.name.startswith((".", "$")) or entry.name.lower() in U.SKIP_FOLDERS_LOWER:
                continue
            if entry.is_dir():
                folders.append(entry.name)
            elif Path(entry.name).suffix.lower() in U.VIDEO_EXTENSIONS:
                videos.append(Path(entry.path))
        infos = list(self.pool.map(self.info, videos))
        _json_save(self.work / "probe-cache.json", self.cache)
        manifest = U.read_manifest(self.work)
        queued = {q["path"] for q in self.queue}
        files = []
        for p, i in zip(videos, infos):
            e = manifest.get(str(p), {})
            status = ("working" if self.job and self.job["path"] == str(p) else "queued" if str(p) in queued
                      else "" if e.get("status") == "discarded" else e.get("status", ""))
            files.append({"name": p.name, "path": str(p), "ext": p.suffix.lower(), "status": status,
                          "size_mb": round(i.get("size", 0) / 1e6), "preset": pick_preset(i), **{k: v for k, v in i.items()
                                                                       if k not in ("size", "mtime")}})
        rel = "/".join(p for p in rel.replace("\\", "/").split("/") if p)
        return {"library": str(self.library), "dir": rel, "folders": folders, "files": files}

    # ---------------------------------------------------------------------------------------- jobs

    def start_preview(self, path: str, settings: dict, start: float | None) -> None:
        src = self.inside(path)
        with self.lock:
            if self.preview and self.preview.get("state") == "working":
                raise RuntimeError("a preview is already running")
            self.preview = {"path": path, "name": src.name, "state": "working", "done": 0, "total": 0, "fps": 0,
                            "step": "checking the file"}
            self.preview_cancel.clear()
        settings = {k: v for k, v in settings.items() if k != "auto"}
        threading.Thread(target=self._preview, args=(src, U.Settings(**settings), start),
                         name="preview", daemon=True).start()

    def _preview(self, src: Path, s: U.Settings, start: float | None) -> None:
        job = self.preview

        def progress(done, total, fps):
            job.update(done=done, total=total, fps=round(fps, 1), step="restoring")

        try:
            info = U.probe(src)
            job["step"] = "loading the AI"
            r = U.make_preview(src, s, self.ai(s), self.work, start, 20, progress, self.preview_cancel, info)
            urls = {k: "/files/previews/" + quote(Path(r[k]).name) for k in
                    ("before.png", "after.png", "before.mp4", "after.mp4")}
            result = {**{k: v for k, v in r.items() if not isinstance(v, Path)}, **urls,
                      "settings": s.__dict__, "at": time.time()}
            self.previews[str(src)] = result
            _json_save(self.work / "previews.json", self.previews)
            job.update(state="done", result=result)
        except U.Cancelled:
            job.update(state="cancelled")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            job.update(state="failed", error=str(e).splitlines()[0])

    def add(self, paths: list[str], settings: dict) -> int:
        """Queue files. With settings["auto"], each file gets the preset pick_preset chooses for it, keeping
        the rest of the settings (edges)."""
        settings = dict(settings)
        auto = settings.pop("auto", False)
        U.Settings(**settings)  # validate
        manifest = U.read_manifest(self.work)
        n = 0
        with self.lock:
            have = {q["path"] for q in self.queue} | ({self.job["path"]} if self.job else set())
            for path in paths:
                self.inside(path)
                if path in have or manifest.get(path, {}).get("status") in {"done", "applied"}:
                    continue
                item = {"path": path, "name": Path(path).name, "settings": settings}
                if auto:
                    preset = pick_preset(self.info(Path(path)))
                    item.update(settings={**settings, **PRESETS[preset]}, preset=preset)
                self.queue.append(item)
                n += 1
            self.save_queue()
        return n

    def _worker(self) -> None:
        while True:
            self.wake.wait(2)
            self.wake.clear()
            with self.lock:
                if not self.running or self.job:
                    continue
                if not self.queue:
                    if self.running:
                        self.running = False
                        self.notice = "Queue finished."
                    continue
                item = self.queue.pop(0)
                self.save_queue()
                self.cancel.clear()
                self.job = {"path": item["path"], "name": item["name"], "done": 0, "total": 0, "fps": 0,
                            "started": time.time(), "step": "checking the file"}
            self._restore(item)
            self.wake.set()

    def _restore(self, item: dict) -> None:
        src, s, job = Path(item["path"]), U.Settings(**item["settings"]), self.job

        def progress(done, total, fps):
            job.update(done=done, total=total, fps=round(fps, 1), step="restoring")

        try:
            st = src.stat()
            info = U.probe(src)
            job["step"] = "loading the AI"
            dst = U.staged_path(self.work, src)
            stats = U.restore(src, dst, s, self.ai(s), self.work / "logs" / f"{src.stem}.log",
                              quiet=True, progress=progress, cancel=self.cancel, info=info)
            U.log_manifest(self.work, {"src": str(src), "status": "done", "out": str(dst), "src_size": st.st_size,
                                       "src_mtime": st.st_mtime, "out_size": dst.stat().st_size, **stats,
                                       "interlaced": bool(info.field), "settings": s.__dict__})
        except U.Cancelled:
            with self.lock:
                self.queue.insert(0, item)  # stopped now: back to the front, to start over later
                self.save_queue()
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            U.log_manifest(self.work, {"src": str(src), "status": "failed", "error": str(e).splitlines()[0]})
        finally:
            with self.lock:
                self.job = None

    def apply(self, path: str) -> str:
        e = U.read_manifest(self.work).get(path)
        if not e or e["status"] != "done":
            raise RuntimeError("that file isn't waiting to be swapped in")
        src, out = Path(e["src"]), Path(e["out"])
        if src.suffix.lower() != out.suffix.lower():
            raise RuntimeError(f"{src.name} would become {out.suffix}; swapping in renamed files needs the "
                               "station update, so it waits in the work folder for now")
        if self.on_air_name() == src.name:
            raise RuntimeError("it's on the air right now; try again when it's over")
        U.apply_one(self.work, e, None)
        return f"Swapped in {src.name}; the original is kept in the work folder." + self.rescan()

    def discard(self, path: str) -> str:
        """Throw away a restored (not swapped-in) or failed result, so the file can be queued again."""
        e = U.read_manifest(self.work).get(path)
        if not e or e["status"] not in {"done", "failed"}:
            raise RuntimeError("only restored or failed files that aren't swapped in can be deleted; "
                               "for a swapped-in file press Undo first")
        if e["status"] == "done":
            U._remove(Path(e["out"]))
            if Path(e["out"]).exists():
                raise RuntimeError(f"couldn't delete {e['out']}; is it open in a player?")
        U.log_manifest(self.work, {"src": path, "status": "discarded"})
        return f"Deleted the restored copy of {Path(path).name}; the original is untouched."

    def redo(self, path: str, settings: dict) -> str:
        self.discard(path)
        self.add([path], settings)
        return f"{Path(path).name} is back in the queue with the current settings. Press Start when ready."

    def undo(self, path: str) -> str:
        e = U.read_manifest(self.work).get(path)
        if not e or e["status"] != "applied":
            raise RuntimeError("that file hasn't been swapped in")
        if self.on_air_name() == Path(e["final"]).name:
            raise RuntimeError("it's on the air right now; try again when it's over")
        U.undo_one(self.work, Path(e["src"]), Path(e["backup"]), Path(e["final"]), None)
        return f"Put the original {Path(e['src']).name} back." + self.rescan()

    def state(self) -> dict:
        manifest = U.read_manifest(self.work)
        recent = sorted(manifest.values(), key=lambda e: e.get("at", ""), reverse=True)
        return {
            "library": str(self.library) if self.library else None, "station": self.pi,
            "running": self.running, "job": self.job, "preview": self.preview, "notice": self.notice,
            "queue": self.queue,
            "finished": [{"path": e["src"], "name": Path(e["src"]).name, "status": e["status"],
                          "error": e.get("error"), "src_mb": round(e.get("src_size", 0) / 1e6),
                          "out_mb": round(e.get("out_size", 0) / 1e6) if isinstance(e.get("out_size"), int) else 0,
                          "renames": Path(e["src"]).suffix.lower() != Path(e.get("out", e["src"])).suffix.lower(),
                          "at": e.get("at")} for e in recent if e["status"] != "discarded"][:200],
        }


class Handler(BaseHTTPRequestHandler):
    app: App

    def log_message(self, fmt, *args):  # quiet console
        pass

    def send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def reply(self, data, code: int = 200) -> None:
        self.send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json")

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path == "/":
                page = PAGE.read_text("utf-8").replace("/*PRESETS*/{}", json.dumps(PRESETS))
                return self.send(200, page.encode(), "text/html; charset=utf-8")
            if url.path == "/api/state":
                return self.reply(self.app.state())
            if url.path == "/api/list":
                return self.reply(self.app.listing(q.get("dir", "")))
            if url.path == "/api/preview":
                return self.reply(self.app.previews.get(q.get("path", "")))
            if url.path.startswith("/files/previews/"):
                return self.file(self.app.work / "previews" / Path(unquote(url.path)).name)
            self.reply({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            self.reply({"error": str(e)}, 400)

    def file(self, path: Path) -> None:
        if not path.is_file():
            return self.reply({"error": "not found"}, 404)
        size = path.stat().st_size
        ctype = {".png": "image/png", ".mp4": "video/mp4"}.get(path.suffix, "application/octet-stream")
        rng = self.headers.get("Range", "")
        start, end = 0, size - 1
        if rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else max(size - int(b), 0)
            end = int(b) if a and b else size - 1
        with open(path, "rb") as f:
            f.seek(start)
            body = f.read(end - start + 1)
        if rng:
            self.send(206, body, ctype, {"Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes"})
        else:
            self.send(200, body, ctype, {"Accept-Ranges": "bytes"})

    def do_POST(self):
        app = self.app
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            p = urlparse(self.path).path
            if p == "/api/library":
                folder = Path(body["path"])
                if not folder.is_dir():
                    raise RuntimeError(f"can't open {folder}")
                app.library = folder
                return self.reply({"ok": True})
            if p == "/api/preview":
                app.start_preview(body["path"], body["settings"], body.get("start"))
            elif p == "/api/preview/cancel":
                app.preview_cancel.set()
            elif p == "/api/queue":
                added = app.add(body["paths"], body["settings"])
                return self.reply({"added": added})
            elif p == "/api/queue/remove":
                with app.lock:
                    app.queue = [x for x in app.queue if x["path"] != body["path"]]
                    app.save_queue()
            elif p == "/api/queue/clear":
                with app.lock:
                    app.queue = []
                    app.save_queue()
            elif p == "/api/start":
                app.running, app.notice = True, ""
                app.wake.set()
            elif p == "/api/stop":
                app.running = False
                app.notice = "Stopping after this file." if app.job and not body.get("now") else ""
                if body.get("now"):
                    app.cancel.set()
            elif p == "/api/apply":
                return self.reply({"message": app.apply(body["path"])})
            elif p == "/api/discard":
                return self.reply({"message": app.discard(body["path"])})
            elif p == "/api/redo":
                return self.reply({"message": app.redo(body["path"], body["settings"])})
            elif p == "/api/undo":
                return self.reply({"message": app.undo(body["path"])})
            else:
                return self.reply({"error": "not found"}, 404)
            self.reply({"ok": True})
        except Exception as e:  # noqa: BLE001
            self.reply({"error": str(e)}, 400)


def serve(work: Path, library: str | None, port: int, pi: str | None, open_browser: bool = True) -> None:
    cfg = U.station_config().get("upscale", {})
    library = library or cfg.get("library")
    pi = pi or cfg.get("station") or "http://retrotv.local"
    work.mkdir(parents=True, exist_ok=True)
    Handler.app = App(work, library, pi)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://localhost:{port}"
    print(f"Restore page: {url}   (library: {library or 'not set'}; work folder: {work})")
    print("Leave this window open while it works. Ctrl-C closes the page and stops any job in progress.")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        Handler.app.cancel.set()
        Handler.app.preview_cancel.set()
        print("closed")
