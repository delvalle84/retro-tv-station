"""Propose and apply file renames so the scanner reads clean titles, years and series.

    python tools/library_cleanup.py plan  <lib>            # writes rename-plan.csv, changes nothing
    python tools/library_cleanup.py apply rename-plan.csv # renames, writes rename-undo-<time>.csv
    python tools/library_cleanup.py undo  rename-undo-....csv
    python tools/library_cleanup.py subs  rename-undo-....csv  # plan renames for subtitle files that a
                                                               # past video rename left behind
    python tools/library_cleanup.py folders <lib>          # writes folder-plan.csv (folder renames)
    python tools/library_cleanup.py relink rename-undo-....csv [data/station.db] [--reverse]

After any apply (files or folders), run relink with the undo file before the next library scan. It
points the station's database at the new paths so every file keeps its id, and with it its hidden
status, tags, notes, collection memberships and schedule. Without it a renamed file looks new to the
scanner. After an undo, run relink again with --reverse.

Subtitle files (.srt and friends) named after a video are renamed along with it, keeping any language
tag: "Old Name.en.srt" follows "Old Name.mp4" to "New Name.en.srt". The player only finds subtitles
whose name starts with the video's name.

Safety rules:
- Only renames within the same folder. Never deletes, never moves between folders, never overwrites.
- Skips anything under a protected folder (still downloading, etc.), and any file whose size changed
  since the plan was made.
- A file that is open in another program (for example playing right now) fails to rename and is
  reported; run apply again later to pick it up.

Library-specific rules live in tools/cleanup_rules.py (see cleanup_rules_example.py).
"""

from __future__ import annotations

import csv
import re
import sys
import time
from pathlib import Path

VIDEO = {".mp4", ".m4v", ".mkv", ".avi", ".mov", ".mpg", ".mpeg", ".ts", ".webm", ".wmv"}
SUBTITLES = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup"}
PROTECTED: list[str] = []  # folders to leave alone, e.g. while they are still downloading
_BAD_CHARS = re.compile(r'[<>:"/\\|?*]')

# Rules for one particular library (its download names, box sets, folder names) live in
# tools/cleanup_rules.py, which is kept out of git. Without it, cleanup_rules_example.py is used:
# copy that file to cleanup_rules.py and fill it in for your own library.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import cleanup_rules as rules
except ImportError:
    import cleanup_rules_example as rules

def _episode_title(raw: str) -> str:
    """Readable episode title: dots to spaces, PT. 1 to Part 1, ALL CAPS to Title Case."""
    t = raw.replace(".", " ") if " " not in raw else raw  # Dotted.Release.Names
    t = re.sub(r"\s+", " ", t).strip(" .")
    if t.isupper():
        words = []
        for i, w in enumerate(t.split()):
            lw = w.lower()
            words.append(lw if i and lw in _SMALL else lw[:1].upper() + lw[1:])
        t = " ".join(words)
    t = re.sub(r"\bPt\.?\s*(\d)", r"Part \1", t, flags=re.I)
    return t.replace(".", "")


def propose_series(top: str, stem: str) -> tuple[str, str] | None:
    for prefix, pattern, show, season in rules.SERIES_RULES:
        if not top.startswith(prefix):
            continue
        m = re.match(pattern, stem, flags=re.I)
        if not m:
            continue
        s = int(m.group("s")) if "s" in m.groupdict() and m.group("s") is not None else season
        name = f"{show} - S{s:02d}E{int(m.group('e')):02d}"
        if "t" in m.groupdict() and m.group("t"):
            t = m.group("t").strip() if show in rules.KEEP_TITLES else _episode_title(m.group("t"))
            name += f" - {t}"
        return name, f"series: {show}"
    return None

_SMALL = {"a", "an", "and", "the", "of", "in", "on", "to", "vs", "from", "at", "for", "with"}


def _words(name: str) -> str:
    name = name.replace("_", " ")
    name = re.sub(r"(?<=[a-z])(?=[A-Z0-9])", " ", name)  # CamelCase -> Camel Case
    out = []
    for i, w in enumerate(name.split()):
        out.append(w.lower() if i and w.lower() in _SMALL else w[:1].upper() + w[1:])
    return " ".join(out)


def propose(root: Path, path: Path) -> tuple[str, str] | None:
    """Return (new_stem, why) or None to leave the file alone."""
    rel = path.relative_to(root)
    top = rel.parts[0] if len(rel.parts) > 1 else ""
    stem = path.stem

    got = rules.propose_special(top, stem, path, _words)
    if got:
        return got
    got = propose_series(top, stem)
    if got:
        return got
    if stem in rules.LOOSE:
        return rules.LOOSE[stem], "film: title (year)"
    return None


def sidecar_rows(folder: Path, old_stem: str, new_stem: str, seen_targets: set[str]) -> list[dict]:
    """Rows renaming the subtitle files that belong to a video renamed from old_stem to new_stem."""
    rows = []
    for sub in sorted(folder.iterdir()):
        if sub.suffix.lower() not in SUBTITLES or not sub.is_file():
            continue
        rest = sub.name[len(old_stem):]
        if not sub.name.startswith(old_stem) or not rest.startswith("."):
            continue  # belongs to some other video
        target = folder / (new_stem + rest)
        note = "subtitle follows its video"
        if target.exists() or str(target).lower() in seen_targets:
            note = "SKIP: a file with that name already exists"
        seen_targets.add(str(target).lower())
        rows.append({"folder": str(folder), "old_name": sub.name, "new_name": target.name,
                     "size": sub.stat().st_size, "note": note})
    return rows


def _write_plan(rows: list[dict], out: Path) -> None:
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["folder", "old_name", "new_name", "size", "note"])
        w.writeheader()
        w.writerows(rows)
    skips = sum(r["note"].startswith("SKIP") for r in rows)
    print(f"{len(rows) - skips} renames proposed, {skips} skipped -> {out}")


def cmd_subs(undo_csv: Path, out: Path) -> None:
    """Plan subtitle renames for videos that an earlier apply renamed without them."""
    rows, seen = [], set()
    for r in csv.DictReader(open(undo_csv, encoding="utf-8")):
        folder = Path(r["folder"])
        if Path(r["old_name"]).suffix.lower() in VIDEO and folder.is_dir():
            rows += sidecar_rows(folder, Path(r["old_name"]).stem, Path(r["new_name"]).stem, seen)
    _write_plan(rows, out)


def cmd_plan(root: Path, out: Path) -> None:
    rows, seen_targets = [], set()
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() not in VIDEO or not path.is_file():
            continue
        if any(p in str(path) for p in PROTECTED):
            continue
        got = propose(root, path)
        if not got:
            continue
        new_stem, why = got
        new_name = _BAD_CHARS.sub("", new_stem).strip() + path.suffix.lower()
        if new_name == path.name:
            continue
        target = path.with_name(new_name)
        note = why
        if target.exists() or str(target).lower() in seen_targets:
            note = "SKIP: a file with that name already exists (likely a duplicate)"
        seen_targets.add(str(target).lower())
        rows.append({"folder": str(path.parent), "old_name": path.name, "new_name": new_name,
                     "size": path.stat().st_size, "note": note})
        if not note.startswith("SKIP"):
            rows += sidecar_rows(path.parent, path.stem, Path(new_name).stem, seen_targets)
    _write_plan(rows, out)


# ---------------------------------------------------------------- folders
# "Lost in Space S01 (360p re-dvdrip)" -> "Season 01"; a second show sharing the folder keeps its name.
_SEASON_SUB = re.compile(r"^(?P<show>.+?) S(?P<s>\d{1,2}) \(\d+p [^)]*\)$")


def folder_rows(root: Path) -> list[dict]:
    """Subfolders first (deepest first, while their parents still have the old names), then top level."""
    rows: list[dict] = []

    def add(path: Path, new_name: str, why: str) -> None:
        new_name = _BAD_CHARS.sub("", new_name).strip()
        if new_name == path.name:
            return
        target = path.with_name(new_name)
        note = "SKIP: a folder with that name already exists" if target.exists() else why
        rows.append({"folder": str(path.parent), "old_name": path.name, "new_name": new_name, "size": "", "note": note})

    for parent_rel in rules.FOLDER_FROM_VIDEO:
        parent = root / parent_rel
        if not parent.is_dir():
            continue
        for sub in sorted(p for p in parent.iterdir() if p.is_dir()):
            videos = [f for f in sub.iterdir() if f.is_file() and f.suffix.lower() in VIDEO]
            if len(videos) == 1:
                add(sub, videos[0].stem, "folder: named after the film inside")
    for top_old, top_new in rules.FOLDERS.items():
        top = root / top_old
        if not top.is_dir():
            continue
        show_name = re.sub(r" \([\d-]+\)$", "", top_new)
        for sub in sorted(p for p in top.iterdir() if p.is_dir()):
            m = _SEASON_SUB.match(sub.name)
            if m:
                season = f"Season {int(m.group('s')):02d}"
                show = m.group("show")
                add(sub, season if show == show_name else f"{show} - {season}", "folder: season")
    for top_old, top_new in rules.FOLDERS.items():
        top = root / top_old
        if top.is_dir() and not any(p in str(top) for p in PROTECTED):
            add(top, top_new, "folder: title (years)")
    return rows


def cmd_folders(root: Path, out: Path) -> None:
    _write_plan(folder_rows(root), out)


def cmd_relink(rename_csv: Path, db_path: Path, reverse: bool) -> None:
    """Point the station's database at renamed files/folders so each keeps its id, and with it
    hidden/tags/notes/collections/schedule. Run right after apply (or undo, with --reverse), before a scan."""
    import sqlite3

    rows = list(csv.DictReader(open(rename_csv, encoding="utf-8")))
    if reverse:
        rows.reverse()
    conn = sqlite3.connect(db_path, timeout=30)
    moved = conflicts = 0
    for r in rows:
        if r["note"].startswith("SKIP"):
            continue
        old, new = str(Path(r["folder"]) / r["old_name"]), str(Path(r["folder"]) / r["new_name"])
        if reverse:
            old, new = new, old
        # A folder rename moves everything inside it. The separator depends on where the library lives:
        # "\" on the Windows PC, "/" on the Pi.
        hits = conn.execute("SELECT id, path FROM media WHERE path = ? OR substr(path, 1, ?) IN (?, ?)",
                            (old, len(old) + 1, old + "\\", old + "/")).fetchall()
        for mid, path in hits:
            new_path = new + path[len(old):]
            if conn.execute("SELECT 1 FROM media WHERE path = ?", (new_path,)).fetchone():
                conflicts += 1
                print(f"  already in the database under the new name, left as is: {new_path}")
                continue
            conn.execute("UPDATE media SET path = ? WHERE id = ?", (new_path, mid))
            moved += 1
    conn.commit()
    conn.close()
    print(f"{moved} library entries relinked, {conflicts} left as is")


def _rename_rows(rows, from_key, to_key, log_path: Path | None) -> None:
    done = failed = 0
    log = []
    for r in rows:
        if r["note"].startswith("SKIP") or any(p in r["folder"] for p in PROTECTED):
            continue
        src = Path(r["folder"]) / r[from_key]
        dst = Path(r["folder"]) / r[to_key]
        try:
            if not src.exists():
                raise OSError("source no longer exists")
            if dst.exists():
                raise OSError("target already exists")
            if r.get("size") and src.stat().st_size != int(r["size"]):
                raise OSError("file changed since the plan was made")
            src.rename(dst)
            log.append({**r, "old_name": r["old_name"], "new_name": r["new_name"]})
            done += 1
        except OSError as e:
            failed += 1
            print(f"  not renamed: {src.name}: {e}")
    if log_path and log:
        with log_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["folder", "old_name", "new_name", "size", "note"])
            w.writeheader()
            w.writerows(log)
    print(f"{done} renamed, {failed} not renamed" + (f"; undo file: {log_path}" if log_path and log else ""))


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in {"plan", "folders", "apply", "undo", "subs", "relink"}:
        print(__doc__)
        return 2
    if argv[0] in {"plan", "subs", "folders"}:
        cmd, default = {"plan": (cmd_plan, "rename-plan.csv"), "subs": (cmd_subs, "subtitle-plan.csv"),
                        "folders": (cmd_folders, "folder-plan.csv")}[argv[0]]
        cmd(Path(argv[1]), Path(argv[2] if len(argv) > 2 else default))
        return 0
    if argv[0] == "relink":
        cmd_relink(Path(argv[1]), Path(argv[2] if len(argv) > 2 and not argv[2].startswith("--") else "data/station.db"),
                   "--reverse" in argv)
        return 0
    rows = list(csv.DictReader(open(argv[1], encoding="utf-8")))
    if argv[0] == "apply":
        _rename_rows(rows, "old_name", "new_name", Path(f"rename-undo-{time.strftime('%Y%m%d-%H%M%S')}.csv"))
    else:
        for r in rows:
            r["size"] = ""  # sizes are unchanged by a rename; skip that check on undo
        # Last renamed, first restored: a subfolder goes back only after its parent has its old name again.
        _rename_rows(list(reversed(rows)), "new_name", "old_name", None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
