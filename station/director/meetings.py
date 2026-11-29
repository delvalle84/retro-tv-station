"""Programming meetings: the director runs on its own every week or so, without being asked.

Left alone, the station repeats the same weekly lineup forever: the scheduler fills each block with
the next episodes and rotates the films, but the shape of the week never changes. At each meeting the
director looks over the lineup and plans one or two special presentations for the coming days: one-off
blocks built around a theme (a director, a decade, a monster, an upcoming holiday), filled with titles
it picks from the library. They outrank the regular block they land on, run once, and expire on their
own. It may also refresh one regular block that has gone stale. It writes the owner a short memo.

Each meeting is an ordinary director conversation (id "meeting-..."), so every step shows up in the
Director tab and the audit log like any other request.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from station import db
from station.director.agent import Director, DirectorUnavailable

log = logging.getLogger(__name__)

PREFIX = "meeting-"
CHECK_EVERY_S = 600        # how often the scheduler thread looks at the clock
MAX_STEPS = 40             # tool rounds a meeting may take (a request gets director.max_steps)
CADENCES = (3, 7, 14)      # allowed days between meetings
DEFAULTS = {"enabled": True, "every_days": 7, "hour": 4, "last_run": None}

BRIEF = """<programming_meeting>
This is your regular programming meeting, held every {every_days} days. The owner isn't here and \
hasn't asked for anything: you act on your own judgment, and they'll read your memo afterwards. The \
regular weekly lineup keeps a familiar shape; your job is to keep it from feeling the same every week.

1. Review the lineup: list_blocks, and the guide for the next {every_days} days (get_schedule, up to \
96 hours per call).

2. Plan one or two special presentations for the next {every_days} days (up to three if a date in the \
briefing calls for it). A special is a one-off block: start_date and end_date set, priority 5 or more, \
so it takes over from the regular block in that slot for one night. Build each around a theme: a director \
or star, a decade, a kind of monster, a mood, a double or triple feature, an anniversary, a holiday \
from the briefing. Name it the way a 1970s station would bill it in the TV listings.
   - Choose the exact titles with search_media, put them in a new collection named "Special: <name>", \
and point the block at that collection only, so nothing else airs in it. Size the window to fit them: \
programs start on the hour and half hour; check each title's duration.
   - Put specials where they'll be seen: evenings, late nights, weekends. Don't bury them at 4 AM.
   - Prefer titles that haven't aired in a while. Don't repeat a theme from recent meetings: {recent}.
   - In the block notes, say in a sentence why this special, this week.

3. Optionally refresh one regular (recurring) block, only if it has clearly gone stale: a series that \
keeps repeating, or a block with too few titles to rotate. Change at most one. Never delete or disable a \
regular block, and never change blocks whose created_by is "user": the owner made those.

4. Call rebuild_schedule once, then check each special with get_schedule.

5. Reply with a memo to the owner: at most six short lines, plain sentences, no headings. For each \
special: its name, day and time, what's in it, and why. Then anything you refreshed.
</programming_meeting>"""


class Meetings:
    def __init__(self, cfg, director: Director, clock=time.time):
        self.cfg = cfg
        self.director = director
        self.clock = clock
        self.path: Path = cfg.data_dir / "meetings.json"
        self._stop = threading.Event()
        self.last_error: str | None = None

    # ---- settings -----------------------------------------------------------------------------

    def settings(self) -> dict:
        try:
            saved = json.loads(self.path.read_text())
        except (OSError, ValueError):
            saved = {}
        return DEFAULTS | {k: v for k, v in saved.items() if k in DEFAULTS}

    def _save(self, settings: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(settings, indent=1))
        tmp.replace(self.path)

    def update(self, changes: dict) -> dict:
        s = self.settings()
        for k, v in changes.items():
            if k == "enabled":
                s[k] = bool(v)
            elif k == "every_days":
                if int(v) not in CADENCES:
                    raise ValueError(f"every_days must be one of {CADENCES}")
                s[k] = int(v)
            elif k == "hour":
                if not 0 <= int(v) <= 23:
                    raise ValueError("hour must be 0-23")
                s[k] = int(v)
            else:
                raise ValueError(f"Unknown meeting setting {k!r}")
        self._save(s)
        return s

    def next_due(self, s: dict | None = None) -> float:
        """The next meeting time: `every_days` after the last one, at `hour`. The first one is the next `hour`."""
        s = s or self.settings()
        now = datetime.fromtimestamp(self.clock())
        if s["last_run"]:
            day = datetime.fromtimestamp(s["last_run"]).date() + timedelta(days=s["every_days"])
            return datetime(day.year, day.month, day.day, s["hour"]).timestamp()
        due = now.replace(hour=s["hour"], minute=0, second=0, microsecond=0)
        return (due if due > now else due + timedelta(days=1)).timestamp()

    # ---- running ------------------------------------------------------------------------------

    def start(self) -> None:
        threading.Thread(target=self._loop, name="meetings", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(CHECK_EVERY_S):
            try:
                s = self.settings()
                if s["enabled"] and self.clock() >= self.next_due(s):
                    self.hold()
            except (DirectorUnavailable, RuntimeError) as e:
                # No API key, or the owner is talking to the director right now: try again next check.
                self.last_error = str(e)
            except Exception:
                log.exception("Programming meeting")

    def hold(self) -> str:
        """Start a meeting now, in the background. Returns its conversation id."""
        with db.session(self.cfg.db_path) as conn:
            recent = recent_specials(conn)
        s = self.settings()
        brief = BRIEF.format(every_days=s["every_days"],
                             recent="; ".join(recent) if recent else "none yet, this is the first")
        cid = PREFIX + datetime.fromtimestamp(self.clock()).strftime("%Y%m%d-%H%M")
        cid = self.director.start_turn(cid, brief, display="Programming meeting", max_steps=MAX_STEPS)
        s["last_run"] = self.clock()
        self._save(s)
        self.last_error = None
        log.info("Programming meeting started (%s)", cid)
        return cid

    def state(self) -> dict:
        s = self.settings()
        busy = self.director.status().get("busy_conversation") or ""
        with db.session(self.cfg.db_path) as conn:
            past = meetings(conn)
        return {"settings": s, "cadences": list(CADENCES), "next_due": self.next_due(s) if s["enabled"] else None,
                "running": busy.startswith(PREFIX), "last_error": self.last_error, "meetings": past}


# ---- read models ------------------------------------------------------------------------------

def recent_specials(conn, limit: int = 12) -> list[str]:
    """Names of the specials planned at recent meetings, newest first, so themes don't repeat."""
    rows = conn.execute(
        "SELECT input FROM director_action WHERE tool = 'create_block' AND ok = 1 AND conversation_id LIKE ? "
        "ORDER BY id DESC LIMIT ?", (PREFIX + "%", limit))
    names = []
    for (raw,) in rows:
        try:
            names.append(json.loads(raw).get("name") or "")
        except ValueError:
            pass
    return [n for n in names if n]


def _memo(conn, conversation_id: str) -> str | None:
    """The director's last words in a conversation: its memo."""
    for (raw,) in conn.execute("SELECT content FROM director_message WHERE conversation_id = ? AND role = 'assistant' "
                               "ORDER BY id DESC", (conversation_id,)):
        texts = [b.get("text", "") for b in json.loads(raw) if b.get("type") == "text" and b.get("text", "").strip()]
        if texts:
            return texts[-1].strip()
    return None


def meetings(conn, limit: int = 6) -> list[dict]:
    """Past meetings, newest first: when, the memo, and the specials they created."""
    out = []
    for r in conn.execute(
            "SELECT conversation_id, MIN(created_at) AS started FROM director_message WHERE conversation_id LIKE ? "
            "GROUP BY conversation_id ORDER BY started DESC LIMIT ?", (PREFIX + "%", limit)):
        cid = r["conversation_id"]
        specials = [row[0] for row in conn.execute(
            "SELECT summary FROM director_action WHERE conversation_id = ? AND tool = 'create_block' AND ok = 1 "
            "ORDER BY id", (cid,))]
        out.append({"conversation_id": cid, "started": r["started"], "memo": _memo(conn, cid), "specials": specials})
    return out
