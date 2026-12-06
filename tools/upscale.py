"""AI cleanup for low-quality video: removes compression blocks, mosquito noise and smear, sharpens,
and re-encodes small. Runs on the Windows PC's NVIDIA GPU (built for an RTX 3090), not on the Pi.

The CRT shows about 480 lines, so each file is restored at 4x by Real-ESRGAN and scaled back down to
clean, square-pixel 480p. The AI works as a restorer rather than a resolution boost, and the output stays
small: clean video compresses far better than noisy video, and it is encoded as HEVC on the GPU (NVENC).

    python tools/upscale.py ui                           # the Restore page: browse, preview, queue, swap in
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
--cq (encoder quality: lower = bigger and better; 32 default), --codec hevc|h264, --height (480).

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
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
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
# The same files the station's scanner reads (station/library/scanner.py).
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mkv", ".avi", ".mov", ".mpg", ".mpeg", ".ts", ".m2ts", ".webm",
                    ".wmv", ".flv", ".vob", ".ogv", ".3gp", ".divx"}
SKIP_FOLDERS_LOWER = {"system volume information", "lost+found", "recycler", "recycled", "$recycle.bin"}


# ---------------------------------------------------------------------------------------------- settings

@dataclass
class Settings:
    model: str = "fast"
    denoise: float = 0.5
    sharpen: float = 0.3
    height: int = 480
    codec: str = "hevc"
    cq: int = 32
    stabilize: float = 4.0
    batch: int = 4
    edges: bool = True   # paint tape junk around the picture black (see detect_edges)
    focus: float = 0.8   # 0-1: keep out-of-focus areas soft instead of letting the AI paint them (see guard)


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
    edges: tuple[int, int, int, int] = (0, 0, 0, 0)  # left, right, top, bottom: source pixels to paint black

    @property
    def deinterlace(self) -> list[str]:
        return [f"bwdif=mode=send_frame:parity={self.field}"] if self.field else []

    @property
    def mask(self) -> list[str]:
        l, r, t, b = self.edges
        return [f"fillborders=left={l}:right={r}:top={t}:bottom={b}:mode=fixed:color=black"] if any(self.edges) else []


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


EDGE_ROWS = 0.04   # most of the height that counts as top or bottom junk (19 lines of 480)
EDGE_COLS = 0.08   # most of the width that counts as a side bar (51 of 640 pixels)


def edges_from_frames(f) -> tuple[int, int, int, int]:
    """(left, right, top, bottom) from grey frames shaped (n, h, w), sampled across the file.

    Top and bottom: VHS captures carry a band of torn, jittering lines at the bottom (head switching) and
    often caption data and half-lines at the top. Those rows differ from the row two above them (same
    field) far more than the picture just inside does. Sides: columns that are black in nine of ten
    sampled frames are a capture bar; their ragged inner edge gets two pixels of margin."""
    import numpy as np

    n, h, w = f.shape
    vd = np.median(np.abs(f[:, 2:] - f[:, :-2]).mean(axis=2), axis=0)   # vd[y]: row y against row y + 2
    rows = max(2, int(h * EDGE_ROWS))

    def run(scores, ref):
        ref = max(float(ref), 1.0)   # in flat or black areas the ratio means nothing
        k = 0
        while k < rows and scores[k] > 2.0 * ref:
            k += 1
        return min(k + 1, rows) if k else 0

    top = run([vd[k] for k in range(rows)], np.median(vd[rows:3 * rows]))
    bottom = run([vd[h - 3 - k] for k in range(rows)], np.median(vd[h - 2 - 3 * rows:h - 2 - rows]))

    cols = max(2, int(w * EDGE_COLS))
    # Capture bars measure 1-8 here; the darkest film picture seen at an edge (Plan 9 night scenes) 18-33.
    dark = np.percentile(f.mean(axis=1), 90, axis=0) < 12   # per column

    def side(order):
        k = 0
        while k < cols and dark[order[k]]:
            k += 1
        return min(k + 2, cols) if k else 0

    return side(range(w)), side(range(w - 1, -1, -1)), top, bottom


def detect_edges(path: Path, info: Source) -> tuple[int, int, int, int]:
    """Look at 48 frames from across the file for tape junk around the picture (standard definition only:
    digital and HD transfers don't have it)."""
    import numpy as np

    w, h = info.width, info.height
    frames = []
    for at in (0.15, 0.3, 0.45, 0.6, 0.75, 0.9):
        try:
            raw = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{info.duration * at:.1f}",
                                  "-i", str(path), "-map", "0:v:0", "-vf", r"select=not(mod(n\,5))",
                                  "-fps_mode", "passthrough", "-frames:v", "8", "-pix_fmt", "gray",
                                  "-f", "rawvideo", "-"], capture_output=True, timeout=120).stdout
        except subprocess.TimeoutExpired:
            continue
        k = len(raw) // (w * h)
        if k:
            frames.append(np.frombuffer(raw[:k * w * h], np.uint8).reshape(k, h, w))
    if sum(len(x) for x in frames) < 12:
        return (0, 0, 0, 0)
    return edges_from_frames(np.concatenate(frames).astype(np.float32))


def probe(path: Path, analyze: bool = True) -> Source:
    """What's in the file. analyze=False skips looking at the picture (interlacing, tape edges)."""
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
             or ("" if order == "progressive" or not analyze else detect_fields(path, duration)))
    src = Source(
        width=v["width"], height=v["height"], sar=sar,
        fps=parse_rate(v.get("avg_frame_rate"), v.get("r_frame_rate")),
        field=field,
        duration=duration,
        audio=[s.get("codec_name", "") for s in streams if s.get("codec_type") == "audio"],
        subs=[s.get("codec_name", "") for s in streams if s.get("codec_type") == "subtitle"],
    )
    if analyze and src.height <= 576 and duration > 30:
        src.edges = detect_edges(path, src)
    return src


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

def decode_size(info: Source, height: int) -> tuple[int, int]:
    """The frame size handed to the AI. Anything taller than the output is shrunk to it first: the AI works
    at 4x, so a 1080p frame would mean an 8K picture for a 480-line result, about 5x slower for nothing."""
    if info.height <= height:
        return info.width, info.height
    return max(2, round(info.width * height / info.height / 2) * 2), height


def decode_cmd(src: Path, info: Source, start: float | None, seconds: float | None,
               size: tuple[int, int] | None = None) -> list[str]:
    vf = info.mask + info.deinterlace + ([f"scale={size[0]}:{size[1]}:flags=area"] if size and size != (info.width, info.height)
                             else []) + ["format=rgb24"]
    cmd = ["ffmpeg", "-v", "error", "-nostdin"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if seconds:
        cmd += ["-t", f"{seconds:.3f}"]
    return cmd + ["-map", "0:v:0", "-an", "-sn", "-dn", "-sws_flags", "bicubic+accurate_rnd+full_chroma_int",
                  "-vf", ",".join(vf), "-fps_mode", "cfr", "-r", info.fps,
                  "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]


def muxer_args(dst: Path) -> list[str]:
    """Name the container outright: by extension alone ffmpeg writes .m4v as an iPod file, which can't
    hold HEVC. (A .partial suffix in the name would also confuse the guess.)"""
    fmt = {".mp4": "mp4", ".m4v": "mp4", ".mov": "mov", ".mkv": "matroska"}.get(dst.suffix.lower())
    return ["-f", fmt] if fmt else []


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
            "-color_range", "tv", "-metadata:s:v:0", "title=", *muxer_args(dst), str(dst)]
    return cmd


# ---------------------------------------------------------------------------------------------- the AI

def models_dir() -> Path:
    """<data_dir>/models, next to the station database (data_dir from config/station.toml)."""
    return db_path(None).parent / "models"


def ensure_model(name: str) -> Path:
    path = models_dir() / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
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

    def _gauss(self, x, sigma: float):
        F = self.F
        r = max(1, int(sigma * 3))
        k = self.torch.arange(-r, r + 1, device=x.device, dtype=x.dtype)
        k = self.torch.exp(-k * k / (2 * sigma * sigma))
        k = k / k.sum()
        c = x.shape[1]
        x = F.conv2d(F.pad(x, (r, r, 0, 0), mode="replicate"), k.view(1, 1, 1, -1).repeat(c, 1, 1, 1), groups=c)
        return F.conv2d(F.pad(x, (0, 0, r, r), mode="replicate"), k.view(1, 1, -1, 1).repeat(c, 1, 1, 1), groups=c)

    def guard(self, x, y, strength: float):
        """Undo contrast the AI invented. Where the source is out of focus (a soft background behind an
        actor) the AI can't tell deliberate blur from damage and paints it into hard-edged blobs. Compare
        mid-scale detail in the AI's picture with the source's: removing blocks and noise lowers it, so
        that cleanup is untouched; where the AI raised it a lot, blend toward a smoothed copy of its own
        result (still clean, but soft again). x: source batch (N,3,h,w); y: AI result at output size."""
        g = self._gauss
        coef = self.torch.tensor([0.299, 0.587, 0.114], device=y.device).view(1, 3, 1, 1)
        yd = self.F.interpolate(y, size=x.shape[-2:], mode="area") if y.shape[-2:] != x.shape[-2:] else y

        def energy(img):
            lum = (img * coef).sum(1, keepdim=True)
            return g((g(lum, 1.0) - g(lum, 3.0)) ** 2, 4.0)

        gain = self.torch.sqrt((energy(yd) + 1e-5) / (energy(x) + 1e-5))
        lo = 1.1 + 0.6 * (1 - strength)          # strength 1: pull back from 1.1x invented contrast
        keep = 1 - ((gain - lo) / 0.4).clamp(0, 1)
        keep = g(keep, 2.0)
        keep = keep * keep * (3 - 2 * keep)
        keep = self.F.interpolate(keep, size=y.shape[-2:], mode="bilinear", align_corners=False)
        if float(keep.min()) > 0.995:
            return y
        return keep * y + (1 - keep) * g(y, 4.0)

    def __call__(self, frames, out_h: int, out_w: int, focus: float = 0.0):
        """uint8 NHWC numpy batch -> restored uint8 NHWC numpy batch at (out_h, out_w)."""
        torch, F = self.torch, self.F
        with torch.inference_mode():
            x = torch.from_numpy(frames).to(self.dev, non_blocking=True)
            x = x.permute(0, 3, 1, 2).half().div_(255)
            y = self.model(x).float()
            y = F.interpolate(y, size=(out_h, out_w), mode="bicubic", antialias=True, align_corners=False)
            if focus > 0:
                y = self.guard(x.float(), y, min(focus, 1.0))
            y = y.clamp_(0, 1).mul_(255).round_().to(torch.uint8).permute(0, 2, 3, 1).contiguous()
            return y.cpu().numpy()


class Cancelled(Exception):
    pass


def _drain(q: queue.Queue) -> None:
    """Empty a frame queue until its reader signs off (None), so the reader thread can finish."""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            if q.get(timeout=1) is None:
                return
        except queue.Empty:
            pass


def _remove(path: Path) -> None:
    """Delete a half-written file, retrying briefly while Windows releases it; never raises."""
    for _ in range(20):
        try:
            path.unlink(missing_ok=True)
            return
        except OSError:
            time.sleep(0.25)


def restore(src: Path, dst: Path, s: Settings, ai: Restorer, log: Path,
            start: float | None = None, seconds: float | None = None, quiet: bool = False,
            progress=None, cancel: threading.Event | None = None, info: Source | None = None) -> dict:
    """Decode -> AI on the GPU -> NVENC encode, all through pipes (no frames on disk). Writes dst
    atomically: a .partial file that is renamed only once the result checks out. progress(done, total,
    fps) is called about twice a second; setting `cancel` stops it and raises Cancelled."""
    import numpy as np

    info = info or probe(src)
    if not s.edges:
        info = replace(info, edges=(0, 0, 0, 0))
    w, h = output_size(info, s.height)
    total =int((seconds or info.duration) * float(Fraction(info.fps))) or 1
    dst.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    partial = dst.with_name(dst.stem + ".partial" + dst.suffix)
    in_w, in_h = decode_size(info, s.height)
    frame_bytes = in_w * in_h * 3

    errlog = open(log, "wb")
    dec = subprocess.Popen(decode_cmd(src, info, start, seconds, (in_w, in_h)), stdout=subprocess.PIPE, stderr=errlog,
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
                    inq.put(arr.reshape(n_frames, in_h, in_w, 3))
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
            outq.put(ai(batch, h, w, s.focus))
            done += len(batch)
            now = time.monotonic()
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if progress and now - last >= 0.5:
                last = now
                progress(min(done, total), total, done / (now - t0))
            elif not quiet and not progress and now - last >= 1:
                last = now
                fps = done / (now - t0)
                eta = max(total - done, 0) / fps if fps else 0
                print(f"\r    {min(done / total, 1):5.1%}  {done}/{total} frames  {fps:5.1f} fps  "
                      f"ETA {time.strftime('%H:%M:%S', time.gmtime(eta))}  ", end="", flush=True)
            if errors:
                break
        outq.put(None)
        if batch is not None:
            # Stopped early because the encoder or decoder failed: end both, so the reader isn't left
            # blocked on a full queue (joining it would then wait forever).
            for p in (dec, enc):
                p.kill()
            _drain(inq)
        for t in threads:
            t.join()
        enc.wait()
        dec.wait()
    except BaseException:
        for p in (dec, enc):
            p.kill()
        for p in (dec, enc):
            try:
                p.wait(10)  # Windows keeps the file locked until the process has really gone
            except subprocess.TimeoutExpired:
                pass
        _drain(inq)
        errlog.close()
        _remove(partial)
        raise
    finally:
        if not quiet and not progress:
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
        got = probe(partial, analyze=False)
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
                    codec=a.codec, cq=a.cq, stabilize=a.stabilize, batch=a.batch,
                    edges=not a.keep_edges, focus=a.focus)


def make_preview(src: Path, s: Settings, ai: Restorer, work: Path, start: float | None = None,
                 seconds: float = 20, progress=None, cancel=None, info: Source | None = None) -> dict:
    """Restore a short clip and make what's needed to compare it: a still of each side at the same moment
    and a browser-playable clip of each side (H.264), all at the restored file's size."""
    info = info or probe(src)
    if start is None:
        start = max(0.0, min(info.duration * 0.3, info.duration - seconds))
    w, h = output_size(info, s.height)
    tag = f"{src.stem}-{int(start)}s-{s.model}-dn{s.denoise:g}-sh{s.sharpen:g}-cq{s.cq}-fg{s.focus:g}{'' if s.edges else '-e0'}"
    out = work / "previews"
    restored = out / f"{tag}-restored.mkv"
    stats = restore(src, restored, s, ai, work / "logs" / f"{tag}.log", start, seconds, quiet=True,
                    progress=progress, cancel=cancel, info=info)
    files = {k: out / f"{tag}-{k}" for k in ("before.png", "after.png", "before.mp4", "after.mp4")}
    mid = seconds / 2
    deint = "".join(f + "," for f in info.deinterlace)
    scale = f"scale={w}:{h}:flags=bicubic,setsar=1"  # the original as the station shows it today
    run = lambda *a: subprocess.run(["ffmpeg", "-y", "-v", "error", "-nostdin", *a], check=True)  # noqa: E731
    # Each side is seeked on its own: exact on the restored clip (it starts at 0) and on the original.
    run("-ss", f"{start + mid:.3f}", "-i", str(src), "-frames:v", "1", "-vf", deint + scale,
        str(files["before.png"]))
    run("-ss", f"{mid:.3f}", "-i", str(restored), "-frames:v", "1", str(files["after.png"]))
    h264 = ["-c:v", "h264_nvenc", "-cq", "19", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart"]
    run("-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(src), "-vf", deint + scale,
        "-map", "0:v:0", "-map", "0:a:0?", *h264, str(files["before.mp4"]))
    run("-i", str(restored), "-map", "0:v:0", "-map", "0:a:0?", *h264, str(files["after.mp4"]))
    return {"start": start, "seconds": seconds, "in_res": f"{info.width}x{info.height}", "out_res": f"{w}x{h}",
            "interlaced": bool(info.field), "fps": stats["fps"], "restored": restored,
            "edges": list(info.edges) if s.edges else [0, 0, 0, 0],
            "mb_per_hour": round(restored.stat().st_size / 1e6 * 3600 / seconds),
            "src_mb_per_hour": round(src.stat().st_size / 1e6 * 3600 / info.duration) if info.duration else None,
            **files}


def cmd_preview(a) -> None:
    src = Path(a.file)
    work = work_dir(a.work)
    s = settings_from(a)
    info = probe(src)
    print(f"{src.name}: {info.width}x{info.height}{' interlaced' if info.field else ''}, "
          f"{a.seconds:g} s clip")
    if any(info.edges) and s.edges:
        print("  tape edges painted black (left, right, top, bottom px): " + ", ".join(map(str, info.edges)))
    r = make_preview(src, s, Restorer(s), work, a.start, a.seconds, info=info)
    print(f"  {r['fps']} fps on the GPU; restored size ~{r['mb_per_hour']} MB per hour "
          f"(original {r['src_mb_per_hour']} MB per hour)")
    print(f"  before still: {r['before.png']}")
    print(f"  after still:  {r['after.png']}")
    print(f"  before clip:  {r['before.mp4']}")
    print(f"  after clip:   {r['after.mp4']}")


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


def apply_one(work: Path, e: dict, conn: sqlite3.Connection | None) -> dict:
    """Swap one restored file into the library: original to <work>/originals, restored into its place.
    With conn, a changed name (.avi -> .mkv) is relinked in that database. Raises RuntimeError(reason)."""
    src, out = Path(e["src"]), Path(e["out"])
    final = src.with_suffix(out.suffix)
    backup = backup_path(work, src)
    try:
        st = src.stat()
    except FileNotFoundError:
        raise RuntimeError("the original is no longer there") from None
    if st.st_size != e["src_size"] or st.st_mtime != e["src_mtime"]:
        raise RuntimeError("the original changed since it was restored; restore it again")
    if not out.exists():
        raise RuntimeError(f"restored file missing: {out}")
    if final != src and final.exists():
        raise RuntimeError(f"{final.name} already exists")
    backup.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(src, backup)
    except OSError as err:
        raise RuntimeError(f"couldn't move the original (playing right now?): {err}") from None
    try:
        shutil.move(out, final)
    except OSError as err:
        shutil.move(backup, src)
        raise RuntimeError(f"couldn't move the restored file into place: {err}") from None
    note = ""
    if conn is not None:
        note = relink(conn, str(src), str(final))
        conn.commit()
    entry = {**e, "status": "applied", "final": str(final), "backup": str(backup)}
    log_manifest(work, entry)
    return {"original": str(src), "backup": str(backup), "restored": str(final), "note": note}


def undo_one(work: Path, orig: Path, backup: Path, restored: Path, conn: sqlite3.Connection | None) -> None:
    """Put an original back; the restored file goes back to staging so it can be applied again."""
    if not backup.exists():
        raise RuntimeError(f"backup missing: {backup}")
    staged = staged_path(work, orig)
    try:
        if restored.exists():
            staged.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(restored, staged)
        shutil.move(backup, orig)
    except OSError as err:
        raise RuntimeError(f"couldn't undo {orig.name}: {err}") from None
    if conn is not None:
        relink(conn, str(restored), str(orig))
        conn.commit()
    e = read_manifest(work).get(str(orig))
    if e:
        log_manifest(work, {**e, "status": "done", "out": str(staged)})


def cmd_apply(a) -> None:
    work = work_dir(a.work)
    ready = [e for e in read_manifest(work).values() if e["status"] == "done"]
    if not ready:
        print("nothing waiting to be applied")
        return
    conn = sqlite3.connect(db_path(a.db), timeout=30)
    undo_file = Path(f"upscale-undo-{time.strftime('%Y%m%d-%H%M%S')}.csv")
    undo_rows = []
    for e in ready:
        try:
            row = apply_one(work, e, conn)
        except RuntimeError as err:
            print(f"  skipped {Path(e['src']).name}: {err}")
            continue
        undo_rows.append(row)
        print(f"  {Path(row['original']).name} -> {Path(row['restored']).name}"
              + (f"  ({row['note']})" if row["note"] else ""))
    conn.close()
    if undo_rows:
        with open(undo_file, "w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fieldnames=["original", "backup", "restored", "note"])
            wr.writeheader()
            wr.writerows(undo_rows)
    print(f"{len(undo_rows)} applied, {len(ready) - len(undo_rows)} skipped"
          + (f"; undo file: {undo_file}" if undo_rows else ""))
    print(f"Originals are in {work / 'originals'}. Delete them yourself once you're happy with the results.")


def cmd_undo(a) -> None:
    work = work_dir(a.work)
    conn = sqlite3.connect(db_path(a.db), timeout=30)
    n = 0
    for r in reversed(list(csv.DictReader(open(a.undo, encoding="utf-8")))):
        try:
            undo_one(work, Path(r["original"]), Path(r["backup"]), Path(r["restored"]), conn)
            n += 1
        except RuntimeError as err:
            print(f"  {err}")
    conn.close()
    print(f"{n} originals restored to the library")


def cmd_ui(a) -> None:
    import upscale_ui
    upscale_ui.serve(work_dir(a.work), a.library, a.port, a.pi, open_browser=not a.no_browser)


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
        p.add_argument("--cq", type=int, default=32, help="encoder quality, lower = bigger/better")
        p.add_argument("--stabilize", type=float, default=4.0,
                       help="temporal smoothing against AI shimmer, 0 = off (smaller files when on)")
        p.add_argument("--batch", type=int, default=4, help="frames per GPU batch")
        p.add_argument("--focus", type=float, default=0.8,
                       help="keep out-of-focus backgrounds soft, 0 = off, 1 = strongest")
        p.add_argument("--keep-edges", action="store_true",
                       help="don't paint tape junk at the picture's edges black (SD captures)")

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
    p = sub.add_parser("ui", help="open the web page on this PC: browse, preview, queue and apply")
    p.add_argument("--library", help="library folder (default: [upscale] library in config/station.toml)")
    p.add_argument("--pi", help="station address, to rescan after applying (default: [upscale] station)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")

    a = ap.parse_args(argv)
    try:
        {"plan": cmd_plan, "preview": cmd_preview, "run": cmd_run, "status": cmd_status,
         "apply": cmd_apply, "undo": cmd_undo, "ui": cmd_ui}[a.cmd](a)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
