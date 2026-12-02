# Retro TV Station: Architecture & Plan

A clock-driven television station. A Raspberry Pi 4 plays a **pre-computed, persisted schedule**
to a CRT; a separate machine optionally runs an AI programming director that *proposes* programming
but never touches playback timing.

---

## 1. The one idea everything hangs on

**The schedule is data, written ahead of time. Playout is a pure function of the clock.**

```
what_is_on_air(now) = the schedule_entry where start <= now < end
position_in_file    = entry.in_point + (now - entry.start)
```

Consequences, all of which fall out for free:

- Turn the TV on at 8:45 for an 8:00 movie → you join 45 minutes in.
- The playout process crashes, the Pi reboots, or the power blinks → on restart it asks the same
  question and lands in the same place. There is no "resume" state to lose.
- The AI service is down → nothing happens. The Pi already holds days of schedule.
- A manual override is just a write to the schedule table. Playout notices on its next tick.

Every other component either **writes the schedule** (generator, AI director, manual edits) or
**reads it** (playout, dashboard). They never talk to each other directly.

---

## 2. System architecture

```
                    ┌─────────────────────── PC / home server (optional) ───────────────────────┐
                    │  AI Programming Director                                                  │
                    │   • LLM (Claude API, or local via Ollama / llama.cpp)                     │
                    │   • reads catalog + history over the station API                          │
                    │   • writes PROGRAMMING PLANS (blocks + rules, JSON), never raw timings    │
                    │  Media prep worker (later): proxy transcodes, thumbnails, metadata enrich │
                    └───────────────────────────────▲───────────────────────────────────────────┘
                                                    │ HTTP (LAN). Pi works fine when this is gone.
┌───────────────────────────── Raspberry Pi 4 ("the station") ───────────────────────────────────┐
│                                                                                                │
│  ┌──────────────┐   ┌──────────────────┐   ┌─────────────────┐   ┌─────────────────────────┐   │
│  │ 1. Library   │──▶│ 2. Scheduler     │──▶│  SQLite         │◀──│ 5. Web API + dashboard  │   │
│  │ scan/ffprobe │   │ deterministic    │   │  media          │   │ FastAPI, static UI      │   │
│  │ never writes │   │ rules + plans    │   │  schedule_entry │   │ phone / desktop         │   │
│  │ media files  │   │ fills gaps       │   │  airing         │   └─────────────────────────┘   │
│  └──────────────┘   └──────────────────┘   └───────▲─────────┘                                 │
│                                                    │ read every 0.5 s                          │
│                                           ┌────────┴─────────┐   ┌─────────────────────────┐   │
│                                           │ 4. Playout engine│──▶│ mpv (JSON IPC)          │──▶ composite
│                                           │ clock → entry    │   │ hardware decode, no     │    → RF mod
│                                           │ drift correction │   │ transcoding             │    → CRT
│                                           │ crash recovery   │   └─────────────────────────┘   │
│                                           └──────────────────┘                                 │
│  6. Device integration (later): AirPlay receiver, input switching, storage watchdog, systemd   │
└────────────────────────────────────────────────────────────────────────────────────────────────┘
```

**Process model.** Milestone 1 runs as one Python process: playout thread + web server + mpv child.
That keeps it simple to run on Windows. Modules only share the database, never in-memory state,
so on the Pi we can split playout and web into two systemd services. A web-server crash then
can't take the picture off the air.

---

## 3. Technology stack

| Concern | Choice | Why / alternatives considered |
|---|---|---|
| Backend language | **Python 3.11+** | Your preference, and right: scheduling is logic-heavy, not CPU-heavy. Go would give a single static binary for the Pi; not worth the learning cost now. |
| Database | **SQLite (WAL mode)** | One file, zero admin, handles 100k+ media rows easily, safe concurrent readers. Postgres buys nothing here. |
| Playback | **mpv via JSON IPC** | Proven, hardware-decodes on the Pi, frame-accurate seeking, scriptable. VLC's control API is weaker; raw FFmpeg→framebuffer means rebuilding a player. |
| Probing | **ffprobe** | The standard. Read-only. |
| Web API | **FastAPI + uvicorn** | Typed, small, auto docs at `/docs`. Flask is fine too; FastAPI's Pydantic models pay off once the AI director needs validated JSON. |
| Dashboard | **M1: no-build HTML/CSS/JS. M2+: React + TypeScript + Vite** | M1 needs two panels and no Node toolchain. The EPG grid and library editor in M2 justify React. The API contract stays the same. |
| AI | **Provider interface; Claude API default, Ollama for local** | AI output is a validated JSON *plan*, so swapping models is a config change. |
| Pi service mgmt | **systemd** (`Restart=always`, watchdog) | Boot autostart and crash restarts with no custom code. |
| Config | **TOML** (stdlib `tomllib`) | Human-editable, comments allowed. |

**Prior art you should know about:** *FieldStation42* (Python + mpv, built for exactly this
Pi-to-CRT use), *ErsatzTV* and *Tunarr* (IPTV channel builders that need a client device). None of them
has an AI director or the product design you're after, which is why building is justified. But
FieldStation42 is worth reading for its edge cases.

---

## 4. Repository structure

```
retro-tv/
├── config/station.example.toml   # copy to station.toml
├── docs/ARCHITECTURE.md
├── station/                      # the Python package
│   ├── cli.py                    # `python -m station scan|schedule|now|run`
│   ├── config.py                 # typed config loading
│   ├── db.py                     # schema + connections (schema-versioned)
│   ├── library/                  # (1) indexing: probe.py, scanner.py
│   ├── scheduling/               # (2) clock.py, generator.py, timeline.py
│   ├── director/                 # (3) AI director: M3
│   ├── playout/                  # (4) player.py (interface + simulator), mpv.py, engine.py
│   ├── api/                      # (5) app.py: REST API
│   ├── web/                      # (5) dashboard static files (→ /dashboard React app in M2)
│   └── devices/                  # (6) AirPlay, storage watchdog: M4
├── deploy/pi/                    # moving a PC's station to a Pi (install.sh sets up a new one)
├── tools/make_test_media.py      # generates fake programs/commercials with FFmpeg
├── tests/                        # unittest, no extra deps
└── data/                         # runtime: station.db, logs/ (git-ignored)
```

---

## 5. Core data models

M1 implements the **bold** tables. The rest are designed now so M1's schema doesn't paint us into a corner.

**`media`**: one row per file. Never deleted (history depends on it); `available` flips when files vanish.
`id, path (unique), root, title, kind[program|short|commercial|bumper], duration_s, width, height,
video_codec, audio_codec, size_bytes, mtime, available, probe_error, added_at, last_seen_at`
→ later: `year, genres[], themes[], mood, rating, series_id, season, episode, pi_safe, proxy_path, artwork_path`

**`schedule_entry`**: the broadcast log of the future. Contiguous, non-overlapping.
`id, start_ts, end_ts (UTC epoch), media_id (null = slate), kind, in_point_s, block, batch_id, note`
→ later: `source[generator|director|manual], locked (manual overrides survive regeneration), reason (AI explanation)`

**`airing`**: what actually went out, including failures. Feeds repeat-avoidance and debugging.
`id, schedule_entry_id, media_id, started_at, ended_at, join_offset_s, status[on_air|aired|failed], detail`

Later:
- `series` (title, slot rules, episode order: sequential vs shuffle)
- `collection` + `collection_item` (e.g. "NASA footage", "70s ads")
- `block_template`: recurring slot: weekday mask, start time, length, collection/filters, filler policy ("Sat 07:00–11:00 cartoons, vintage ads")
- `programming_plan`: AI- or user-authored JSON for a date range (blocks, constraints, rationale), versioned
- `rule`: constraints like "don't repeat media 123 for 30 days" (`media_id, kind, until_ts`)

Times are stored as UTC epoch seconds and rendered in station-local time.

---

## 6. Scheduling engine design

Layered from deterministic to creative:

1. **Grid.** The day is divided into slots (default 30 min, aligned to local midnight). Programs start on slot
   boundaries, like real TV.
2. **Program selection.** Pick from eligible programs (available, has duration, outside its repeat cooldown).
   If everything is in cooldown, rotate in the least-recently-aired. Seeded RNG, so the same inputs
   give the same schedule.
3. **Break filling.** Between a program's end and the next boundary: a short (if the gap ≥ 5 min), then
   commercials/shorts, then a **station ID ending exactly on the boundary**. An unfillable remainder becomes a
   `slate` entry ("PLEASE STAND BY"), which reads as period-authentic dead air.
4. *(M2)* **Block templates and series** constrain step 2 per time range.
5. *(M3)* **AI plans** produce block templates and per-night overrides. The generator stays the only thing that
   turns intent into timestamps, so a bad AI answer can never produce an overlapping or empty schedule.

The schedule is extended in the background to a **48 h horizon** (configurable; set it to 7 days on the Pi
for long offline stretches). If the station was off longer than the horizon, generation restarts at the
current slot, so you still tune into something "already in progress."

---

## 7. Playout engine design

A 0.5 s supervisory loop, not an event-driven playlist. Each tick:

1. `entry = timeline.entry_at(now)`. If it changed: load file in mpv with `start = in_point + (now − start)`.
2. Every 5 s: compare mpv's `time-pos` to the expected position; if off by > 2.5 s (disk spin-up, stall), seek.
3. If mpv went idle early: retry once at the correct offset, then mark the airing `failed` and show the slate
   until the entry ends.
4. If mpv died or hung (IPC timeout → kill): restart with exponential backoff and re-tune. The clock-based
   model means no position is lost.
5. Missing file / disconnected drive: checked before loading → slate + logged failure; the station keeps going.

Gaps between entries take 0.5 s to switch. That's fine for this aesthetic; truly gapless needs mpv's internal
playlist with pre-buffering (M5 refinement).

---

## 8. Major technical risks (ordered by how likely they are to bite)

| Risk | Reality | Mitigation |
|---|---|---|
| **AirPlay over composite** | **Unvalidated; treat as a research spike.** UxPlay runs on Pi 4 with hardware H.264 decode (GStreamer v4l2). Composite on the Pi 4 is enabled through KMS (`vc4-kms-v3d,composite` + `enable_tvout=1`) and **disables HDMI**. UxPlay draws to whatever display the compositor owns, so composite *should* work, but mpv and UxPlay can't both be the DRM master on a bare console. | M4 spike on real hardware first. Likely design: a minimal Wayland compositor (cage/labwc) hosting both, or the engine pauses/hides mpv while UxPlay is connected (detect via UxPlay's `-dacp` connection file / log). Request a 4:3 SD stream (`-s 720x480`). **Fallback if mirroring is unreliable:** an "iPhone channel" where the phone *sends a URL or file* to the station (Shortcuts share-sheet → API) and mpv plays it. Same return-to-schedule experience, no mirroring stack. |
| **Codec load on the Pi** | Pi 4 hardware-decodes H.264 (≤1080p) and HEVC. No hardware AV1/VP9; 1080p software decode + downscale to 480i will stutter. | Scanner flags `pi_safe`. A PC-side worker makes **SD H.264 proxies once** (originals untouched). Never transcode on the Pi. |
| **3.5 mm composite cable pinout** | The Pi 4 carries composite on its TRRS jack, and camcorder cables swap pins. Wrong cable = no video or no audio. | Buy a cable documented for the Pi, or test with a multimeter. |
| **HDD spin-down / USB power** | 3.5" drives need their own 12 V supply (fine). Spin-down causes multi-second stalls at program start. | Disable spindown (`hdparm -S 0`/hd-idle); drift correction recovers stalls. |
| **SD card wear** | 24/7 SQLite + logs on microSD eventually kill it. | Put `data/` on the HDD, rotate logs, WAL mode. |
| **Clock without internet** | Pi 4 has no RTC; after an offline reboot the clock resets to its last saved time. | NTP when available; a $5 RTC module (DS3231) for true offline. Important because the whole design relies on the clock. |
| **Probe durations vs reality** | Some files (old AVIs, broken MPEG-TS) report wrong durations. | Early-EOF detection → slate; later, a "verify" pass that seeks to the end. |
| **AI unreliability** | LLMs hallucinate titles and miscount runtimes. | AI only references catalog IDs, output is schema-validated, and the generator does all the arithmetic. |

---

## 9. Phased roadmap

| Milestone | Outcome |
|---|---|
| **M1: A working station** *(this build)* | Scan → durations → slot-aligned 48 h schedule with commercial breaks → mpv plays the correct file at the correct offset → Now Playing / Up Next dashboard. Crash/missing-file recovery. Runs on Windows. |
| **M2: Real programming** | Series & episodes (sequential), collections, block templates ("Saturday cartoons 07:00–11:00"), locked manual overrides, React+TS dashboard with **TV Guide grid** and **Library editor**, thumbnails, repeat rules. |
| **M3: AI programming director** | Provider abstraction (Claude / Ollama), catalog summarization, natural-language → validated `programming_plan`, "why is this on?" explanations stored per entry, holiday/event awareness, runs on PC against the Pi's API. |
| **M4: Device integration spike** | Pi 4 composite output validated on the TR-542A, UxPlay test, input-switch design, chosen AirPlay approach (or URL-cast fallback). |
| **M5: Deploy to Pi** | systemd units, boot-to-broadcast, storage watchdog, data on HDD, remote restart, log shipping, 7-day schedule horizon, proxy transcode worker on PC. |
| **M6: Atmosphere** | Real slate/test cards, station-ID generator, sign-off/sign-on, weather/clock interstitials, "broadcast quality" filters (optional mpv shaders). |

**MVP definition:** M1 + M2 + M5. That's a station you can leave running on the CRT that programs itself
by rules. AI (M3) and AirPlay (M4) enhance it; neither is required for it to be a television station.

---

## 12. Milestone 3 scope (implemented): AI programming director

**Shape.** `station/director/` is a tool-using agent on Claude (`claude-opus-5-5`, effort `medium`, adaptive
thinking, server-side refusal fallback, prompt caching). It never computes timings. It can only act through 14
tools (`tools.py`): read (catalog overview, media search, guide, blocks, collections) and write (blocks,
collections, tags, holds, enable/disable, single locked picks with a stated reason, rebuild). Every write goes
through the same validation as the dashboard, and every action is logged in `director_action`.

**One-off and seasonal blocks.** `block_template.start_date/end_date` make "tonight only" or "Dec 20–26"
possible. Expired one-off blocks are pruned automatically. `notes` hold the director's (or your) rationale.

**Context without cache-busting.** The system prompt and tool list never change. Each request carries a
`<station_briefing>` (clock, on air, up next, upcoming holidays) in the user turn, so the cached prefix holds.

**Conversations** are stored exactly as returned by the API and replayed append-only (required by preserved
thinking). Turns run in a background thread; the dashboard polls and shows each action live.

**Failure isolation.** No key, no network, API errors, or a crash in a turn never affect playout: the director
reports "offline" and the station keeps broadcasting by its rules.

**Separate machine (M5).** For M3 the director runs inside the station process, which is fine on the PC. On the
Pi it should run on the PC instead: the tool layer is the seam, and an HTTP-backed version will call the Pi's API
rather than its database.

**Other AIs.** `connection.py` holds the dashboard's choice of service, model and key (`data/ai.json`, ahead of `station.toml` and the environment). `openai_style.py` runs the same tool loop on OpenAI (Responses API) or any OpenAI-compatible service (Chat Completions), translating to and from the stored Claude-style blocks.

**Local models.** `director.base_url` points the same SDK at an Anthropic-compatible local server (e.g. Ollama).
That path is written but **not tested here**: no local model server was available.

## 11. Milestone 2 scope (implemented)

**Programming model**
- `series` (sequential or shuffle), parsed from `Show - S01E02`, `Show 1x02`, `Show - Episode 2`, or
  `series/<Show>/Season N/`. Years from `Title (1979)`.
- `collection` + `collection_item`: hand-curated groups ("Cartoons", "NASA footage").
- Media fields: `tags`, `year`, `enabled`, `hold_until` ("don't repeat for N days"), `notes`, `user_edited`.
  Hand edits win; the scanner only refreshes name-derived fields on items nobody edited.
- `block_template`: recurring windows (days + start/end, may cross midnight) whose sources are collections,
  series, tags and a year range, with a priority for overlaps.
- `schedule_entry.locked/source/reason`: manual overrides are locked entries; the generator plans around them
  and never deletes them on rebuild. Every entry records why it is on the air.

**Generator rules added.** Inside a block, only matching programs are eligible, and programs that finish
inside the block are preferred. A sequential series competes as one unit and airs its next episode
(a block built around a series runs as a marathon). Holds and disabled items are skipped. A "play now"
override cuts the current program at that moment; a future override re-plans the slot it lands in.

**Dashboard:** React 18 + TypeScript + Vite in `dashboard/`, built into `station/web/` so the Pi only needs
Python. Hash routing, no router or state library. Sections: On Air, Guide, Library (media/series/collections),
Blocks, Settings (station, schedule and library are editable and saved in `data/settings.json`, which wins over `station.toml`; playback, network and storage are read-only).

**Deliberately deferred:** in-dashboard config editing (M5), drag-to-reschedule in the guide, bulk
editing, block "hard start" times (a block currently waits for the running program to end).

## 10. Milestone 1 scope (implemented)

- **Volume leveller** (`picture.LEVELLERS`): FFmpeg's `dynaudnorm` inside mpv. Measured on 40 titles from a real library
  (integrated loudness, LUFS): unlevelled they ran from -31 to -11 (standard deviation 4.3); Normal gives -23 to -18 (1.0)
  for no extra CPU to speak of. `loudnorm` was no more even and cost seven times the CPU on a Pi 4.
- **Screen fill**: mpv's `panscan`. A title's `media.fill_screen` wins over its `series.fill_screen`, which wins over the
  station's setting. It works on the file's shape, so black bars that are part of the video itself stay.
- `station/library/jellyfin.py`: movies and episodes from a Jellyfin server, stored in `media` with a `jellyfin://<id>` path. The engine streams them, and `ScheduleGenerator.cover` fills in from local files when the server can't be reached.
- `python -m station scan`: indexes the folders listed in `config/station.toml`. The folder name sets the kind:
  `commercials/`, `bumpers/` (station IDs), `shorts/`; everything else is a program.
- `python -m station schedule`: generates/extends the schedule; `--regenerate` rebuilds future entries.
- `python -m station now`: prints what is on air and where.
- `python -m station run`: scan + schedule + playout + dashboard at http://localhost:8080.
- `--simulate` runs everything without mpv (headless testing; the dashboard behaves identically).

Explicitly **not** in M1: metadata editing, series, templates, AI, AirPlay, Pi deployment, artwork.
