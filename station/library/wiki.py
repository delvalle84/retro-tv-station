"""Who directed it and who's in it, from Wikipedia. Free, with no account or key.

Wikidata, its database, finds the right film or show by title and year; the article then gives the director, the cast and the
parts they play, and a show's episode lists give each episode's director. Only titles are sent.

A wrong cast is worse than none, so a match has to be earned: a film by its title and year, or by the people its write-up
already names; a show by its name and year, and by its episodes being called what Wikipedia calls them.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from station import db
from station.config import Config
from station.library.duplicates import plain

log = logging.getLogger(__name__)

WIKIDATA, WIKIPEDIA = "www.wikidata.org", "en.wikipedia.org"
TIMEOUT_S = 30
PAUSE_S = 2.0                    # between requests: Wikipedia asks robots to take it easy, and there's no hurry
IDLE_S, RETRY_S, FIRST_S = 600, 1800, 90
KEEP_S = 365 * 86400             # looked up again after this
CAST, REGULARS = 8, 6
SAME_EPISODES = 0.25             # share of a show's episode titles that Wikipedia has to know
PAGES = 20                       # articles per request

# What Wikidata calls a film or a show. "Instance of" isn't inherited, so the common kinds are all named.
FILMS = ("Q11424", "Q506240", "Q226730", "Q202866", "Q24862", "Q24869", "Q29168811", "Q17517379")
SHOWS = ("Q5398426", "Q581714", "Q63952888", "Q1259759", "Q117467246", "Q526877", "Q7725310")


class WikiError(Exception):
    """A message for the user."""


Get = Callable[..., dict]


def fetch(host: str, **query: Any) -> dict:
    query |= {"format": "json", "formatversion": 2}
    # POST, because a request for many articles is too long for an address.
    req = urllib.request.Request(f"https://{host}/w/api.php", urllib.parse.urlencode(query).encode(), {"User-Agent": "retro-tv-station (personal TV station)"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                d = json.load(r)
            return d if isinstance(d, dict) else {}
        except urllib.error.HTTPError as e:
            e.close()
            if e.code not in (429, 503):
                raise WikiError(f"Wikipedia answered with an error ({e.code})") from None
            asked = str(e.headers.get("Retry-After") or "")
            wait = min(300, int(asked)) if asked.isdigit() else 30
        except (OSError, ValueError):
            raise WikiError("Can't reach Wikipedia. Is the station online?") from None
        if attempt < 3:
            time.sleep(wait)
    raise WikiError("Wikipedia is busy. The station will try again later.")


# ---- reading an article -----------------------------------------------------------------------------


def _split(s: str, mark: str = "|") -> list[str]:
    """Split on `mark`, but not inside [[links]] or {{templates}}."""
    out, depth, start, i = [], 0, 0, 0
    while i < len(s):
        two = s[i:i + 2]
        if two in ("[[", "{{"):
            depth, i = depth + 1, i + 2
            continue
        if two in ("]]", "}}"):
            depth, i = max(0, depth - 1), i + 2
            continue
        if s[i] == mark and depth == 0:
            out.append(s[start:i])
            start = i + 1
        i += 1
    return [*out, s[start:]]


def templates(text: str, name: str) -> list[tuple[int, dict[str, str]]]:
    """Every {{name ...}} in the text: where it starts, and its named values."""
    out = []
    for m in re.finditer(r"\{\{\s*" + name + r"[^|{}]*(?=\||\}\})", text, re.I):
        depth, i = 0, m.start()
        while i < len(text):
            two = text[i:i + 2]
            if two in ("{{", "}}"):
                depth, i = depth + (1 if two == "{{" else -1), i + 2
                if depth == 0:
                    break
                continue
            i += 1
        values = {}
        for part in _split(text[m.end():i - 2])[1:]:
            k, eq, v = part.partition("=")
            if eq:
                values[k.strip().lower()] = v.strip()
        out.append((m.start(), values))
    return out


def clean(s: str) -> str:
    """Wiki markup to plain words."""
    s = re.sub(r"<!--.*?-->|<ref[^>]*/>|<ref.*?</ref>", "", s, flags=re.S)
    s = re.sub(r"\[\[(?:File|Image):[^\[\]]*(?:\[\[[^\]]*\]\][^\[\]]*)*\]\]", "", s, flags=re.I)
    for _ in range(4):             # from the inside out
        s = re.sub(r"\{\{\s*(?:sortname|sort name)\s*\|([^|{}]*)\|([^|{}]*)[^{}]*\}\}", r"\1 \2", s, flags=re.I)
        s = re.sub(r"\{\{\s*(?:nowrap|nobold|small|ill|interlanguage link|illm|visible anchor|va|lang\|[a-z-]+|not a typo|sic)\s*\|([^|{}]*)[^{}]*\}\}", r"\1", s, flags=re.I)
        s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\[https?://\S+\s*([^\]]*)\]", r"\1", s)
    s = re.sub(r"<[^>]+>|'{2,}", " ", s).replace("&nbsp;", " ").replace("&ndash;", "–").replace("&amp;", "&")
    return re.sub(r"\s+", " ", s).strip(" \t,;:–-")


def names(value: str) -> list[str]:
    """The people in an infobox line, however it lists them."""
    value = re.sub(r"<!--.*?-->|<ref[^>]*/>|<ref.*?</ref>", "", value, flags=re.S)
    if m := re.match(r"\s*\{\{\s*(?:ubl|unbulleted list|plainlist|plain list|flatlist|hlist|cast listing|ublist)\b(.*)\}\}\s*$", value, re.S | re.I):
        value = "\n".join(_split(m[1]))
    out = []
    for part in re.split(r"<br\s*/?>|\n|\*", value):
        for n in re.split(r",(?!\s*[JS]r\b)(?![^\[\]{}]*[\]}])|\s(?:and|&)\s", part):
            n = re.sub(r"\s*\([^)]*\)\s*$", "", clean(n))
            if 3 <= len(n) <= 40 and n[0].isupper() and "=" not in n and not re.match(r"(Uncredited|See |Unknown|Various)", n):
                out.append(n)
    return list(dict.fromkeys(out))


# Where a part turns into its story. Not after "Dr." or an initial.
_SENTENCE = re.compile(r"(?<!\bDr)(?<!\bMr)(?<!\bMrs)(?<!\bMs)(?<!\bSt)(?<!\bLt)(?<!\bCol)(?<!\bGen)(?<!\bCapt)(?<!\bProf)(?<!\bSgt)(?<!\bRev)(?<!\b[A-Z])\.\s"
                       r"|;|:\s|\s[–—]\s|\sand as\s")


def _part(s: str) -> str:
    """"Frankenstein's Monster / The Monster (credited as Karloff)" -> the part alone, and no life story."""
    s = re.sub(r"^as\s+", "", re.sub(r"\s*\([^)]*\)", "", s).strip(" –—-"))
    s = _SENTENCE.split(s)[0]
    if len(s) > 32:
        s = re.split(r",\s", s)[0]
    if len(s) > 48:
        s = re.split(r"\s(?:who|which|that|whose)\s", s)[0]
    s = s.strip(" ,.")
    return s if len(s) <= 60 and s.count('"') % 2 == 0 else ""


def _credit(line: str) -> tuple[str, str] | None:
    """One line of a cast list: "[[Peter Lorre]] as Baron Ikito", or "Fox Mulder is portrayed by [[David Duchovny]]: ..."."""
    line = line.strip()
    if not line.startswith("*") or re.search(r"uncredited", line, re.I):
        return None
    line = clean(line.lstrip("*: "))
    if by := re.match(r"(.{2,60}?)(?:\s+(?:is|was))?,?\s*\(?(?:voiced|played|portrayed) by:?\s+([A-Z][^,;:()–]{2,40})", line):
        part, name = by[1], by[2]
    elif as_ := re.match(r"(.{3,60}?)(?:\s*\([^)]*\))?,?\s+(?:as|[–—…]|\.\.\.|-)\s+(.+)", line) or re.match(r"([^:]{5,40}):\s+(.+)", line):
        name, part = as_[1], as_[2]
    else:
        return None
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name).strip(" .")
    name = name if "(" in name else name.rstrip(") ")
    return (name, _part(part)) if 3 <= len(name) <= 40 and name[0].isupper() and len(name.split()) <= 5 else None


def guests(text: str) -> list[list[str]]:
    """Who's in this episode, from the box on its page."""
    box = next((v["guests"] for _, v in templates(text, "Infobox television episode") if v.get("guests")), "")
    return [list(c) for c in dict(filter(None, map(_credit, box.split("\n")))).items()]


def cast(text: str, limit: int) -> list[list[str]]:
    """[name, part] from an article's cast section, or the names under "starring" when it has none."""
    starring = names(next((v["starring"] for _, v in templates(text, "Infobox") if v.get("starring")), ""))
    out: dict[str, str] = {}
    m = re.search(r"\n(==+)[ \t]*((?:[\w' ]+ )?(?:Cast|Characters|Starring|Regulars)\b[^=\n]*)\1[ \t]*\n(.*?)(?=\n==[^=]|\Z)", text, re.S | re.I)
    for line in (m[3] if m else "").split("\n"):
        if c := _credit(line):
            out.setdefault(*c)
        if len(out) >= limit:
            break
    if len(out) >= 2:
        return [[n, p] for n, p in out.items()]
    return [[n, out.get(n, "")] for n in starring[:limit]]


def stars(value: str) -> list[list[str]]:
    """An episode list's own stars column: "[[Ralph Meeker]] as Carl Spann,<br>[[Vera Miles]] as Elsa Spann"."""
    out = {}
    for piece in re.split(r"<br\s*/?>|\n", value):
        for one in _split(piece, ","):
            name, _, part = clean(one).partition(" as ")
            name = re.sub(r"\s*\([^)]*\)\s*$", "", name).strip(" .")
            if 5 <= len(name) <= 40 and name[0].isupper() and " " in name:
                out.setdefault(name, _part(part) if part else "")
    return [[n, p] for n, p in out.items()]


def director(text: str) -> list[str]:
    return names(next((v["director"] for _, v in templates(text, "Infobox") if v.get("director")), ""))[:3]


def articles(get: Get, titles: list[str]) -> dict[str, tuple[str, str]]:
    """{title asked for: (the article's own title, its text)}, following redirects."""
    out: dict[str, tuple[str, str]] = {}
    titles = list(dict.fromkeys(t for t in titles if t))
    for i in range(0, len(titles), PAGES):
        batch, pages, moved, more = titles[i:i + PAGES], {}, {}, {}
        while True:
            d = get(WIKIPEDIA, action="query", prop="revisions", rvprop="content", rvslots="main", redirects=1, titles="|".join(batch), **more)
            q = d.get("query") or {}
            for x in (q.get("normalized") or []) + (q.get("redirects") or []):
                moved[x["from"]] = x["to"]
            for p in q.get("pages") or []:
                if p.get("revisions"):
                    pages[p["title"]] = ((p["revisions"][0].get("slots") or {}).get("main") or {}).get("content") or ""
            more = d.get("continue") or {}
            if not more:
                break
        for t in batch:
            to = t
            for _ in range(3):
                to = moved.get(to, to)
            if to in pages:
                out[t] = (to, pages[to])
    return out


# ---- finding the right one --------------------------------------------------------------------------


def _values(entity: dict, prop: str) -> list[Any]:
    return [s["mainsnak"]["datavalue"]["value"] for s in (entity.get("claims") or {}).get(prop, []) if "datavalue" in s.get("mainsnak", {})]


def _years(entity: dict) -> list[int]:
    return sorted({int(v["time"][1:5]) for p in ("P577", "P580", "P571") for v in _values(entity, p) if re.match(r"\+\d{4}", str(v.get("time")))})


def _called(entity: dict) -> set[str]:
    article = re.sub(r"\s*\([^)]*\)$", "", _article(entity) or "")
    found = [((entity.get("labels") or {}).get("en") or {}).get("value"), article, *(a["value"] for a in (entity.get("aliases") or {}).get("en", []))]
    return {plain(x) for x in found if x}


def _article(entity: dict) -> str | None:
    return ((entity.get("sitelinks") or {}).get("enwiki") or {}).get("title")


def search(get: Get, title: str, kinds: tuple[str, ...]) -> list[dict]:
    words = re.sub(r"[^\w\s'&.-]", " ", title)
    hits = (get(WIKIDATA, action="query", list="search", srlimit=10, srsearch=f"{words} haswbstatement:{'|'.join(f'P31={k}' for k in kinds)}").get("query") or {}).get("search") or []
    ids = [h["title"] for h in hits if re.fullmatch(r"Q\d+", str(h.get("title")))]
    if not ids:
        return []
    found = get(WIKIDATA, action="wbgetentities", ids="|".join(ids), props="labels|aliases|claims|sitelinks", languages="en", sitefilter="enwiki").get("entities") or {}
    return [found[i] for i in ids if i in found and "missing" not in found[i]]


def _credits(entity: dict, article: str | None, who: list[str], people: list[list[str]], tmdb: str | None) -> dict:
    return {"director": who, "cast": people, "wiki": article, "tmdb": tmdb, "source": "wikipedia"}


def _tmdb(entity: dict, prop: str, kind: str) -> str | None:
    return next((f"{kind}/{v}" for v in _values(entity, prop) if str(v).isdigit()), None)


def _agrees(info: str | None, who: list[str], people: list[list[str]]) -> bool:
    """Whether our own write-up names this film's director, or two of its cast."""
    said = f" {plain(info or '')} "
    has = lambda n: f" {plain(n)} " in said  # noqa: E731
    return any(map(has, who)) or sum(has(n) for n, _ in people) >= 2


def find_film(get: Get, title: str, year: int | None, duration: float | None, info: str | None, about: str | None = None) -> dict | None:
    """`about`: something the article has to mention, such as The Three Stooges."""
    for name in [title] + ([title.split(" - ", 1)[1]] if " - " in title else []):       # "Some Show - The Film"
        found = [e for e in search(get, name, FILMS) if not year or any(abs(y - year) <= 1 for y in _years(e))]
        same = [e for e in found if plain(name) in _called(e)]
        if year:
            same.sort(key=lambda e: year not in _years(e))
        looked = (same or found[:2])[:5]
        pages = articles(get, [_article(e) or "" for e in looked])
        read = []
        for e in looked:
            text = pages.get(_article(e) or "", ("", ""))[1]
            if not about or f" {plain(about)} " in f" {plain(text[:20000])} ":
                read.append((e, director(text), cast(text, 12)))
        pick = next((x for x in read if _agrees(info, x[1], x[2])), None)
        if pick is None and about and same:
            pick = next((x for x in read if x[0] in same), None)
        if pick is None and same:
            minutes = lambda e: [abs(float(v["amount"]) * 60 - (duration or 0)) for v in _values(e, "P2047") if re.match(r"\+\d", str(v.get("amount")))]  # noqa: E731
            near = [x for x in read if any(d <= 0.07 * (duration or 1) for d in minutes(x[0]))]
            if year:               # right name, right year: enough when there's one, or one that's as long as ours
                pick = read[0] if len(read) == 1 else near[0] if len(near) == 1 else None
            elif len(read) == 1 and near:
                pick = read[0]
        if pick:
            e, who, people = pick
            return _credits(e, _article(e), who, people[:CAST], _tmdb(e, "P4947", "movie"))
    return None


_JUNK = re.compile(r"\b(\d{3,4}p|x26[45]|h\.?26[45]|blu-?ray|web-?(dl|rip)|dvd-?rip|hdtv|xvid)\b.*$", re.I)


def episode_name(title: str, series: str) -> str | None:
    """"The Munsters S01E04 Rock-A-Bye Munster" -> "Rock-A-Bye Munster". None when the file only has a number."""
    t = title.strip()
    if t.lower().startswith(series.lower()):
        t = t[len(series):]
    t = re.sub(r"^[\s\-–—:·.]*(S\d+\s*E\d+(-?E\d+)?)?[\s\-–—:·.]*", "", t, flags=re.I)
    t = _JUNK.sub("", t).strip(" -.")
    return t if re.search(r"[A-Za-z]{2}", t) and not re.fullmatch(r"(episode|part)\s*\d+", t, re.I) else None


def series_year(name: str, paths: list[str], years: list[int | None]) -> int | None:
    """From the show's own folder, as in "The Outer Limits (1963-1965)", or the episodes' own year."""
    show = plain(re.sub(r"\([^)]*\)", "", name))
    for p in paths[:3]:
        for folder in p.replace("\\", "/").split("/")[:-1]:
            if (m := re.search(r"\((?:[^()]*\s)?(19\d\d|20\d\d)\b[^)]*\)", folder)) and plain(folder[:m.start()]) == show:
                return int(m[1])
    return min((y for y in years if y), default=None)


def _season(title: str) -> int | None:
    m = re.search(r"\b(?:season|series)\s*(\d{1,2})\b", title, re.I)
    return int(m[1]) if m else None


def episode_list(get: Get, article: str, text: str, name: str) -> list[dict]:
    """Every episode in a show's lists: {title, link, director, season, number, stars, regulars}."""
    linked = lambda t: [x.strip() for x in re.findall(r"\{\{:([^}|#]+)", t)]  # noqa: E731
    mains = [x.strip() for m in re.findall(r"\{\{\s*(?:Main|See also|Further)\s*\|([^}]*)\}\}", text, re.I) for x in m.split("|") if "episodes" in x.lower()]
    first = linked(text) + mains + [f"List of {article} episodes", f"List of {name} episodes"]
    seen: dict[str, str] = {article: text}
    for batch in (first, None):
        want = batch if batch is not None else [x for t in list(seen.values()) for x in linked(t)]
        for to, body in articles(get, [t for t in want if t not in seen and not t.startswith(("Template", "File"))][:40]).values():
            seen[to] = body
    out = []
    for title, body in seen.items():
        heads = [(m.start(), _season(m[1])) for m in re.finditer(r"\n==+([^=\n]+)==+", body)]
        # Some lists have a column for the stars; the table's heading says which one that is.
        column = next((k[:-1] for _, v in templates(body, r"(?:#invoke:\s*)?Episode table") for k, x in v.items()
                       if re.fullmatch(r"aux\d?t", k) and re.search(r"\b(star|cast|guest)", x, re.I)), None)
        season_cast = next((names(v["starring"]) for _, v in templates(body, "Infobox television season") if v.get("starring")), [])
        for at, v in templates(body, r"(?:#invoke:\s*)?Episode list"):
            raw = v.get("title") or v.get("rtitle") or ""
            number = re.match(r"\s*(\d+)", v.get("episodenumber2") or v.get("episodenumber") or "")
            link = re.match(r"[\s\"']*\[\[([^|\]#]+)(?:\|[^\]]*)?\]\][\s\"']*$", re.sub(r"<ref.*", "", raw, flags=re.S))
            out.append({"title": clean(raw).strip('"'), "link": link[1].strip() if link else None, "director": names(v.get("directedby") or "")[:3],
                        "regulars": season_cast, "stars": stars(v.get(column) or "") if column else [],
                        "season": _season(title) or next((s for p, s in reversed(heads) if p < at and s), None), "number": int(number[1]) if number else None})
    if not any(e["season"] for e in out):
        out = [e | {"season": 1} for e in out]            # a show with one season doesn't number it
    return [e for e in out if e["title"]]


def find_series(get: Get, name: str, year: int | None, episodes: list[dict]) -> dict[int, dict]:
    """Credits for a show's episodes, by our media id. `episodes`: {id, title, season, episode}."""
    query = re.sub(r"\s*\([^)]*\)\s*$", "", name) or name
    want = plain(query)
    titled = {e["id"]: n for e in episodes if (n := episode_name(e["title"], name))}
    found = [e for e in search(get, query, SHOWS) if _article(e) and (not year or not _years(e) or any(abs(y - year) <= 1 for y in _years(e)))
             and any(want == c or f" {want} " in f" {c} " for c in _called(e))]
    found.sort(key=lambda e: want not in _called(e))
    best: tuple[float, dict, str, str, list[dict]] | None = None
    for e in found[:4]:
        page = articles(get, [_article(e) or ""]).get(_article(e) or "")
        if not page:
            continue
        listed = episode_list(get, *page, query)
        known = {plain(x["title"]) for x in listed}
        score = sum(plain(n) in known for n in titled.values()) / len(titled) if len(titled) >= 3 and listed else 0.5 if len(found) == 1 and year else 0.0
        if best is None or score > best[0]:
            best = (score, e, *page, listed)
        if score >= 0.6:
            break
    if best is None or best[0] < SAME_EPISODES:
        # Not a show there, but perhaps a run of short films, like The Three Stooges.
        shorts = {i: find_film(get, n, next((e.get("year") for e in episodes if e["id"] == i), None), None, None, about=query) for i, n in titled.items()}
        return {i: c for i, c in shorts.items() if c}
    _, entity, article, text, listed = best
    regulars = cast(text, REGULARS)
    by_name = {plain(x["title"]): x for x in reversed(listed)}
    by_number = {(x["season"], x["number"]): x for x in reversed(listed) if x["season"] and x["number"]}
    match: dict[int, dict] = {}
    for e in episodes:
        if title := titled.get(e["id"]):
            x = by_name.get(plain(title))
            if x is None and (close := difflib.get_close_matches(plain(title), list(by_name), 1, 0.85)):     # spelled a little differently
                x = by_name[close[0]]
        else:
            x = by_number.get((e["season"] or 1, e["episode"]))
        if x:
            match[e["id"]] = x
    own = articles(get, [x["link"] for x in match.values() if x["link"]])            # many episodes have an article of their own
    out = {}
    for e in episodes:
        x = match.get(e["id"])
        to, body = own.get((x or {}).get("link") or "", (None, ""))
        if body and not templates(body, "Infobox television episode"):              # the link was to something else, such as a real place
            to, body = None, ""
        people = cast(body, CAST) if body else []
        if len(people) < 2:
            here = (x or {}).get("regulars") or []             # who was in the show that season
            always = [r for r in regulars if not here or r[0] in here]
            week = (guests(body) if body else []) or (x or {}).get("stars") or []
            people = always[:3 if week else REGULARS] + [g for g in week if g[0] not in {r[0] for r in always}]
            people = people[:CAST]
        out[e["id"]] = _credits(entity, to or article, (x or {}).get("director") or (director(body) if body else []), people, _tmdb(entity, "P4983", "tv"))
    return out


# ---- the worker ---------------------------------------------------------------------------------------


class CastFinder:
    """Looks up whatever has no credits yet, what airs soonest first, unless that's turned off in Settings."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.error: str | None = None
        self._stop = threading.Event()

    def state(self) -> dict:
        with db.session(self.cfg.db_path) as conn:
            done, found, total = conn.execute("SELECT COUNT(credits_at), COUNT(credits), COUNT(*) FROM media WHERE kind = 'program' AND available = 1").fetchone()
        return {"done": done, "found": found, "total": total, "error": self.error}

    def start(self) -> None:
        threading.Thread(target=self._run, name="cast", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _get(self, host: str, **query: Any) -> dict:
        self._stop.wait(PAUSE_S)
        return fetch(host, **query)

    def _run(self) -> None:
        wait: float = FIRST_S
        while not self._stop.wait(wait):
            wait = 30                    # so turning it on is noticed soon
            if not self.cfg.library.look_up_cast:
                continue
            try:
                while self.cfg.library.look_up_cast and not self._stop.is_set() and self.look_up_one(self._get):
                    self.error = None
                wait = IDLE_S
            except WikiError as e:
                self.error, wait = str(e), RETRY_S
                log.warning("Casts: %s", e)
            except Exception:
                log.exception("Casts")
                wait = RETRY_S

    def look_up_one(self, get: Get) -> bool:
        """One film, or all of one show's episodes. False when there's nothing left to do."""
        now = time.time()
        due = "m.kind = 'program' AND m.available = 1 AND (m.credits_at IS NULL OR m.credits_at < ?)"
        with db.session(self.cfg.db_path) as conn:
            row = conn.execute(f"SELECT m.* FROM schedule_entry s JOIN media m ON m.id = s.media_id WHERE s.end_ts > ? AND {due} ORDER BY s.start_ts LIMIT 1", (now, now - KEEP_S)).fetchone() \
                or conn.execute(f"SELECT m.* FROM media m WHERE {due} ORDER BY m.series_id IS NOT NULL, m.id LIMIT 1", (now - KEEP_S,)).fetchone()
            if row is None:
                return False
            show, eps = None, []
            if row["series_id"] is not None:
                show = conn.execute("SELECT title FROM series WHERE id = ?", (row["series_id"],)).fetchone()[0]
                eps = [dict(r) for r in conn.execute("SELECT id, path, title, season, episode, year FROM media WHERE series_id = ? AND kind = 'program' AND available = 1", (row["series_id"],))]
        try:
            if show is not None:
                got = find_series(get, show, series_year(show, [e["path"] for e in eps], [e["year"] for e in eps]), eps)
                results = {e["id"]: got.get(e["id"]) for e in eps}
            else:
                results = {row["id"]: find_film(get, row["title"], row["year"], row["duration_s"], row["info"])}
        except WikiError:
            raise
        except Exception:                # one article written oddly mustn't hold up the rest
            log.exception("Reading the cast of %s", show or row["title"])
            results = {e["id"]: None for e in eps} or {row["id"]: None}
        with db.session(self.cfg.db_path) as conn:
            for media_id, credits in results.items():
                # Jellyfin's own credits stay; so does what was found before if it can't be found again.
                conn.execute("UPDATE media SET credits = COALESCE(?, credits) WHERE id = ? AND (credits IS NULL OR credits LIKE '%\"source\": \"wikipedia\"%')",
                             (json.dumps(credits, ensure_ascii=False) if credits else None, media_id))
                conn.execute("UPDATE media SET credits_at = ? WHERE id = ?", (now, media_id))
        return True
