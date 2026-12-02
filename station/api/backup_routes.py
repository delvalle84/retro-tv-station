"""Backups on the Settings page: download one, look inside one, and put one back."""

from __future__ import annotations

import re
import time
import uuid

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from station import backup, service
from station.backup import BackupError
from station.config import Config


def build_router(cfg: Config) -> APIRouter:
    r = APIRouter(prefix="/api")

    @r.get("/backup")
    def download():
        path = backup.folder(cfg) / f".download-{uuid.uuid4().hex}.zip"
        backup.create(cfg, path)
        name = re.sub(r"[^a-z0-9]+", "-", cfg.station.name.lower()).strip("-") or "station"
        return FileResponse(path, media_type="application/zip", filename=f"{name}-backup-{time.strftime('%Y-%m-%d')}.zip",
                            headers={"Cache-Control": "no-store"}, background=BackgroundTask(path.unlink, missing_ok=True))

    @r.get("/backups")
    def state():
        return {"copies": backup.copies(cfg), "can_restart": service.can_restart(), "restored": backup.result(cfg)}

    @r.get("/backups/summary")
    def summary(name: str):
        try:
            return backup.summary(cfg, name)
        except BackupError as e:
            raise HTTPException(status_code=422, detail=str(e))

    @r.post("/backups/upload")
    async def upload(request: Request):
        """A backup from someone's phone or computer. Only checked here; restoring it is a second step."""
        # Not a kind of request another website can make a browser send.
        if request.headers.get("content-type") != "application/zip":
            raise HTTPException(status_code=415, detail="Send the backup as application/zip")
        backup.folder(cfg).mkdir(parents=True, exist_ok=True)
        part = backup.folder(cfg) / f".upload-{uuid.uuid4().hex}"
        size = 0
        try:
            with open(part, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > backup.MAX_UPLOAD:
                        raise HTTPException(status_code=413, detail="That file is too large to be a backup")
                    f.write(chunk)
            part.replace(backup.folder(cfg) / backup.UPLOADED)
        finally:
            part.unlink(missing_ok=True)
        return await run_in_threadpool(summary, backup.UPLOADED)

    @r.post("/backups/restore")
    def restore(name: str = Body(..., embed=True)):
        try:
            backup.request(cfg, name)
        except BackupError as e:
            raise HTTPException(status_code=422, detail=str(e))
        if not service.can_restart():
            return {"restarting": False}
        service.restart(delay=0.5)        # after this answer has been sent
        return {"restarting": True}

    return r
