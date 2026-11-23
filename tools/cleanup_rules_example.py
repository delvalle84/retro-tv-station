"""Example rename rules for library_cleanup.py.

Copy this file to tools/cleanup_rules.py (which git ignores) and fill it in for your own library.
Each table maps the messy names in your library to clean ones the scanner reads well:
"Title (Year)" for films and "Show - S01E02 - Title" for episodes.
"""

from __future__ import annotations

from pathlib import Path

# Loose films: old file name (without extension) -> new name.
LOOSE = {
    "Night.of.the.Living.Dead.1968.480p": "Night of the Living Dead (1968)",
    "PLAN 9 FROM OUTER SPACE 1959": "Plan 9 from Outer Space (1959)",
}

# TV series the scanner can't group on its own:
# (top folder prefix, file-name regex with groups s/e/t, show name, season to use when the name has none).
_T = r"(?P<t>.+?)"
SERIES_RULES = [
    ("Space Patrol", rf"Space Patrol - E(?P<e>\d+) \({_T}\)$", "Space Patrol", 1),
    ("Rocket Ranger", r"rocket\.ranger\.s(?P<s>\d+)e(?P<e>\d+)\..*$", "Rocket Ranger", None),
]

# Shows whose episode titles are already clean and should be kept exactly as written.
KEEP_TITLES: set[str] = set()

# Top-level folders: download name -> "Title (years)". Folders not listed are left alone.
FOLDERS = {
    "Space.Patrol.S01.Complete.480p": "Space Patrol (1950-1955)",
}

# Folders whose single-film subfolders should be named after the film file inside.
FOLDER_FROM_VIDEO: list[str] = []


def propose_special(top: str, stem: str, path: Path, words) -> tuple[str, str] | None:
    """Renames that need more than a lookup table (box sets, odd naming schemes).
    `words` turns "Some_FileName" into "Some File Name". Return (new_stem, why) or None."""
    return None
