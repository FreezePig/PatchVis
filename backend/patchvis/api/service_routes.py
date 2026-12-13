"""Service-first APIs and a same-origin, authenticated streaming service proxy."""
from __future__ import annotations

import asyncio
import re

import anyio
from fastapi import Depends, FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.security import HTTPBearer
from starlette.requests import ClientDisconnect

from patchvis.api.schemas import (
    AllowedRootsRecord, AllowedRootsUpdate, DirectoryListing, DirectoryScan, DirectoryWorkspaceCreate, DirectoryWorkspaceResult,
    InputListing, OpenDirectory, OpenFiles, OpenResult, PickInput,
    RemoteServer, ServerCreate, Servers, ServerUpdate, ServiceInfo, WorkspaceRecord,
)
from patchvis.domain.errors import AppError
from patchvis.infrastructure.imaging import SLIDE_EXTENSIONS
from patchvis.infrastructure.servers import proxy_path

REQUEST_HEADERS = {"accept", "accept-language", "content-type", "content-length", "content-encoding", "if-none-match", "if-match",
                   "if-modified-since", "if-unmodified-since", "range", "if-range"}
RESPONSE_HEADERS = {"content-type", "content-length", "content-encoding", "content-disposition", "etag",
                    "last-modified", "cache-control", "expires", "vary", "accept-ranges", "content-range",
                    "server-timing", "retry-after", "x-content-type-options"}


async def close_response(upstream):
    with anyio.CancelScope(shield=True):
        await upstream.aclose()


class ProxyResponse(StreamingResponse):
    def __init__(self, upstream, method):
        self.upstream = upstream
        hop_headers = {part.strip().lower() for part in upstream.headers.get("connection", "").split(",")}
        headers = {key: value for key, value in upstream.headers.items()
                   if key.lower() in RESPONSE_HEADERS and key.lower() not in hop_headers}
        # Mock/ASGI transports may already have decoded and buffered a response.
        if upstream.is_stream_consumed:
            headers.pop("content-encoding", None)
            headers.pop("content-length", None)
        vary = [part.strip() for part in headers.get("vary", "").split(",") if part.strip()]
        headers["vary"] = ", ".join(dict.fromkeys([*vary, "Cookie", "Authorization"]))
        headers["x-content-type-options"] = "nosniff"
        async def chunks():
            if method == "HEAD" or upstream.status_code in {204, 304}:
                return
            if upstream.is_stream_consumed:
                yield upstream.content
            else:
                async for chunk in upstream.aiter_raw():
                    yield chunk
        super().__init__(chunks(), status_code=upstream.status_code, headers=headers)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await close_response(self.upstream)


async def proxy_request(request, registry, server_id, rest):
    proxy_path(rest)
    hop_headers = {part.strip().lower() for part in request.headers.get("connection", "").split(",")}
    headers = {key: value for key, value in request.headers.items()
               if key.lower() in REQUEST_HEADERS and key.lower() not in hop_headers}
    body_complete = asyncio.Event()
    async def body():
        try:
            async for chunk in request.stream():
                yield chunk
        finally:
            body_complete.set()
    has_body = request.method in {"POST", "PUT", "PATCH", "DELETE"} or request.headers.get("content-length", "0") != "0" or "transfer-encoding" in request.headers
    if not has_body:
        body_complete.set()
    async def open_upstream():
        record = await registry.connection(server_id)
        return await registry.open_proxy(record, request.method, rest,
            request.url.query.encode("ascii"), headers, body() if has_body else None)
    work = asyncio.create_task(open_upstream())
    handed_off = False
    try:
        while not work.done():
            done, _ = await asyncio.wait({work}, timeout=0.05)
            # Never race ASGI receive with an in-progress upload.
            if not done and body_complete.is_set() and await request.is_disconnected():
                return Response(status_code=499)
        upstream = await work
        response = ProxyResponse(upstream, request.method)
        handed_off = True
        return response
    except ClientDisconnect:
        return Response(status_code=499)
    finally:
        if not handed_off:
            with anyio.CancelScope(shield=True):
                if not work.done():
                    work.cancel()
                result, = await asyncio.gather(work, return_exceptions=True)
                if hasattr(result, "aclose"):
                    await close_response(result)


def native_picker_enabled(request, runtime):
    if not runtime.settings.native_picker or runtime.root_access.snapshot.source not in {"startup", "session"}:
        return False
    headers = request.headers
    host = headers.get("host", "")
    if (not request.client or request.client.host not in {"127.0.0.1", "::1"}
            or not re.fullmatch(r"(127\.0\.0\.1|localhost|\[::1\])(:\d{1,5})?", host)
            or any(key in {"forwarded", "x-patchvis-proxy"} or key.startswith("x-forwarded-") for key in headers)
            or headers.get("sec-fetch-site", "same-origin") != "same-origin"):
        return False
    # Browsers may omit Origin on same-origin GET, never on a picker POST.
    origins = headers.getlist("origin")
    return (not origins and request.method == "GET") or origins == [f"{request.url.scheme}://{host}"]


def add_service_routes(app: FastAPI, rt, config):
    # Middleware enforces the separate credential; this dependency also makes
    # the administrator Bearer input available in OpenAPI/Swagger Authorize.
    admin_auth = Depends(HTTPBearer(auto_error=False, scheme_name="PatchVisAdmin",
        description="The backend's PATCHVIS_ADMIN_TOKEN; ordinary service tokens cannot manage roots."))

    @app.get("/api/v1/service", response_model=ServiceInfo)
    def service(request: Request):
        return {"status": "ok", "service_id": rt(request).service_id, "name": config.service_name,
                "capabilities": {"direct_open": True, "native_picker": native_picker_enabled(request, rt(request)),
                                 "directory_browser": True, "directory_workspaces": True, "patch_workspaces": True,
                                 "pathodynamics_h5": True, "coordinate_collections": True, "coordinate_collection_delete": True,
                                 "native_coordinate_split": True, "slide_extensions": list(SLIDE_EXTENSIONS)}}

    @app.get("/api/v1/filesystem/directories", response_model=DirectoryListing)
    def directories(request: Request, path: str | None = None):
        return rt(request).directories.browse(path)

    @app.get("/api/v1/filesystem/inputs", response_model=InputListing)
    def inputs(request: Request, path: str | None = None):
        return rt(request).directories.browse(path, inputs=True)

    @app.post("/api/v1/workspaces/open", response_model=OpenResult)
    def open_workspace(request: Request, body: OpenDirectory | OpenFiles):
        return rt(request).directories.open(**body.model_dump())

    @app.post("/api/v1/filesystem/pick", response_model=OpenResult | None)
    def pick(request: Request, body: PickInput):
        runtime = rt(request)
        if not native_picker_enabled(request, runtime):
            raise AppError("picker_disabled", "Native dialogs require an unmanaged local desktop session", 403)
        if request.query_params:
            raise AppError("invalid_input", "The local picker accepts only the selection kind", 422)
        return runtime.directories.pick(body.kind)

    @app.get("/api/v1/filesystem/allowed-roots", response_model=AllowedRootsRecord)
    @app.get("/api/v1/admin/filesystem/allowed-roots", response_model=AllowedRootsRecord, dependencies=[admin_auth])
    def allowed_roots(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {**rt(request).resources.root_access.describe(), "management_enabled": bool(config.admin_token)}

    @app.put("/api/v1/admin/filesystem/allowed-roots", response_model=AllowedRootsRecord, dependencies=[admin_auth])
    def replace_allowed_roots(request: Request, response: Response, body: AllowedRootsUpdate):
        result = rt(request).resources.root_access.replace(body.roots, body.expected_revision)
        response.headers["Cache-Control"] = "no-store"
        return {**result, "management_enabled": bool(config.admin_token)}

    @app.post("/api/v1/workspaces/from-directory", status_code=201,
              response_model=DirectoryWorkspaceResult, response_model_exclude_unset=True)
    def create_directory_workspace(request: Request, body: DirectoryWorkspaceCreate):
        return rt(request).directories.create(body.name, body.directory)

    @app.get("/api/v1/workspaces/{wid}", response_model=WorkspaceRecord)
    def get_workspace(wid: str, request: Request):
        return rt(request).catalog.workspace(wid)

    @app.get("/api/v1/workspaces/{wid}/discovery", response_model=DirectoryScan, response_model_exclude_unset=True)
    def directory_scan(wid: str, request: Request):
        return rt(request).directories.get(wid)

    @app.post("/api/v1/workspaces/{wid}/discovery", status_code=202,
              response_model=DirectoryScan, response_model_exclude_unset=True)
    def rescan_directory(wid: str, request: Request):
        return rt(request).directories.rescan(wid)

    @app.get("/api/v1/servers", response_model=Servers)
    def servers(request: Request):
        return {"items": rt(request).servers.list()}

    @app.post("/api/v1/servers", status_code=201, response_model=RemoteServer)
    async def add_server(request: Request, body: ServerCreate):
        return await rt(request).servers.add(body.model_dump())

    @app.put("/api/v1/servers/{server_id}", response_model=RemoteServer)
    async def update_server(server_id: str, request: Request, body: ServerUpdate):
        return await rt(request).servers.update(server_id, body.model_dump(exclude_unset=True))

    async def proxy(server_id: str, rest: str, request: Request):
        return await proxy_request(request, rt(request).servers, server_id, rest)

    for method in ("GET", "POST", "PUT", "DELETE", "HEAD", "PATCH"):
        app.add_api_route("/api/v1/servers/{server_id}/proxy/{rest:path}", proxy, methods=[method],
            operation_id=f"service_proxy_{method.lower()}", response_class=Response,
            responses={200: {"description": "Remote API response streamed with safe headers", "content": {
                "application/json": {"schema": {}}, "application/xml": {"schema": {"type": "string"}},
                "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
                "image/png": {"schema": {"type": "string", "format": "binary"}}}},
                304: {"description": "Remote resource unchanged after its version check"},
                502: {"description": "Remote unavailable or redirect refused"},
                504: {"description": "Remote request timed out"}})
