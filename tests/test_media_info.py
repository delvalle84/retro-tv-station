import json
import tempfile
import time
import types
import unittest
from pathlib import Path

from station import db
from station.director.media_info import InfoWriter


def _reply(text, tokens=(1000, 500), stop="end_turn"):
    return types.SimpleNamespace(usage=types.SimpleNamespace(input_tokens=tokens[0], output_tokens=tokens[1]),
                                 stop_reason=stop, content=[types.SimpleNamespace(type="text", text=text)])


class FakeClient:
    def __init__(self, replies=None):
        self.calls, self._replies = [], list(replies or [])
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if self._replies:
            return self._replies.pop(0)
        items = json.loads(kw["messages"][0]["content"])
        return _reply("```json\n" + json.dumps({"items": [
            {"id": i["id"], "info": f"About {i['title']}.", "confidence": "low" if "Ep" in i["title"] else "high"}
            for i in items]}) + "\n```")


class MediaInfoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "s.db"
        db.init_db(self.db_path)
        with db.session(self.db_path) as c:
            for i, (title, kind, enabled) in enumerate([("Them!", "program", 1), ("Ep One", "program", 1),
                                                        ("Hidden Film", "program", 0), ("Ad", "commercial", 1)], 1):
                c.execute("INSERT INTO media (id, path, root, title, kind, duration_s, added_at, last_seen_at, enabled) "
                          "VALUES (?, ?, '/r', ?, ?, 600, ?, 0, ?)", (i, f"/r/{title}.mkv", title, kind, i, enabled))

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, client, **kw):
        w = InfoWriter(self.db_path, lambda: client)
        w.start(**kw)
        for _ in range(100):
            if not w.state["running"]:
                break
            time.sleep(0.05)
        return w.state

    def test_writes_notes_for_enabled_programs_only(self):
        st = self._run(FakeClient(), limit=50)
        self.assertEqual((st["total"], st["written"], st["low"], st["remaining"]), (2, 2, 1, 0))
        self.assertGreater(st["cost_usd"], 0)
        with db.session(self.db_path) as c:
            rows = dict(c.execute("SELECT title, info FROM media").fetchall())
            src = c.execute("SELECT info_source FROM media WHERE id = 2").fetchone()[0]
        self.assertEqual(rows["Them!"], "About Them!.")
        self.assertIsNone(rows["Hidden Film"])
        self.assertIsNone(rows["Ad"])
        self.assertIn("low confidence", src)

    def test_second_run_skips_titles_that_have_notes(self):
        self._run(FakeClient(), limit=50)
        client = FakeClient()
        self.assertEqual(self._run(client, limit=50)["total"], 0)
        self.assertEqual(client.calls, [])

    def test_garbled_reply_is_retried_and_unknown_ids_ignored(self):
        good = _reply(json.dumps({"items": [{"id": 1, "info": "Giant ants.", "confidence": "high"},
                                            {"id": 99, "info": "Not ours.", "confidence": "high"}]}))
        st = self._run(FakeClient([_reply("sorry, no JSON here"), good]), ids=[1])
        self.assertEqual((st["written"], st["errors"]), (1, []))

    def test_lookup_redoes_vague_episodes_one_season_per_request(self):
        with db.session(self.db_path) as c:
            sid = c.execute("INSERT INTO series (title) VALUES ('Show')").lastrowid
            for i, (season, ep) in enumerate([(1, 1), (1, 2), (2, 1)], 10):
                c.execute("INSERT INTO media (id, path, root, title, kind, duration_s, added_at, last_seen_at, series_id,"
                          " season, episode, info, info_source) VALUES (?, ?, '/r', ?, 'program', 1500, 0, 0, ?, ?, ?,"
                          " 'vague', 'm (low confidence)')", (i, f"/r/s{i}.mkv", f"Show S{season}E{ep}", sid, season, ep))
        paused = types.SimpleNamespace(usage=types.SimpleNamespace(input_tokens=5000, output_tokens=100,
                                       server_tool_use=types.SimpleNamespace(web_search_requests=1)),
                                       stop_reason="pause_turn", content=[])
        done = lambda ids: _reply("Found it.\n" + json.dumps({"items": [  # noqa: E731
            {"id": i, "info": "Real plot.", "confidence": "high"} for i in ids]}))
        client = FakeClient([paused, done([10, 11]), done([12])])
        st = self._run(client, lookup=True, limit=50)
        self.assertEqual((st["total"], st["written"], st["low"], st["web_searches"], st["remaining"]), (3, 3, 0, 1, 0))
        self.assertEqual(len(client.calls), 3)                     # season 1 (paused once) + season 2
        self.assertEqual(len(client.calls[1]["messages"]), 2)       # the paused turn was carried forward
        with db.session(self.db_path) as c:
            self.assertEqual(c.execute("SELECT info_source FROM media WHERE id = 12").fetchone()[0],
                             "claude-sonnet-5-5 (looked up)")

    def test_lookup_can_be_limited_to_chosen_episodes(self):
        with db.session(self.db_path) as c:
            sid = c.execute("INSERT INTO series (title) VALUES ('Show')").lastrowid
            for i in (20, 21):
                c.execute("INSERT INTO media (id, path, root, title, kind, duration_s, added_at, last_seen_at, series_id,"
                          " season, episode, info, info_source) VALUES (?, ?, '/r', 'Show', 'program', 1500, 0, 0, ?, 1,"
                          " ?, 'vague', 'm (low confidence)')", (i, f"/r/{i}.mkv", sid, i))
        client = FakeClient([_reply(json.dumps({"items": [{"id": 21, "info": "Real.", "confidence": "high"}]}))])
        self.assertEqual(self._run(client, lookup=True, ids=[21])["total"], 1)

    def test_parse_finds_items_among_other_json_and_text(self):
        from station.director.media_info import parse
        text = 'Checked {"season": 1}.\n{"items": [{"id": 1, "info": "x"}]}\n{"note": "done"}'
        self.assertEqual(parse(text), [{"id": 1, "info": "x"}])

    def test_lookup_keeps_old_note_when_not_found_or_meta_text(self):
        with db.session(self.db_path) as c:
            sid = c.execute("INSERT INTO series (title) VALUES ('Show')").lastrowid
            for i in (30, 31, 32):
                c.execute("INSERT INTO media (id, path, root, title, kind, duration_s, added_at, last_seen_at, series_id,"
                          " season, episode, info, info_source) VALUES (?, ?, '/r', 'Show', 'program', 1500, 0, 0, ?, 1,"
                          " ?, 'vague', 'm (low confidence)')", (i, f"/r/{i}.mkv", sid, i))
        client = FakeClient([_reply(json.dumps({"items": [
            {"id": 30, "info": "A stranger arrives in town.", "confidence": "high"},
            {"id": 31, "info": "A man buys a car. I could not verify the guest stars.", "confidence": "high"},
            {"id": 32, "info": "Some episode.", "confidence": "low"}]}))])
        st = self._run(client, lookup=True)
        self.assertEqual((st["written"], st["kept"]), (1, 2))
        with db.session(self.db_path) as c:
            rows = dict(c.execute("SELECT id, info FROM media WHERE id >= 30").fetchall())
        self.assertEqual(rows, {30: "A stranger arrives in town.", 31: "vague", 32: "vague"})


if __name__ == "__main__":
    unittest.main()
