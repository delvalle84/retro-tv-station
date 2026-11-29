"""Programming meetings: the director planning specials on its own schedule."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from station import db
from station.config import Config
from station.director.meetings import PREFIX, Meetings, meetings, recent_specials
from station.scheduling.blocks import load_blocks
from tests import test_director as td
from tests.test_director import text, tool_use


class StubDirector:
    def __init__(self, busy=False):
        self.calls, self.busy = [], busy

    def start_turn(self, conversation_id, text, display=None, max_steps=None):
        if self.busy:
            raise RuntimeError("The director is still working on the previous request")
        self.calls.append({"id": conversation_id, "text": text, "display": display, "max_steps": max_steps})
        return conversation_id

    def status(self):
        return {"busy_conversation": None}


class MeetingScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(data_dir=Path(self.tmp.name))
        db.init_db(self.cfg.db_path)
        self.now = datetime(2026, 11, 25, 10, 0).timestamp()   # a Wednesday morning

    def tearDown(self):
        self.tmp.cleanup()

    def meetings(self, director=None):
        return Meetings(self.cfg, director or StubDirector(), clock=lambda: self.now)

    def test_on_by_default_first_meeting_at_the_next_set_hour(self):
        m = self.meetings()
        self.assertTrue(m.settings()["enabled"])
        self.assertEqual(datetime.fromtimestamp(m.next_due()), datetime(2026, 11, 26, 4, 0))  # 4 AM tomorrow

    def test_holding_a_meeting_schedules_the_next_one_a_cadence_later(self):
        d = StubDirector()
        m = self.meetings(d)
        cid = m.hold()
        self.assertTrue(cid.startswith(PREFIX))
        self.assertEqual(d.calls[0]["display"], "Programming meeting")
        self.assertIn("<programming_meeting>", d.calls[0]["text"])
        self.assertIn("this is the first", d.calls[0]["text"])
        self.assertEqual(datetime.fromtimestamp(m.next_due()), datetime(2026, 12, 2, 4, 0))   # a week later
        m.update({"every_days": 3})
        self.assertEqual(datetime.fromtimestamp(m.next_due()), datetime(2026, 11, 28, 4, 0))

    def test_a_busy_director_means_try_again_later(self):
        m = self.meetings(StubDirector(busy=True))
        with self.assertRaises(RuntimeError):
            m.hold()
        self.assertIsNone(m.settings()["last_run"])   # still due at the next check

    def test_settings_are_validated(self):
        m = self.meetings()
        with self.assertRaises(ValueError):
            m.update({"every_days": 5})
        with self.assertRaises(ValueError):
            m.update({"volume": 11})
        self.assertFalse(m.update({"enabled": False})["enabled"])


class MeetingRunTests(unittest.TestCase):
    """A real director turn, scripted: the meeting plans a special and leaves a memo."""
    # Borrow the director tests' library and fake model, without re-running their tests.
    setUp, tearDown, director = td.DirectorTests.setUp, td.DirectorTests.tearDown, td.DirectorTests.director

    def test_meeting_creates_a_special_and_the_memo_is_kept(self):
        day = (date.today() + timedelta(days=2)).isoformat()
        script = [
            ([tool_use("list_blocks", {}, 1)], "tool_use"),
            ([tool_use("create_collection", {"name": "Special: Atomic Age Double Feature",
                                             "media_ids": [self.ids["Phase IV"], self.ids["Dark Star"]]}, 2)], "tool_use"),
            ([tool_use("create_block", {"name": "Atomic Age Double Feature", "days": ["Fri"], "start": "20:00",
                                        "end": "23:30", "start_date": day, "end_date": day, "priority": 5,
                                        "collections": ["Special: Atomic Age Double Feature"],
                                        "notes": "Two 1974 sci-fi films that haven't aired lately."}, 3)], "tool_use"),
            ([tool_use("rebuild_schedule", {}, 4)], "tool_use"),
            ([text("Atomic Age Double Feature, Friday 8 PM: Phase IV and Dark Star, two 1974 oddities.")], "end_turn"),
        ]
        d, client = self.director(script)
        d.run_turn_sync(PREFIX + "test", "<programming_meeting>…</programming_meeting>",
                        display="Programming meeting", max_steps=40)

        special = next(b for b in load_blocks(self.conn) if b.name == "Atomic Age Double Feature")
        self.assertEqual((special.start_date, special.end_date, special.priority), (day, day, 5))
        past = meetings(self.conn)
        self.assertEqual(len(past), 1)
        self.assertIn("Phase IV and Dark Star", past[0]["memo"])
        self.assertIn("Atomic Age Double Feature", past[0]["specials"][0])
        self.assertEqual(recent_specials(self.conn), ["Atomic Age Double Feature"])   # so the theme isn't reused


if __name__ == "__main__":
    unittest.main()
