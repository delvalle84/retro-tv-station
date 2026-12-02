"""Director API: talk to the AI programming director and watch it work."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from station import db
from station.config import Config
from station.director.agent import Director, DirectorUnavailable, conversations, transcript
from station.director.media_info import InfoWriter
from station.director.meetings import Meetings
from station.director.openai_style import AiError


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class InfoIn(BaseModel):
    sample: int | None = Field(None, ge=1, le=50)     # mixed test set
    limit: int | None = Field(None, ge=1, le=2000)    # next N titles without info
    ids: list[int] | None = Field(None, max_length=200)
    lookup: bool = False                               # redo vague episode notes using the web


class AiIn(BaseModel):
    provider: str = Field(max_length=20)
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(None, max_length=500)     # left out: keep using the current one
    base_url: str | None = Field(None, max_length=300)    # "other" only


class MeetingsIn(BaseModel):
    enabled: bool | None = None
    every_days: int | None = None
    hour: int | None = Field(None, ge=0, le=23)


def build_router(cfg: Config, director: Director, writer: InfoWriter | None = None,
                 meetings: Meetings | None = None) -> APIRouter:
    r = APIRouter(prefix="/api/director")
    meetings = meetings or Meetings(cfg, director)

    # ---- programming meetings (the director acting on its own) --------------------------------

    @r.get("/meetings")
    def meetings_state():
        return meetings.state()

    @r.put("/meetings")
    def meetings_settings(body: MeetingsIn):
        try:
            meetings.update(body.model_dump(exclude_none=True))
        except ValueError as e:
            raise HTTPException(422, str(e))
        return meetings.state()

    @r.post("/meetings/run", status_code=202)
    def meeting_now():
        """Hold a programming meeting right away (it's billed like any director request)."""
        try:
            return {"conversation_id": meetings.hold()}
        except DirectorUnavailable as e:
            raise HTTPException(503, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))

    # ---- which AI -----------------------------------------------------------------------------

    @r.get("/ai")
    def ai_state():
        return director.ai.state()

    @r.put("/ai")
    def ai_connect(body: AiIn):
        """Checked with the service before it's saved. The key goes in and never comes back out."""
        try:
            director.ai.connect(body.provider, body.model, body.api_key, body.base_url)
        except AiError as e:
            raise HTTPException(422, str(e))
        return director.ai.state()

    @r.delete("/ai")
    def ai_disconnect():
        """Forget the dashboard's choice and key. A key in the environment, if there is one, applies again."""
        director.ai.forget()
        return director.ai.state()

    @r.get("/status")
    def status():
        return director.status()

    @r.post("/messages", status_code=202)
    def send(body: MessageIn):
        try:
            cid = director.start_turn(body.conversation_id, body.text)
        except DirectorUnavailable as e:
            raise HTTPException(503, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return {"conversation_id": cid}

    @r.get("/conversations")
    def list_conversations():
        with db.session(cfg.db_path) as conn:
            return conversations(conn)

    @r.get("/conversations/{conversation_id}")
    def get_conversation(conversation_id: str):
        with db.session(cfg.db_path) as conn:
            t = transcript(conn, conversation_id)
        return t | {"busy": director.status()["busy_conversation"] == conversation_id}

    @r.get("/actions")
    def recent_actions(limit: int = 30):
        """Audit log of everything the director changed, newest first."""
        with db.session(cfg.db_path) as conn:
            rows = conn.execute(
                "SELECT tool, summary, ok, created_at, conversation_id FROM director_action "
                "WHERE tool NOT IN ('catalog_overview','search_media','check_library','get_schedule','list_blocks','list_collections') "
                "ORDER BY id DESC LIMIT ?", (min(limit, 200),)).fetchall()
        return [dict(x) for x in rows]

    # ---- program notes (media.info) -----------------------------------------------------------
    writer = writer or InfoWriter(cfg.db_path, director._client_or_raise, lambda: director.ai.choice().notes_model)

    @r.post("/info", status_code=202)
    def write_info(body: InfoIn):
        """Have the connected AI write program notes for titles that don't have any yet. Billed per run."""
        try:
            return writer.start(body.sample, body.limit, body.ids, body.lookup)
        except DirectorUnavailable as e:
            raise HTTPException(503, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))

    @r.get("/info")
    def info_progress():
        return writer.state

    return r
