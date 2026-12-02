"""Choosing the director's AI, and running the real tool loop against fake OpenAI-style servers."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from station import db
from station.config import Config, ScheduleConfig
from station.director import openai_style
from station.director.agent import Director, transcript
from station.director.connection import AiConnection
from station.director.media_info import InfoWriter
from station.director.openai_style import AiError, OpenAIStyleClient, plain
from tests.test_scheduling import add_media

KEY = "sk-test-0123456789"


class FakeService(BaseHTTPRequestHandler):
    """Answers from a script and records what it was sent. Each entry: (status, body) or a body."""

    def _any(self):
        srv = self.server
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        srv.requests.append(SimpleNamespace(method=self.command, path=self.path, auth=self.headers.get("Authorization"), body=body))
        if srv.auth and self.headers.get("Authorization") != f"Bearer {KEY}":
            status, out = 401, {"error": {"message": f"Incorrect API key: {self.headers.get('Authorization')}"}}
        elif self.command == "GET" and self.path.startswith("/v1/models/"):
            known = self.path.rsplit("/", 1)[1] in srv.models
            status, out = (200, {"id": "ok"}) if known else (404, {"error": {"message": "The model does not exist"}})
        else:
            out = srv.script.pop(0)
            status, out = out if isinstance(out, tuple) else (200, out)
        data = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _any

    def log_message(self, *args):
        pass


def responses(*output, status="completed", **kw):
    return {"status": status, "output": list(output),
            "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 40}, "output_tokens": 20}} | kw


def message(text):
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def call(name, args, i):
    return {"type": "function_call", "id": f"fc_{i}", "call_id": f"call_{i}", "name": name, "arguments": json.dumps(args)}


def chat(text=None, calls=(), finish="stop", **extra):
    msg = {"role": "assistant", "content": text} | extra
    if calls:
        msg["tool_calls"] = [{"id": f"{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                             for i, (n, a) in enumerate(calls)]
    return {"choices": [{"message": msg, "finish_reason": finish}], "usage": {"prompt_tokens": 50, "completion_tokens": 5}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(data_dir=Path(tmp.name), schedule=ScheduleConfig(horizon_hours=6))
        self.cfg.director.api_key_env = "RETROTV_TEST_KEY"
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "RETROTV_"))}
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        db.init_db(self.cfg.db_path)
        self.conn = db.connect(self.cfg.db_path)
        self.addCleanup(self.conn.close)
        self.film = add_media(self.conn, "The Fog", "program", 5400)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeService)
        self.server.script, self.server.requests, self.server.models, self.server.auth = [], [], {"gpt-6.2-sol", "gpt-6-luna"}, True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        for target in (mock.patch.object(openai_style, "OPENAI_URL", self.url), mock.patch.object(openai_style.time, "sleep")):
            target.start()
            self.addCleanup(target.stop)
        self.director = Director(self.cfg)
        self.ai = self.director.ai

    def posts(self):
        return [r.body for r in self.server.requests if r.method == "POST"]


class ConnectTests(Base):
    def test_nothing_connected(self):
        st = self.ai.state()
        self.assertEqual((st["connected"], st["source"], st["provider"]), (False, "config", "claude"))

    def test_openai_key_is_checked_saved_and_never_shown(self):
        self.ai.connect("openai", "gpt-6.2-sol", f" {KEY} ", None)
        self.assertEqual(self.server.requests[0].path, "/v1/models/gpt-6.2-sol")
        st = self.director.status()
        self.assertEqual((st["available"], st["provider"], st["model"]), (True, "openai", "gpt-6.2-sol"))
        self.assertNotIn(KEY, json.dumps(self.ai.state()))
        self.assertEqual(AiConnection(self.cfg).choice().api_key, KEY)   # after a restart
        if os.name != "nt":
            self.assertEqual((self.cfg.data_dir / "ai.json").stat().st_mode & 0o777, 0o600)

    def test_bad_key_or_model_saves_nothing(self):
        for model, key, want in (("gpt-6.2-sol", "sk-wrong-key-00000", "rejected"), ("gpt-nope", KEY, "does not exist"),
                                 ("gpt-6.2-sol", None, "Enter your OpenAI"), ("gpt-6.2-sol", "two words here", "doesn't look like"),
                                 ("../x y", KEY, "model's name")):
            with self.subTest(model=model, key=key), self.assertRaisesRegex(AiError, want) as cm:
                self.ai.connect("openai", model, key, None)
            self.assertNotIn("sk-", str(cm.exception))
        self.assertFalse(self.ai.state()["connected"])

    def test_changing_only_the_model_keeps_the_key(self):
        self.ai.connect("openai", "gpt-6.2-sol", KEY, None)
        self.ai.connect("openai", "gpt-6-luna", None, None)
        self.assertEqual((self.ai.choice().model, self.ai.choice().api_key), ("gpt-6-luna", KEY))

    def test_a_key_never_follows_to_another_service(self):
        self.ai.connect("openai", "gpt-6.2-sol", KEY, None)
        self.server.requests.clear()
        self.server.auth = False
        self.server.script = [chat("OK")]
        self.ai.connect("other", "qwen3", None, self.url)
        self.assertIsNone(self.server.requests[0].auth)
        self.server.script = [chat("OK")]
        self.ai.connect("other", "qwen3", KEY, self.url)
        self.server.requests.clear()
        self.server.script = [chat("OK")]
        self.ai.connect("other", "qwen3", None, self.url.replace("127.0.0.1", "localhost"))
        self.assertIsNone(self.server.requests[0].auth)

    def test_environment_key_goes_only_to_claude_and_is_not_copied(self):
        os.environ["RETROTV_TEST_KEY"] = "sk-ant-from-the-environment"
        with self.assertRaisesRegex(AiError, "Enter your OpenAI"):
            self.ai.connect("openai", "gpt-6.2-sol", None, None)
        with mock.patch.object(AiConnection, "_check") as check:
            self.ai.connect("claude", "claude-sonnet-5-5", None, None)
        self.assertEqual(check.call_args.args[0].api_key, "sk-ant-from-the-environment")
        self.assertNotIn("sk-ant", (self.cfg.data_dir / "ai.json").read_text())
        self.assertEqual((self.ai.choice().model, self.ai.state()["connected"]), ("claude-sonnet-5-5", True))
        self.ai.forget()
        self.assertEqual((self.ai.choice().model, self.ai.choice().source), (self.cfg.director.model, "config"))

    def test_other_service_must_support_tools(self):
        self.server.auth = False
        self.server.script = [(400, {"error": {"message": "llama2 does not support tools"}})]
        with self.assertRaisesRegex(AiError, "does not support tools"):
            self.ai.connect("other", "llama2", None, self.url)
        self.assertIn("tools", self.posts()[0])
        with self.assertRaisesRegex(AiError, "Is the server running"):
            self.ai.connect("other", "qwen3", None, "http://127.0.0.1:9/v1")


class LoopTests(Base):
    def test_openai_runs_tools_and_hands_its_reasoning_back(self):
        self.ai.connect("openai", "gpt-6.2-sol", KEY, None)
        thought = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "abc"}
        self.server.script = [
            responses(thought, call("update_media", {"media_ids": [self.film], "hold_days": 30}, 1), call("rebuild_schedule", {}, 2)),
            responses(message("Held for a month.")),
            responses(message("You're welcome.")),
        ]
        self.director.run_turn_sync("c1", "Rest The Fog for a month")
        first, second = self.posts()
        self.assertEqual((first["store"], first["reasoning"], first["input"][0]["role"]), (False, {"effort": "medium"}, "developer"))
        self.assertIn("programming director", first["input"][0]["content"])
        self.assertEqual({t["strict"] for t in first["tools"]}, {False})
        tail = second["input"][len(first["input"]):]
        self.assertEqual(tail[0], thought)
        self.assertEqual([(x["type"], x["call_id"]) for x in tail[1:]],
                         [("function_call", "call_1"), ("function_call", "call_2"), ("function_call_output", "call_1"), ("function_call_output", "call_2")])
        self.assertIsNotNone(self.conn.execute("SELECT hold_until FROM media WHERE id = ?", (self.film,)).fetchone()[0])
        t = transcript(self.conn, "c1")
        self.assertEqual([i["type"] for i in t["items"]], ["user", "action", "action", "assistant"])
        self.assertTrue(all(i["ok"] for i in t["items"] if i["type"] == "action"))
        self.assertEqual(t["tokens"], {"input": 120, "cache_read": 80, "output": 40})
        self.director.run_turn_sync("c1", "Thanks")
        self.assertEqual(self.posts()[2]["input"][:len(second["input"])], second["input"])   # append-only

    def test_compatible_service_gets_its_own_message_back_with_unique_ids(self):
        self.server.auth = False
        self.server.script = [chat("OK")]
        self.ai.connect("other", "gemini-flash", None, self.url)
        self.server.requests.clear()
        self.server.script = [chat(None, [("list_blocks", {})], "tool_calls", extra_content={"google": {"thought_signature": "sig"}}),
                              chat(None, [("list_blocks", {})], "tool_calls"), chat("None yet.")]
        self.director.run_turn_sync("c2", "What blocks are there?")
        _, second, third = self.posts()
        assistant, result = second["messages"][-2:]
        self.assertEqual(assistant["extra_content"], {"google": {"thought_signature": "sig"}})
        self.assertEqual((result["role"], result["tool_call_id"]), ("tool", assistant["tool_calls"][0]["id"]))
        ids = [m["tool_calls"][0]["id"] for m in third["messages"] if m.get("tool_calls")]
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(sum(i["type"] == "action" for i in transcript(self.conn, "c2")["items"]), 2)

    def test_switching_ai_mid_conversation(self):
        self.ai.connect("openai", "gpt-6.2-sol", KEY, None)
        self.server.script = [responses({"type": "reasoning", "id": "rs", "encrypted_content": "x"}, call("list_blocks", {}, 1)),
                              responses(message("None."))]
        self.director.run_turn_sync("c3", "Blocks?")
        self.ai.connect("openai", "gpt-6-luna", None, None)
        self.server.script = [responses(message("Still none."))]
        self.director.run_turn_sync("c3", "And now?")
        self.assertNotIn("encrypted_content", json.dumps(self.posts()[-1]))   # another model can't read it
        self.assertIn("function_call_output", json.dumps(self.posts()[-1]))
        history = plain(Director._history(self.conn, "c3"))                   # what Claude would be sent
        self.assertEqual({b["type"] for m in history for b in m["content"]}, {"text", "tool_use", "tool_result"})

    def test_claude_thinking_is_left_out_for_others(self):
        items = OpenAIStyleClient(KEY)._to_items("m", [{"role": "assistant", "content": [
            {"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": "Hi"}]}])
        self.assertEqual(items, [{"role": "assistant", "content": [{"type": "output_text", "text": "Hi"}]}])

    def test_cut_off_refused_and_broken_answers(self):
        c = OpenAIStyleClient(KEY)
        ask = lambda: c.create("gpt-6.2-sol", "s", [{"role": "user", "content": "hi"}])  # noqa: E731
        self.server.script = [responses(status="incomplete", incomplete_details={"reason": "max_output_tokens"}),
                              responses({"type": "message", "content": [{"type": "refusal", "refusal": "No."}]}),
                              responses({"type": "function_call", "call_id": "c", "name": "x", "arguments": "{oops"})]
        self.assertEqual(ask().stop_reason, "max_tokens")
        self.assertEqual(ask().stop_reason, "refusal")
        self.assertEqual(ask().content[-1]["input"], {})

    def test_busy_service_is_retried_but_an_empty_account_is_not(self):
        c = OpenAIStyleClient(KEY)
        self.server.script = [(503, {}), (429, {"error": {"message": "slow down"}}), responses(message("ok"))]
        self.assertEqual(c.create("m", "s", [{"role": "user", "content": "hi"}]).text, "ok")
        self.server.requests.clear()
        self.server.script = [(429, {"error": {"message": "quota", "code": "insufficient_quota"}})]
        with self.assertRaisesRegex(AiError, "no credit"):
            c.create("m", "s", [{"role": "user", "content": "hi"}])
        self.assertEqual(len(self.server.requests), 1)

    def test_program_notes_use_the_connected_ai(self):
        self.ai.connect("openai", "gpt-6-luna", KEY, None)
        self.server.script = [responses(message(json.dumps({"items": [{"id": self.film, "info": "Ghosts.", "confidence": "high"}]})))]
        w = InfoWriter(self.cfg.db_path, self.director._client_or_raise, lambda: self.ai.choice().notes_model)
        with self.assertRaisesRegex(Exception, "needs Claude"):
            w.start(lookup=True)
        w.start(ids=[self.film])
        for _ in range(200):
            if not w.state["running"]:
                break
            threading.Event().wait(0.02)
        self.assertEqual((w.state["written"], w.state["errors"]), (1, []))
        row = self.conn.execute("SELECT info, info_source FROM media WHERE id = ?", (self.film,)).fetchone()
        self.assertEqual(tuple(row), ("Ghosts.", "gpt-6.2-sol"))


if __name__ == "__main__":
    unittest.main()
