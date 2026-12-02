"""Which AI the director uses, and its key.

Set on the dashboard and kept in data/ai.json, readable only by the station's user. Without that file the
station uses station.toml's [director] section and the key in the environment, as it always has.

The dashboard has no login, so a key goes in and never comes back out, and it's only ever sent to the service
it was entered for: changing the service or its address needs the key again.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from station import private_file
from station.director.openai_style import AiError, OpenAIStyleClient, clean_url

if TYPE_CHECKING:
    from station.config import Config

NAMES = {"claude": "Claude", "openai": "OpenAI", "other": "Other"}
# The first is the default. notes_model writes the short program notes, which need recall rather than planning.
MODELS = {
    "claude": [("claude-opus-5-5", "Claude Opus 5.5", "best results"),
               ("claude-sonnet-5-5", "Claude Sonnet 5.5", "about half the price"),
               ("claude-haiku-5-5", "Claude Haiku 5.5", "cheapest, for simple requests")],
    "openai": [("gpt-6.2-sol", "GPT-6.2 Sol", "good balance"),
               ("gpt-6.2-astra", "GPT-6.2 Astra", "most capable, about four times the price"),
               ("gpt-6-luna", "GPT-6 Luna", "cheapest, for simple requests")],
    "other": [],
}
NOTES_MODEL = {"claude": "claude-sonnet-5-5", "openai": "gpt-6.2-sol"}


class DirectorUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Choice:
    provider: str
    model: str
    api_key: str | None
    base_url: str | None       # claude: a compatible local server from station.toml; other: its address
    source: str                # dashboard | config

    @property
    def notes_model(self) -> str:
        return self.model if self.base_url else NOTES_MODEL.get(self.provider, self.model)


class AiConnection:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._built: tuple[Choice, Any] | None = None

    @property
    def _path(self) -> Path:
        return self.cfg.data_dir / "ai.json"

    def choice(self) -> Choice:
        d = self.cfg.director
        env_key = os.environ.get(d.api_key_env) or None
        s = private_file.load(self._path)
        if s and s.get("provider") in NAMES and s.get("model"):
            key = s.get("api_key") or (env_key if s["provider"] == "claude" else None)
            return Choice(s["provider"], s["model"], key, s.get("base_url"), "dashboard")
        return Choice("claude", d.model, env_key, d.base_url, "config")

    # ---- clients ------------------------------------------------------------------------------

    def client(self, choice: Choice | None = None) -> Any:
        """A ready client, or DirectorUnavailable saying what's missing."""
        if not self.cfg.director.enabled:
            raise DirectorUnavailable("The director is disabled in config/station.toml.")
        choice = choice or self.choice()
        with self._lock:
            if self._built and self._built[0] == choice:
                return self._built[1]
            client = self._build(choice)
            self._built = (choice, client)
            return client

    @staticmethod
    def _build(c: Choice) -> Any:
        if c.provider == "openai":
            if not c.api_key:
                raise DirectorUnavailable("No OpenAI API key is set.")
            return OpenAIStyleClient(c.api_key)
        if c.provider == "other":
            return OpenAIStyleClient(c.api_key, c.base_url)
        try:
            import anthropic
        except ImportError:
            raise DirectorUnavailable("The 'anthropic' package isn't installed (pip install anthropic).")
        missing = DirectorUnavailable("No AI is connected yet.")
        try:
            if c.base_url:
                client = anthropic.Anthropic(api_key=c.api_key or "local", base_url=c.base_url)
            elif c.api_key:
                client = anthropic.Anthropic(api_key=c.api_key)
            else:
                client = anthropic.Anthropic()  # may resolve an `ant auth login` profile
        except Exception:
            raise missing
        # The client constructs without credentials and only fails at request time, so check up front
        # (the same conditions the SDK uses; values are never read).
        if not (getattr(client, "api_key", None) or getattr(client, "auth_token", None)
                or getattr(client, "_token_cache", None) is not None):
            raise missing
        return client

    # ---- dashboard ----------------------------------------------------------------------------

    def state(self) -> dict:
        """For the dashboard. Never includes a key."""
        c = self.choice()
        try:
            self.client(c)
            connected, reason = True, None
        except DirectorUnavailable as e:
            connected, reason = False, str(e)
        return {
            "connected": connected, "reason": reason, "enabled": self.cfg.director.enabled,
            "provider": c.provider, "name": NAMES[c.provider], "model": c.model,
            "base_url": c.base_url, "source": c.source, "has_key": bool(c.api_key),
            "models": {p: [{"id": i, "name": n, "note": t} for i, n, t in m] for p, m in MODELS.items()},
        }

    def connect(self, provider: str, model: str, api_key: str | None, base_url: str | None) -> None:
        """Check a choice with the service itself, then save it. Raises AiError with a message for the owner."""
        if not self.cfg.director.enabled:
            raise AiError("The director is disabled in config/station.toml.")
        if provider not in NAMES:
            raise AiError("Unknown AI service.")
        model, api_key = model.strip(), (api_key or "").strip() or None
        if not re.fullmatch(r"[A-Za-z0-9][\w.:/@+-]{0,199}", model):
            raise AiError("Enter the model's name.")
        if api_key and not re.fullmatch(r"[!-~]{8,500}", api_key):
            raise AiError("That doesn't look like an API key. Copy the whole key, with no spaces.")
        base_url = clean_url(base_url or "") if provider == "other" else None

        # Without a new key, one that was already going to this same service may be used again. A key from the
        # environment only ever goes to Claude, and stays in the environment rather than being copied to a file.
        old, saved = self.choice(), private_file.load(self._path) or {}
        same = old.source == "dashboard" and old.provider == provider and old.base_url == base_url
        keep = api_key or (saved.get("api_key") if same else None)
        use = keep or (os.environ.get(self.cfg.director.api_key_env) if provider == "claude" else None)
        if not use and provider != "other":
            raise AiError(f"Enter your {NAMES[provider]} API key.")
        self._check(Choice(provider, model, use, base_url, "dashboard"))
        private_file.save(self._path, {"provider": provider, "model": model, "api_key": keep, "base_url": base_url})

    def _check(self, c: Choice) -> None:
        if c.provider != "claude":
            self._build(c).check(c.model)
            return
        try:
            client = self._build(c)
        except DirectorUnavailable as e:
            raise AiError(str(e)) from None
        try:
            client.with_options(timeout=20.0, max_retries=1).models.retrieve(c.model)   # free: no tokens used
        except Exception as e:
            raise AiError(describe_error(e)) from None

    def forget(self) -> None:
        self._path.unlink(missing_ok=True)


def describe_error(e: Exception) -> str:
    if isinstance(e, AiError):
        return str(e)
    try:
        import anthropic
    except ImportError:
        return str(e)
    if isinstance(e, anthropic.AuthenticationError):
        return "The API key was rejected."
    if isinstance(e, anthropic.PermissionDeniedError):
        return "This API key can't use the chosen model."
    if isinstance(e, anthropic.NotFoundError):
        return "Model not found. Check the model in Settings."
    if isinstance(e, anthropic.RateLimitError):
        return "Rate limited by the API; try again in a minute."
    if isinstance(e, anthropic.APIStatusError):
        return f"API error {e.status_code}: {e.message}"
    if isinstance(e, anthropic.APIConnectionError):
        return "Couldn't reach the AI service (offline?). The station keeps broadcasting."
    return f"{type(e).__name__}: {e}"
