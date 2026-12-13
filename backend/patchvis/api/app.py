from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib.metadata
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import Body, FastAPI, File, Request, UploadFile
from fastapi import Query as QueryParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from patchvis import __version__
from patchvis.api.schemas import ImportManifest, ProviderRegionRequest, Query, RegionRequest, ResumeRequest, WorkspaceCreate
from patchvis.api.service_routes import add_service_routes
from patchvis.api.coordinate_routes import add_coordinate_routes
from patchvis.application.jobs import csv_manifest
from patchvis.config import Settings
from patchvis.domain.errors import AppError
from patchvis.infrastructure.resources import fingerprint, required_string
from patchvis.infrastructure.imaging import SLIDE_EXTENSIONS
from patchvis.runtime import Runtime


def error_response(exc):
    return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": str(exc),
        "retryable": exc.retryable, "resource_ref": exc.resource_ref}})


def create_app(settings: Settings | None = None):
    config = settings or Settings()
    @asynccontextmanager
    async def lifespan(app):
        app.state.runtime = Runtime(config)
        try:
            yield
        finally:
            await app.state.runtime.close()

    app = FastAPI(title="PatchVis", version=__version__, lifespan=lifespan,
                  description="Single-owner patch workspaces; immutable pixels and explicit slide locations.")

    @app.exception_handler(AppError)
    async def application_error(request, exc):
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        messages = [f"{'.'.join(str(v) for v in error['loc'])}: {error['msg']}" for error in exc.errors()]
        return error_response(AppError("invalid_input", "; ".join(messages), 422))

    @app.middleware("http")
    async def authenticate(request, call_next):
        path = request.url.path
        if path.startswith("/api/v1/admin/"):
            if not config.admin_token:
                return error_response(AppError("admin_not_configured", "Directory management requires PATCHVIS_ADMIN_TOKEN", 403))
            bearer = request.headers.get("authorization", "")
            provided = bearer[7:] if bearer.startswith("Bearer ") else ""
            if not hmac.compare_digest(provided.encode(), config.admin_token.encode()):
                return error_response(AppError("admin_authentication_required", "Enter the service administrator token", 401))
        elif path.startswith("/api/v1/") and path not in {"/api/v1/health", "/api/v1/session"}:
            provider = path.startswith("/api/v1/resources")
            if provider and not config.api_token:
                return error_response(AppError("authentication_required", "Resource publishing requires PATCHVIS_API_TOKEN", 403))
            if config.api_token:
                bearer = request.headers.get("authorization", "")
                provided = bearer[7:] if bearer.startswith("Bearer ") else ""
                if not provider and not provided:
                    provided = request.cookies.get("patchvis_session", "")
                if not hmac.compare_digest(provided.encode(), config.api_token.encode()):
                    return error_response(AppError("authentication_required", "Enter the service access token", 401))
        return await call_next(request)

    def rt(request: Request):
        return request.app.state.runtime

    def workspace(request, wid):
        runtime = rt(request)
        runtime.catalog.workspace(wid)
        return runtime

    add_service_routes(app, rt, config)
    add_coordinate_routes(app, rt)

    async def image_response(request, fn, *args, media_type="image/png", **kwargs):
        started = time.perf_counter()
        # Reads validate source/version even when the browser has this image.
        # A 304 saves the transfer/decode without hiding changed/offline sources.
        data = await rt(request).executor.run(fn, *args, **kwargs)
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                   "Server-Timing": f"image;dur={(time.perf_counter() - started) * 1000:.2f}"}
        if request.method in {"GET", "HEAD"}:
            etag = '"' + hashlib.sha256(data).hexdigest() + '"'
            headers.update({"Cache-Control": "private, max-age=0, must-revalidate", "ETag": etag,
                            "Vary": "Cookie, Authorization"})
            candidates = [tag.strip().removeprefix("W/") for tag in request.headers.get("if-none-match", "").split(",")]
            if etag in candidates or "*" in candidates:
                return Response(status_code=304, headers=headers)
        return Response(data, media_type=media_type, headers=headers)

    async def resource_image_response(request, wid, kind, ref, operation, *, media_type="image/png", **options):
        started = time.perf_counter()
        runtime = rt(request)
        work = asyncio.create_task(runtime.images.read(wid, kind, ref, operation,
            if_none_match=request.headers.get("if-none-match", "") if request.method == "GET" else "", **options))
        try:
            # ASGI does not automatically cancel an endpoint on disconnect.
            # Drop its demand explicitly; shared/native producers stay protected.
            while not work.done():
                done, _ = await asyncio.wait({work}, timeout=0.05)
                if not done and await request.is_disconnected():
                    work.cancel()
                    await asyncio.gather(work, return_exceptions=True)
                    return Response(status_code=499)
            result = await work
        finally:
            if not work.done():
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                   "Server-Timing": f"image;dur={(time.perf_counter() - started) * 1000:.2f}"}
        if request.method == "GET":
            headers.update({"Cache-Control": "private, max-age=0, must-revalidate", "ETag": result.etag,
                            "Vary": "Cookie, Authorization"})
            if result.data is None:
                return Response(status_code=304, headers=headers)
        return Response(result.data, media_type=media_type, headers=headers)

    @app.get("/api/v1/health")
    def health(request: Request):
        import openslide
        names = ("fastapi", "pydantic", "Pillow", "openslide-python")
        return {"status": "ok", "service_id": rt(request).service_id,
                "versions": {**{name: importlib.metadata.version(name) for name in names},
                             "openslide": openslide.__library_version__, "patchvis": __version__}}

    @app.post("/api/v1/session")
    def session(request: Request, body: dict = Body(...)):
        token = body.get("token", "")
        if config.api_token and (not isinstance(token, str) or not hmac.compare_digest(token.encode(), config.api_token.encode())):
            raise AppError("authentication_required", "Service access token is incorrect", 401)
        response = JSONResponse({"authenticated": True})
        if config.api_token:
            response.set_cookie("patchvis_session", config.api_token, httponly=True, samesite="strict",
                                secure=request.url.scheme == "https", path="/")
        return response

    @app.get("/api/v1/workspaces")
    def workspaces(request: Request):
        return {"items": rt(request).catalog.workspaces()}

    @app.post("/api/v1/workspaces", status_code=201)
    def add_workspace(request: Request, body: WorkspaceCreate):
        return rt(request).catalog.create_workspace(body.name)

    @app.post("/api/v1/workspaces/import", status_code=201)
    def import_workspace(request: Request, body: dict = Body(...)):
        return rt(request).snapshots.restore(body)

    @app.get("/api/v1/workspaces/{wid}/collections")
    def collections(wid: str, request: Request):
        return {"items": workspace(request, wid).catalog.collections(wid)}

    @app.post("/api/v1/workspaces/{wid}/collections", status_code=201)
    def add_collection(wid: str, request: Request, body: dict = Body(...)):
        return workspace(request, wid).catalog.create_collection(wid, body)

    @app.get("/api/v1/workspaces/{wid}/sources")
    def sources(wid: str, request: Request):
        return {"items": workspace(request, wid).resources.sources(wid)}

    @app.post("/api/v1/workspaces/{wid}/sources", status_code=201)
    def add_source(wid: str, request: Request, body: dict = Body(...)):
        return workspace(request, wid).resources.add_source(wid, body)

    @app.put("/api/v1/workspaces/{wid}/sources/{sid}")
    def rebind_source(wid: str, sid: str, request: Request, body: dict = Body(...)):
        return workspace(request, wid).resources.rebind(wid, sid, body)

    @app.get("/api/v1/workspaces/{wid}/sources/{sid}/resources")
    def resources(wid: str, sid: str, request: Request):
        return {"items": workspace(request, wid).resources.list_resources(wid, sid)}

    @app.post("/api/v1/workspaces/{wid}/sources/{sid}/resources", status_code=201)
    def add_resource(wid: str, sid: str, request: Request, body: dict = Body(...)):
        return workspace(request, wid).resources.register(wid, sid, required_string(body, "kind"),
                                                         required_string(body, "relative_locator"))

    @app.post("/api/v1/workspaces/{wid}/sources/{sid}/discover")
    def discover(wid: str, sid: str, request: Request):
        runtime = workspace(request, wid)
        description, connection = runtime.resources.source(wid, sid)
        if description["kind"] == "patchvis":
            return {"items": runtime.resources.list_resources(wid, sid), "errors": []}
        if not connection.get("root_path"):
            raise AppError("resource_unavailable", "Source must be rebound before discovery", 503)
        root = Path(connection["root_path"])
        errors, count = [], 0
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if any(part.startswith(".") or part in {"node_modules", "__pycache__"} for part in relative.parts):
                continue
            extension = path.suffix.lower()
            if not path.is_file() or extension not in {".png", ".jpg", ".jpeg", *SLIDE_EXTENSIONS}:
                continue
            if count >= 5000:
                errors.append({"code": "discovery_limit", "message": "Discovery limited to 5000 images; use explicit registration for more"})
                break
            try:
                kind = "asset" if extension in {".png", ".jpg", ".jpeg"} else "slide"
                runtime.resources.register(wid, sid, kind, relative.as_posix())
            except AppError as exc:
                errors.append({"relative_locator": relative.as_posix(), "code": exc.code, "message": str(exc)})
            count += 1
        return {"items": runtime.resources.list_resources(wid, sid), "errors": errors}

    @app.post("/api/v1/workspaces/{wid}/uploads", status_code=201)
    def upload(wid: str, request: Request, file: UploadFile = File(...), kind: str = "asset"):
        runtime = workspace(request, wid)
        if kind not in {"asset", "slide"}:
            raise AppError("invalid_input", "Upload kind must be asset or slide", 422)
        root = config.data_dir / "uploads" / wid
        root.mkdir(parents=True, exist_ok=True)
        sid = "managed-uploads"
        if not any(s["source_id"] == sid for s in runtime.resources.sources(wid)):
            runtime.resources.add_source(wid, {"source_id": sid, "name": "上传文件", "kind": "filesystem", "root_path": str(root)})
        suffix = Path(file.filename or "image").suffix.lower()
        locator = f"{uuid.uuid4().hex}{suffix}"
        target = root / locator
        size = 0
        try:
            with target.open("xb") as output:
                while chunk := file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > config.upload_bytes:
                        raise AppError("upload_too_large", "Upload exceeds the configured size limit", 413)
                    output.write(chunk)
            resource = runtime.resources.register(wid, sid, kind, locator)
            resource["display_name"] = Path(file.filename or locator).name
            return runtime.resources._save_resource(wid, resource)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        finally:
            file.file.close()

    @app.get("/api/v1/workspaces/{wid}/sources/{sid}/slides/{rid}")
    def slide_metadata(wid: str, sid: str, rid: str, request: Request):
        registry = workspace(request, wid).resources
        rows = [r for r in registry.list_resources(wid, sid) if r.get("slide_id") == rid]
        if not rows:
            raise AppError("resource_unavailable", "Slide not found", 404)
        record = rows[-1]
        registry.guard(wid, "slide", {k: record[k] for k in ("source_id", "slide_id", "content_version")})
        return record

    @app.get("/api/v1/workspaces/{wid}/sources/{sid}/slides/{rid}/versions/{version}/metadata")
    async def versioned_slide_metadata(wid: str, sid: str, rid: str, version: str, request: Request):
        registry = workspace(request, wid).resources
        return await rt(request).image_io.run(registry.slide_metadata, wid,
            {"source_id": sid, "slide_id": rid, "content_version": version})

    @app.get("/api/v1/workspaces/{wid}/sources/{sid}/slides/{rid}/versions/{version}/thumbnail")
    async def slide_thumbnail(wid: str, sid: str, rid: str, version: str, request: Request):
        return await resource_image_response(request, wid, "slide", {"source_id": sid, "slide_id": rid, "content_version": version}, "thumbnail")

    @app.get("/api/v1/workspaces/{wid}/sources/{sid}/slides/{rid}/versions/{version}/zoom.dzi")
    async def slide_dzi(wid: str, sid: str, rid: str, version: str, request: Request):
        return await resource_image_response(request, wid, "slide", {"source_id": sid, "slide_id": rid, "content_version": version}, "dzi", media_type="application/xml")

    @app.get("/api/v1/workspaces/{wid}/sources/{sid}/slides/{rid}/versions/{version}/zoom_files/{level}/{column}_{row}.jpeg")
    async def slide_tile(wid: str, sid: str, rid: str, version: str, level: int, column: int, row: int, request: Request):
        return await resource_image_response(request, wid, "slide", {"source_id": sid, "slide_id": rid, "content_version": version},
                                    "tile", level=level, column=column, row=row, media_type="image/jpeg")

    @app.post("/api/v1/workspaces/{wid}/regions")
    async def region(wid: str, request: Request, body: RegionRequest):
        return await resource_image_response(request, wid, "slide", body.slide_ref.model_dump(), "region",
                                    geometry=body.geometry_l0.model_dump(), sampling=body.sampling.model_dump())

    @app.post("/api/v1/workspaces/{wid}/patches/query")
    def query_patches(wid: str, request: Request, body: Query):
        return workspace(request, wid).catalog.query(wid, body.model_dump())

    @app.get("/api/v1/workspaces/{wid}/patches/{pid}")
    def patch(wid: str, pid: str, request: Request):
        return workspace(request, wid).catalog.patch(wid, pid)

    @app.get("/api/v1/workspaces/{wid}/patches/{pid}/pixels/{version}/image")
    async def patch_image(wid: str, pid: str, version: int, request: Request,
                          max_size: int | None = QueryParam(default=None, ge=1, le=4096)):
        catalog = workspace(request, wid).catalog
        return await image_response(request, catalog.image, wid, pid, version, max_size)

    @app.put("/api/v1/workspaces/{wid}/patches/{pid}/location")
    def update_location(wid: str, pid: str, request: Request, body: dict = Body(...)):
        return workspace(request, wid).catalog.update_location(wid, pid, body)

    @app.delete("/api/v1/workspaces/{wid}/patches/{pid}/location")
    def delete_location(wid: str, pid: str, request: Request, body: dict = Body(...)):
        return workspace(request, wid).catalog.update_location(wid, pid, body, delete=True)

    @app.post("/api/v1/workspaces/{wid}/patches/{pid}/pixel-versions", status_code=201)
    def new_pixels(wid: str, pid: str, request: Request, body: dict = Body(...)):
        return workspace(request, wid).catalog.new_pixels(wid, pid, body)

    def context_data(request, wid, pid, binding_id, revision, pixel_version):
        return workspace(request, wid).catalog.context(wid, pid, binding_id, revision, pixel_version)

    @app.get("/api/v1/workspaces/{wid}/patches/{pid}/context")
    def patch_context(wid: str, pid: str, request: Request, binding_id: str, revision: int, pixel_version: int):
        context = context_data(request, wid, pid, binding_id, revision, pixel_version)
        ref = context["slide_ref"]
        prefix = f"/api/v1/workspaces/{quote(wid, safe='')}/sources/{quote(ref['source_id'], safe='')}/slides/{quote(ref['slide_id'], safe='')}/versions/{quote(ref['content_version'], safe='')}"
        query = f"binding_id={quote(binding_id,safe='')}&revision={revision}&pixel_version={pixel_version}"
        return {**context, "thumbnail_url": prefix + "/thumbnail",
                "region_url": f"/api/v1/workspaces/{quote(wid,safe='')}/patches/{quote(pid,safe='')}/context/image?{query}"}

    @app.get("/api/v1/workspaces/{wid}/patches/{pid}/context/image")
    async def context_image(wid: str, pid: str, request: Request, binding_id: str, revision: int, pixel_version: int):
        runtime = workspace(request, wid)
        def read():
            context = runtime.catalog.context(wid, pid, binding_id, revision, pixel_version)
            g = context["geometry_l0"]
            # The linked local view covers the supplied footprint only; never invent a business patch.
            scale = min(1.0, 768 / max(g["width"], g["height"]))
            sampling = {"output_size_px": [max(1, round(g["width"] * scale)), max(1, round(g["height"] * scale))]}
            data = runtime.resources.image(wid, "slide", context["slide_ref"], "region", geometry=g, sampling=sampling)
            runtime.catalog.context(wid, pid, binding_id, revision, pixel_version)
            return data
        return await image_response(request, read)

    @app.post("/api/v1/workspaces/{wid}/imports", status_code=202)
    def submit_import(wid: str, request: Request, body: ImportManifest):
        return workspace(request, wid).jobs.submit(wid, body.model_dump(exclude_unset=True))

    @app.post("/api/v1/workspaces/{wid}/imports/csv", status_code=202)
    def submit_csv(wid: str, request: Request, body: dict = Body(...)):
        runtime = workspace(request, wid)
        return runtime.jobs.submit(wid, csv_manifest(wid, body))

    @app.get("/api/v1/workspaces/{wid}/jobs")
    def jobs(wid: str, request: Request):
        return {"items": workspace(request, wid).jobs.list(wid)}

    @app.get("/api/v1/jobs/{jid}")
    def job(jid: str, request: Request):
        return rt(request).jobs.job(jid)

    @app.post("/api/v1/jobs/{jid}/cancel")
    def cancel(jid: str, request: Request):
        return rt(request).jobs.cancel(jid)

    @app.post("/api/v1/jobs/{jid}/resume")
    def resume(jid: str, request: Request, body: ResumeRequest):
        return rt(request).jobs.resume(jid, body.mode)

    @app.get("/api/v1/workspaces/{wid}/view-state")
    def get_view(wid: str, request: Request):
        return workspace(request, wid).catalog.view_state(wid)

    @app.put("/api/v1/workspaces/{wid}/view-state")
    def set_view(wid: str, request: Request, body: dict = Body(...)):
        return workspace(request, wid).catalog.view_state(wid, body)

    @app.post("/api/v1/workspaces/{wid}/export")
    def export(wid: str, request: Request):
        snapshot = workspace(request, wid).snapshots.export(wid)
        return JSONResponse(snapshot, headers={"Content-Disposition": 'attachment; filename="patchvis-workspace.json"'})

    @app.delete("/api/v1/cache")
    def clear_cache(request: Request, include_native: bool = False):
        rt(request).resources.clear_cache(include_native=include_native)
        return {"cleared": True, "native_cleared": True} if include_native else {"cleared": True}

    # Read-only provider API. Provider resource IDs never become workspace patch IDs.
    @app.get("/api/v1/resources/service")
    def provider_service(request: Request):
        return {"service_id": rt(request).service_id}

    @app.get("/api/v1/resources")
    def provider_resources(request: Request):
        return {"items": rt(request).resources.provider_list()}

    @app.get("/api/v1/resources/{rid}/metadata")
    def provider_metadata(rid: str, request: Request):
        runtime = rt(request)
        wid, record = runtime.resources.provider_resource(rid)
        _, connection = runtime.resources.source(wid, record["source_id"])
        if not connection.get("root_path"):
            raise AppError("resource_unavailable", "Resource source is disconnected", 503, True)
        path = runtime.resources.safe_path(connection["root_path"], record["relative_locator"])
        current_version = fingerprint(path)
        if record["kind"] == "slide" and current_version == record["content_version"]:
            record = runtime.resources.slide_metadata(wid,
                {key: record[key] for key in ("source_id", "slide_id", "content_version")})
        return {**record, "resource_id": rid, "content_version": current_version}

    async def provider_image(request, rid, version, operation, **kwargs):
        runtime = rt(request)
        wid, record = await run_in_threadpool(runtime.resources.provider_resource, rid)
        kind = record["kind"]
        if operation == "asset" and kind != "asset" or operation in {"dzi", "tile", "region"} and kind != "slide":
            raise AppError("invalid_input", "Image operation does not match resource kind", 422)
        ref = {"source_id": record["source_id"], "slide_id" if kind == "slide" else "asset_id": rid, "content_version": version}
        media_type = "application/xml" if operation == "dzi" else "image/jpeg" if operation == "tile" else "image/png"
        return await resource_image_response(request, wid, kind, ref, operation, media_type=media_type, **kwargs)

    @app.get("/api/v1/resources/{rid}/versions/{version}/image")
    async def provider_asset(rid: str, version: str, request: Request, max_size: int | None = QueryParam(default=None, ge=1, le=4096)):
        return await provider_image(request, rid, version, "asset", max_size=max_size)

    @app.get("/api/v1/resources/{rid}/versions/{version}/thumbnail")
    async def provider_thumbnail(rid: str, version: str, request: Request):
        return await provider_image(request, rid, version, "thumbnail")

    @app.get("/api/v1/resources/{rid}/versions/{version}/zoom.dzi")
    async def provider_dzi(rid: str, version: str, request: Request):
        return await provider_image(request, rid, version, "dzi")

    @app.get("/api/v1/resources/{rid}/versions/{version}/zoom_files/{level}/{column}_{row}.jpeg")
    async def provider_tile(rid: str, version: str, level: int, column: int, row: int, request: Request):
        return await provider_image(request, rid, version, "tile", level=level, column=column, row=row)

    @app.post("/api/v1/resources/{rid}/versions/{version}/region")
    async def provider_region(rid: str, version: str, request: Request, body: ProviderRegionRequest):
        if ((body.native_level is None and body.max_size is not None)
                or (body.native_level is not None and body.recipe is not None)):
            raise AppError("invalid_input", "Use max_size only with native_level, or use a region recipe", 422)
        return await provider_image(request, rid, version, "region", geometry=body.geometry_l0.model_dump(),
                                    sampling=body.sampling.model_dump(), recipe=body.recipe,
                                    native_level=body.native_level, max_size=body.max_size)

    if config.frontend_dist.is_dir():
        assets = config.frontend_dist / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")
        @app.get("/{path:path}", include_in_schema=False)
        def frontend(path: str):
            if path.startswith("api/"):
                raise AppError("not_found", "API endpoint not found", 404)
            return FileResponse(config.frontend_dist / "index.html")
    return app


app = create_app()
