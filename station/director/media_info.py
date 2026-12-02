"""Program notes: a short write-up (plot, director, cast) for each title, written by the connected AI.

The text goes into media.info and is shown with what's playing. Titles that already have info
are skipped, so a run after new downloads only writes the new ones. Runs inside the station
(it has the API key) in a background thread; the dashboard API starts it and reads progress.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from typing import Any, Callable

from station import db
from station.director.connection import DirectorUnavailable
from station.director.openai_style import OpenAIStyleClient

log = logging.getLogger(__name__)

MODEL = "claude-sonnet-5-5"
PRICES = {MODEL: (2.00, 10.00), "gpt-6.2-sol": (2.00, 10.00)}   # USD per million tokens, in and out; others show no cost
PER_REQUEST = 10                       # titles per request: the instructions are sent once per request

SYSTEM = """You write the short program notes a TV station shows on screen next to what's playing: \
like a TV Guide listing. You get a batch of library items (films, TV episodes, cartoons, shorts), each with \
its title, year and filename; filenames are often messy download names.

For each item write 2-3 sentences, at most 60 words, in plain present tense:
- Films: what it's about (no ending spoilers), then the director and one to three lead actors.
- TV episodes: what happens in this episode, then the series' premise in a few words if room remains.
- Cartoons and shorts: what it is and who made it (studio, director), if known.

Accuracy matters more than color. Only state facts you're confident about. If you don't recognize the \
specific item, write one sentence describing it from what you do know (the series, the studio, the era) \
without inventing plot, names or dates, and mark it "low". Never guess cast or directors.

Reply with only a JSON object, no other text:
{"items": [{"id": <id>, "info": "<text>", "confidence": "high" or "low"}, ...]}"""

PRICE_SEARCH = 0.01                    # USD per web search
LOOKUP_GROUP = 40                      # episodes per lookup request: a whole season, so it's read from one page

LOOKUP_SYSTEM = """You write the short program notes a TV station shows on screen next to what's playing. \
You get episodes from one season of one TV series whose notes are still vague. Look them up on that season's \
own episode page, not the series' all-seasons list (long lists get cut off). Wikipedia has a page per season \
for many long-running shows, e.g. search "<series> season <n>" and fetch it; if there is none, use the \
season's section of a "List of ... episodes" page, or IMDb, TV Tango or a fan wiki.

Theatrical short series (The Three Stooges, cartoons, serials) have no season pages: their lists give only \
titles and dates. For those, and whenever the season page has no plots, look up each titled episode on its \
own page instead, e.g. search "<episode title> <year> short" and fetch its Wikipedia article. Spend your \
searches on the episodes, not on more list pages.

Match each item by season and episode number (in original airing order). Some files have no episode title, \
only a number: match those by number alone. When a file does have a title and it disagrees with the number, \
trust the title.

For each episode you find, write 2-3 sentences, at most 60 words, in plain present tense: what happens (no \
twist endings), then the guest stars if the source lists them. Use only what the source says. The text goes \
on screen exactly as written, so never mention sources, searching, or what you could or couldn't check. \
Leave out any episode you can't find; its old note stays as it is.

Finish with only a JSON object, no other text after it:
{"items": [{"id": <id>, "info": "<text>", "confidence": "high"}, ...]}"""

# Notes that talk about the research instead of the episode never go on screen.
_META = re.compile(r"\b(I (could|couldn't|can't|cannot|was unable|did not|didn't)|unable to (find|verify|confirm|check)|"
                   r"could not (find|verify|confirm|check)|the source|my search|not (listed|found|available) in)\b", re.I)

_BASE = ("SELECT m.id, m.title, m.kind, m.year, m.duration_s, m.path, m.season, m.episode, s.title AS series "
         "FROM media m LEFT JOIN series s ON s.id = m.series_id "
         "WHERE m.info IS NULL AND m.enabled = 1 AND m.available = 1 AND m.kind = 'program'")


def select_items(conn: sqlite3.Connection, sample: int | None = None, limit: int | None = None,
                 ids: list[int] | None = None, lookup: bool = False) -> list[sqlite3.Row]:
    if lookup:
        # Vague notes on series episodes, in series/season order so each request covers one season.
        # With ids, only those episodes (e.g. one season to test with).
        only = f" AND m.id IN ({','.join('?' * len(ids))})" if ids else ""
        return conn.execute(
            _BASE.replace("m.info IS NULL", "m.info_source LIKE '%low confidence%' AND m.series_id IS NOT NULL")
            + only + " ORDER BY s.title, m.season, m.episode LIMIT ?", (*(ids or []), limit or 200)).fetchall()
    if ids:
        return conn.execute(_BASE.replace("m.info IS NULL AND ", "") +
                            f" AND m.id IN ({','.join('?' * len(ids))})", ids).fetchall()
    if sample:
        # A spread for judging quality: standalone films plus episodes from several different series.
        n_eps = sample * 2 // 5
        films = conn.execute(_BASE + " AND m.series_id IS NULL ORDER BY random() LIMIT ?", (sample - n_eps,)).fetchall()
        eps = conn.execute(
            _BASE + " AND m.id IN (SELECT (SELECT id FROM media WHERE series_id = x.series_id AND enabled = 1 "
            "AND info IS NULL ORDER BY random() LIMIT 1) FROM (SELECT DISTINCT series_id FROM media "
            "WHERE series_id IS NOT NULL) x) ORDER BY random() LIMIT ?", (n_eps,)).fetchall()
        return films + eps
    return conn.execute(_BASE + " ORDER BY m.added_at LIMIT ?", (limit or 50,)).fetchall()


def remaining(conn: sqlite3.Connection, lookup: bool = False) -> int:
    """Programs still without notes, or (lookup) series episodes whose notes are still vague."""
    sql = _BASE.replace("SELECT m.id, m.title, m.kind, m.year, m.duration_s, m.path, m.season, "
                        "m.episode, s.title AS series", "SELECT COUNT(*)")
    if lookup:
        sql = sql.replace("m.info IS NULL", "m.info_source LIKE '%low confidence%' AND m.series_id IS NOT NULL")
    return conn.execute(sql).fetchone()[0]


def describe(r: sqlite3.Row) -> dict:
    d = {"id": r["id"], "title": r["title"]}
    if not r["path"].startswith("jellyfin://"):   # those have an id for a path, which says nothing
        d["file"] = r["path"].replace("\\", "/").rsplit("/", 2)[-2:]
    for k in ("year", "series", "season", "episode"):
        if r[k] is not None:
            d[k] = r[k]
    if r["duration_s"]:
        d["minutes"] = round(r["duration_s"] / 60)
    return d


def _season_groups(rows: list[sqlite3.Row]) -> list[list[sqlite3.Row]]:
    """Split rows (already in series/season order) into one request per season, at most LOOKUP_GROUP each."""
    groups: list[list[sqlite3.Row]] = []
    for r in rows:
        g = groups[-1] if groups else None
        if g and (g[0]["series"], g[0]["season"]) == (r["series"], r["season"]) and len(g) < LOOKUP_GROUP:
            g.append(r)
        else:
            groups.append([r])
    return groups


def parse(text: str) -> list[dict]:
    """The {"items": [...]} object in a reply, even with other text or braces around it."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("items"), list):
            return obj["items"]
    raise ValueError("no JSON object in the reply")


class InfoWriter:
    """Runs one write job at a time in the background and keeps its progress for the API."""

    def __init__(self, db_path, client_getter: Callable[[], Any], model_getter: Callable[[], str] = lambda: MODEL):
        self.db_path = db_path
        self._model_getter = model_getter
        self.model = MODEL
        self._client_getter = client_getter
        self._lock = threading.Lock()
        self.state: dict = {"running": False}

    def start(self, sample: int | None = None, limit: int | None = None, ids: list[int] | None = None,
              lookup: bool = False) -> dict:
        client = self._client_getter()          # raises if there's no API key, before anything starts
        if lookup and isinstance(client, OpenAIStyleClient):
            raise DirectorUnavailable("Looking episodes up on the web needs Claude.")
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Already writing program notes")
        try:
            with db.session(self.db_path) as conn:
                rows = select_items(conn, sample, limit, ids, lookup)
        except Exception:
            self._lock.release()
            raise
        self.model = self._model_getter()
        self.state = {"running": True, "mode": "lookup" if lookup else "write", "started_at": time.time(),
                      "total": len(rows), "written": 0, "low": 0, "kept": 0, "tokens_in": 0, "tokens_out": 0,
                      "web_searches": 0, "cost_usd": 0.0, "items": [], "errors": []}
        groups = _season_groups(rows) if lookup else [rows[n:n + PER_REQUEST] for n in range(0, len(rows), PER_REQUEST)]
        threading.Thread(target=self._run, args=(client, rows, groups, lookup), name="media-info", daemon=True).start()
        return self.state

    def _run(self, client, rows, groups, lookup) -> None:
        st = self.state
        try:
            titles = {r["id"]: r["title"] for r in rows}
            for group in groups:
                items = self._lookup(client, group) if lookup else self._request(client, group)
                with db.session(self.db_path) as conn:
                    for it in items or []:
                        mid, info = it.get("id"), str(it.get("info") or "").strip()
                        if mid not in titles or not info:
                            continue
                        low = it.get("confidence") == "low"
                        if lookup and (low or _META.search(info)):
                            st["kept"] += 1            # not found: keep the old note rather than a new guess
                            continue
                        source = self.model + (" (low confidence)" if low else " (looked up)" if lookup else "")
                        conn.execute("UPDATE media SET info = ?, info_source = ? WHERE id = ?", (info, source, mid))
                        st["written"] += 1
                        st["low"] += low
                        st["items"].append({"id": mid, "title": titles[mid], "info": info, "low": low})
            with db.session(self.db_path) as conn:
                st["remaining"] = remaining(conn, lookup)
            per = st["cost_usd"] / max(st["written"], 1)
            st["cost_per_title"] = round(per, 5)
            st["estimate_rest_usd"] = round(per * st["remaining"], 2)
        except Exception as e:  # the station must never be affected
            log.exception("Writing program notes failed")
            st["errors"].append(f"{type(e).__name__}: {e}")
        finally:
            st["running"] = False
            st["finished_at"] = time.time()
            self._lock.release()

    def _count(self, resp) -> None:
        st = self.state
        st["tokens_in"] += resp.usage.input_tokens
        st["tokens_out"] += resp.usage.output_tokens
        stu = getattr(resp.usage, "server_tool_use", None)
        st["web_searches"] += (getattr(stu, "web_search_requests", 0) or 0) if stu else 0
        price_in, price_out = PRICES.get(self.model, (0, 0))
        st["cost_usd"] = round(st["tokens_in"] / 1e6 * price_in + st["tokens_out"] / 1e6 * price_out
                               + st["web_searches"] * PRICE_SEARCH, 5)

    def _lookup(self, client, batch) -> list[dict] | None:
        """One season's vague episodes: Claude finds the episode guide on the web and rewrites them."""
        messages: list[dict] = [{"role": "user", "content": json.dumps([describe(r) for r in batch], ensure_ascii=False)}]
        try:
            for _ in range(4):
                resp = client.messages.create(
                    model=self.model, max_tokens=12000, system=LOOKUP_SYSTEM, messages=messages,
                    # 3 of each wasn't always enough to get from a search to a page with the plots, and
                    # theatrical shorts need one fetch per episode page.
                    tools=[{"type": "web_search_20260209", "name": "web_search", "max_uses": 5},
                           {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 8}],
                    extra_body={"output_config": {"effort": "low"}})
                self._count(resp)
                if resp.stop_reason == "pause_turn":     # the server-side tool loop paused; let it carry on
                    messages.append({"role": "assistant", "content": resp.content})
                    continue
                if resp.stop_reason == "refusal":
                    raise ValueError("the model declined this batch")
                text = "\n".join(b.text for b in resp.content if b.type == "text")
                items = parse(text)
                if not items:      # keep the model's explanation so an empty result can be diagnosed
                    self.state["errors"].append(f"lookup of {batch[0]['series']} S{batch[0]['season']} found "
                                                f"nothing: {text[-600:]}")
                return items
            raise ValueError("lookup didn't finish")
        except Exception as e:
            self.state["errors"].append(f"lookup of {batch[0]['series']} S{batch[0]['season']} skipped: "
                                        f"{type(e).__name__}: {e}")
            return None

    def _request(self, client, batch) -> list[dict] | None:
        st = self.state
        payload = json.dumps([describe(r) for r in batch], ensure_ascii=False)
        for attempt in range(3):
            try:
                messages = [{"role": "user", "content": payload}]
                if isinstance(client, OpenAIStyleClient):
                    resp = client.create(self.model, SYSTEM, messages, effort="low")
                    text = resp.text
                else:
                    # Plain recall, no reasoning needed: thinking off, low effort.
                    extra = {"extra_body": {"thinking": {"type": "between_tools"}, "output_config": {"effort": "low"}}} \
                        if self.model == MODEL else {}
                    resp = client.messages.create(model=self.model, max_tokens=4000, system=SYSTEM, messages=messages, **extra)
                    text = "".join(b.text for b in resp.content if b.type == "text")
                self._count(resp)
                if resp.stop_reason == "refusal":
                    raise ValueError("the model declined this batch")
                return parse(text)
            except Exception as e:
                msg = f"{type(e).__name__}: {e}"
                # Retry network hiccups, rate limits and garbled replies; a rejected request won't improve.
                if attempt == 2 or getattr(e, "status_code", None) in (400, 401, 403, 404):
                    st["errors"].append(f"batch of {len(batch)} skipped: {msg}")
                    return None
                time.sleep(5 * (attempt + 1))
        return None
