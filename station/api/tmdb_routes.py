"""The TMDB key for casts and directors. It goes in and never comes back out."""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from station.library.tmdb import Tmdb, TmdbError


def build_router(tmdb: Tmdb) -> APIRouter:
    r = APIRouter(prefix="/api/tmdb")

    @r.get("")
    def state():
        return tmdb.state()

    @r.put("")
    def connect(api_key: str = Body(..., embed=True, min_length=1, max_length=1000)):
        """Checked with TMDB before it's saved."""
        try:
            tmdb.connect(api_key)
        except TmdbError as e:
            raise HTTPException(422, str(e))
        return tmdb.state()

    @r.delete("")
    def disconnect():
        tmdb.disconnect()
        return tmdb.state()

    return r
