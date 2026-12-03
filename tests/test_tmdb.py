"""Casts and directors: the right film and show or none at all, kept and shown safely, and the key never given away."""

from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from station import db
from station.api.app import create_app
from station.config import Config
from station.library import tmdb
from station.library.credits import for_dashboard
from station.library.duplicates import plain
from station.library.jellyfin import _credits
from station.library.tmdb import TmdbError, episode_name, find_film, find_series, series_year

KEY = "0123456789abcdef0123456789abcdef"


def film(i, title, year, director="Someone Else", cast=(), runtime=90, original=None):
    return {"id": i, "title": title, "original_title": original or title, "release_date": f"{year}-05-01", "runtime": runtime,
            "credits": {"crew": [{"job": "Producer", "name": "P"}, {"job": "Director", "name": director}],
                        "cast": [{"name": n, "character": c, "order": k} for k, (n, c) in enumerate(cast)]},
            "external_ids": {"wikidata_id": f"Q{i}"}}


BLOB = film(1, "The Blob", 1958, "Irvin S. Yeaworth Jr.", [("Steve McQueen", "Steve Andrews"), ("Aneta Corsaut", "Jane Martin"), ("X", "Man (uncredited)")], 86)
BLOB88 = film(2, "The Blob", 1988, "Chuck Russell", [("Kevin Dillon", "Brian Flagg")], 95)
BARAGON = film(3, "Frankenstein vs. Baragon", 1965, "Ishiro Honda", [("Nick Adams", "Dr. James Bowen")], 94)


def server(films=(), shows=(), alias=None):
    """Answers like TMDB: films by any of their names, and shows with their seasons."""
    asked = []

    def get(path, **q):
        asked.append((path, q))
        if path == "/search/movie":
            hits = [f for f in films if q["query"].lower() in f["title"].lower() or f["id"] in (alias or {}).get(q["query"], ())]
            return {"results": [{k: f[k] for k in ("id", "title", "original_title", "release_date")} for f in hits if not q.get("year") or f["release_date"][:4] == str(q["year"])]}
        if path.startswith("/movie/"):
            return next(f for f in films if f["id"] == int(path.split("/")[2]))
        if path == "/search/tv":
            return {"results": [{k: s[k] for k in ("id", "name", "first_air_date")} for s in shows if plain(q["query"]) in plain(s["name"])]}
        show = next(s for s in shows if s["id"] == int(path.split("/")[2]))
        if "/season/" in path:
            return show["seasons"].get(int(path.split("/")[4]), {})
        return {"id": show["id"], "credits": {"cast": []}, "external_ids": {"wikidata_id": f"Q{show['id']}"}}
    get.asked = asked
    return get


def show(i, name, year, *episodes, regulars=()):
    return {"id": i, "name": name, "first_air_date": f"{year}-09-01", "seasons": {1: {
        "credits": {"cast": [{"name": n, "character": c, "order": k} for k, (n, c) in enumerate(regulars)]},
        "episodes": [{"episode_number": n, "name": t, "crew": [{"job": "Director", "name": f"Director of {t}"}],
                      "guest_stars": [{"name": f"Guest in {t}", "character": "Stranger", "order": 500}]} for n, t in enumerate(episodes, 1)]}}}


class FilmTests(unittest.TestCase):
    def find(self, title, year=None, minutes=86, info=None, films=(BLOB, BLOB88, BARAGON), **kw):
        got = find_film(server(films, **kw), title, year, minutes * 60, info)
        return got and got["tmdb"]

    def test_everything_thats_kept(self):
        self.assertEqual(find_film(server([BLOB]), "The Blob", 1958, 86 * 60, None), {
            "director": ["Irvin S. Yeaworth Jr."], "cast": [["Steve McQueen", "Steve Andrews"], ["Aneta Corsaut", "Jane Martin"]],
            "tmdb": "movie/1", "wikidata": "Q1", "source": "tmdb"})

    def test_the_right_one_of_two(self):
        self.assertEqual((self.find("The Blob", 1958), self.find("Blob, The", 1988), self.find("The Blob", 1959)), ("movie/1", None, "movie/1"))
        self.assertIsNone(self.find("The Blob", 1972))

    def test_without_a_year_the_write_up_decides(self):
        self.assertIsNone(self.find("The Blob"))
        self.assertEqual(self.find("The Blob", info="Goo. Chuck Russell directs this remake."), "movie/2")
        self.assertEqual(self.find("The Blob", info="Goo, with Steve McQueen and Aneta Corsaut."), "movie/1")
        self.assertIsNone(self.find("The Blob", info="With Steve McQueen."))             # one actor isn't proof

    def test_shown_inside_a_hosted_show(self):
        self.assertEqual(self.find("MonsterVision - The Blob", minutes=120, info="Chuck Russell directs."), "movie/2")
        self.assertIsNone(self.find("MonsterVision - The Blob", minutes=120))

    def test_known_there_under_another_name(self):
        alias = {"Frankenstein Conquers the World": (3,)}
        self.assertIsNone(self.find("Frankenstein Conquers the World", 1965, alias=alias))
        self.assertEqual(self.find("Frankenstein Conquers the World", 1965, info="Ishiro Honda directs.", alias=alias), "movie/3")

    def test_two_of_a_name_in_a_year(self):
        a, b = film(5, "The Cat", 1966, runtime=87), film(6, "The Cat", 1966, runtime=20)
        self.assertEqual(self.find("The Cat", 1966, 87, films=(b, a)), "movie/5")


class ShowTests(unittest.TestCase):
    OLD = show(10, "The Outer Limits", 1963, "The Galaxy Being", "The Hundred Days of the Dragon", "The Architects of Fear", "Behold, Eck!", regulars=[("Vic Perrin", "Control Voice")])
    NEW = show(11, "The Outer Limits", 1995, "Sandkings", "Valerie 23", "Blood Brothers", "The Second Soul")

    def eps(self, *titles, name="The Outer Limits"):
        return [{"id": n, "title": f"{name} S01E{n:02d} {t}".strip(), "season": 1, "episode": n} for n, t in enumerate(titles, 1)]

    def test_the_old_show_not_the_new_one(self):
        eps = self.eps("The Galaxy Being", "The Hundred Days Of The Dragon", "The Architects of Fear")
        for year in (1963, None):
            got = find_series(server(shows=[self.NEW, self.OLD]), "The Outer Limits", year, eps)
            self.assertEqual(got[1], {"director": ["Director of The Galaxy Being"], "cast": [["Vic Perrin", "Control Voice"], ["Guest in The Galaxy Being", "Stranger"]],
                                      "tmdb": "tv/10/season/1/episode/1", "wikidata": "Q10", "source": "tmdb"})

    def test_by_title_when_the_numbers_disagree(self):
        got = find_series(server(shows=[self.OLD]), "The Outer Limits", 1963, self.eps("The Architects of Fear", "Behold Eck", "The Galaxy Being", "Something Else"))
        self.assertEqual([got[i]["tmdb"].rpartition("/")[2] for i in (1, 2, 3)], ["3", "4", "1"])
        self.assertEqual((got[4]["tmdb"], got[4]["director"], got[4]["cast"]), ("tv/10", [], [["Vic Perrin", "Control Voice"]]))      # the show, but no guess

    def test_a_show_whose_episodes_dont_match_is_left_alone(self):
        self.assertEqual(find_series(server(shows=[self.OLD]), "The Outer Limits", 1963, self.eps("Punch Drunks", "Men in Black", "Three Little Pigskins")), {})

    def test_files_with_only_numbers(self):
        kolchak = show(12, "Kolchak: The Night Stalker", 1974, "The Ripper", "The Zombie")
        eps = self.eps("720p BluRay x264-GalaxyTV", "720p BluRay x264-GalaxyTV", name="Kolchak The Night Stalker")
        got = find_series(server(shows=[kolchak]), "Kolchak The Night Stalker", 1974, eps)
        self.assertEqual(got[2]["director"], ["Director of The Zombie"])
        self.assertEqual(find_series(server(shows=[self.OLD, self.NEW]), "The Outer Limits", None, self.eps("", "")), {})      # either could be it

    def test_longer_name_there(self):
        alcoa = show(13, "Alcoa Presents: One Step Beyond", 1959, "The Bride Possessed", "Night of April 14th", "Emergency Only")
        eps = self.eps("The Bride Possessed", "Night Of April 14th", "Emergency Only", name="One Step Beyond")
        self.assertEqual(find_series(server(shows=[alcoa]), "One Step Beyond", 1959, eps)[1]["tmdb"], "tv/13/season/1/episode/1")

    def test_names_and_years(self):
        for title, want in (("The Munsters S01E04 Rock-A-Bye Munster", "Rock-A-Bye Munster"), ("The Munsters - S01E04 - Rock-A-Bye Munster", "Rock-A-Bye Munster"),
                            ("The Munsters S01E04", None), ("The Munsters S01E04 720p BluRay x264-GalaxyTV", None), ("The Munsters - S03E16", None)):
            self.assertEqual(episode_name(title, "The Munsters"), want)
        self.assertEqual(series_year(["/mnt/x/The Outer Limits (1963-1965)/Season 01/a.mkv"], [None]), 1963)
        self.assertEqual((series_year(["/mnt/x/a.mkv"], [None, 1967, 1966]), series_year(["/a"], [None])), (1966, None))


class KeptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(data_dir=Path(tmp.name))
        db.init_db(self.cfg.db_path)
        self.tmdb = tmdb.Tmdb(self.cfg)
        self.add("The Blob", 1958)
        self.add("Unknown Film", 1950)

    def add(self, title, year, **more):
        with db.session(self.cfg.db_path) as conn:
            return conn.execute("INSERT INTO media (path, root, title, kind, duration_s, year, added_at, last_seen_at, credits, credits_at) VALUES (?, '/', ?, 'program', 5160, ?, 1, 1, ?, ?)",
                                (f"/{title}", title, year, more.get("credits"), more.get("at"))).lastrowid

    def row(self, title):
        with db.session(self.cfg.db_path) as conn:
            return dict(conn.execute("SELECT * FROM media WHERE title = ?", (title,)).fetchone())

    def test_each_title_once_and_again_after_months(self):
        get = server([BLOB])
        while self.tmdb.look_up_one(get):
            pass
        self.assertIn("Steve McQueen", self.row("The Blob")["credits"])
        self.assertEqual((self.row("Unknown Film")["credits"], self.row("Unknown Film")["credits_at"] > 0), (None, True))
        n = len(get.asked)
        self.assertFalse(self.tmdb.look_up_one(get))
        self.assertEqual(len(get.asked), n)
        with db.session(self.cfg.db_path) as conn:
            conn.execute("UPDATE media SET credits_at = ?", (time.time() - 200 * 86400,))
        self.assertTrue(self.tmdb.look_up_one(server([])))                   # gone there now: what was found is kept
        self.assertIn("Steve McQueen", self.row("The Blob")["credits"])

    def test_jellyfins_own_are_left_alone(self):
        item = {"Type": "Movie", "ProviderIds": {"Tmdb": "77"}, "People": [{"Name": "A", "Type": "Actor", "Role": "Hero"}, {"Name": "D", "Type": "Director"}, {"Name": "W", "Type": "Writer"}]}
        self.add("From Jellyfin", 1960, credits=_credits(item), at=1.0)
        while self.tmdb.look_up_one(server([film(9, "From Jellyfin", 1960)])):
            pass
        self.assertEqual(json.loads(self.row("From Jellyfin")["credits"])["cast"], [["A", "Hero"]])
        self.assertIsNone(_credits({"People": []}))

    def test_dashboard(self):
        while self.tmdb.look_up_one(server([BLOB])):
            pass
        now = time.time()
        with db.session(self.cfg.db_path) as conn:
            conn.execute("INSERT INTO schedule_entry (start_ts, end_ts, media_id, kind, batch_id) VALUES (?, ?, 1, 'program', 'x')", (now - 5, now + 900))
        with TestClient(create_app(self.cfg, tmdb=self.tmdb)) as web:
            c = web.get("/api/status").json()["on_air"]["credits"]
            self.assertEqual((c["director"], c["cast"][0]), (["Irvin S. Yeaworth Jr."], ["Steve McQueen", "Steve Andrews"]))
            self.assertEqual([x["url"] for x in c["links"]], ["https://www.wikidata.org/wiki/Special:GoToLinkedPage/enwiki/Q1", "https://www.themoviedb.org/movie/1"])
            self.assertIsNone(web.get("/api/guide").json()["entries"][0]["credits"])
            self.assertIsNotNone(web.get("/api/schedule/entries/1").json()["credits"])
            found = lambda q: [m["title"] for m in web.get("/api/media", params={"q": q}).json()["items"]]  # noqa: E731
            self.assertEqual((found("mcqueen"), found("yeaworth"), found("Steve Andrews"), found("movie/1"), found("cast")), (["The Blob"], ["The Blob"], [], [], []))
            web.patch("/api/media/1", json={"year": 1988})
            self.assertEqual((self.row("The Blob")["credits"], self.row("The Blob")["credits_at"]), (None, None))      # looked up again

    def test_links_are_only_ever_to_those_two_places(self):
        bad = for_dashboard(json.dumps({"director": ["<b>"], "cast": [["a", "b"], ["c"]], "tmdb": "../evil", "wikidata": "javascript:1"}))
        self.assertEqual((bad["links"], bad["cast"]), ([], [["a", "b"]]))
        self.assertEqual([for_dashboard(x) for x in (None, "", "[]", "junk", '{"cast": 5}')], [None] * 5)


class KeyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(data_dir=Path(tmp.name))
        db.init_db(self.cfg.db_path)
        self.seen = []

    def answer(self, req, timeout=None):
        self.seen.append(req)
        if "f" * 32 in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 401, "", None, io.BytesIO())
        return io.BytesIO(b'{"images": {}}')

    def test_checked_before_its_saved_and_never_given_back(self):
        with mock.patch.object(tmdb.urllib.request, "urlopen", self.answer), TestClient(create_app(self.cfg)) as web:
            for key, said in (("hello", "doesn't look like"), ("f" * 32, "didn't accept")):
                r = web.put("/api/tmdb", json={"api_key": key})
                self.assertEqual(r.status_code, 422)
                self.assertIn(said, r.json()["detail"])
                self.assertFalse(web.get("/api/tmdb").json()["connected"])
            r = web.put("/api/tmdb", json={"api_key": f" {KEY} "})
            self.assertTrue(r.json()["connected"])
            self.assertNotIn(KEY, r.text + web.get("/api/tmdb").text)
            self.assertFalse(web.delete("/api/tmdb").json()["connected"])

    def test_both_kinds_of_key(self):
        token = "eyJ" + "a" * 150
        with mock.patch.object(tmdb.urllib.request, "urlopen", self.answer):
            tmdb.Client(KEY).get("/configuration")
            tmdb.Client(token).get("/configuration")
        self.assertIn(f"api_key={KEY}", self.seen[0].full_url)
        self.assertNotIn("eyJ", self.seen[1].full_url)
        self.assertEqual(self.seen[1].get_header("Authorization"), f"Bearer {token}")

    def test_no_key_in_errors(self):
        with mock.patch.object(tmdb.urllib.request, "urlopen", side_effect=urllib.error.URLError(f"no route to ?api_key={KEY}")), self.assertRaises(TmdbError) as e:
            tmdb.Client(KEY).get("/configuration")
        self.assertNotIn(KEY, str(e.exception))


if __name__ == "__main__":
    unittest.main()
