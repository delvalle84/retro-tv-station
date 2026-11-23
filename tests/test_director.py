"""Director tests against a scripted fake model: exercises the real tool loop, persistence and tools."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from station import db
from station.config import Config, ScheduleConfig
from station.director.agent import Director, transcript
from station.director.context import holidays, upcoming_holidays
from station.director.tools import ToolContext, run_tool
from station.scheduling import timeline
from station.scheduling.generator import ScheduleGenerator
from tests.test_scheduling import add_media


def tool_use(name, inp, i):
    return {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": inp}


def text(t):
    return {"type": "text", "text": t}


class FakeMessages:
    """Replays a script of responses and records every request."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        content, stop = self.script.pop(0)
        return SimpleNamespace(content=content, stop_reason=stop,
                               usage=SimpleNamespace(model_dump=lambda **_: {"input_tokens": 100, "output_tokens": 20}))


class FakeClient:
    def __init__(self, script):
        self.messages = FakeMessages(script)
        self.beta = SimpleNamespace(messages=self.messages)


class DirectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(data_dir=Path(self.tmp.name),
                          schedule=ScheduleConfig(horizon_hours=24, program_cooldown_hours=1))
        db.init_db(self.cfg.db_path)
        self.conn = db.connect(self.cfg.db_path)
        self.ids = {}
        for title, year, tags in [("Phase IV", 1974, ["sci-fi"]), ("Dark Star", 1974, ["sci-fi", "comedy"]),
                                  ("Saturn 3", 1980, ["sci-fi"]), ("The Fog", 1980, ["horror"])]:
            mid = add_media(self.conn, title, "program", 90 * 60)
            self.conn.execute("UPDATE media SET year = ?, tags = ? WHERE id = ?", (year, json.dumps(tags), mid))
            self.ids[title] = mid
        for i in range(4):
            add_media(self.conn, f"Ad {i}", "commercial", 30)
        self.conn.commit()
        ScheduleGenerator(self.conn, self.cfg.schedule).ensure_horizon()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def director(self, script):
        client = FakeClient(script)
        return Director(self.cfg, client_factory=lambda: client), client

    def test_marathon_request_creates_block_and_rebuilds(self):
        today = date.today().isoformat()
        script = [
            ([text("Let me look."), tool_use("search_media", {"tags": ["sci-fi"], "year_min": 1980}, 1)], "tool_use"),
            ([tool_use("create_block", {"name": "Sci-Fi Marathon", "days": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
                                        "start": "00:00", "end": "23:59", "start_date": today, "end_date": today,
                                        "tags": ["sci-fi"], "year_min": 1980, "priority": 5,
                                        "notes": "Owner asked for 1980s sci-fi tonight."}, 2)], "tool_use"),
            ([tool_use("rebuild_schedule", {}, 3)], "tool_use"),
            ([text("Tonight is now an 80s sci-fi marathon.")], "end_turn"),
        ]
        d, client = self.director(script)
        d.run_turn_sync("c1", "Make tonight a 1980s science-fiction marathon.")

        # The request carried the briefing, the system prompt and tool definitions.
        first = client.messages.requests[0]
        self.assertIn("<station_briefing", first["messages"][0]["content"][0]["text"])
        self.assertIn("programming director", first["system"][0]["text"])
        self.assertEqual(first["fallbacks"], "default")
        self.assertEqual(first["output_config"], {"effort": "medium"})
        # Tool results came back in one user message, paired by id.
        second = client.messages.requests[1]["messages"]
        self.assertEqual(second[-1]["content"][0]["tool_use_id"], "toolu_1")

        # The block exists and the guide now airs only Saturn 3 (the only 1980s sci-fi) inside it.
        # (The program on air now is left alone by a rebuild; check what starts after it, today.)
        after = timeline.entry_at(self.conn, time.time()).end
        end_of_day = datetime.combine(date.today(), datetime.min.time()).timestamp() + 23.5 * 3600
        progs = [e for e in timeline.between(self.conn, after, end_of_day) if e.kind == "program" and e.start >= after]
        if not progs:
            self.skipTest("Run too close to midnight to observe today's one-off block")
        self.assertTrue(all(e.block == "Sci-Fi Marathon" for e in progs))
        self.assertTrue(all(e.media_id == self.ids["Saturn 3"] for e in progs))

        t = transcript(self.conn, "c1")
        kinds = [i["type"] for i in t["items"]]
        self.assertEqual(kinds[0], "user")
        self.assertEqual(kinds[-1], "assistant")
        self.assertTrue(any(i["type"] == "action" and "Sci-Fi Marathon" in i["summary"] for i in t["items"]))
        self.assertEqual(t["tokens"]["input"], 400)

    def test_tool_errors_are_returned_to_the_model(self):
        script = [
            ([tool_use("schedule_program", {"media_id": 9999, "start": "now", "reason": "x"}, 1)], "tool_use"),
            ([text("That id doesn't exist.")], "end_turn"),
        ]
        d, client = self.director(script)
        d.run_turn_sync("c2", "Play something")
        result = client.messages.requests[1]["messages"][-1]["content"][0]
        self.assertTrue(result["is_error"])
        self.assertIn("Unknown media", result["content"])

    def test_auto_rebuild_when_model_forgets(self):
        script = [
            ([tool_use("update_media", {"media_ids": [self.ids["The Fog"]], "hold_days": 30}, 1)], "tool_use"),
            ([text("Held for 30 days.")], "end_turn"),
        ]
        d, _ = self.director(script)
        d.run_turn_sync("c3", "Don't repeat The Fog for 30 days")
        future = [e for e in timeline.between(self.conn, time.time() + 4 * 3600, time.time() + 20 * 3600)
                  if e.media_id == self.ids["The Fog"]]
        self.assertEqual(future, [])
        summaries = [i["summary"] for i in transcript(self.conn, "c3")["items"] if i["type"] == "action"]
        self.assertTrue(any("automatic" in s for s in summaries))

    def test_history_is_replayed_unchanged(self):
        thinking = {"type": "thinking", "thinking": "", "signature": "sig-abc"}
        d, client = self.director([([thinking, text("Hello.")], "end_turn"), ([text("Again.")], "end_turn")])
        d.run_turn_sync("c4", "hi")
        d.run_turn_sync("c4", "hi again")
        replay = client.messages.requests[1]["messages"]
        self.assertEqual(replay[1]["content"][0], thinking)  # thinking block passed back byte-for-byte
        self.assertEqual(len(replay), 3)

    def test_override_reason_and_source(self):
        script = [([tool_use("schedule_program", {"media_id": self.ids["Dark Star"], "start": "now",
                                                  "reason": "A comedy palate cleanser"}, 1)], "tool_use"),
                  ([text("Done.")], "end_turn")]
        d, _ = self.director(script)
        d.run_turn_sync("c5", "Put on something funny now")
        on = timeline.entry_at(self.conn, time.time() + 1)
        self.assertEqual(on.media_id, self.ids["Dark Star"])
        self.assertEqual(on.source, "director")
        self.assertTrue(on.locked)
        self.assertIn("palate cleanser", on.reason)

    def test_unavailable_when_disabled(self):
        cfg = Config(data_dir=self.cfg.data_dir)
        cfg.director.enabled = False
        st = Director(cfg).status()
        self.assertFalse(st["available"])
        self.assertIn("disabled", st["reason"])

    def test_unavailable_without_credentials(self):
        import os
        from unittest import mock
        cfg = Config(data_dir=self.cfg.data_dir)
        cfg.director.api_key_env = "RETROTV_TEST_NO_SUCH_KEY"
        clean = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        with mock.patch.dict(os.environ, clean, clear=True):
            st = Director(cfg).status()
        self.assertFalse(st["available"])
        self.assertIn("RETROTV_TEST_NO_SUCH_KEY", st["reason"])


class ToolTests(unittest.TestCase):
    def test_one_off_block_only_applies_on_its_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp))
            db.init_db(cfg.db_path)
            conn = db.connect(cfg.db_path)
            ctx = ToolContext(conn, cfg)
            tomorrow = (date.today() + timedelta(days=1)).isoformat()
            out, summary, ok = run_tool(ctx, "create_block", {
                "name": "Holiday", "days": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], "start": "20:00",
                "end": "23:00", "start_date": tomorrow, "end_date": tomorrow, "notes": "test"})
            self.assertTrue(ok, out)
            from station.scheduling.blocks import active_block, load_blocks
            blocks = load_blocks(conn)
            tonight = datetime.combine(date.today(), datetime.min.time()) + timedelta(hours=21)
            self.assertIsNone(active_block(blocks, tonight.timestamp()))
            self.assertIsNotNone(active_block(blocks, (tonight + timedelta(days=1)).timestamp()))
            self.assertTrue(ctx.needs_rebuild)
            conn.close()

    def test_bad_input_is_a_tool_error_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp))
            db.init_db(cfg.db_path)
            conn = db.connect(cfg.db_path)
            ctx = ToolContext(conn, cfg)
            out, summary, ok = run_tool(ctx, "create_block", {"name": "X", "days": ["Funday"], "start": "25:00",
                                                              "end": "01:00", "notes": ""})
            self.assertFalse(ok)
            self.assertIn("error", json.loads(out))
            conn.close()

    def test_update_media_tags_a_whole_series(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp))
            db.init_db(cfg.db_path)
            conn = db.connect(cfg.db_path)
            sid = conn.execute("INSERT INTO series (title) VALUES ('Space Ghost')").lastrowid
            eps = [add_media(conn, f"Ep {i}", "program", 420) for i in range(3)]
            other = add_media(conn, "A Film", "program", 5400)
            conn.executemany("UPDATE media SET series_id = ? WHERE id = ?", [(sid, e) for e in eps])
            out, summary, ok = run_tool(ToolContext(conn, cfg), "update_media",
                                        {"series_ids": [sid], "add_tags": ["cartoon", "Hanna-Barbera"]})
            self.assertTrue(ok, out)
            self.assertEqual(json.loads(out)["updated"], 3)
            tags = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT id, tags FROM media")}
            self.assertTrue(all(tags[e] == ["cartoon", "hanna-barbera"] for e in eps))
            self.assertEqual(tags[other], [])
            conn.close()


class CalendarTests(unittest.TestCase):
    def test_holidays(self):
        names = dict((n, d) for d, n in holidays(2026))
        self.assertEqual(names["Thanksgiving (US)"], date(2026, 11, 26))
        self.assertEqual(names["Halloween"], date(2026, 10, 31))
        self.assertIn("Friday the 13th", [n for _, n in holidays(2026)])  # Feb, Mar, Nov 2026
        self.assertTrue(upcoming_holidays(date(2026, 11, 15)))


if __name__ == "__main__":
    unittest.main()
