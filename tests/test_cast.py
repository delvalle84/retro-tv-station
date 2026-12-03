"""Directors and casts from Wikipedia: reading its pages, the right film and show or none at all, and what's kept and shown."""

from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from station import db, settings
from station.api.app import create_app
from station.config import Config
from station.library import wiki
from station.library.credits import for_dashboard
from station.library.duplicates import plain
from station.library.jellyfin import _credits
from station.library.wiki import cast, clean, episode_name, find_film, find_series, names, series_year, stars

BRIDE = """{{Infobox film
| name = Bride of Frankenstein
| director = [[James Whale]]
| starring = {{Plainlist|
* [[Boris Karloff]]
* [[Colin Clive]]
}}
| runtime = 75 minutes
}}
'''''Bride of Frankenstein''''' is a film.<ref name="x">{{cite book|title=A}}</ref>

==Plot==
* Not a person as such

==Cast==
[[File:Poster.jpg|thumb|Lobby card, with [[Boris Karloff]] as himself]]
{{div col}}
* [[Boris Karloff]] as Frankenstein's Monster / The Monster (credited as '''Karloff''')
* [[Colin Clive]] as Baron Henry Frankenstein<ref>x</ref>
* [[Elsa Lanchester]] as [[Bride (character)|The Monster's Mate]] (credited as '''?''') and as [[Mary Shelley]]
* [[Ernest Thesiger]] as Dr. Septimus Pretorius. A former mentor of Henry's.
* John Carradine as a hunter (uncredited)
{{div col end}}

==Production==
* [[Someone Else]] as a mistake
"""


class ReadingTests(unittest.TestCase):
    def test_a_film_article(self):
        self.assertEqual(wiki.director(BRIDE), ["James Whale"])
        self.assertEqual(cast(BRIDE, 8), [["Boris Karloff", "Frankenstein's Monster / The Monster"], ["Colin Clive", "Baron Henry Frankenstein"],
                                          ["Elsa Lanchester", "The Monster's Mate"], ["Ernest Thesiger", "Dr. Septimus Pretorius"]])
        self.assertEqual(cast(BRIDE.split("==Cast==")[0], 8), [["Boris Karloff", ""], ["Colin Clive", ""]])      # no cast section

    def test_the_ways_casts_are_written(self):
        section = lambda body: cast("Text.\n== Cast and characters ==\n" + body + "\n== See also ==\n", 8)  # noqa: E731
        self.assertEqual(section("{{cast listing|\n* [[Jon Hall (actor)|Jon Hall]] as Frank Raymond\n* [[Peter Lorre]] as Baron Ikito\n}}"), [["Jon Hall", "Frank Raymond"], ["Peter Lorre", "Baron Ikito"]])
        self.assertEqual(section("* [[Michael Tolan]] – as Steve Grave\n* [[Olive Deering]] – as Lisa"), [["Michael Tolan", "Steve Grave"], ["Olive Deering", "Lisa"]])
        self.assertEqual(section("* '''Jonny Quest''' (voiced by [[Tim Matheson]]): the boy\n* '''Race Bannon''' (voiced by [[Mike Road]])"), [["Tim Matheson", "Jonny Quest"], ["Mike Road", "Race Bannon"]])
        self.assertEqual(section("* [[A. One]] as Detective Sergeant William Harrington, who has been on the force for thirty years\n* [[Bea Two]] as B"),
                         [["A. One", "Detective Sergeant William Harrington"], ["Bea Two", "B"]])

    def test_names(self):
        for value, want in (("[[Byron Haskin]]<br />[[Gerd Oswald]]", ["Byron Haskin", "Gerd Oswald"]), ("{{ubl|Don Sullivan|[[Fred Graham (actor)|Fred Graham]]}}", ["Don Sullivan", "Fred Graham"]),
                            ("Norman Taurog, [[Sam Wood]] and Irvin S. Yeaworth, Jr.<ref>a, b</ref>", ["Norman Taurog", "Sam Wood", "Irvin S. Yeaworth, Jr."]),
                            ("{{sortname|Ezra|Stone}}", ["Ezra Stone"]), ("", []), ("TBA", ["TBA"])):
            self.assertEqual(names(value), want)
        self.assertEqual(stars("[[Ralph Meeker]] as Carl Spann,<br>[[Vera Miles]] as Elsa Spann"), [["Ralph Meeker", "Carl Spann"], ["Vera Miles", "Elsa Spann"]])
        self.assertEqual(clean("''[[A|B]]''{{efn|note}}&nbsp;<!-- hm -->c"), "B c")

    def test_broken_markup_is_survived(self):
        for text in ("{{Infobox film\n| director = [[A", "==Cast==\n* [[", "{{" * 500, "== Cast ==\n" + "*" * 2000, "{{Episode list|Title=" + "[[" * 300):
            cast(text, 8), wiki.director(text), wiki.templates(text, "Episode list")


def entity(i, name, year, article=None, minutes=None, aliases=(), **ids):
    t = lambda v: [{"mainsnak": {"datavalue": {"value": v}}}]  # noqa: E731
    claims = {"P577": t({"time": f"+{year}-05-01T00:00:00Z"})} | ({"P2047": t({"amount": f"+{minutes}"})} if minutes else {}) | {k: t(v) for k, v in ids.items()}
    return {"id": f"Q{i}", "labels": {"en": {"value": name}}, "aliases": {"en": [{"value": a} for a in aliases]}, "claims": claims,
            "sitelinks": {"enwiki": {"title": article or name}}}


def film(who, *people):
    return "{{Infobox film\n| director = " + who + "\n}}\n== Cast ==\n" + "\n".join(f"* [[{n}]] as {p}" for n, p in people)


def server(entities, pages, moved=None):
    """Answers like Wikidata and Wikipedia."""
    asked = []

    def get(host, **q):
        asked.append((host, q))
        if q.get("list") == "search":
            words = set(plain(q["srsearch"].split("haswbstatement")[0]).split())
            return {"query": {"search": [{"title": e["id"]} for e in entities if words & set(plain(" ".join(wiki._called(e))).split())]}}
        if q["action"] == "wbgetentities":
            return {"entities": {e["id"]: e for e in entities if e["id"] in q["ids"].split("|")}}
        titles = q["titles"].split("|")
        return {"query": {"redirects": [{"from": a, "to": b} for a, b in (moved or {}).items() if a in titles],
                          "pages": [{"title": t, "revisions": [{"slots": {"main": {"content": pages[t]}}}]} if t in pages else {"title": t, "missing": True}
                                    for t in dict.fromkeys((moved or {}).get(t, t) for t in titles)]}}
    get.asked = asked
    return get


BLOBS = server([entity(1, "The Blob", 1958, minutes=82, P4947="8851"), entity(2, "The Blob", 1988, "The Blob (1988 film)", 91), entity(3, "Frankenstein Conquers the World", 1965, "Frankenstein vs. Baragon"),
                entity(4, "Furankenshutain", 1965, "Other Monster Film")],
               {"The Blob": film("[[Irvin Yeaworth]]", ("Steve McQueen", "Steve Andrews"), ("Aneta Corsaut", "Jane Martin")),
                "The Blob (1988 film)": film("[[Chuck Russell]]", ("Kevin Dillon", "Brian Flagg"), ("Shawnee Smith", "Meg Penny")),
                "Frankenstein vs. Baragon": film("[[Ishirō Honda]]", ("Nick Adams (actor)|Nick Adams", "Dr. James Bowen"))})


class FilmTests(unittest.TestCase):
    def find(self, title, year=None, minutes=82, info=None):
        got = find_film(BLOBS, title, year, minutes * 60, info)
        return got and got["wiki"]

    def test_everything_thats_kept(self):
        self.assertEqual(find_film(BLOBS, "The Blob", 1958, 82 * 60, None), {"director": ["Irvin Yeaworth"], "cast": [["Steve McQueen", "Steve Andrews"], ["Aneta Corsaut", "Jane Martin"]],
                                                                            "wiki": "The Blob", "tmdb": "movie/8851", "source": "wikipedia"})

    def test_the_right_one_of_two(self):
        self.assertEqual((self.find("The Blob", 1958), self.find("Blob, The", 1988), self.find("The Blob", 1959), self.find("The Blob", 1972)), ("The Blob", "The Blob (1988 film)", "The Blob", None))

    def test_without_a_year_the_write_up_decides(self):
        self.assertIsNone(self.find("The Blob"))
        self.assertEqual(self.find("The Blob", info="Goo. Chuck Russell directs this remake."), "The Blob (1988 film)")
        self.assertEqual(self.find("The Blob", info="Goo, with Steve McQueen and Aneta Corsaut."), "The Blob")
        self.assertIsNone(self.find("The Blob", info="With Steve McQueen."))             # one actor isn't proof

    def test_shown_inside_a_hosted_show(self):
        self.assertEqual(self.find("MonsterVision - The Blob", minutes=120, info="Chuck Russell directs."), "The Blob (1988 film)")
        self.assertIsNone(self.find("MonsterVision - The Blob", minutes=120))

    def test_known_there_under_another_name(self):
        self.assertEqual(self.find("Frankenstein Conquers the World", 1965), "Frankenstein vs. Baragon")
        self.assertEqual(self.find("Frankenstein vs Baragon", 1965), "Frankenstein vs. Baragon")


def listed(*episodes, template="{{Episode list/sublist|X"):
    return "\n".join(f"{template}\n| EpisodeNumber = {n + 100}\n| EpisodeNumber2 = {n}\n| Title = {t}\n| DirectedBy = [[{d}]]\n{more}| ShortSummary = A {{{{nowrap|b}}}} | c [[d|e]]\n}}}}"
                     for n, (t, d, more) in enumerate(episodes, 1))


OLD, NEW = entity(10, "The Outer Limits", 1963, "The Outer Limits (1963 TV series)", P4983="21567"), entity(11, "The Outer Limits", 1995, "The Outer Limits (1995 TV series)")
SHOWS = server([NEW, OLD], {
    "The Outer Limits (1963 TV series)": "{{Infobox television}}\n== Cast ==\n* [[Vic Perrin]] as The Control Voice\n* [[Bob Johnson]] as The Other Voice\n== Episodes ==\n{{Main|List of The Outer Limits (1963 TV series) episodes}}",
    "List of The Outer Limits (1963 TV series) episodes": "{{:Outer Limits season 1}}",
    "Outer Limits season 1": listed(("[[The Galaxy Being]]", "Leslie Stevens", ""), ("The Hundred Days of the Dragon", "Byron Haskin", ""), ("[[Earth|The Architects of Fear]]", "Byron Haskin", ""), ("\"Behold, Eck!\"", "Byron Haskin", "")),
    "The Galaxy Being": "{{Infobox television episode\n| director = [[Leslie Stevens]]\n}}\n== Cast ==\n* [[Cliff Robertson]] – as Allan Maxwell\n* [[Jacqueline Scott]] – as Carol Maxwell",
    "Earth": "{{Infobox planet}}\n== Cast ==\n* Not as An Episode\n* Nor as This",
    "The Outer Limits (1995 TV series)": "{{Infobox television}}\n== Season 1 ==\n" + listed(("Sandkings", "A", ""), ("Valerie 23", "B", ""), ("Blood Brothers", "C", ""))})


class ShowTests(unittest.TestCase):
    def eps(self, *titles, name="The Outer Limits"):
        return [{"id": n, "title": f"{name} S01E{n:02d} {t}".strip(), "season": 1, "episode": n} for n, t in enumerate(titles, 1)]

    def test_the_old_show_not_the_new_one(self):
        for year in (1963, None):
            got = find_series(SHOWS, "The Outer Limits", year, self.eps("The Galaxy Being", "The Hundred Days Of The Dragon", "The Architects of Fear"))
            self.assertEqual(got[1], {"director": ["Leslie Stevens"], "cast": [["Cliff Robertson", "Allan Maxwell"], ["Jacqueline Scott", "Carol Maxwell"]],
                                      "wiki": "The Galaxy Being", "tmdb": "tv/21567", "source": "wikipedia"})
            for i in (2, 3):         # no article of its own, or a link to something that isn't one
                self.assertEqual((got[i]["director"], got[i]["cast"][0][0], got[i]["wiki"]), (["Byron Haskin"], "Vic Perrin", "The Outer Limits (1963 TV series)"))

    def test_by_title_when_the_numbers_disagree(self):
        got = find_series(SHOWS, "The Outer Limits", 1963, self.eps("Behold Eck", "The Galaxey Being", "The Architects of Fear", "Something Else"))
        self.assertEqual([got[i]["director"] for i in (1, 2, 3, 4)], [["Byron Haskin"], ["Leslie Stevens"], ["Byron Haskin"], []])

    def test_a_show_whose_episodes_dont_match_is_left_alone(self):
        self.assertEqual(find_series(SHOWS, "The Outer Limits", 1963, self.eps("Punch Drunks", "Men in Black", "Three Little Pigskins")), {})

    def test_lists_with_a_column_for_the_stars(self):
        page = "{{Infobox television}}\n{{Episode table |title= |director= |aux2= |aux2T=Stars |airdate= }}\n" + listed(
            ("Revenge", "Alfred Hitchcock", "| Aux2 = [[Ralph Meeker]] as Carl Spann,<br>[[Vera Miles]] as Elsa Spann\n"), ("Premonition", "Robert Stevens", "| Aux2 = [[John Forsythe]] as Kim Stanger\n"),
            ("Breakdown", "Alfred Hitchcock", ""), template="{{#invoke:Episode list|sublist|X season 1")
        get = server([entity(12, "Alfred Hitchcock Presents", 1955)], {"Alfred Hitchcock Presents": page})
        got = find_series(get, "Alfred Hitchcock Presents", 1955, self.eps("Revenge", "Premonition", "Breakdown", name="Alfred Hitchcock Presents"))
        self.assertEqual(got[1]["cast"], [["Ralph Meeker", "Carl Spann"], ["Vera Miles", "Elsa Spann"]])
        self.assertEqual((got[2]["cast"], got[3]["cast"], got[3]["director"]), ([["John Forsythe", "Kim Stanger"]], [], ["Alfred Hitchcock"]))

    def test_regulars_of_that_season_and_the_weeks_guests(self):
        show = "{{Infobox television}}\n== Cast and characters {{main|X}} ==\n=== Starring ===\n" + "\n".join(
            f"* [[{part}]] is portrayed by [[{who}]]:<br />{part} is an agent, who believes." for part, who in (("Fox Mulder", "David Duchovny"), ("Dana Scully", "Gillian Anderson"), ("John Doggett", "Robert Patrick")))
        get = server([entity(14, "The X-Files", 1993)], {
            "The X-Files": show + "\n== Episodes ==\n{{:The X-Files season 1}}",
            "The X-Files season 1": "{{Infobox television season\n| starring = {{Plainlist|\n* [[David Duchovny]]\n* [[Gillian Anderson]]\n}}\n}}\n" + listed(("[[Deep Throat (The X-Files)|Deep Throat]]", "Daniel Sackheim", ""), ("Squeeze", "Harry Longstreet", ""), ("Conduit", "D", "")),
            "Deep Throat (The X-Files)": "{{Infobox television episode\n| director = X\n| guests = \n* [[Jerry Hardin]] as [[A|Deep Throat]]\n* [[Seth Green]] as Emil\n}}\n== Plot =="})
        got = find_series(get, "The X-Files", 1993, self.eps("Deep Throat", "Squeeze", "Conduit", name="The X-Files"))
        self.assertEqual(got[1]["cast"], [["David Duchovny", "Fox Mulder"], ["Gillian Anderson", "Dana Scully"], ["Jerry Hardin", "Deep Throat"], ["Seth Green", "Emil"]])
        self.assertEqual(got[2]["cast"], [["David Duchovny", "Fox Mulder"], ["Gillian Anderson", "Dana Scully"]])

    def test_a_run_of_short_films(self):
        get = server([entity(15, "Punch Drunks", 1934), entity(16, "Men in Black", 1934, "Men in Black (1934 film)"), entity(17, "Men in Black", 1997, "Men in Black (1997 film)")],
                     {"Punch Drunks": "With [[The Three Stooges]].\n" + film("[[Lou Breslow]]", ("Moe Howard", "Moe"), ("Curly Howard", "Curly")), "Men in Black (1934 film)": "The Three Stooges.\n" + film("[[Ray McCarey]]"),
                      "Men in Black (1997 film)": film("[[Barry Sonnenfeld]]", ("Will Smith", "J"), ("Tommy Lee Jones", "K"))})
        got = find_series(get, "The Three Stooges", None, self.eps("Punch Drunks", "Men in Black", "Nowhere", name="The Three Stooges"))
        self.assertEqual({i: (c["director"], c["wiki"]) for i, c in got.items()}, {1: (["Lou Breslow"], "Punch Drunks"), 2: (["Ray McCarey"], "Men in Black (1934 film)")})

    def test_files_with_only_numbers(self):
        get = server([entity(13, "Kolchak: The Night Stalker", 1974)], {"Kolchak: The Night Stalker": "{{Infobox television}}\n== Episodes ==\n" + listed(("The Ripper", "Allen Baron", ""), ("The Zombie", "Alex Grasshoff", ""))})
        eps = self.eps("720p BluRay x264-GalaxyTV", "720p BluRay x264-GalaxyTV", name="Kolchak The Night Stalker")
        self.assertEqual(find_series(get, "Kolchak The Night Stalker", 1974, eps)[2]["director"], ["Alex Grasshoff"])
        self.assertEqual(find_series(SHOWS, "The Outer Limits", None, self.eps("", "")), {})      # either could be it

    def test_names_and_years(self):
        for title, want in (("The Munsters S01E04 Rock-A-Bye Munster", "Rock-A-Bye Munster"), ("The Munsters - S01E04 - Rock-A-Bye Munster", "Rock-A-Bye Munster"),
                            ("The Munsters S01E04", None), ("The Munsters S01E04 720p BluRay x264-GalaxyTV", None), ("The Munsters - S03E16", None)):
            self.assertEqual(episode_name(title, "The Munsters"), want)
        self.assertEqual(series_year("The Outer Limits", ["/mnt/x/The Outer Limits (1963-1965)/Season 01/a.mkv"], [None]), 1963)
        self.assertIsNone(series_year("The Alfred Hitchcock Hour", ["/mnt/x/Alfred Hitchcock Presents (1955-1965)/The Alfred Hitchcock Hour - Season 01/a.mkv"], [None]))
        self.assertEqual((series_year("X", ["/mnt/x/a.mkv"], [None, 1967, 1966]), series_year("X", ["/a"], [None])), (1966, None))


class KeptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(data_dir=Path(tmp.name))
        db.init_db(self.cfg.db_path)
        self.finder = wiki.CastFinder(self.cfg)
        self.add("The Blob", 1958)
        self.add("Unknown Film", 1950)

    def add(self, title, year, **more):
        with db.session(self.cfg.db_path) as conn:
            conn.execute("INSERT INTO media (path, root, title, kind, duration_s, year, added_at, last_seen_at, credits, credits_at) VALUES (?, '/', ?, 'program', 4920, ?, 1, 1, ?, ?)",
                         (f"/{title}", title, year, more.get("credits"), more.get("at")))

    def row(self, title):
        with db.session(self.cfg.db_path) as conn:
            return dict(conn.execute("SELECT * FROM media WHERE title = ?", (title,)).fetchone())

    def all(self, get=BLOBS):
        while self.finder.look_up_one(get):
            pass

    def test_each_title_once_and_again_after_a_year(self):
        self.all()
        self.assertIn("Steve McQueen", self.row("The Blob")["credits"])
        self.assertEqual((self.row("Unknown Film")["credits"], self.row("Unknown Film")["credits_at"] > 0), (None, True))
        n = len(BLOBS.asked)
        self.assertFalse(self.finder.look_up_one(BLOBS))
        self.assertEqual(len(BLOBS.asked), n)
        with db.session(self.cfg.db_path) as conn:
            conn.execute("UPDATE media SET credits_at = ?", (time.time() - 400 * 86400,))
        self.all(server([], {}))                                             # not found this time: what was found is kept
        self.assertIn("Steve McQueen", self.row("The Blob")["credits"])

    def test_one_bad_page_doesnt_hold_up_the_rest(self):
        with mock.patch.object(wiki, "find_film", side_effect=ValueError("odd")), self.assertLogs("station.library.wiki"):
            self.all()
        self.assertIsNotNone(self.row("Unknown Film")["credits_at"])

    def test_jellyfins_own_are_left_alone(self):
        item = {"Type": "Movie", "ProviderIds": {"Tmdb": "77"}, "People": [{"Name": "A", "Type": "Actor", "Role": "Hero"}, {"Name": "D", "Type": "Director"}, {"Name": "W", "Type": "Writer"}]}
        with db.session(self.cfg.db_path) as conn:
            conn.execute("UPDATE media SET credits = ?, credits_at = 1", (_credits(item),))
        self.all()
        self.assertEqual(json.loads(self.row("The Blob")["credits"])["cast"], [["A", "Hero"]])
        self.assertIsNone(_credits({"People": []}))

    def test_dashboard(self):
        self.all()
        now = time.time()
        with db.session(self.cfg.db_path) as conn:
            conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) VALUES (?, ?, 1, 'program', 'x')", (now - 5, now + 900))
        with TestClient(create_app(self.cfg, cast=self.finder)) as web:
            c = web.get("/api/status").json()["on_air"]["credits"]
            self.assertEqual((c["director"], c["cast"][0]), (["Irvin Yeaworth"], ["Steve McQueen", "Steve Andrews"]))
            self.assertEqual([x["url"] for x in c["links"]], ["https://en.wikipedia.org/wiki/The_Blob", "https://www.themoviedb.org/movie/8851"])
            self.assertIsNone(web.get("/api/guide").json()["entries"][0]["credits"])
            self.assertIsNotNone(web.get("/api/schedule/entries/1").json()["credits"])
            found = lambda q: [m["title"] for m in web.get("/api/media", params={"q": q}).json()["items"]]  # noqa: E731
            self.assertEqual((found("mcqueen"), found("yeaworth"), found("Steve Andrews"), found("movie/8851"), found("cast")), (["The Blob"], ["The Blob"], [], [], []))
            self.assertEqual(web.get("/api/settings").json()["library"]["cast"], {"done": 2, "found": 1, "total": 2, "error": None})
            web.patch("/api/media/1", json={"year": 1988})
            self.assertEqual((self.row("The Blob")["credits"], self.row("The Blob")["credits_at"]), (None, None))      # looked up again
        self.assertTrue(self.cfg.library.look_up_cast)
        settings.update(self.cfg, {"library": {"look_up_cast": False}})
        self.assertFalse(self.cfg.library.look_up_cast)

    def test_links_are_only_ever_to_those_two_places(self):
        bad = for_dashboard(json.dumps({"director": ["<b>"], "cast": [["a", "b"], ["c"]], "tmdb": "../evil", "wiki": "//evil.example/?x=\"><script>"}))
        self.assertEqual([x["url"] for x in bad["links"]], ["https://en.wikipedia.org/wiki///evil.example/%3Fx%3D%22%3E%3Cscript%3E"])
        self.assertEqual(for_dashboard(json.dumps({"wiki": "Behold, Eck! (The Outer Limits)"}))["links"][0]["url"], "https://en.wikipedia.org/wiki/Behold,_Eck!_(The_Outer_Limits)")
        self.assertEqual([for_dashboard(x) for x in (None, "", "[]", "junk", '{"cast": 5}')], [None] * 5)


class AskingTests(unittest.TestCase):
    def test_waits_as_long_as_its_told_to_and_then_gives_up(self):
        busy = lambda: urllib.error.HTTPError("u", 429, "", {"Retry-After": "12"}, io.BytesIO())  # noqa: E731
        for answers, waited in (([busy(), io.BytesIO(b'{"ok": 1}')], [12]), ([busy() for _ in range(4)], [12, 12, 12])):
            with mock.patch.object(wiki.urllib.request, "urlopen", side_effect=answers), mock.patch.object(wiki.time, "sleep") as sleep:
                try:
                    self.assertEqual(wiki.fetch("en.wikipedia.org", action="query"), {"ok": 1})
                except wiki.WikiError as e:
                    self.assertIn("busy", str(e))
            self.assertEqual([c.args[0] for c in sleep.call_args_list], waited)

    def test_says_what_it_is_and_nothing_about_who(self):
        with mock.patch.object(wiki.urllib.request, "urlopen", return_value=io.BytesIO(b"{}")) as opened:
            wiki.fetch("www.wikidata.org", action="query", srsearch="The Blob")
        req = opened.call_args.args[0]
        self.assertEqual(req.get_header("User-agent"), "retro-tv-station (personal TV station)")
        self.assertEqual(set(urllib.parse.parse_qs(req.data.decode())), {"action", "srsearch", "format", "formatversion"})


if __name__ == "__main__":
    unittest.main()
