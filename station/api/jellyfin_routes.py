"""Jellyfin connection API. The API key goes in and never comes back out."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from station.library.jellyfin import JellyfinError, JellyfinSource, summary


class ConnectIn(BaseModel):
    url: str = Field(min_length=1, max_length=300)
    api_key: str = Field(min_length=1, max_length=200)


class LibrariesIn(BaseModel):
    ids: list[str] = Field(max_length=200)


def build_router(source: JellyfinSource) -> APIRouter:
    r = APIRouter(prefix="/api/jellyfin")

    @r.get("")
    def state():
        return source.state()

    @r.put("")
    def connect(body: ConnectIn):
        """Both address and key are always needed: changing only the address would send the saved key there."""
        try:
            source.connect(body.url, body.api_key)
        except JellyfinError as e:
            raise HTTPException(422, str(e))
        return source.state()

    @r.delete("")
    def disconnect():
        source.disconnect()
        return source.state()

    @r.get("/libraries")
    def libraries():
        """What can be chosen, asked from the server now."""
        try:
            return source.client().libraries()
        except JellyfinError as e:
            raise HTTPException(502, str(e))

    @r.put("/libraries")
    def choose(body: LibrariesIn):
        try:
            counts = source.choose_libraries(body.ids)
        except JellyfinError as e:
            raise HTTPException(502, str(e))
        return {"state": source.state(), "summary": summary(counts)}

    return r
