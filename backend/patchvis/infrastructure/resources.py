"""Filesystem and read-only HTTP resource connectors; no remote project writes."""
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass
import math
import hashlib
import hmac
import os
import threading
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from patchvis.config import Settings
from patchvis.domain.errors import AppError
from patchvis.infrastructure.allowed_roots import AllowedRoots
from patchvis.infrastructure.database import Database, dumps, loads


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def fingerprint(path: Path) -> str:
    try:
        stat = path.stat()
        if not path.is_file():
            raise FileNotFoundError(path)
    except OSError as exc:
        raise AppError("resource_unavailable", f"Resource file is unavailable: {path.name}", 404, True) from exc
    return hashlib.sha256(f"{stat.st_size}:{stat.st_mtime_ns}:reader-v1".encode()).hexdigest()


def required_string(data: dict, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AppError("invalid_input", f"{key} must be a nonempty string", 422)
    return value


@dataclass
class ImageRequest:
    wid: str
    kind: str
    ref: dict
    operation: str
    key: str
    options: dict
    priority: int
    epoch: int

    @property
    def flight_key(self) -> tuple[str, int]:
        return self.key, self.epoch


@dataclass
class ImageFlight:
    future: Future
    waiters: int = 0
    started: bool = False
    task: object = None


class ResourceRegistry:
    def __init__(self, db: Database, settings: Settings, reader, cache, *, root_access=None):
        self.db, self.settings, self.reader, self.cache = db, settings, reader, cache
        self.root_access = root_access if root_access is not None else AllowedRoots(
            db, settings.directory_roots, root_file=settings.root_file)
        self.http = httpx.Client(timeout=httpx.Timeout(30, connect=5), follow_redirects=False, trust_env=False)
        self._image_lock = threading.Lock()
        self._image_flights: dict[tuple[str, int], ImageFlight] = {}
        self._cache_clear_lock = threading.Lock()
        self._migrate_identities()

    @staticmethod
    def _path_key(path):
        return os.path.normcase(str(path))

    def _migrate_identities(self):
        migrated = self.db.read(lambda db: db.execute(
            "SELECT 1 FROM settings WHERE key='filesystem_identities_v1'").fetchone())
        if migrated:
            return
        rows = self.db.read(lambda db: db.execute(
            "SELECT r.workspace_id,r.source_id,r.kind,r.resource_id,r.relative_locator,s.config FROM resources r "
            "JOIN sources s ON r.workspace_id=s.workspace_id AND r.source_id=s.source_id "
            "WHERE json_extract(s.description,'$.kind')='filesystem' ORDER BY r.rowid").fetchall())
        identities, paths = [], {}
        # One migration over registered database rows, never a directory walk.
        # Historical versions reuse a single resolution of their stored locator.
        for row in rows:
            root = loads(row["config"]).get("root_path")
            if not root:
                continue
            key = (root, row["relative_locator"])
            if key not in paths:
                try:
                    paths[key] = self._path_key(self.safe_path(*key))
                except AppError:
                    paths[key] = None
            if paths[key]:
                identities.append((row["workspace_id"], row["source_id"], row["kind"], row["resource_id"], paths[key]))
        def save(db):
            db.executemany("INSERT OR IGNORE INTO filesystem_identities VALUES (?,?,?,?,?)", identities)
            db.execute("INSERT OR IGNORE INTO settings VALUES ('filesystem_identities_v1','done')")
        self.db.write(save)

    def close(self):
        self.http.close()

    def clear_cache(self, *, include_native: bool = False):
        if not self._cache_clear_lock.acquire(blocking=False):
            raise AppError("busy_retryable", "Cache is being cleared; retry later", 503, True)
        try:
            self.cache.clear()
            if include_native:
                try:
                    self.reader.clear_cache()
                finally:
                    # Invalidate work prepared while native leases were draining,
                    # including encoders that outlive their native handle lease.
                    self.cache.clear()
        finally:
            self._cache_clear_lock.release()

    def source(self, wid: str, sid: str) -> tuple[dict, dict]:
        row = self.db.read(lambda db: db.execute(
            "SELECT description,config FROM sources WHERE workspace_id=? AND source_id=?", (wid, sid)
        ).fetchone())
        if row is None:
            raise AppError("resource_unavailable", "Source is not registered in this workspace", 404)
        return loads(row["description"]), loads(row["config"])

    def public_source(self, wid, sid):
        description, config = self.source(wid, sid)
        return {**description, "connected": bool(config)}

    def sources(self, wid):
        rows = self.db.read(lambda db: db.execute(
            "SELECT source_id FROM sources WHERE workspace_id=? ORDER BY source_id", (wid,)
        ).fetchall())
        return [self.public_source(wid, r["source_id"]) for r in rows]

    def allowed_root(self, raw: str) -> Path:
        try:
            root = Path(raw).resolve()
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            raise AppError("invalid_input", "Invalid directory path", 422) from exc
        allowed = (*self.root_access.snapshot.roots, self.settings.data_dir)
        if not any(root.is_relative_to(parent) for parent in allowed):
            raise AppError("root_not_allowed", "Root must be inside a configured allowed data root", 403)
        if not root.is_dir():
            raise AppError("resource_unavailable", "Data root does not exist", 404)
        return root

    def safe_path(self, root: str, locator: str) -> Path:
        # Revalidate the source too: a formerly valid directory may have been
        # replaced with a symlink since it was bound.
        base = self.allowed_root(root)
        try:
            path = (base / locator).resolve()
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            raise AppError("invalid_locator", "Invalid resource locator", 403) from exc
        if not path.is_relative_to(base) or Path(locator).is_absolute():
            raise AppError("invalid_locator", "Resource locator must remain inside its source root", 403)
        return path

    def _endpoint(self, endpoint):
        if not isinstance(endpoint, str):
            raise AppError("invalid_endpoint", "Remote endpoint is required", 422)
        parts = urlsplit(endpoint)
        if parts.username or parts.password or parts.query or parts.fragment or not parts.hostname:
            raise AppError("invalid_endpoint", "Use an endpoint without embedded credentials or query", 422)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in
                                                {"localhost", "127.0.0.1", "::1"}):
            raise AppError("invalid_endpoint", "Remote resources require HTTPS (HTTP permitted on loopback)", 422)
        return endpoint.rstrip("/")

    def request(self, config, method, suffix, **kwargs):
        endpoint = config.get("endpoint")
        if not endpoint:
            raise AppError("resource_unavailable", "Source must be connected or rebound", 503, True)
        base = endpoint if endpoint.endswith("/api/v1") else endpoint + "/api/v1"
        headers = {"Authorization": f"Bearer {config['token']}"} if config.get("token") else {}
        try:
            response = self.http.request(method, base + suffix, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise AppError("resource_unavailable", "Remote resource service is unreachable", 503, True) from exc
        if response.is_error or response.is_redirect:
            try:
                error = response.json()["error"]
            except (ValueError, KeyError, TypeError):
                error = {"code": "resource_unavailable", "message": "Remote service rejected the resource request",
                         "retryable": response.status_code >= 500}
            raise AppError(error.get("code", "resource_unavailable"), error.get("message", "Remote request failed"),
                           response.status_code if response.is_error else 502, error.get("retryable", False),
                           error.get("resource_ref"))
        return response

    def add_source(self, wid, body):
        sid = body.get("source_id") or new_id("source")
        name = body.get("name") or sid
        kind = body.get("kind")
        if kind == "filesystem":
            root = self.allowed_root(required_string(body, "root_path"))
            description = {"source_id": sid, "name": name, "kind": kind, "root_alias": root.name}
            config = {"root_path": str(root)}
        elif kind == "patchvis":
            config = {"endpoint": self._endpoint(body.get("endpoint")), "token": body.get("token", "")}
            provider = self.request(config, "GET", "/resources/service").json()["service_id"]
            description = {"source_id": sid, "name": name, "kind": kind, "provider_service_id": provider}
        else:
            raise AppError("invalid_input", "Source kind must be filesystem or patchvis", 422)
        def save(db):
            if db.execute("SELECT 1 FROM sources WHERE workspace_id=? AND source_id=?", (wid, sid)).fetchone():
                raise AppError("source_conflict", "Source ID already exists", 409)
            db.execute("INSERT INTO sources VALUES (?,?,?,?)", (wid, sid, dumps(description), dumps(config)))
        self.db.write(save)
        return self.public_source(wid, sid)

    def rebind(self, wid, sid, body):
        description, config = self.source(wid, sid)
        if description["kind"] == "filesystem":
            config = {"root_path": str(self.allowed_root(required_string(body, "root_path")))}
        else:
            config = {"endpoint": self._endpoint(body.get("endpoint", config.get("endpoint"))),
                      "token": body.get("token", config.get("token", ""))}
            service_id = self.request(config, "GET", "/resources/service").json()["service_id"]
            if not hmac.compare_digest(service_id, description["provider_service_id"]):
                raise AppError("provider_changed", "This is a different resource provider; create a new source", 409)
        self.db.write(lambda db: db.execute("UPDATE sources SET config=? WHERE workspace_id=? AND source_id=?",
                                           (dumps(config), wid, sid)))
        return self.public_source(wid, sid)

    def _save_resource(self, wid, record):
        rid = record.get("slide_id") if record["kind"] == "slide" else record.get("asset_id")
        self.db.write(lambda db: db.execute("INSERT OR REPLACE INTO resources VALUES (?,?,?,?,?,?,?)",
            (wid, record["source_id"], record["kind"], rid, record["content_version"],
             record["relative_locator"], dumps(record))))
        return record

    def register(self, wid, sid, kind, locator):
        if kind not in {"slide", "asset"}:
            raise AppError("invalid_input", "Resource kind must be slide or asset", 422)
        description, config = self.source(wid, sid)
        if description["kind"] != "filesystem" or not config.get("root_path"):
            raise AppError("invalid_input", "Register files on a connected filesystem source", 422)
        path = self.safe_path(config["root_path"], locator)
        before = fingerprint(path)
        metadata = self.reader.inspect(path, kind)
        if fingerprint(path) != before:
            raise AppError("resource_changed", "File changed while inspecting it", 409)
        path_key = self._path_key(path)
        def save(db):
            # A physical file has one published identity across workspaces. The
            # indexed lookup adds no directory traversal or per-file table scan.
            shared = db.execute("SELECT resource_id FROM filesystem_identities WHERE path_key=? AND kind=? "
                                "ORDER BY rowid LIMIT 1", (path_key, kind)).fetchone()
            old = None if shared else db.execute(
                "SELECT r.resource_id,p.path_key FROM resources r LEFT JOIN filesystem_identities p "
                "ON r.workspace_id=p.workspace_id AND r.source_id=p.source_id AND r.kind=p.kind AND r.resource_id=p.resource_id "
                "WHERE r.workspace_id=? AND r.source_id=? AND r.kind=? AND r.relative_locator=? LIMIT 1",
                (wid, sid, kind, locator)).fetchone()
            rid = shared[0] if shared else old[0] if old and old["path_key"] in {None, path_key} else new_id(kind)
            record = {"kind": kind, "source_id": sid, "slide_id" if kind == "slide" else "asset_id": rid,
                      "content_version": before, "version_strength": "fingerprint",
                      "relative_locator": locator, "metadata": metadata}
            db.execute("INSERT OR IGNORE INTO filesystem_identities VALUES (?,?,?,?,?)", (wid, sid, kind, rid, path_key))
            db.execute("INSERT OR REPLACE INTO resources VALUES (?,?,?,?,?,?,?)",
                       (wid, sid, kind, rid, before, locator, dumps(record)))
            return record
        return self.db.write(save)

    def list_resources(self, wid, sid):
        description, config = self.source(wid, sid)
        if description["kind"] == "patchvis" and config:
            data = self.request(config, "GET", "/resources").json()
            for remote in data["items"]:
                record = {**remote, "source_id": sid, "provider_resource_id": remote["resource_id"]}
                record["slide_id" if remote["kind"] == "slide" else "asset_id"] = remote["resource_id"]
                self._save_resource(wid, record)
        rows = self.db.read(lambda db: db.execute(
            "SELECT record FROM resources WHERE workspace_id=? AND source_id=? ORDER BY rowid",
            (wid, sid)).fetchall())
        # A single discovery row per resource; historical versions remain addressable.
        latest = {}
        for row in rows:
            r = loads(row["record"])
            rid = r.get("slide_id", r.get("asset_id"))
            latest[(r["kind"], rid)] = r
        return list(latest.values())

    def record(self, wid, kind, ref):
        rid = ref.get("slide_id") if kind == "slide" else ref.get("asset_id")
        row = self.db.read(lambda db: db.execute(
            "SELECT record FROM resources WHERE workspace_id=? AND source_id=? AND kind=? AND resource_id=? AND content_version=?",
            (wid, ref.get("source_id"), kind, rid, ref.get("content_version"))).fetchone())
        if row is None:
            raise AppError("resource_version_unavailable", "This resource version is not registered", 404, False, ref)
        return loads(row["record"])

    def guard(self, wid, kind, ref):
        # One read transaction checks the workspace/resource/source tuple. Two
        # independent SQLite connections per guard used to dominate warm tiles.
        rid = ref.get("slide_id") if kind == "slide" else ref.get("asset_id")
        row = self.db.read(lambda db: db.execute(
            "SELECT r.record,s.description,s.config FROM resources r JOIN sources s "
            "ON r.workspace_id=s.workspace_id AND r.source_id=s.source_id "
            "WHERE r.workspace_id=? AND r.source_id=? AND r.kind=? AND r.resource_id=? AND r.content_version=?",
            (wid, ref.get("source_id"), kind, rid, ref.get("content_version"))).fetchone())
        if row is None:
            raise AppError("resource_version_unavailable", "This resource version is not registered", 404, False, ref)
        record, description, config = (loads(row[key]) for key in ("record", "description", "config"))
        if description["kind"] == "filesystem":
            if not config.get("root_path"):
                raise AppError("resource_unavailable", "Source needs a data root", 503, True, ref)
            path = self.safe_path(config["root_path"], record["relative_locator"])
            if fingerprint(path) != ref["content_version"]:
                raise AppError("resource_changed", "Original file changed; explicitly create a new pixel version", 409, False, ref)
            return record, path
        remote = self.request(config, "GET", f"/resources/{quote(record.get('provider_resource_id', record.get('slide_id', record.get('asset_id'))), safe='')}/metadata").json()
        if remote["content_version"] != ref["content_version"]:
            raise AppError("resource_changed", "Remote resource content changed", 409, False, ref)
        return record, config

    def slide_metadata(self, wid, ref):
        record, target = self.guard(wid, "slide", ref)
        if record["metadata"].get("calibration_version") != 1:
            if isinstance(target, Path):
                metadata = self.reader.inspect(target, "slide")
                self.guard(wid, "slide", ref)
                record = {**record, "metadata": {**record["metadata"], **metadata}}
            else:
                rid = record.get("provider_resource_id", record["slide_id"])
                remote = self.request(target, "GET", f"/resources/{quote(rid, safe='')}/metadata").json()
                if remote["content_version"] != ref["content_version"]:
                    raise AppError("resource_changed", "Remote resource content changed", 409, False, ref)
                record = {**record, "metadata": {**record["metadata"], **remote.get("metadata", {})}}
                if remote.get("display_name"):
                    record["display_name"] = remote["display_name"]
            self.db.write(lambda db: db.execute(
                "UPDATE resources SET record=? WHERE workspace_id=? AND source_id=? AND kind='slide' AND resource_id=? AND content_version=?",
                (dumps(record), wid, ref["source_id"], ref["slide_id"], ref["content_version"])))
        return {**record, "display_name": record.get("display_name") or Path(record["relative_locator"]).name}

    def prepare_image(self, wid, kind, ref, operation, *, geometry=None, sampling=None, recipe=None,
                      max_size=None, level=None, column=None, row=None, identity=None, native_level=None):
        epoch = self.cache.epoch
        record, _ = self.guard(wid, kind, ref)
        priority = 1
        if operation == "tile":
            width, height = record["metadata"]["dimensions_l0"]
            top = math.ceil(math.log2(max(width, height)))
            if (type(level) is not int or not 0 <= level <= top or type(column) is not int
                    or type(row) is not int or min(column, row) < 0):
                raise AppError("invalid_tile", "Tile address is outside the Deep Zoom pyramid", 404)
            scale = 2 ** (top - level)
            if column >= math.ceil(math.ceil(width / scale) / 254) or row >= math.ceil(math.ceil(height / scale) / 254):
                raise AppError("invalid_tile", "Tile address is outside the Deep Zoom pyramid", 404)
            # Coarse coverage is useful while clear tiles are still queued.
            priority = 0 if level <= top - 5 else 1
        elif operation == "dzi":
            priority = 0
        elif operation == "thumbnail":
            priority = 2
        key = self.cache.key({"workspace_id": wid, "kind": kind, "ref": ref, "operation": operation,
            "geometry": geometry, "sampling": sampling, "recipe": recipe, "max_size": max_size,
            "tile": [level, column, row], "identity": identity, "pipeline": "display-v1-srgb-v1",
            **({"native_level": native_level} if native_level is not None else {})})
        return ImageRequest(wid, kind, ref, operation, key,
            {"geometry": geometry, "sampling": sampling, "recipe": recipe, "max_size": max_size,
             "level": level, "column": column, "row": row, "native_level": native_level}, priority, epoch)

    def claim_image(self, request, *, started=False):
        with self._image_lock:
            flight = self._image_flights.get(request.flight_key)
            owner = flight is None
            if owner:
                flight = ImageFlight(Future(), started=started)
                self._image_flights[request.flight_key] = flight
            flight.waiters += 1
            return flight, owner

    def release_image(self, request, flight):
        with self._image_lock:
            flight.waiters -= 1
            if flight.waiters == 0 and not flight.started and flight.task is not None:
                # Only the async producer can be queued. A sync producer marks
                # itself started before leaving the claim lock.
                if self._image_flights.get(request.flight_key) is flight:
                    self._image_flights.pop(request.flight_key)
                flight.task.cancel()
                flight.future.cancel()

    def start_image(self, flight):
        with self._image_lock:
            flight.started = True

    def fail_image(self, request, flight, exc):
        with self._image_lock:
            if not flight.future.done():
                flight.future.set_exception(exc)
            if self._image_flights.get(request.flight_key) is flight:
                self._image_flights.pop(request.flight_key)

    def produce_image(self, request, flight, *, memory_only=False):
        try:
            # Recheck both source and cache after queueing, including rebinds.
            record, target = self.guard(request.wid, request.kind, request.ref)
            data = self.cache.peek(request.key) if memory_only else self.cache.get(request.key)
            if data is None:
                data = self._read_image(request.wid, request.kind, request.ref, request.operation,
                                        record, target, **request.options)
            self.guard(request.wid, request.kind, request.ref)
            self.cache.put(request.key, data, expected_epoch=request.epoch)
            # The cache is visible before the flight can disappear.
            with self._image_lock:
                flight.future.set_result(data)
                if self._image_flights.get(request.flight_key) is flight:
                    self._image_flights.pop(request.flight_key)
            return data
        except BaseException as exc:
            self.fail_image(request, flight, exc)
            raise

    def image(self, wid, kind, ref, operation, **options):
        request = self.prepare_image(wid, kind, ref, operation, **options)
        cached = self.cache.get(request.key)
        if cached is not None:
            self.guard(wid, kind, ref)
            return cached
        # Sync import workers and async HTTP requests share this same flight.
        # Mark sync ownership under the lock so an async cancellation cannot
        # cancel a producer that is about to start on the worker thread.
        flight, owner = self.claim_image(request, started=True)
        try:
            if owner:
                return self.produce_image(request, flight)
            data = flight.future.result()
            self.guard(wid, kind, ref)
            return data
        finally:
            self.release_image(request, flight)

    def _read_image(self, wid, kind, ref, operation, record, target, *, geometry, sampling, recipe, max_size,
                    level, column, row, native_level=None):
        if isinstance(target, Path):
            if operation == "region" and native_level is not None:
                data = self.reader.native_patch(target, geometry, native_level, sampling["output_size_px"], max_size)
            elif operation == "region":
                data, _ = self.reader.region(target, geometry, sampling, recipe)
            elif operation == "asset":
                data, _ = self.reader.asset(target, max_size)
            elif operation == "thumbnail":
                data, _ = self.reader.thumbnail(target, max_size or 512)
            elif operation == "dzi":
                data = self.reader.dzi(target)
            elif operation == "tile":
                data, _ = self.reader.tile(target, level, column, row)
            else:
                raise AppError("invalid_input", "Unknown image operation", 422)
        else:
            suffix = f"/resources/{quote(record.get('provider_resource_id', record.get('slide_id', record.get('asset_id'))), safe='')}/versions/{quote(ref['content_version'], safe='')}"
            if operation == "region":
                body = {"geometry_l0": geometry, "sampling": sampling, "recipe": recipe}
                if native_level is not None:
                    body.update(native_level=native_level, max_size=max_size)
                data = self.request(target, "POST", suffix + "/region", json=body).content
            elif operation == "tile":
                data = self.request(target, "GET", suffix + f"/zoom_files/{level}/{column}_{row}.jpeg").content
            else:
                route = {"asset": "/image", "thumbnail": "/thumbnail", "dzi": "/zoom.dzi"}[operation]
                params = {"max_size": max_size} if max_size else {}
                data = self.request(target, "GET", suffix + route, params=params).content
        return data

    def provider_resource(self, resource_id):
        row = self.db.read(lambda db: db.execute(
            "SELECT r.workspace_id,r.record FROM resources r JOIN sources s ON r.workspace_id=s.workspace_id AND r.source_id=s.source_id "
            "WHERE r.resource_id=? AND json_extract(s.description,'$.kind')='filesystem' ORDER BY r.rowid DESC LIMIT 1",
            (resource_id,)).fetchone())
        if row is None:
            raise AppError("resource_unavailable", "Resource is not published by this service", 404)
        return row["workspace_id"], loads(row["record"])

    def provider_list(self):
        rows = self.db.read(lambda db: db.execute(
            "SELECT r.record,(SELECT i.resource_id FROM filesystem_identities i "
            "WHERE i.path_key=p.path_key AND i.kind=p.kind ORDER BY i.rowid LIMIT 1) AS provider_id "
            "FROM resources r JOIN sources s ON r.workspace_id=s.workspace_id AND r.source_id=s.source_id "
            "LEFT JOIN filesystem_identities p ON p.workspace_id=r.workspace_id AND p.source_id=r.source_id "
            "AND p.kind=r.kind AND p.resource_id=r.resource_id "
            "WHERE json_extract(s.description,'$.kind')='filesystem' ORDER BY r.rowid"
        ).fetchall())
        latest = {}
        for row in rows:
            r = loads(row["record"])
            rid = r.get("slide_id", r.get("asset_id"))
            if row["provider_id"] and row["provider_id"] != rid:
                continue
            latest[rid] = {**r, "resource_id": rid}
        return list(latest.values())
