"""Coordinate API contract shared with frontend/src/api/coordinates.ts."""
from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from patchvis.domain.contracts import Geometry, SlideRef


class CoordinateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class OpenCoordinates(CoordinateRequest):
    wsi: Annotated[StrictStr, Field(min_length=1)]
    h5: Annotated[list[Annotated[StrictStr, Field(min_length=1)]], Field(min_length=1, max_length=5000)]
    anomaly_policy: Literal["skip", "keep"] = "skip"


class DiscoverCoordinates(CoordinateRequest):
    anomaly_policy: Literal["skip", "keep"] = "skip"


class AddCoordinate(CoordinateRequest):
    x: Annotated[StrictInt, Field(ge=0, le=2**63 - 1)]
    y: Annotated[StrictInt, Field(ge=0, le=2**63 - 1)]


class DeleteCoordinates(CoordinateRequest):
    ids: Annotated[list[StrictStr], Field(max_length=1_000_000)]


class ExportCoordinates(CoordinateRequest):
    filename: StrictStr
    save: StrictBool = False
    skip_anomalies: StrictBool = False
    extended: StrictBool = False
    parents: dict[StrictStr, StrictStr] = Field(default_factory=dict)


class SplitCoordinates(CoordinateRequest):
    slide_ref: SlideRef
    native_level: Annotated[StrictInt, Field(ge=0)]
    reference_size: Annotated[StrictInt, Field(gt=0, le=4096)]
    native_mpp: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    image_uid: Annotated[StrictStr, Field(min_length=1)] | None = None
    tissue_threshold: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    stride: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)] | None = None
    overlap: Annotated[float, Field(ge=0, lt=1, allow_inf_nan=False)] | None = None
    roi: Geometry | None = None
    name: Annotated[StrictStr, Field(min_length=1, max_length=200)] | None = None

    @field_validator("image_uid", "name")
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("Value must contain non-whitespace text")
        return value


class ConsumedCoordinateFile(FileResponse):
    def __init__(self, manager, oid, path, filename):
        super().__init__(path, filename=filename, media_type="application/x-hdf5",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        self.manager, self.oid = manager, oid

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Runs on completion AND on a disconnected/cancelled transfer.
            self.manager.consumed_download(self.oid)


def add_coordinate_routes(app: FastAPI, rt):
    prefix = "/api/v1/workspaces/{wid}/coordinate-collections"

    @app.get("/api/v1/workspaces/{wid}/coordinate-files")
    def coordinate_files(wid: str, request: Request, path: str = ""):
        return rt(request).coordinates.files.listing(wid, path)

    @app.get(prefix)
    def coordinate_collections(wid: str, request: Request):
        return rt(request).coordinates.collections(wid)

    @app.post(prefix + "/open", status_code=202)
    async def open_coordinates(wid: str, request: Request, body: OpenCoordinates):
        return await rt(request).coordinates.open(wid, body.wsi, body.h5, body.anomaly_policy)

    @app.post(prefix + "/discover", status_code=202)
    async def discover_coordinates(wid: str, request: Request, body: DiscoverCoordinates):
        return await rt(request).coordinates.discover(wid, body.anomaly_policy)

    @app.post(prefix + "/split", status_code=202)
    async def split_coordinates(wid: str, request: Request, body: SplitCoordinates):
        return await rt(request).coordinates.split(wid, body.model_dump(exclude_none=True))

    @app.get(prefix + "/{cid}")
    def coordinate_collection(wid: str, cid: str, request: Request):
        return rt(request).coordinates.collection(wid, cid)

    @app.delete(prefix + "/{cid}")
    def delete_coordinate_collection(wid: str, cid: str, request: Request):
        return rt(request).coordinates.delete_collection(wid, cid)

    @app.get(prefix + "/{cid}/rows")
    def coordinate_rows(wid: str, cid: str, request: Request,
                        offset: int = Query(default=0, ge=0), limit: int = Query(default=10000, ge=1, le=10000)):
        return rt(request).coordinates.rows(wid, cid, offset, limit)

    @app.get(prefix + "/{cid}/rows/{pid}")
    def coordinate_row(wid: str, cid: str, pid: str, request: Request):
        return rt(request).coordinates.row(wid, cid, pid)

    @app.get(prefix + "/{cid}/rows/{pid}/image")
    async def coordinate_image(wid: str, cid: str, pid: str, request: Request,
                               max_size: int | None = Query(default=None, ge=1, le=4096)):
        manager = rt(request).coordinates
        work = asyncio.create_task(manager.image(wid, cid, pid, max_size, request.headers.get("if-none-match", "")))
        try:
            while not work.done():
                done, _ = await asyncio.wait({work}, timeout=.05)
                if not done and await request.is_disconnected():
                    work.cancel()
                    await asyncio.gather(work, return_exceptions=True)
                    return Response(status_code=499)
            result = await work
        finally:
            if not work.done():
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
        headers = {"Cache-Control": "private, max-age=0, must-revalidate", "ETag": result.etag,
                   "Vary": "Cookie, Authorization", "X-Content-Type-Options": "nosniff"}
        return Response(result.data, status_code=304 if result.data is None else 200, media_type="image/png", headers=headers)

    @app.post(prefix + "/{cid}/rows")
    def add_coordinate(wid: str, cid: str, request: Request, body: AddCoordinate):
        return rt(request).coordinates.add(wid, cid, body.x, body.y)

    @app.post(prefix + "/{cid}/delete")
    def delete_coordinates(wid: str, cid: str, request: Request, body: DeleteCoordinates):
        return rt(request).coordinates.delete(wid, cid, body.ids)

    @app.post(prefix + "/{cid}/undo")
    def undo_coordinates(wid: str, cid: str, request: Request):
        return rt(request).coordinates.undo(wid, cid)

    @app.post(prefix + "/{cid}/close-session")
    def close_coordinate_session(wid: str, cid: str, request: Request):
        return rt(request).coordinates.close_session(wid, cid)

    @app.post(prefix + "/{cid}/export", status_code=202)
    async def export_coordinates(wid: str, cid: str, request: Request, body: ExportCoordinates):
        return await rt(request).coordinates.export(wid, cid, body.model_dump())

    @app.get("/api/v1/coordinate-operations/{oid}")
    def coordinate_operation(oid: str, request: Request):
        return rt(request).coordinates.operation(oid)

    @app.post("/api/v1/coordinate-operations/{oid}/cancel")
    def cancel_coordinate_operation(oid: str, request: Request):
        return rt(request).coordinates.cancel(oid)

    @app.get("/api/v1/coordinate-operations/{oid}/download")
    def download_coordinates(oid: str, request: Request):
        manager = rt(request).coordinates
        path, filename = manager.take_download(oid)
        return ConsumedCoordinateFile(manager, oid, path, filename)
