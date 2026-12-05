"""AI cleanup for low-quality video: removes compression blocks, mosquito noise and smear, sharpens,
and re-encodes small. Runs on the Windows PC's NVIDIA GPU (built for an RTX 3090), not on the Pi.

The CRT shows about 480 lines, so each file is restored at 4x by Real-ESRGAN and scaled back down to
clean, square-pixel 480p. The AI works as a restorer rather than a resolution boost, and the output stays
small: clean video compresses far better than noisy video, and it is encoded as HEVC on the GPU (NVENC).

    python tools/upscale.py plan                         # writes upscale-plan.csv, worst first; changes nothing
    python tools/upscale.py plan --match MonsterVision   # pick files by name/folder, at any resolution
    python tools/upscale.py preview "E:/Show/ep.avi"     # 20 s before/after clip + still, to judge settings
    python tools/upscale.py run upscale-plan.csv         # restores into the work folder; Ctrl-C and re-run resumes
    python tools/upscale.py run upscale-plan.csv --hours 8   # start no new file after 8 hours (overnight)
    python tools/upscale.py status                       # progress, space saved, time left
    python tools/upscale.py apply                        # swaps finished files into the library
    python tools/upscale.py undo upscale-undo-<time>.csv

plan, preview and run only read the library. apply moves each original to <work>/originals (outside the
library, so the scanner never sees it), moves the restored file into its place and points the station
database at it, so notes, tags, holds and the schedule stay attached. .avi files become .mkv (AVI can't
carry HEVC properly); every other file keeps its exact name. Run apply while the station is stopped, or at
least while the files aren't on air: Windows won't move a file that mpv has open, and those are skipped.

Settings: --denoise 0-1 (how hard to scrub noise and blocks; 0.5 default), --sharpen 0-1 (extra contrast-
adaptive sharpening after restoring; 0.3 default), --model fast|quality (quality is ~5x slower),
--cq (encoder quality: lower = bigger and better; 28 default), --codec hevc|h264, --height (480).

The work folder (staging, originals, previews, logs) comes from --work, or [upscale] work_dir in
config/station.toml. Put it on a big drive: restored files take roughly 150-300 MB per hour of video.

Setup, once (into the project's .venv). spandrel first: it pulls a CPU-only torch from PyPI, which the
second line replaces with the CUDA build:
    pip install spandrel numpy
    pip install --force-reinstall --no-deps torch torchvision --index-url https://download.pytorch.org/whl/cu130
Model weights (official Real-ESRGAN releases) are fetched into data/models/ on first use.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = ROOT / "data" / "models"
RELEASES = "https://github.com/xinntao/Real-ESRGAN/releases/download"
MODEL_FILES = {
    "realesr-general-x4v3.pth": f"{RELEASES}/v0.2.5.0/realesr-general-x4v3.pth",
    "realesr-general-wdn-x4v3.pth": f"{RELEASES}/v0.2.5.0/realesr-general-wdn-x4v3.pth",
    "RealESRGAN_x4plus.pth": f"{RELEASES}/v0.1.0/RealESRGAN_x4plus.pth",
}
MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "opus", "alac", "flac", "mp2"}
TEXT_SUBS = {"subrip", "ass", "ssa", "mov_text", "webvtt", "text"}
# Containers that can carry HEVC and our stream mix as-is; anything else becomes .mkv.
KEEP_SUFFIX = {".mkv", ".mp4", ".m4v", ".mov"}
PLAN_FIELDS = ["path", "kind", "width", "height", "codec", "minutes", "size_mb", "kbps"]


# ---------------------------------------------------------------------------------------------- settings

@dataclass
class Settings:
    model: str = "fast"
    denoise: float = 0.5
    sharpen: float = 0.3
    height: int = 480
    codec: str = "hevc"
    cq: int = 28
    stabilize: float = 4.0
    batch: int = 4


def station_config() -> dict:
    """config/station.toml, read like the station reads it (utf-8-sig: Notepad may add a BOM)."""
    cfg = ROOT / "config" / "station.toml"
    return tomllib.loads(cfg.read_text(encoding="utf-8-sig")) if cfg.exists() else {}


def work_dir(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    w = station_config().get("upscale", {}).get("work_dir")
    if w:
        p = Path(w)
        return p if p.is_absolute() else ROOT / p
    return ROOT / "data" / "upscale"


def db_path(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    p = Path(station_config().get("data_dir", "data"))
    return (p if p.is_absolute() else ROOT / p) / "station.db"


# ---------------------------------------------------------------------------------------------- probing

@dataclass
class Source:
    width: int
    height: int
    sar: Fraction
    fps: str          # as ffmpeg wants it, e.g. "30000/1001"
    field: str        # "" progressive, "tff" / "bff" interlaced (top / bottom field first)
    duration: float
    audio: list[str]  # codec names, in stream order
    subs: list[str]

    @property
    def deinterlace(self) -> list[str]:
        return [f"bwdif=mode=send_frame:parity={self.field}"] if self.field else []


def parse_rate(*candidates: str | None) -> str:
    """First sane frame rate among ffprobe's avg_frame_rate / r_frame_rate."""
    for c in candidates:
        try:
            f = Fraction(c)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if 10 <= f <= 61:
            return f"{f.numerator}/{f.denominator}"
    return "30000/1001"


def detect_fields(path: Path, duration: float) -> str:
    """Interlaced or not, by looking at the picture. TV and VHS captures are often interlaced without
    saying so in the file; fed to the AI as-is, their comb lines get "restored" into the picture."""
    tff = bff = prog = 0
    for at in (0.25, 0.6):
        proc = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-ss", f"{duration * at:.1f}", "-t", "8",
                               "-i", str(path), "-map", "0:v:0", "-vf", "idet", "-an", "-f", "null", "-"],
                              capture_output=True)
        # ffmpeg reports once per filter graph and the first one can be empty: use the last.
        found = re.findall(rb"Multi frame detection: TFF:\s*(\d+) BFF:\s*(\d+) Progressive:\s*(\d+)", proc.stderr)
        if found:
            t, b, pr = map(int, found[-1])
            tff, bff, prog = tff + t, bff + b, prog + pr
    if tff + bff > 2 * prog and tff + bff >= 50:
        return "tff" if tff >= bff else "bff"
    return ""


def probe(path: Path) -> Source:
    path = Path(path)
    if not path.exists():
        raise RuntimeError(f"file not found: {path}"
                           + ("  (is the drive connected?)" if path.anchor and not Path(path.anchor).exists()
                              or not path.parent.exists() else ""))
    proc = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                           str(path)], capture_output=True)
    if proc.returncode:
        msg = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(f"ffprobe can't read {path}: {msg[-1] if msg else 'unknown error'}")
    data = json.loads(proc.stdout)
    streams = data.get("streams", [])
    v = next(s for s in streams if s.get("codec_type") == "video"
             and not s.get("disposition", {}).get("attached_pic"))
    try:
        n, d = (v.get("sample_aspect_ratio") or "1:1").split(":")
        sar = Fraction(int(n), int(d)) if int(n) and int(d) else Fraction(1)
    except ValueError:
        sar = Fraction(1)
    duration = float(data.get("format", {}).get("duration") or v.get("duration") or 0)
    order = v.get("field_order")
    field = ({"tt": "tff", "tb": "tff", "bb": "bff", "bt": "bff"}.get(order)
             or ("" if order == "progressive" else detect_fields(path, duration)))
    return Source(
        width=v["width"], height=v["height"], sar=sar,
        fps=parse_rate(v.get("avg_frame_rate"), v.get("r_frame_rate")),
        field=field,
        duration=duration,
        audio=[s.get("codec_name", "") for s in streams if s.get("codec_type") == "audio"],
        subs=[s.get("codec_name", "") for s in streams if s.get("codec_type") == "subtitle"],
    )


def output_size(src: Source, height: int) -> tuple[int, int]:
    """Square-pixel frame `height` tall with the source's display aspect (anamorphic DVD rips included)."""
    dar = src.width * src.sar / src.height
    return max(2, round(height * dar / 2) * 2), height


def output_suffix(path: Path) -> str:
    s = path.suffix.lower()
    return path.suffix if s in KEEP_SUFFIX else ".mkv"


def staged_path(work: Path, src: Path) -> Path:
    """E:\\Show\\ep.avi -> <work>/restored/E/Show/ep.mkv (a mirror, so names never collide)."""
    p = Path(src)
    drive = p.drive.rstrip(":").replace("\\", "").replace("/", "") or "_"
    rel = p.relative_to(p.anchor) if p.anchor else p
    return (work / "restored" / drive / rel).with_suffix(output_suffix(p))


def backup_path(work: Path, src: Path) -> Path:
    p = Path(src)
    drive = p.drive.rstrip(":").replace("\\", "").replace("/", "") or "_"
    return work / "originals" / drive / (p.relative_to(p.anchor) if p.anchor else p)


# ---------------------------------------------------------------------------------------------- ffmpeg

def decode_cmd(src: Path, info: Source, start: float | None, seconds: float | None) -> list[str]:
    vf = info.deinterlace + ["format=rgb24"]
    cmd = ["ffmpeg", "-v", "error", "-nostdin"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if seconds:
        cmd += ["-t", f"{seconds:.3f}"]
    return cmd + ["-map", "0:v:0", "-an", "-sn", "-dn", "-sws_flags", "bicubic+accurate_rnd+full_chroma_int",
                  "-vf", ",".join(vf), "-fps_mode", "cfr", "-r", info.fps,
                  "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]


def video_codec_args(s: Settings, mp4: bool) -> list[str]:
    common = ["-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", str(s.cq), "-b:v", "0",
              "-multipass", "fullres", "-spatial-aq", "1", "-temporal-aq", "1", "-rc-lookahead", "32",
              "-bf", "4", "-b_ref_mode", "middle"]
    if s.codec == "h264":
        return ["-c:v", "h264_nvenc", *common, "-profile:v", "high"]
    return ["-c:v", "hevc_nvenc", *common, "-profile:v", "main"] + (["-tag:v", "hvc1"] if mp4 else [])


def encode_cmd(src: Path, dst: Path, info: Source, size: tuple[int, int], s: Settings,
               start: float | None, seconds: float | None, with_audio: bool = True) -> list[str]:
    w, h = size
    mp4 = dst.suffix.lower() in {".mp4", ".m4v", ".mov"}
    vf = ["scale=out_color_matrix=bt601:out_range=tv", "format=yuv444p"]
    if s.stabilize > 0:
        # Temporal-only smoothing: steadies the frame-to-frame shimmer the AI leaves on flat areas,
        # which costs nothing visible and lets the encoder spend far fewer bits.
        vf.append(f"hqdn3d=0:0:{s.stabilize:g}:{s.stabilize:g}")
    if s.sharpen > 0:
        vf.append(f"cas=strength={min(s.sharpen, 1):.2f}:planes=1")  # luma only: no colour fringes
    vf.append("format=yuv420p")
    cmd = ["ffmpeg", "-y", "-v", "error", "-nostdin",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", info.fps, "-i", "pipe:0"]
    if with_audio:
        if start:
            cmd += ["-ss", f"{start:.3f}"]
        if seconds:
            cmd += ["-t", f"{seconds:.3f}"]
        cmd += ["-i", str(src)]
    cmd += ["-map", "0:v"]
    if with_audio and (start or seconds):
        # A clip (preview): copied audio keeps its pre-seek timestamps in some files, so re-encode it,
        # and leave out subtitles and chapters, which would stretch the clip to the original's timeline.
        cmd += ["-map", "1:a?", "-c:a", "aac", "-b:a", "160k", "-map_chapters", "-1"]
    elif with_audio:
        cmd += ["-map", "1:a?", "-c:a", "copy", "-map_metadata", "1", "-map_chapters", "1"]
        if mp4:
            for i, c in enumerate(info.audio):
                if c not in MP4_AUDIO:
                    cmd += [f"-c:a:{i}", "aac", f"-b:a:{i}", "160k"]
            text = [i for i, c in enumerate(info.subs) if c in TEXT_SUBS]
            for i in text:
                cmd += ["-map", f"1:s:{i}"]
            if text:
                cmd += ["-c:s", "mov_text"]
        else:
            cmd += ["-map", "1:s?", "-c:s", "copy", "-map", "1:t?", "-c:t", "copy"]
            for i, c in enumerate(info.subs):
                if c == "mov_text":
                    cmd += [f"-c:s:{i}", "srt"]
    cmd += ["-vf", ",".join(vf), *video_codec_args(s, mp4),
            "-colorspace", "smpte170m", "-color_primaries", "smpte170m", "-color_trc", "smpte170m",
            "-color_range", "tv", "-metadata:s:v:0", "title=", str(dst)]
    return cmd


# ---------------------------------------------------------------------------------------------- the AI

def ensure_model(name: str) -> Path:
    path = MODELS_DIR / name
    if not path.exists():
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        print(f"downloading {name} from the official Real-ESRGAN release ...")
        tmp = path.with_suffix(".part")
        urllib.request.urlretrieve(MODEL_FILES[name], tmp)
        tmp.replace(path)
    return path


class Restorer:
    """Real-ESRGAN on the GPU in half precision. `fast` is the compact real-world video model, with
    --denoise blending its strong-denoise and weak-denoise weights (Real-ESRGAN's own DNI trick)."""

    def __init__(self, s: Settings):
        import torch
        import torch.nn.functional as F
        from spandrel import ModelLoader

        if not torch.cuda.is_available():
            raise SystemExit("PyTorch can't see a CUDA GPU. Install the CUDA build: "
                             "pip install --force-reinstall --no-deps torch torchvision "
                             "--index-url https://download.pytorch.org/whl/cu130")
        self.torch, self.F = torch, F
        self.dev = torch.device("cuda")
        torch.backends.cudnn.benchmark = True

        def load(name):
            sd = torch.load(ensure_model(name), map_location="cpu", weights_only=True)
            for key in ("params_ema", "params"):
                if key in sd:
                    return sd[key]
            return sd

        if s.model == "quality":
            sd = load("RealESRGAN_x4plus.pth")
        else:
            strong, weak = load("realesr-general-x4v3.pth"), load("realesr-general-wdn-x4v3.pth")
            d = min(max(s.denoise, 0.0), 1.0)
            sd = {k: d * strong[k] + (1 - d) * weak[k] for k in strong}
        desc = ModelLoader().load_from_state_dict(sd)
        self.scale = desc.scale
        self.model = desc.model.to(self.dev).half().eval()

    def __call__(self, frames, out_h: int, out_w: int):
        """uint8 NHWC numpy batch -> restored uint8 NHWC numpy batch at (out_h, out_w)."""
        torch, F = self.torch, self.F
        with torch.inference_mode():
            x = torch.from_numpy(frames).to(self.dev, non_blocking=True)
            x = x.permute(0, 3, 1, 2).half().div_(255)
            y = self.model(x).float()
            y = F.interpolate(y, size=(out_h, out_w), mode="bicubic", antialias=True, align_corners=False)
            y = y.clamp_(0, 1).mul_(255).round_().to(torch.uint8).permute(0, 2, 3, 1).contiguous()
            return y.cpu().numpy()


def restore(src: Path, dst: Path, s: Settings, ai: Restorer, log: Path,
            start: float | None = None, seconds: float | None = None, quiet: bool = False) -> dict:
    """Decode -> AI on the GPU -> NVENC encode, all through pipes (no frames on disk). Writes dst
    atomically: a .partial file that is renamed only once the result checks out."""
    import numpy as np

    info = probe(src)
    w, h = output_size(info, s.height)
    total = int((seconds or info.duration) * float(Fraction(info.fps))) or 1
    dst.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    partial = dst.with_name(dst.stem + ".partial" + dst.suffix)
    frame_bytes = info.width * info.height * 3

    errlog = open(log, "wb")
    dec = subprocess.Popen(decode_cmd(src, info, start, seconds), stdout=subprocess.PIPE, stderr=errlog,
                           bufsize=frame_bytes * 8)
    enc = subprocess.Popen(encode_cmd(src, partial, info, (w, h), s, start, seconds), stdin=subprocess.PIPE,
                           stderr=errlog, bufsize=w * h * 3 * 8)
    inq: queue.Queue = queue.Queue(maxsize=6)
    outq: queue.Queue = queue.Queue(maxsize=6)
    errors: list[BaseException] = []

    def reader():
        try:
            while True:
                buf = bytearray(frame_bytes * s.batch)
                view, got = memoryview(buf), 0
                while got < len(buf):
                    n = dec.stdout.readinto(view[got:])
                    if not n:
                        break
                    got += n
                n_frames = got // frame_bytes
                if n_frames:
                    arr = np.frombuffer(buf, np.uint8, n_frames * frame_bytes)
                    inq.put(arr.reshape(n_frames, info.height, info.width, 3))
                if got < len(buf):
                    break
        except BaseException as e:  # noqa: BLE001 - surfaced by the main thread
            errors.append(e)
        finally:
            inq.put(None)

    def writer():
        try:
            while (item := outq.get()) is not None:
                enc.stdin.write(memoryview(item).cast("B"))
            enc.stdin.close()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)
            while outq.get() is not None:  # drain so the GPU loop never blocks
                pass

    threads = [threading.Thread(target=reader, daemon=True), threading.Thread(target=writer, daemon=True)]
    for t in threads:
        t.start()
    t0 = last = time.monotonic()
    done = 0
    try:
        while (batch := inq.get()) is not None:
            outq.put(ai(batch, h, w))
            done += len(batch)
            now = time.monotonic()
            if not quiet and now - last >= 1:
                last = now
                fps = done / (now - t0)
                eta = max(total - done, 0) / fps if fps else 0
                print(f"\r    {min(done / total, 1):5.1%}  {done}/{total} frames  {fps:5.1f} fps  "
                      f"ETA {time.strftime('%H:%M:%S', time.gmtime(eta))}  ", end="", flush=True)
            if errors:
                break
        outq.put(None)
        for t in threads:
            t.join()
        enc.wait()
        dec.wait()
    except BaseException:
        for p in (dec, enc):
            p.kill()
        errlog.close()
        partial.unlink(missing_ok=True)
        raise
    finally:
        if not quiet:
            print("\r" + " " * 78 + "\r", end="")
    errlog.close()
    elapsed = time.monotonic() - t0

    problem = None
    if errors:
        problem = f"{type(errors[0]).__name__}: {errors[0]}"
    elif dec.returncode or enc.returncode:
        problem = f"ffmpeg failed (decode {dec.returncode}, encode {enc.returncode})"
    elif done < total * 0.98:
        problem = f"only {done} of ~{total} frames came out of the decoder"
    else:
        got = probe(partial)
        want = seconds or info.duration
        if abs(got.duration - want) > max(2.0, want * 0.01):
            problem = f"restored file is {got.duration:.1f} s long, source is {want:.1f} s"
    if problem:
        partial.unlink(missing_ok=True)
        tail = log.read_text("utf-8", "replace").strip().splitlines()[-3:]
        raise RuntimeError(problem + ("\n      " + "\n      ".join(tail) if tail else ""))
    partial.replace(dst)
    log.unlink(missing_ok=True)
    return {"frames": done, "seconds": round(elapsed, 1), "fps": round(done / elapsed, 1) if elapsed else 0,
            "in_res": f"{info.width}x{info.height}", "out_res": f"{w}x{h}"}


# ---------------------------------------------------------------------------------------------- manifest

def manifest_path(work: Path) -> Path:
    return work / "manifest.jsonl"


def read_manifest(work: Path) -> dict[str, dict]:
    """Latest entry per source path."""
    entries: dict[str, dict] = {}
    p = manifest_path(work)
    if p.exists():
        for line in p.read_text("utf-8").splitlines():
            if line.strip():
                e = json.loads(line)
                entries[e["src"]] = e
    return entries


def log_manifest(work: Path, entry: dict) -> None:
    work.mkdir(parents=True, exist_ok=True)
    entry["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(manifest_path(work), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def fmt_hours(h: float) -> str:
    return f"{h / 24:.1f} days" if h >= 48 else f"{h:.1f} hours"


# ---------------------------------------------------------------------------------------------- commands

def cmd_plan(a) -> None:
    conn = sqlite3.connect(db_path(a.db))
    kinds = [k.strip() for k in a.kinds.split(",") if k.strip()]
    # --match picks files by name or folder at any resolution (e.g. VHS recordings that are 640x480 but
    # rough); without it, everything at or under --max-height lines.
    matches = [m.lower() for m in a.match or []]
    rows = conn.execute(
        f"SELECT path, kind, width, height, video_codec, duration_s, size_bytes FROM media "
        f"WHERE available = 1 AND enabled = 1 AND height IS NOT NULL AND (? OR height <= ?) "
        f"AND kind IN ({','.join('?' * len(kinds))}) AND duration_s > 0",
        (bool(matches), a.max_height, *kinds)).fetchall()
    if matches:
        rows = [r for r in rows if any(m in r[0].lower() for m in matches)]
    done = {k for k, e in read_manifest(work_dir(a.work)).items() if e["status"] in {"done", "applied"}}
    plan = []
    for path, kind, w, h, codec, dur, size in rows:
        if path in done or not os.path.exists(path):
            continue
        kbps = (size or 0) * 8 / 1000 / dur
        plan.append({"path": path, "kind": kind, "width": w, "height": h, "codec": codec,
                     "minutes": round(dur / 60, 1), "size_mb": round((size or 0) / 1e6), "kbps": round(kbps)})
    # Worst first: lowest resolution, then lowest bitrate per pixel (the blockiest files).
    plan.sort(key=lambda r: (r["height"], r["kbps"] / max(r["width"] * r["height"], 1)))
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=PLAN_FIELDS)
        wr.writeheader()
        wr.writerows(plan)
    hours = sum(r["minutes"] for r in plan) / 60
    missing = len(rows) - len(plan) - len(done & {r[0] for r in rows})
    print(f"{len(plan)} files, {hours:.0f} hours of video, {sum(r['size_mb'] for r in plan) / 1000:.0f} GB "
          f"-> {a.out}")
    if missing:
        print(f"({missing} matching files aren't reachable right now and were left out; is the drive connected?)")
    speeds = [e["fps"] for e in read_manifest(work_dir(a.work)).values() if e.get("fps")]
    if speeds and plan:
        fps = sorted(speeds)[len(speeds) // 2]
        print(f"at the {fps:.0f} fps measured so far: about {fmt_hours(hours * 3600 * 29.97 / fps / 3600)}")
    print("Delete rows you want to skip, then: python tools/upscale.py run " + a.out)


def settings_from(a) -> Settings:
    return Settings(model=a.model, denoise=a.denoise, sharpen=a.sharpen, height=a.height,
                    codec=a.codec, cq=a.cq, stabilize=a.stabilize, batch=a.batch)


def cmd_preview(a) -> None:
    src = Path(a.file)
    work = work_dir(a.work)
    s = settings_from(a)
    info = probe(src)
    start = a.start if a.start is not None else max(0.0, min(info.duration * 0.3, info.duration - a.seconds))
    w, h = output_size(info, s.height)
    tag = f"{src.stem}-{int(start)}s-{s.model}-dn{s.denoise:g}-sh{s.sharpen:g}"
    out_dir = work / "previews"
    restored = out_dir / f"{tag}-restored.mkv"
    print(f"{src.name}: {info.width}x{info.height} -> {w}x{h}, {a.seconds:g} s from {start:.0f} s")
    stats = restore(src, restored, s, Restorer(s), work / "logs" / f"{tag}.log", start, a.seconds)
    # Left: the original scaled the ordinary way (what the station plays now). Right: restored.
    side = out_dir / f"{tag}-compare.mp4"
    still = out_dir / f"{tag}-compare.png"
    # setpts lines both sides up from their first frame (seeking in an AVI doesn't land at exactly 0).
    base = (f"[0:v]{''.join(f + ',' for f in info.deinterlace)}scale={w}:{h}:flags=bicubic,setsar=1,"
            f"setpts=PTS-STARTPTS[a];[1:v]setsar=1,setpts=PTS-STARTPTS[b];[a][b]hstack")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{a.seconds:.3f}", "-i", str(src),
                    "-i", str(restored), "-filter_complex", base + "[v]", "-map", "[v]", "-map", "1:a?",
                    "-c:v", "h264_nvenc", "-cq", "18", "-c:a", "aac", str(side)], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a.seconds / 2:.3f}", "-i", str(side),
                    "-frames:v", "1", str(still)], check=True)
    print(f"  {stats['fps']} fps on the GPU")
    print(f"  side by side (left original, right restored): {side}")
    print(f"  still frame: {still}")
    print(f"  restored clip on its own: {restored}  ({restored.stat().st_size / 1e6:.1f} MB for {a.seconds:g} s)")


def cmd_run(a) -> None:
    work = work_dir(a.work)
    s = settings_from(a)
    rows = list(csv.DictReader(open(a.plan, encoding="utf-8")))
    seen = read_manifest(work)
    todo = [r for r in rows if seen.get(r["path"], {}).get("status") not in {"done", "applied"}]
    print(f"{len(rows) - len(todo)} of {len(rows)} already restored; {len(todo)} to go. Work folder: {work}")
    if not todo:
        return
    ai = Restorer(s)
    deadline = time.monotonic() + a.hours * 3600 if a.hours else None
    ok = failed = 0
    try:
        for i, r in enumerate(todo[:a.limit] if a.limit else todo, 1):
            if deadline and time.monotonic() > deadline:
                print(f"--hours {a.hours:g} reached; re-run to continue.")
                break
            src = Path(r["path"])
            if not src.exists():
                print(f"[{i}/{len(todo)}] missing, skipped: {src}")
                continue
            dst = staged_path(work, src)
            st = src.stat()
            print(f"[{i}/{len(todo)}] {src}  ({r['width']}x{r['height']}, {r['minutes']} min)")
            try:
                stats = restore(src, dst, s, ai, work / "logs" / f"{src.stem}.log")
            except RuntimeError as e:
                failed += 1
                print(f"    FAILED: {e}")
                log_manifest(work, {"src": str(src), "status": "failed", "error": str(e).splitlines()[0]})
                continue
            ok += 1
            new = dst.stat().st_size
            print(f"    done in {stats['seconds'] / 60:.1f} min at {stats['fps']} fps, "
                  f"{st.st_size / 1e6:.0f} MB -> {new / 1e6:.0f} MB")
            log_manifest(work, {"src": str(src), "status": "done", "out": str(dst), "src_size": st.st_size,
                                "src_mtime": st.st_mtime, "out_size": new, **stats, "settings": asdict(s)})
    except KeyboardInterrupt:
        print("\nstopped; the file in progress was discarded. Re-run the same command to resume.")
    print(f"{ok} restored, {failed} failed. Review a few, then: python tools/upscale.py apply")


def cmd_status(a) -> None:
    work = work_dir(a.work)
    m = read_manifest(work)
    by = {k: [e for e in m.values() if e["status"] == k] for k in ("done", "applied", "failed")}
    fin = by["done"] + by["applied"]
    before = sum(e.get("src_size", 0) for e in fin) / 1e9
    after = sum(e["out_size"] for e in fin if isinstance(e.get("out_size"), int)) / 1e9
    print(f"work folder: {work}")
    print(f"restored, waiting for apply: {len(by['done'])}   applied: {len(by['applied'])}   "
          f"failed: {len(by['failed'])}")
    if fin:
        fps = sorted(e["fps"] for e in fin)[len(fin) // 2]
        print(f"size: {before:.1f} GB of originals -> {after:.1f} GB restored; median speed {fps} fps")
    for e in by["failed"][-5:]:
        print(f"  failed: {e['src']}: {e.get('error', '')}")


def relink(conn: sqlite3.Connection, old: str, new: str) -> str:
    if old == new:
        return ""
    if conn.execute("SELECT 1 FROM media WHERE path = ?", (new,)).fetchone():
        return "new path already in the database; left as is"
    conn.execute("UPDATE media SET path = ? WHERE path = ?", (new, old))
    return ""


def cmd_apply(a) -> None:
    work = work_dir(a.work)
    m = read_manifest(work)
    ready = [e for e in m.values() if e["status"] == "done"]
    if not ready:
        print("nothing waiting to be applied")
        return
    conn = sqlite3.connect(db_path(a.db), timeout=30)
    undo_file = Path(f"upscale-undo-{time.strftime('%Y%m%d-%H%M%S')}.csv")
    undo_rows = []
    applied = skipped = 0
    for e in ready:
        src, out = Path(e["src"]), Path(e["out"])
        final = src.with_suffix(out.suffix)
        backup = backup_path(work, src)
        try:
            st = src.stat()
        except FileNotFoundError:
            print(f"  skipped, original no longer there: {src}")
            skipped += 1
            continue
        if st.st_size != e["src_size"] or st.st_mtime != e["src_mtime"]:
            print(f"  skipped, original changed since it was restored (re-plan it): {src}")
            skipped += 1
            continue
        if not out.exists() or (final != src and final.exists()):
            print(f"  skipped, {'restored file missing' if not out.exists() else 'target exists'}: {final}")
            skipped += 1
            continue
        backup.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(src, backup)
        except OSError as err:
            print(f"  skipped, couldn't move the original (playing right now?): {src} ({err})")
            skipped += 1
            continue
        try:
            shutil.move(out, final)
        except OSError as err:
            shutil.move(backup, src)
            print(f"  skipped, couldn't move the restored file into place: {final} ({err})")
            skipped += 1
            continue
        note = relink(conn, str(src), str(final))
        conn.commit()
        undo_rows.append({"original": str(src), "backup": str(backup), "restored": str(final), "note": note})
        log_manifest(work, {**e, "status": "applied", "final": str(final), "backup": str(backup)})
        applied += 1
        print(f"  {src.name} -> {final.name}" + (f"  ({note})" if note else ""))
    conn.close()
    if undo_rows:
        with open(undo_file, "w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fieldnames=["original", "backup", "restored", "note"])
            wr.writeheader()
            wr.writerows(undo_rows)
    print(f"{applied} applied, {skipped} skipped" + (f"; undo file: {undo_file}" if undo_rows else ""))
    print(f"Originals are in {work / 'originals'}. Delete them yourself once you're happy with the results.")


def cmd_undo(a) -> None:
    work = work_dir(a.work)
    conn = sqlite3.connect(db_path(a.db), timeout=30)
    m = read_manifest(work)
    n = 0
    for r in reversed(list(csv.DictReader(open(a.undo, encoding="utf-8")))):
        orig, backup, restored = Path(r["original"]), Path(r["backup"]), Path(r["restored"])
        if not backup.exists():
            print(f"  backup missing, left as is: {backup}")
            continue
        try:
            if restored.exists():
                staged = staged_path(work, orig)
                staged.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(restored, staged)  # back to staging, so it can be re-applied
            shutil.move(backup, orig)
        except OSError as err:
            print(f"  couldn't undo {orig}: {err}")
            continue
        relink(conn, str(restored), str(orig))
        conn.commit()
        e = m.get(str(orig))
        if e:
            log_manifest(work, {**e, "status": "done", "out": str(staged_path(work, orig))})
        n += 1
    conn.close()
    print(f"{n} originals restored to the library")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--work", help="work folder (default: [upscale] work_dir in config/station.toml)")
    ap.add_argument("--db", help="station database (default: from config/station.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def tuning(p):
        p.add_argument("--model", choices=["fast", "quality"], default="fast")
        p.add_argument("--denoise", type=float, default=0.5, help="0 keeps grain, 1 scrubs hardest (fast model)")
        p.add_argument("--sharpen", type=float, default=0.3, help="extra sharpening after restoring, 0-1")
        p.add_argument("--height", type=int, default=480, help="output lines (the CRT shows ~480)")
        p.add_argument("--codec", choices=["hevc", "h264"], default="hevc")
        p.add_argument("--cq", type=int, default=28, help="encoder quality, lower = bigger/better")
        p.add_argument("--stabilize", type=float, default=4.0,
                       help="temporal smoothing against AI shimmer, 0 = off (smaller files when on)")
        p.add_argument("--batch", type=int, default=4, help="frames per GPU batch")

    p = sub.add_parser("plan", help="list low-quality files, worst first, into a CSV")
    p.add_argument("--max-height", type=int, default=479, help="include files this many lines or fewer")
    p.add_argument("--match", action="append", metavar="TEXT",
                   help="only files whose path contains TEXT, at any resolution (repeatable), "
                        "e.g. --match MonsterVision")
    p.add_argument("--kinds", default="program,short,commercial,bumper")
    p.add_argument("--out", default="upscale-plan.csv")
    p = sub.add_parser("preview", help="restore a short clip and make a before/after comparison")
    p.add_argument("file")
    p.add_argument("--start", type=float, help="seconds in (default: 30%% of the way through)")
    p.add_argument("--seconds", type=float, default=20)
    tuning(p)
    p = sub.add_parser("run", help="restore every file in a plan into the work folder (resumable)")
    p.add_argument("plan")
    p.add_argument("--limit", type=int, help="stop after this many files")
    p.add_argument("--hours", type=float, help="start no new file after this many hours")
    tuning(p)
    sub.add_parser("status", help="progress and space saved")
    sub.add_parser("apply", help="swap restored files into the library (originals kept in the work folder)")
    p = sub.add_parser("undo", help="put the originals from an apply back")
    p.add_argument("undo")

    a = ap.parse_args(argv)
    try:
        {"plan": cmd_plan, "preview": cmd_preview, "run": cmd_run, "status": cmd_status,
         "apply": cmd_apply, "undo": cmd_undo}[a.cmd](a)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
