"""Typed configuration loaded from TOML.

Every setting has a sensible default so the station runs with no config file at all.
"""

from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from station import settings

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "station.toml"

log = logging.getLogger(__name__)


@dataclass
class StationConfig:
    name: str = "WRTV"
    channel: int = 3
    tagline: str = "Broadcasting from somewhere else"


@dataclass
class LibraryConfig:
    paths: list[Path] = field(default_factory=lambda: [PROJECT_ROOT / "media"])
    ffprobe_path: str = "ffprobe"
    ffmpeg_path: str = "ffmpeg"
    scan_on_start: bool = True
    look_up_cast: bool = True       # directors and casts from Wikipedia (library/wiki.py); it's sent titles and years


@dataclass
class ScheduleConfig:
    slot_minutes: int = 30
    horizon_hours: float = 48
    program_cooldown_hours: float = 72
    series_cooldown_hours: float = 20      # a sequential series airs at most about once a day by default
    filler_cooldown_minutes: float = 90
    duplicates: str = "jellyfin"           # which copy airs of a title that's on the drive and in Jellyfin: jellyfin, station or both
    sign_off: bool = False                 # go off the air at night, after the program that's on (see scheduling/signoff.py)
    sign_off_min: int = 120                # minutes after midnight: 120 = 2:00 AM
    sign_off_weekend_min: int = 120        # the same for Friday and Saturday nights
    sign_on_min: int = 360                 # 6:00 AM

    @property
    def slot_s(self) -> float:
        return self.slot_minutes * 60.0


@dataclass
class PlayoutConfig:
    backend: str = "mpv"  # "mpv" | "simulate"
    mpv_path: str = "mpv"
    ipc_path: str | None = None
    fullscreen: bool = False
    drift_tolerance_s: float = 2.5
    output: str = ""  # what a Pi with no desktop is plugged into: "hdmi" | "crt" | "composite" (see playout/screen.py)
    extra_args: list[str] = field(default_factory=list)
    standby_image: str = ""  # test card shown during "please stand by"; empty = text on black


@dataclass
class DirectorConfig:
    """The AI programming director. Optional: the station broadcasts fine without it."""
    enabled: bool = True
    model: str = "claude-opus-5-5"
    effort: str = "medium"                 # low | medium | high | xhigh | max
    api_key_env: str = "ANTHROPIC_API_KEY"  # name of the env var holding the key (never the key itself)
    base_url: str | None = None            # an Anthropic-compatible endpoint, e.g. a local Ollama server
    max_steps: int = 24                    # tool-use rounds per request before the director must stop


@dataclass
class WebConfig:
    host: str = "0.0.0.0"
    port: int = 8080


@dataclass
class UpdatesConfig:
    check: bool = True      # ask GitHub once a day whether there's a new version; installing is always your choice


@dataclass
class Config:
    station: StationConfig = field(default_factory=StationConfig)
    library: LibraryConfig = field(default_factory=LibraryConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    playout: PlayoutConfig = field(default_factory=PlayoutConfig)
    web: WebConfig = field(default_factory=WebConfig)
    director: DirectorConfig = field(default_factory=DirectorConfig)
    updates: UpdatesConfig = field(default_factory=UpdatesConfig)
    data_dir: Path = PROJECT_ROOT / "data"
    path: Path | None = None      # the file this came from

    @property
    def db_path(self) -> Path:
        return self.data_dir / "station.db"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def thumb_dir(self) -> Path:
        return self.data_dir / "thumbs"


def resolve_path(p: str | Path) -> Path:
    path = Path(p).expanduser()
    return path if path.is_absolute() else (PROJECT_ROOT / path)


def _section(cls, data: dict, name: str):
    allowed = {f.name for f in fields(cls)}
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"Unknown setting(s) in [{name}]: {', '.join(sorted(unknown))}")
    return cls(**data)


def load_config(path: Path | None = None) -> Config:
    """Load config from TOML. Missing file -> defaults (with a warning)."""
    path = path or DEFAULT_CONFIG_PATH
    raw: dict = {}
    if path.exists():
        # utf-8-sig: tolerate the byte-order mark Windows editors like to add.
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    else:
        log.warning("No config at %s; using defaults (see config/station.example.toml)", path)

    cfg = Config(
        station=_section(StationConfig, raw.get("station", {}), "station"),
        library=_section(LibraryConfig, raw.get("library", {}), "library"),
        schedule=_section(ScheduleConfig, raw.get("schedule", {}), "schedule"),
        playout=_section(PlayoutConfig, raw.get("playout", {}), "playout"),
        web=_section(WebConfig, raw.get("web", {}), "web"),
        director=_section(DirectorConfig, raw.get("director", {}), "director"),
        updates=_section(UpdatesConfig, raw.get("updates", {}), "updates"),
        data_dir=resolve_path(raw.get("data_dir", "data")),
        path=path.resolve() if path.exists() else None,
    )
    cfg.library.paths = [resolve_path(p) for p in cfg.library.paths]
    if cfg.playout.standby_image:
        cfg.playout.standby_image = str(resolve_path(cfg.playout.standby_image))
    if cfg.playout.backend not in ("mpv", "simulate"):
        raise ValueError(f"playout.backend must be 'mpv' or 'simulate', not {cfg.playout.backend!r}")
    if cfg.playout.output not in ("", "hdmi", "crt", "composite"):
        raise ValueError(f"playout.output must be 'hdmi', 'crt', 'composite' or empty, not {cfg.playout.output!r}")
    if (24 * 60) % cfg.schedule.slot_minutes:
        raise ValueError("schedule.slot_minutes must divide evenly into 24 hours")
    settings.load_into(cfg)   # changes made on the dashboard's Settings page win over the file
    return cfg
