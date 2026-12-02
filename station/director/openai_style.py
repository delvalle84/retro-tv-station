"""The director on models other than Claude.

Two wire formats, both plain HTTP so the station needs no extra package:
  * OpenAI itself, through the Responses API. Its current models don't accept tools on Chat Completions.
  * Anything "OpenAI-compatible" (Google Gemini, OpenRouter, Ollama, LM Studio...), through Chat Completions,
    which is what those services offer.

Conversations are stored in one shape whatever the model: Claude-style content blocks. A reply from here also
carries a "raw" block with exactly what the service sent, because reasoning has to be handed back unchanged on
the next step. Raw blocks only ever go back to the service and model that wrote them; to any other model the
conversation is retold from the plain text and tool calls, so switching AI mid-conversation works.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

OPENAI_URL = "https://api.openai.com/v1"
TIMEOUT_S = 600.0            # a reasoning model can think for minutes
CHECK_TIMEOUT_S = 60.0       # checking a connection; a local model may need to load first
MAX_OUTPUT_TOKENS = 25000    # includes reasoning, so a low limit can leave no room for the answer
MAX_CHAT_TOKENS = 8000
RETRIES = 2
RAW = "raw"


class AiError(Exception):
    """A failed request. The message is shown to the owner as is."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class Usage(dict):
    """Token counts under Claude's names, with the SDK's accessors, so callers needn't care which model ran."""

    def __getattr__(self, name):
        return self.get(name, 0)

    def model_dump(self, **_):
        return dict(self)


@dataclass
class Reply:
    content: list[dict]
    stop_reason: str             # end_turn | tool_use | max_tokens | refusal
    usage: Usage = field(default_factory=Usage)

    @property
    def text(self) -> str:
        return "".join(b["text"] for b in self.content if b["type"] == "text")


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the API key to wherever it points."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirects)


def clean_url(url: str) -> str:
    url = url.strip()
    if "://" not in url:
        url = "http://" + url
    try:
        u = urllib.parse.urlsplit(url)
        host, _ = u.hostname, u.port
    except ValueError:
        host = None
    if not host or u.scheme not in ("http", "https") or "@" in u.netloc or re.search(r"\s", url):
        raise AiError("That doesn't look like a server address. Try something like http://192.168.1.20:11434/v1")
    path = re.sub(r"/(chat/completions|models|responses)/?$", "", u.path).rstrip("/")
    return f"{u.scheme}://{u.netloc}{path}"


def plain(messages: list[dict]) -> list[dict]:
    """A stored conversation for Claude: without the raw blocks of other services."""
    out = []
    for m in messages:
        if isinstance(m["content"], list) and any(b.get("type") == RAW for b in m["content"]):
            kept = [b for b in m["content"] if b.get("type") != RAW]
            m = m | {"content": kept or [{"type": "text", "text": "(no reply)"}]}
        out.append(m)
    return out


class OpenAIStyleClient:
    """base_url None: OpenAI itself (Responses API). Otherwise a compatible service (Chat Completions)."""

    def __init__(self, api_key: str | None, base_url: str | None = None):
        self.api_key = api_key
        self.responses = base_url is None
        self.base_url = base_url or OPENAI_URL

    # ---- requests -----------------------------------------------------------------------------

    def _call(self, method: str, path: str, body: dict | None = None, timeout: float = TIMEOUT_S,
              retries: int = RETRIES) -> dict:
        headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "retro-tv-station"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(retries + 1):
            wait = 2.0 * (attempt + 1)
            try:
                req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
                with _opener.open(req, timeout=timeout) as r:
                    out = json.load(r)
                if not isinstance(out, dict):
                    raise ValueError
                return out
            except urllib.error.HTTPError as e:
                error = self._http_error(e)
                if e.code not in (408, 409, 429, 500, 502, 503, 504) or getattr(error, "final", False):
                    raise error from None
                try:
                    wait = min(30.0, float(e.headers.get("Retry-After") or wait))
                except ValueError:
                    pass
            except ValueError:   # before OSError: JSON errors are ValueErrors
                raise AiError("That address answered, but not like an AI service.") from None
            except OSError as e:
                log.debug("AI request failed: %s", e)
                error = AiError("Couldn't reach the AI service (offline?). The station keeps broadcasting.")
            if attempt == retries:
                raise error
            time.sleep(wait)
        raise AssertionError("unreachable")

    def _http_error(self, e: urllib.error.HTTPError) -> AiError:
        try:
            body = json.loads(e.read(100_000))
            body = body[0] if isinstance(body, list) else body
            detail = body.get("error")
            code = detail.get("code") if isinstance(detail, dict) else None
            detail = detail.get("message") if isinstance(detail, dict) else detail
        except (ValueError, OSError, AttributeError, IndexError):
            detail = code = None
        finally:
            e.close()
        if e.code == 401:
            return AiError("The API key was rejected.", 401)   # the service's own text can quote part of the key
        if e.code == 429 and code == "insufficient_quota":
            error = AiError("That account has no credit left. Add some in its billing page.", 429)
            error.final = True
            return error
        if 300 <= e.code < 400:
            return AiError("That address forwards to another one. Enter the one it ends up at.", e.code)
        messages = {403: "This API key isn't allowed to do that.", 404: "Model not found. Check the model's name.",
                    429: "Rate limited by the AI service; try again in a minute."}
        text = str(detail)[:300] if detail else messages.get(e.code, f"The AI service answered with an error ({e.code}).")
        if self.api_key:
            text = text.replace(self.api_key, "…")
        return AiError(text, e.code)

    def check(self, model: str) -> None:
        """Raise AiError unless the key works and the model can be used."""
        if self.responses:
            self._call("GET", "/models/" + urllib.parse.quote(model, safe=""), timeout=CHECK_TIMEOUT_S, retries=0)
            return
        # Compatible services differ in what they list, and many models can't use tools, which the director
        # can't work without. One tiny real request answers both.
        tool = {"name": "ping", "description": "Says the station is there.", "input_schema": {"type": "object", "properties": {}}}
        try:
            self._chat(model, "You are being connected to a TV station.", [tool],
                       [{"role": "user", "content": "Reply with OK."}], max_tokens=200, timeout=CHECK_TIMEOUT_S, retries=0)
        except AiError as e:
            if e.status_code is None and "reach" in str(e):
                raise AiError("Couldn't reach that address. Is the server running?") from None
            raise

    def create(self, model: str, system: str, messages: list[dict], tools: list[dict] | None = None,
               effort: str | None = None) -> Reply:
        if self.responses:
            return self._respond(model, system, tools or [], messages, effort)
        return self._chat(model, system, tools or [], messages)

    # ---- OpenAI: Responses API ------------------------------------------------------------------

    def _respond(self, model: str, system: str, tools: list[dict], messages: list[dict], effort: str | None) -> Reply:
        body: dict = {
            "model": model, "store": False, "max_output_tokens": MAX_OUTPUT_TOKENS,
            # As the first item rather than `instructions`, so the unchanging part leads and is cached.
            "input": [{"role": "developer", "content": system}, *self._to_items(model, messages)],
        }
        if effort:
            body["reasoning"] = {"effort": effort}
        if tools:
            # Not strict: strict mode would demand a value for every optional field.
            body["tools"] = [{"type": "function", "name": t["name"], "description": t["description"],
                              "parameters": t["input_schema"], "strict": False} for t in tools]
        r = self._call("POST", "/responses", body)
        if r.get("status") == "failed" or r.get("error"):
            raise AiError(str((r.get("error") or {}).get("message") or "The AI service couldn't answer.")[:300])
        items = r.get("output") or []
        content: list[dict] = [self._raw(model, items)]
        refused = False
        for it in items:
            if it.get("type") == "message":
                for c in it.get("content") or []:
                    refused |= c.get("type") == "refusal"
                    text = c.get("text") or c.get("refusal")
                    if text:
                        content.append({"type": "text", "text": text})
            elif it.get("type") == "function_call":
                content.append({"type": "tool_use", "id": it["call_id"], "name": it["name"], "input": _arguments(it.get("arguments"))})
        why = (r.get("incomplete_details") or {}).get("reason") if r.get("status") == "incomplete" else None
        u = r.get("usage") or {}
        cached = (u.get("input_tokens_details") or {}).get("cached_tokens") or 0
        return Reply(content, _stop(content, cut=why == "max_output_tokens", refused=refused or why == "content_filter"),
                     _usage(u.get("input_tokens"), cached, u.get("output_tokens")))

    def _to_items(self, model: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            blocks = _blocks(m)
            raw = self._own_raw(model, blocks)
            if raw is not None:
                out += raw
                continue
            for b in blocks:
                if b["type"] == "text" and b["text"].strip():
                    kind = "output_text" if m["role"] == "assistant" else "input_text"
                    out.append({"role": m["role"], "content": [{"type": kind, "text": b["text"]}]})
                elif b["type"] == "tool_use":
                    out.append({"type": "function_call", "call_id": b["id"], "name": b["name"], "arguments": json.dumps(b["input"])})
                elif b["type"] == "tool_result":
                    out.append({"type": "function_call_output", "call_id": b["tool_use_id"], "output": _result_text(b)})
        return out

    # ---- everyone else: Chat Completions --------------------------------------------------------

    def _chat(self, model: str, system: str, tools: list[dict], messages: list[dict], max_tokens: int = MAX_CHAT_TOKENS,
              timeout: float = TIMEOUT_S, retries: int = RETRIES) -> Reply:
        body: dict = {"model": model, "max_tokens": max_tokens,
                      "messages": [{"role": "system", "content": system}, *self._to_chat(model, messages)]}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                               "parameters": t["input_schema"]}} for t in tools]
        r = self._call("POST", "/chat/completions", body, timeout=timeout, retries=retries)
        choice = (r.get("choices") or [{}])[0]
        msg = choice.get("message")
        if not isinstance(msg, dict):
            err = r.get("error")
            raise AiError(str(err.get("message") if isinstance(err, dict) else err or "The AI service sent an empty answer.")[:300])
        msg = {k: v for k, v in msg.items() if v is not None} | {"role": "assistant"}
        content: list[dict] = []
        if isinstance(msg.get("content"), str) and msg["content"].strip():
            content.append({"type": "text", "text": msg["content"]})
        calls = []
        for c in msg.get("tool_calls") or []:
            # Some services number calls from zero each time; the station's log needs ids that never repeat.
            call = c | {"id": f"call_{uuid.uuid4().hex[:20]}", "type": "function"}
            calls.append(call)
            fn = call.get("function") or {}
            content.append({"type": "tool_use", "id": call["id"], "name": fn.get("name") or "", "input": _arguments(fn.get("arguments"))})
        if calls:
            msg["tool_calls"] = calls
        msg.setdefault("content", "")
        finish = choice.get("finish_reason")
        u = r.get("usage") or {}
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        return Reply([self._raw(model, [msg]), *content],
                     _stop(content, cut=finish == "length", refused=finish == "content_filter"),
                     _usage(u.get("prompt_tokens"), cached, u.get("completion_tokens")))

    def _to_chat(self, model: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            blocks = _blocks(m)
            raw = self._own_raw(model, blocks)
            if raw is not None:
                out += raw
                continue
            text = "\n\n".join(b["text"] for b in blocks if b["type"] == "text" and b["text"].strip())
            if m["role"] == "assistant":
                calls = [{"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
                         for b in blocks if b["type"] == "tool_use"]
                if text or calls:
                    out.append({"role": "assistant", "content": text} | ({"tool_calls": calls} if calls else {}))
                continue
            out += [{"role": "tool", "tool_call_id": b["tool_use_id"], "content": _result_text(b)}
                    for b in blocks if b["type"] == "tool_result"]
            if text:
                out.append({"role": "user", "content": text})
        return out

    # ---- raw blocks -----------------------------------------------------------------------------

    def _raw(self, model: str, items: list[dict]) -> dict:
        return {"type": RAW, "service": self.base_url, "model": model, "items": items}

    def _own_raw(self, model: str, blocks: list[dict]) -> list[dict] | None:
        for b in blocks:
            if b["type"] == RAW and b.get("service") == self.base_url and b.get("model") == model:
                return b["items"]
        return None


def _blocks(m: dict) -> list[dict]:
    return [{"type": "text", "text": m["content"]}] if isinstance(m["content"], str) else m["content"]


def _result_text(b: dict) -> str:
    c = b.get("content")
    return c if isinstance(c, str) else json.dumps(c)


def _arguments(raw) -> dict:
    """A model can produce broken JSON. The tool then reports what's missing and the model tries again."""
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _stop(content: list[dict], cut: bool, refused: bool) -> str:
    if refused:
        return "refusal"
    if cut:
        return "max_tokens"
    return "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"


def _usage(total_in, cached, out) -> Usage:
    """Claude counts cached input apart from the rest; these services include it in the total."""
    return Usage(input_tokens=max(0, (total_in or 0) - cached), cache_read_input_tokens=cached, output_tokens=out or 0)
