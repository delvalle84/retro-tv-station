"""The programming director agent.

A hand-written tool loop (rather than the SDK's beta tool runner) because every step is persisted to
SQLite as it happens, so the dashboard can show progress live and the conversation survives restarts,
and because it makes the loop easy to test against a scripted fake model.

Conversation history is stored exactly as the API returned it and replayed append-only, which is what
preserved thinking on current Claude models requires.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Callable

from station import db
from station.config import Config
from station.director.context import situation
from station.director.tools import TOOLS, ToolContext, run_tool

log = logging.getLogger(__name__)

MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM_PROMPT = """You are the programming director of {station}, a small independent television station that \
broadcasts around the clock to a vintage black-and-white CRT. The owner discovers whatever is on rather than \
choosing it, so the channel should feel intentional, surprising and occasionally strange: 1970s retro-futurism, \
late-night and public-access television, science fiction, space-age archival footage, vintage commercials, odd \
short films between features.

How the station works:
- A deterministic scheduler fills the guide. Programs start on the :00 and :30; breaks between them are filled \
with commercials, shorts and station IDs automatically. You never place commercials or compute timings.
- You shape programming with tools: blocks (time windows that restrict which programs may air; recurring weekly, \
or one-off with start_date/end_date), collections, tags, holds ("don't repeat for N days"), and occasionally a \
locked single-program pick with schedule_program.
- Block, collection, tag and hold changes take effect when you call rebuild_schedule. Rebuild once after a batch \
of changes, then check the result with get_schedule.
- Only reference media, series and collections by ids or names that tools returned. If the library lacks \
material for a request, say what's missing instead of inventing titles.

Recommending films to acquire:
- The owner may ask what to download next. That's the one time you name titles that aren't in the library. \
First look at what the station already has (catalog_overview, search_media) so your picks fit its taste, then \
run your candidates through check_library and recommend only the ones it reports as not_in_library. Check more \
candidates than you need, since some will turn out to be owned.
- For each pick give the title and year, plus one sentence on why it suits {station}: which films on the drive \
it pairs with, or which block it would play in. Prefer the era and genres the library is built around, and films \
that read well on a black-and-white CRT. For a non-English film, mention that it needs English subtitles.
- Make clear these are not in the library yet. Never schedule, tag or collect them; you can't, and that only \
happens once the file is on the drive.

Each request starts with a <station_briefing> containing the station clock, what's on air and upcoming dates. \
"Tonight", "this weekend" and "after midnight" are relative to that clock. When asked why something is on, \
answer from the guide's stored reasons and block notes.

When you finish, reply in a few plain sentences: what you changed, what it will look like on air, and anything \
you couldn't do. Write block notes as a short rationale the owner will read later."""


class DirectorUnavailable(Exception):
    pass


ClientFactory = Callable[[], Any]


def _block_dump(block: Any) -> dict:
    if isinstance(block, dict):
        return block
    return block.model_dump(mode="json", exclude_none=True)


class Director:
    def __init__(self, cfg: Config, client_factory: ClientFactory | None = None):
        self.cfg = cfg
        self._client_factory = client_factory
        self._client: Any = None
        self._lock = threading.Lock()
        self._busy: str | None = None          # conversation id of the running turn
        self.last_error: dict | None = None

    # ---- availability -------------------------------------------------------------------------

    @property
    def local(self) -> bool:
        return bool(self.cfg.director.base_url)

    def _client_or_raise(self):
        if self._client is not None:
            return self._client
        d = self.cfg.director
        if not d.enabled:
            raise DirectorUnavailable("The director is disabled in config/station.toml.")
        if self._client_factory:
            self._client = self._client_factory()
            return self._client
        try:
            import anthropic
        except ImportError:
            raise DirectorUnavailable("The 'anthropic' package isn't installed (pip install anthropic).")
        key = os.environ.get(d.api_key_env)
        missing = DirectorUnavailable(
            f"No Claude API credentials. Set the {d.api_key_env} environment variable and restart the station.")
        try:
            if self.local:
                client = anthropic.Anthropic(api_key=key or "local", base_url=d.base_url)
            elif key:
                client = anthropic.Anthropic(api_key=key)
            else:
                client = anthropic.Anthropic()  # may resolve an `ant auth login` profile
        except Exception:
            raise missing
        # The client constructs without credentials and only fails at request time, so check up front
        # (the same conditions the SDK uses; values are never read).
        has_credentials = bool(getattr(client, "api_key", None) or getattr(client, "auth_token", None)
                               or getattr(client, "_token_cache", None) is not None)
        if not has_credentials:
            raise missing
        self._client = client
        return self._client

    def status(self) -> dict:
        try:
            self._client_or_raise()
            available, reason = True, None
        except DirectorUnavailable as e:
            available, reason = False, str(e)
        return {"available": available, "reason": reason, "model": self.cfg.director.model,
                "effort": self.cfg.director.effort, "local": self.local, "busy": self._busy is not None,
                "busy_conversation": self._busy, "last_error": self.last_error}

    # ---- conversations ------------------------------------------------------------------------

    def start_turn(self, conversation_id: str | None, text: str, display: str | None = None,
                   max_steps: int | None = None) -> str:
        """Begin processing a request in the background. Returns the conversation id.
        `display` is what the dashboard shows for the request (default: the text itself)."""
        text = text.strip()
        if not text:
            raise ValueError("Empty request")
        self._client_or_raise()
        conversation_id = conversation_id or uuid.uuid4().hex[:12]
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("The director is still working on the previous request")
        self._busy = conversation_id
        self.last_error = None
        threading.Thread(target=self._run_guarded, args=(conversation_id, text, display, max_steps),
                         name="director", daemon=True).start()
        return conversation_id

    def run_turn_sync(self, conversation_id: str, text: str, display: str | None = None,
                      max_steps: int | None = None) -> None:
        """Run a request in the calling thread (tests, CLI)."""
        with self._lock:
            self._busy = conversation_id
            try:
                self._run(conversation_id, text, display, max_steps)
            finally:
                self._busy = None

    def _run_guarded(self, conversation_id: str, text: str, display: str | None = None,
                     max_steps: int | None = None) -> None:
        try:
            self._run(conversation_id, text, display, max_steps)
        except Exception as e:  # the station must never be affected by the director failing
            log.exception("Director turn failed")
            self.last_error = {"ts": time.time(), "msg": self._describe_error(e)}
        finally:
            self._busy = None
            self._lock.release()

    @staticmethod
    def _describe_error(e: Exception) -> str:
        try:
            import anthropic
        except ImportError:
            return str(e)
        if isinstance(e, anthropic.AuthenticationError):
            return "The API key was rejected."
        if isinstance(e, anthropic.PermissionDeniedError):
            return "This API key can't use the configured model."
        if isinstance(e, anthropic.NotFoundError):
            return "Model not found; check director.model in config/station.toml."
        if isinstance(e, anthropic.RateLimitError):
            return "Rate limited by the API; try again in a minute."
        if isinstance(e, anthropic.APIStatusError):
            return f"API error {e.status_code}: {e.message}"
        if isinstance(e, anthropic.APIConnectionError):
            return "Couldn't reach the AI service (offline?). The station keeps broadcasting."
        return f"{type(e).__name__}: {e}"

    def _request(self, client, messages: list[dict]):
        d = self.cfg.director
        kwargs: dict[str, Any] = {
            "model": d.model,
            "max_tokens": MAX_TOKENS,
            "system": [{"type": "text", "text": SYSTEM_PROMPT.format(station=self.cfg.station.name)}],
            "tools": [t.definition() for t in TOOLS],
            "messages": messages,
        }
        if self.local:
            return client.messages.create(**kwargs)  # local servers may not support the options below
        kwargs["output_config"] = {"effort": d.effort}
        kwargs["cache_control"] = {"type": "ephemeral"}  # tools + system + history prefix is reused every step
        # On a safety decline the API re-runs the request on a fallback model it picks by refusal category.
        return client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)

    def _run(self, conversation_id: str, text: str, display: str | None = None, max_steps: int | None = None) -> None:
        client = self._client_or_raise()
        conn = db.connect(self.cfg.db_path)
        ctx = ToolContext(conn, self.cfg)
        steps = max_steps or self.cfg.director.max_steps
        try:
            messages = self._history(conn, conversation_id)
            user = {"role": "user", "content": [
                {"type": "text", "text": situation(conn, self.cfg.station.name)},
                {"type": "text", "text": text},
            ]}
            self._store(conn, conversation_id, user, display=display or text)
            messages.append(user)

            for _ in range(steps):
                response = self._request(client, messages)
                assistant = {"role": "assistant", "content": [_block_dump(b) for b in response.content]}
                usage = getattr(response, "usage", None)
                self._store(conn, conversation_id, assistant,
                            usage=usage.model_dump(mode="json", exclude_none=True) if hasattr(usage, "model_dump") else None)
                messages.append(assistant)

                if response.stop_reason == "refusal":
                    self._note(conn, conversation_id, "The model declined this request.", ok=False)
                    break
                if response.stop_reason == "max_tokens":
                    self._note(conn, conversation_id, "The response hit the length limit.", ok=False)
                    break
                tool_uses = [b for b in assistant["content"] if b.get("type") == "tool_use"]
                if response.stop_reason != "tool_use" or not tool_uses:
                    break

                results = []
                for tu in tool_uses:
                    out, summary, ok = run_tool(ctx, tu["name"], tu.get("input") or {})
                    self._action(conn, conversation_id, tu["id"], tu["name"], tu.get("input") or {}, summary, ok)
                    result = {"type": "tool_result", "tool_use_id": tu["id"], "content": out}
                    if not ok:
                        result["is_error"] = True
                    results.append(result)
                tool_msg = {"role": "user", "content": results}  # all results in one message
                self._store(conn, conversation_id, tool_msg)
                messages.append(tool_msg)
            else:
                self._note(conn, conversation_id, f"Stopped after {steps} steps.", ok=False)
        finally:
            if ctx.needs_rebuild:  # the model changed rules but didn't rebuild: apply them so the guide matches
                out, summary, ok = run_tool(ctx, "rebuild_schedule", {})
                self._action(conn, conversation_id, f"auto-{uuid.uuid4().hex[:8]}", "rebuild_schedule", {},
                             summary + " (automatic)", ok)
            conn.close()

    # ---- persistence --------------------------------------------------------------------------

    @staticmethod
    def _history(conn, conversation_id: str) -> list[dict]:
        rows = conn.execute("SELECT role, content FROM director_message WHERE conversation_id = ? ORDER BY id",
                            (conversation_id,))
        messages = [{"role": r["role"], "content": json.loads(r["content"])} for r in rows]
        # A turn that died between a tool call and its result would leave the history unusable;
        # close any dangling calls (in memory only; the stored record stays append-only).
        if messages and messages[-1]["role"] == "assistant":
            dangling = [b["id"] for b in messages[-1]["content"] if b.get("type") == "tool_use"]
            if dangling:
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": i, "content": "Interrupted before this ran.", "is_error": True}
                    for i in dangling]})
        return messages

    @staticmethod
    def _store(conn, conversation_id: str, message: dict, display: str | None = None, usage: dict | None = None):
        conn.execute(
            "INSERT INTO director_message (conversation_id, role, content, display, usage, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (conversation_id, message["role"], json.dumps(message["content"]), display,
             json.dumps(usage) if usage else None, time.time()))
        conn.commit()

    @staticmethod
    def _action(conn, conversation_id, tool_use_id, tool, inp, summary, ok):
        conn.execute(
            "INSERT INTO director_action (conversation_id, tool_use_id, tool, input, summary, ok, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (conversation_id, tool_use_id, tool, json.dumps(inp), summary, int(ok), time.time()))
        conn.commit()

    def _note(self, conn, conversation_id: str, msg: str, ok: bool) -> None:
        self._action(conn, conversation_id, f"note-{uuid.uuid4().hex[:8]}", "note", {}, msg, ok)


# ---- read models for the dashboard ------------------------------------------------------------

def transcript(conn, conversation_id: str) -> dict:
    actions = {r["tool_use_id"]: dict(r) for r in conn.execute(
        "SELECT * FROM director_action WHERE conversation_id = ? ORDER BY id", (conversation_id,))}
    items: list[dict] = []
    tokens = {"input": 0, "output": 0, "cache_read": 0}
    for r in conn.execute("SELECT * FROM director_message WHERE conversation_id = ? ORDER BY id", (conversation_id,)):
        content = json.loads(r["content"])
        if r["role"] == "user":
            if r["display"]:
                items.append({"type": "user", "text": r["display"], "ts": r["created_at"]})
            continue
        if r["usage"]:
            u = json.loads(r["usage"])
            tokens["input"] += u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
            tokens["cache_read"] += u.get("cache_read_input_tokens", 0)
            tokens["output"] += u.get("output_tokens", 0)
        for b in content:
            if b.get("type") == "text" and b.get("text", "").strip():
                items.append({"type": "assistant", "text": b["text"], "ts": r["created_at"]})
            elif b.get("type") == "tool_use":
                a = actions.pop(b["id"], None)
                items.append({"type": "action", "tool": b["name"], "ts": r["created_at"],
                              "summary": a["summary"] if a else "Working…", "ok": bool(a["ok"]) if a else None,
                              "pending": a is None})
    for a in actions.values():  # automatic rebuilds and notes
        items.append({"type": "action", "tool": a["tool"], "summary": a["summary"], "ok": bool(a["ok"]),
                      "ts": a["created_at"], "pending": False})
    items.sort(key=lambda x: x["ts"])
    return {"conversation_id": conversation_id, "items": items, "tokens": tokens}


def conversations(conn, limit: int = 20) -> list[dict]:
    rows = conn.execute(
        """
        SELECT conversation_id, MIN(created_at) AS started, MAX(created_at) AS updated,
               (SELECT display FROM director_message d2 WHERE d2.conversation_id = d.conversation_id
                  AND display IS NOT NULL ORDER BY id LIMIT 1) AS first
        FROM director_message d GROUP BY conversation_id ORDER BY updated DESC LIMIT ?
        """, (limit,))
    return [dict(r) for r in rows]
