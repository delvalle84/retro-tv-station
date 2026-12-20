# UHF 13: a retro TV station for a real CRT

![A cream 1970s Panasonic portable TV on a wooden bookshelf, showing the title card of The Mummy in black and white, surrounded by horror movie posters, comics, a Godzilla box and VHS tapes](docs/images/tv.jpg)

A self-programming television station that runs on a Raspberry Pi and broadcasts to a vintage
black-and-white CRT over coax. It builds a clock-based schedule from a media library and plays
whatever is "on" right now: tune in at 8:45 to an 8:00 movie and you join 45 minutes in, with
commercials, station IDs and short subjects filling the breaks the way local TV once did.

A web dashboard (at `http://retrotv.local` on the home network) shows what's on air, the program
guide and the library, and lets you program the station by hand or by asking an AI programming
director in plain English.

```
 media drive ──► Raspberry Pi ──HDMI──► HDMI-to-coax converter ──coax──► vintage black-and-white CRT
                 (FastAPI + mpv)                                         (tuned to channel 3 or 4)
                       ▲
                       └── dashboard in any browser on the network (phone, laptop)
```

![The dashboard's home page: Night of the Living Dead on the air, with a still of the dead crossing a dark field, its director, cast and time remaining, and The Twilight Zone up next](docs/images/on-air.webp)

<p align="center">
  <img src="docs/images/guide.webp" width="74%" alt="The program guide in dark mode: a weekend of Universal monsters, Alfred Hitchcock Presents, Godzilla and The Twilight Zone, each programming block in its own color">
  <img src="docs/images/phone.webp" width="22.6%" alt="Night of the Living Dead on the home page, on a phone">
</p>

<p align="center"><sub>An example lineup. The station comes with no films or shows: you bring your own. The still is from <i>Night of the Living Dead</i> (1968), which is in the public domain in the US.</sub></p>

## What it does

- **Always on air.** The schedule is a function of the clock, not a playlist. If the power goes out
  or the player crashes, the station comes back and re-tunes to the right second of the right program.
- **Real broadcast structure.** Programs start on :00 and :30; breaks are filled with period
  commercials, bumpers and shorts; station IDs land right before the half hour.
- **Program guide.** A TV-Guide-style grid for the next week. Click any slot to see why it was
  scheduled, replace it, lock it, or put a title on a 30-day hold.
- **Programming blocks.** Recurring windows like "Saturday Morning Cartoons, 7–11 AM" drawn from
  collections, series, tags or decades.
- **AI programming director.** Requests like *"Make Friday night a 1950s sci-fi double feature"* or
  *"What films should I add to round out the horror collection?"* The director builds
  blocks and collections through a set of tools and explains each choice. It can recommend films
  you don't own yet, and it checks the library first so it never suggests something already there.
  It never touches playback timing, and the station runs normally without it.
- **Specials, without asking.** Once a week the director looks over the lineup on its own, plans a special or two around a
  theme or a holiday coming up, and leaves you a short memo. You can change how often, or turn it off.
- **What it's about, and who's in it.** Films and episodes show their director, cast and the parts they play, with links to read
  more, and you can search the library by name. It comes from Wikipedia, with nothing to set up. With an AI connected, titles also
  get a short TV-Guide-style write-up of the story.
- **Picture and sound made for an old TV.** Black-and-white, sharpening, contrast, brightness and gamma; a margin for sets that
  hide the edges; and a limit on full white, which buzzes in the sound over coax. Auto picture evens out each program from its own
  measured levels, black bars recorded into a file are trimmed, and a volume leveller keeps ads from blaring after a quiet film.
  How widescreen fits the 4:3 screen is remembered per film or show. It all changes live while you watch, with no restart.
- **Subtitles an old set can show.** Four styles, with the size and height to suit your tube, adjusted while you watch.
- **Title cards, if you want them.** What's on and what's next as a program starts, and what's coming up during breaks, in four period styles
  from a late-movie card to a line of the TV listings.
- **Plays from Jellyfin too.** Films and shows on a [Jellyfin](https://jellyfin.org) server join the schedule, with your own files
  filling in if the server goes off.
- **Easy to set up and keep up.** One line installs it on a Raspberry Pi, a short list on the home page walks you through the rest,
  and new versions install from the dashboard. One that doesn't start is replaced by the version before it.
- **Backup and restore.** Everything you set up, in one small file from the Settings page. Restoring it on a new SD card finds your library again.
- **Off the air at night, if you like.** The station says good night, shows a test pattern, static or a dark screen, and says good
  morning before the first program. Three original test patterns are drawn with your station's own name.

  ![Three black-and-white test patterns: a transmitter mast at night, a 1950s monoscope and a 1970s electronic pattern](docs/images/test-patterns.webp)

- **Library tools.** Turns messy download names into clean titles, years and series/episode numbers.
  Every rename stays in its folder and writes an undo file.

## Design decisions worth calling out

- **The clock is the source of truth.** The scheduler fills the timeline ahead of time; the playout
  engine only asks "what should be on at this second, and how far in?" That one rule is what makes
  crash recovery, tuning in mid-program and multi-day guides all fall out naturally.
  ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains the whole design.)
- **AI is optional and fenced in.** The director works through a fixed set of read and write tools
  over the database. It can't play, skip or retime anything, and every change it makes is logged
  with its reason.
- **Costs are visible.** AI features report tokens and dollars per run. Program notes for a
  2,000-title library cost about $2; per-episode web lookups are offered for the few that need them.
- **Nothing destructive by default.** Media files are only ever read during playback. Library cleanup
  plans every change in a CSV for review first, and each run writes an undo file.

## Tech stack

| Part | Built with |
|---|---|
| Station service | Python 3.11+, FastAPI, SQLite |
| Playout | mpv, controlled over its JSON IPC socket (DRM output on the Pi, no desktop needed) |
| Media probing | FFmpeg / ffprobe |
| Dashboard | React + TypeScript, built with Vite |
| AI director and program notes | Claude (Anthropic Python SDK), OpenAI (Responses API), or any OpenAI-compatible service |
| Hardware | Raspberry Pi 4 or 5 (or a Zero 2 W, experimental), USB media drive, HDMI-to-coax converter, black-and-white CRT |

## Project layout

```
station/
  api/          FastAPI app: dashboard API, picture settings, director endpoints
  director/     AI programming director, its tools, program-notes writer
  library/      scanner (ffprobe), file-name parser, series grouping
  playout/      engine that keeps the right thing on air; mpv controller; picture settings
  scheduling/   clock-based timeline builder and blocks
  web/          built dashboard (served by the station)
dashboard/      dashboard source (React + TypeScript)
install.sh      Raspberry Pi installer
deploy/pi/      moving a station set up on a PC to a Pi, with its library and history
tools/          library cleanup, test media generator, Pi bundle builder
tests/          unit tests
docs/           architecture and Raspberry Pi setup guide
```

## Set it up on a Raspberry Pi

You need a Raspberry Pi 4 or 5 (or a Zero 2 W, as an experiment) with Raspberry Pi OS Lite (64-bit), and your films on a USB drive or a Jellyfin server.
**[The setup guide](docs/PI_SETUP.md) has every step**, from a blank SD card on, and what to check if there's no picture.

**1. Run one line on the Pi.** It asks how the TV is connected and which USB drives hold your films, then installs the station and
starts it at every power-on.

```
curl -fsSL https://raw.githubusercontent.com/delvalle84/retro-tv-station/main/install.sh | sudo bash
```

![The installer in a terminal: it checks the Pi, asks how the TV is connected, asks whether to use the USB drive, and ends with the dashboard's address](docs/images/setup-install.webp)

It works with an old TV through an HDMI converter box, an old TV from the Pi 4's own composite jack, or a modern TV straight from HDMI.
(Pi 5 and composite haven't been tried on real hardware yet.)

A Raspberry Pi Zero 2 W works too, as an experiment. It has a Pi 3's chip and 512 MB of memory, so the station notices it and
plays with lighter settings: hardware H.264 decoding, simpler scaling, smaller buffers, no sharpening. Use H.264 files, 480p
if you can; most HEVC, AV1 and 4K is too much for it. It has been tried on a real Zero 2 W feeding a CRT through an
HDMI-to-coax converter. Until a release includes it, add `-s -- --version main` after `sudo bash` to install the main branch.

**2. Open `http://retrotv.local`** on your phone or computer. The station goes on the air by itself once it finds films, and a short list
covers the rest.

![A new station's home page. Films are ticked off; naming the station, adjusting the picture, adding commercials and connecting an AI are left](docs/images/setup-start.webp)

**3. Make it yours.** Add folders, adjust the picture while you watch the TV, and connect an AI director if you want one.

<p align="center">
  <img src="docs/images/setup-folder.webp" width="31%" alt="Choosing a folder on a phone: the films drive is open, with a Use this folder button">
  <img src="docs/images/setup-picture.webp" width="31%" alt="The picture settings on a phone: black and white, auto picture, how widescreen fits and black bar trimming">
  <img src="docs/images/setup-ai.webp" width="31%" alt="Connecting an AI on a phone: pick Claude, OpenAI or another service, paste a key and pick a model">
</p>

Later versions install from the dashboard.

## Try it on a PC (Windows)

```powershell
winget install -e --id Python.Python.3.12
winget install -e --id Gyan.FFmpeg.Essentials
winget install -e --id shinchiro.mpv
```

Open a new terminal so PATH updates take effect, then in this folder:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy config\station.example.toml config\station.toml
python tools\make_test_media.py --quick   # fake programs, ads and station IDs in .\media
python -m station run                      # scan, schedule, play, serve the dashboard
```

- Dashboard: http://localhost:8080 (the Block Board, in light or dark). The original Station Control console
  is at `/classic`, and the console in an alternate theme at `/alt`.
- `python -m station run --simulate` runs without opening a video window.
- `python -m station now` shows what's on air; `python -m station schedule --show 6` prints the next 6 hours.

The test programs show a running seconds counter. Restart the station mid-program and the counter
picks up where the clock says it should be.

Change the station's name, schedule rules and media folders on the dashboard's Settings page; no restart needed.
Those changes are saved in `data/settings.json` and win over `config/station.toml`. Playback, network and storage
are set only in `config/station.toml`.

The channel number is branding. Your TV tunes to whatever your HDMI-to-coax converter outputs, usually 3 or 4.

> **Keep the dashboard on your home network.** It has no login, so anyone who can open it can control the station.
> Don't forward its port or expose it to the internet. To limit it to the computer it runs on, set
> `host = "127.0.0.1"` under `[web]`; the default, `0.0.0.0`, means any device on your network can connect.

## Using your own media

Set your folders on the dashboard's Settings page, or as `library.paths` in `config/station.toml`. Folder names decide the kind of file:

| Folder name anywhere in the path | Treated as |
|---|---|
| `commercials/`, `ads/` | commercial |
| `bumpers/`, `idents/`, `station-ids/`, `interstitials/` | station ID (placed right before :00 / :30) |
| `shorts/` | short subject (fills long breaks) |
| `signoff/`, `signon/` | film that signs the station off or on at night, instead of the card |
| anything else | program (starts on :00 / :30) |

Programs named like `Show - S01E02 - Title`, `Show 1x02` or `Show - Episode 2`, or stored in
`Show Name/Season 1/`, are grouped into series and air in episode order.

To tidy messy file names, `python tools\library_cleanup.py plan <library-path>` writes `rename-plan.csv`
without changing anything. Review it, then run `apply rename-plan.csv`, which writes an undo file for
`undo <file>`. The rules in that script were written for one particular library, so adjust them for yours.

### Cleaning up rough video (PC with an NVIDIA GPU)

`tools/upscale.py` uses Real-ESRGAN on the GPU to remove compression blocks, tape noise and smear, sharpens the
result, and re-encodes it as HEVC on the GPU, usually smaller than the original. The set shows about 480 lines,
so files are restored at 4x and scaled back to clean 480p rather than blown up to HD. Interlaced TV and VHS
recordings are found and deinterlaced automatically, and on standard-definition captures the torn lines at the
bottom, caption data at the top and ragged black side bars are painted black (`--keep-edges` turns this off).
The AI can't tell a deliberately out-of-focus background from damage and tends to paint it into hard-edged
blobs; "Soft backgrounds" (`--focus`, 0-1) pulls those areas back to soft while keeping the cleanup.

It runs on the PC, and the library can stay on the Pi: point it at the Pi's network share. In
`config/station.toml`:

```toml
[upscale]
work_dir = "D:/retrotv-upscale"    # restored files, the originals they replace, previews (a big drive)
library = "//RETROTV/retrotv"      # the Pi's share
station = "http://retrotv.local"   # rescanned after a file is swapped in
```

Then open the Restore page, which runs on the PC at http://localhost:8765:

```powershell
python tools\upscale.py ui
```

Browse the library (rough files are flagged), preview 20 seconds of any file with a before/after slider, set
cleanup, sharpness and file size or pick a preset, queue files or whole folders, and Start. The Auto preset
(the default) chooses per file: Very rough for badly blocky tapes, Light touch for HD files that look fine,
Recommended for the rest. Restored files wait in the work
folder until you press Swap in; the original is kept, and Undo puts it back. A file that's on the air is left
alone. Files that would change name (`.avi` becomes `.mkv`) wait for a station update that can follow the rename.

Setup, once, in the Python environment you run it from (spandrel first: it pulls in a CPU-only torch that the
second line replaces with the GPU build):

```powershell
pip install spandrel numpy
pip install --force-reinstall --no-deps torch torchvision --index-url https://download.pytorch.org/whl/cu130
```

The same steps work from the command line (`plan`, `preview`, `run`, `apply`, `undo`; see `--help`).

## Using Jellyfin (optional)

If your movies and shows are already in [Jellyfin](https://jellyfin.org), the station can play them from there over your
network instead of from its own drive. In Jellyfin, open Dashboard, then API Keys, and add one. Then on the station's
Settings page choose **Station > Media library > Edit > Connect Jellyfin**, enter the server's address and the key, and tick the libraries to use.

- Titles, years, episode numbers, descriptions and genres come from Jellyfin. Changes there arrive within 6 hours, or at once
  with **Rescan library**. Anything you edit on the station stays as you left it.
- The computer running Jellyfin has to be on. When it isn't, the station fills in from local files, so keep your ads and
  station IDs, and ideally a few programs of different lengths, on the station itself.
- The original file is sent as it is, so the station has to be able to play it. Very large files need a wired or good
  wireless connection.
- A title that's in Jellyfin and in your folders airs as one. Choose whose copy plays in the same place; it's Jellyfin's unless you
  change it, and your own takes over if the server goes off.
- Auto picture and bar trimming only work on files in your own folders.

A folder shared by another computer works too: mount it on the station, for example under `/mnt`, and add it as a
library folder.

## Directors and casts

The station looks these up on Wikipedia by itself, starting with what airs soonest. It asks slowly, so a library of 2,000 titles takes an
hour or two the first time. Only titles are sent. To turn it off, use **Settings > Station > Media library > Edit**.

It leaves a title alone when it isn't sure of the match. A year in a film's name, or in a show's folder name like
`The Outer Limits (1963-1965)`, helps it most. Jellyfin titles use the cast Jellyfin already has.

## Turning on the AI features (optional)

On the dashboard, open **Director** (or **Settings > Station > AI Director**), choose a service, paste your API key and pick a model.
The station checks the key with the service before saving it, and nothing needs a restart. Program notes are then written
automatically for new titles after each library scan.

| Service | What you need |
|---|---|
| **Claude** | An API key from [platform.claude.com](https://platform.claude.com/settings/keys) |
| **OpenAI** (new, not yet tried with a real account) | An API key from [platform.openai.com](https://platform.openai.com/api-keys) |
| **Other** | Any OpenAI-compatible service whose model supports tools: Google Gemini, OpenRouter, or a model on your own computer with Ollama. Also new and little tested |

API use is billed by the service for what you use. A Claude or ChatGPT subscription doesn't include it.

The key is kept in `data/ai.json`, readable only by the station's user, and is never sent back to a browser. Anyone who can
open the dashboard can use the director with it, so set a spending limit at the service. You can also leave the key in the
`ANTHROPIC_API_KEY` environment variable (`/etc/retrotv.env` on the Pi); a choice made on the dashboard comes first.

Each director request typically costs a few cents; the Director page shows tokens per conversation.

## Working on the dashboard

```powershell
cd dashboard
npm install
npm run dev      # hot-reloading UI on http://localhost:5173, talking to the running station
npm run build    # writes station/web/
```

## Releasing a version

1. Raise `__version__` in `station/__init__.py`, build the dashboard, run the tests and merge to `main`.
2. Create a GitHub release tagged with the same number, such as `v0.2.0`. Its notes are shown on every station's dashboard.

If a release needs new system packages, boot options or a changed service file, raise `SETUP` in the same file too. Stations then
ask for the installer's line to be run instead of updating themselves.

## Tests

```powershell
python -m unittest discover -s tests
```
