"""Current coordinate drafts and bounded in-memory open/split/export operations."""
from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from copy import deepcopy
import errno
from io import BytesIO
import math
import os
from pathlib import Path
import tempfile
import threading

import numpy as np
from PIL import Image

from patchvis.application.coordinate_export import safe_filename, unique_parent, write_h5
from patchvis.application.coordinate_files import CoordinateFiles, H5_EXTENSIONS
from patchvis.application.coordinate_h5 import CoordinateCancelled, CoordinateH5, PARENT_NAME, extension_reasons, geometry_warning
from patchvis.application.coordinate_store import CoordinateStore
from patchvis.application.coordinate_tissue import TISSUE_METHOD, TissueEstimator
from patchvis.application.directories import DIRECTORY_SOURCE
from patchvis.application.pathodynamics_h5 import H5_MAX_ROWS, PARENT_RULE
from patchvis.domain.contracts import Sampling
from patchvis.domain.errors import AppError
from patchvis.domain.geometry import _metadata
from patchvis.infrastructure.database import dumps
from patchvis.infrastructure.executor import BoundedExecutor
from patchvis.infrastructure.imaging import SLIDE_EXTENSIONS
from patchvis.infrastructure.resources import fingerprint, new_id

TERMINAL = {"completed", "failed", "cancelled"}


def split_scale(reference_size, native_level, metadata, explicit_mpp=None):
    Sampling(output_size_px=[reference_size] * 2)
    _, levels = _metadata(metadata)
    level = next((entry for entry in levels if entry["level"] == native_level), None)
    if level is None:
        raise AppError("invalid_native_level", "Choose a level from this WSI's native pyramid", 422)
    downsample = level["scale_x"]
    if downsample != level["scale_y"]:
        raise AppError("invalid_native_level", "Square Patch windows require the same native downsample on both axes", 422)
    native_x, native_y = metadata.get("mpp_x"), metadata.get("mpp_y")
    missing = native_x is None or native_y is None
    native_x = explicit_mpp if native_x is None else native_x
    native_y = explicit_mpp if native_y is None else native_y
    for value in (native_x, native_y):
        if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
            raise AppError("calibration_required", "Enter the WSI's native MPP when its physical calibration is missing", 422)
    if abs(native_y / native_x - 1) > .01 + 1e-12:
        raise AppError("invalid_physical_scale", "Native x/y MPP must agree within 1%", 422)
    reference_mpp = native_x * downsample
    # Match the existing H5 reader's integer rounding of the physical field.
    extent = reference_size * reference_mpp / native_x
    if not math.isfinite(extent) or not 1 <= extent <= 2**63 - 1:
        raise AppError("invalid_physical_scale", "Computed level-0 window is outside the supported integer range", 422)
    window = round(extent)
    field_x, field_y = window * native_x, window * native_y
    if not all(math.isfinite(v) and v > 0 for v in (field_x, field_y, field_x / reference_size, field_y / reference_size)):
        raise AppError("invalid_physical_scale", "Computed physical field is outside the supported numeric range", 422)
    return {"reference_mpp": reference_mpp, "reference_size": reference_size, "window_size_level0": window,
        "native_mpp_x": native_x, "native_mpp_y": native_y, "field_um_x": field_x, "field_um_y": field_y,
        "effective_reference_mpp": field_x / reference_size, "coordinate_system": "level0_top_left",
        "small_upsampling": False, "patchvis_native_level": native_level, "patchvis_native_downsample": downsample,
        "calibration_source": "explicit native_mpp" if missing else "slide_metadata"}


class CoordinateManager:
    def __init__(self, db, catalog, resources, settings, executor, images):
        self.db, self.catalog, self.resources, self.settings = db, catalog, resources, settings
        self.executor, self.images = executor, images
        # A single split can scan many native ROIs. Reserve image workers for viewers.
        self.split_executor = BoundedExecutor(slots=1, waiting=2)
        self.store = CoordinateStore(db)
        self.files = CoordinateFiles(catalog, resources, settings)
        self._mutex = threading.RLock()
        self._opening = threading.RLock()
        self._locks = defaultdict(threading.RLock)
        self._undo = defaultdict(lambda: deque(maxlen=20))
        self._exporting = set()
        self._pending = {}
        self._operations, self._tasks = {}, {}
        self._closing = False
        self._temporaries = set()

    def _lock(self, wid, cid):
        with self._mutex:
            return self._locks[(wid, cid)]

    def _summary(self, wid, record):
        cid = record["collection_id"]
        count = self.store.rows(wid, cid, limit=0)["total"]
        attrs = {key: dumps(value) if isinstance(value, (dict, list)) else value
                 for key, value in record["attrs"].items() if not key.startswith("_")}
        return {key: record[key] for key in ("collection_id", "name", "slide_ref", "slide_name", "source_h5",
            "source_count", "skipped_count", "warning_count", "width", "height")} | {
            "attrs": attrs, "count": count, "warnings": record["warnings"],
            "undo_available": bool(self._undo.get((wid, cid))), "extension_reasons": extension_reasons(record["attrs"])}

    def collections(self, wid):
        self.catalog.workspace(wid)
        with self._mutex:
            pending = set(self._pending)
        return {"items": [self._summary(wid, record) for record in self.store.records(wid)
                          if record["collection_id"] not in pending]}

    def collection(self, wid, cid):
        self.catalog.workspace(wid)
        return self._summary(wid, self.store.record(wid, cid))

    def rows(self, wid, cid, offset=0, limit=10000):
        self.catalog.workspace(wid)
        return self.store.rows(wid, cid, offset, limit, require_collection=True)

    def row(self, wid, cid, pid):
        self.catalog.workspace(wid)
        self.store.record(wid, cid)
        return self.store.row(wid, cid, pid)

    def _editable(self, wid, cid):
        if self._closing:
            raise AppError("service_closing", "Coordinate manager is closing", 503)
        if (wid, cid) in self._exporting:
            raise AppError("coordinate_export_locked", "Editing is disabled until this collection's export finishes", 409)
        return self.store.record(wid, cid)

    def _guard(self, wid, record):
        resource, target = self.resources.guard(wid, "slide", record["slide_ref"])
        if record.get("_slide_path") is not None and str(target) != record["_slide_path"]:
            raise AppError("resource_changed", "WSI source path changed; reopen as a new collection", 409)
        if record["source_h5"]:
            root = self.files.root(wid)
            path = self.files.path(root, record["source_h5"])
            if (str(path) != record["_source_path"] or fingerprint(path) != record["_source_version"]
                    or list(CoordinateH5._stat(path.stat())) != record["_source_stat"]):
                raise AppError("resource_changed", "Coordinate source changed; the current draft is retained", 409)
        return resource, target

    def image_options(self, wid, cid, pid, max_size=None):
        record = self.store.record(wid, cid)
        row = self.store.row(wid, cid, pid)
        resource, _ = self._guard(wid, record)
        if row["warning"]:
            raise AppError("coordinate_geometry_anomaly", "Full region read blocked: " + row["warning"], 422)
        attrs = record["attrs"]
        window, size = attrs["window_size_level0"], attrs["reference_size"]
        options = {"geometry": {"x": row["x"], "y": row["y"], "width": window, "height": window}}
        # Preserve the original native read after H5 export/reopen only when the
        # recorded level and coverage agree with the current version of the WSI.
        level, scale = attrs.get("patchvis_native_level"), attrs.get("patchvis_native_downsample")
        if (type(level) is int and type(scale) in {int, float} and abs(size * scale - window) <= .5 + 1e-9
                and any(level == item["level"] and scale == item["scale_x"] == item["scale_y"]
                        for item in resource["metadata"].get("native_levels", []))):
            options.update(native_level=level, max_size=max_size)
        elif max_size is not None:
            size = min(size, max_size)
        options["sampling"] = {"output_size_px": [size, size]}
        return record["slide_ref"], options

    async def image(self, wid, cid, pid, max_size=None, if_none_match=""):
        ref, options = await self.executor.run(self.image_options, wid, cid, pid, max_size)
        result = await self.images.read(wid, "slide", ref, "region", if_none_match=if_none_match, **options)
        await self.executor.run(self._guard, wid, self.store.record(wid, cid))
        return result

    def _estimate_tissue(self, wid, ref, target, metadata, native_mpp, scope, check=lambda: None):
        check()
        width, height = metadata["dimensions_l0"]
        data = self.resources.image(wid, "slide", ref, "thumbnail", max_size=2048,
                                    identity={"coordinate_tissue": "hsv-otsu-overview-v2"})
        with Image.open(BytesIO(data)) as image, image.convert("RGB") as rgb:
            overview = np.asarray(rgb)
        check()
        detail = None
        objective = metadata.get("objective_power")
        # 2 um/px is an analysis target when objective metadata is unavailable.
        target_scale = objective / 5 if objective else 2 / native_mpp if native_mpp else None
        overview_scale = min(width / overview.shape[1], height / overview.shape[0])
        if (isinstance(target, Path) and target_scale is not None and math.isfinite(target_scale)
                and target_scale > 0 and overview_scale > 1):
            detail = self.resources.reader.detail_level(target, target_scale, overview_scale)

        def read_detail(bounds):
            _, current_target = self.resources.guard(wid, "slide", ref)
            if current_target != target:
                raise AppError("resource_changed", "WSI source path changed during foreground detection", 409)
            x, y, right, bottom = bounds
            geometry = {"x": x, "y": y, "width": right - x, "height": bottom - y}
            with self.resources.reader.native_rgb(target, geometry, detail[0]) as (image, _):
                return np.asarray(image)

        return TissueEstimator(overview, width, height, scope=scope, check=check,
            read_detail=read_detail if detail else None, detail_downsample=detail[1] if detail else None), detail

    def add(self, wid, cid, x, y):
        self.catalog.workspace(wid)
        with self._lock(wid, cid):
            record = self._editable(wid, cid)
            window = record["attrs"]["window_size_level0"]
            if any(type(v) is not int or not 0 <= v <= 2**63 - 1 for v in (x, y)):
                raise AppError("invalid_input", "Coordinates must be nonnegative int64 integers", 422)
            warning = geometry_warning(x, y, window, record["width"], record["height"])
            if warning:
                raise AppError("coordinate_geometry_anomaly", "New rows must fit completely inside the WSI", 422)
            slide, target = self._guard(wid, record)
            if self.store.rows(wid, cid, limit=0)["total"] >= H5_MAX_ROWS:
                raise AppError("coordinate_limit", "Coordinate row limit reached", 422)
            tissue, _ = self._estimate_tissue(wid, record["slide_ref"], target, slide["metadata"],
                record["attrs"].get("native_mpp_x"), (x, y, x + window, y + window))
            fraction = tissue.fraction(x, y, window)
            self._guard(wid, record)
            row = {"x": x, "y": y, "source_row": None, "grid_indices": [x // window, y // window],
                "tissue_fraction": fraction, "parent_rows": {name: -1 for name in record.get("_parent_names", [])}, "warning": None}
            row = self.store.append(wid, cid, row, {"added_tissue_method": TISSUE_METHOD})
            self._undo[(wid, cid)].append((True, [row["patch_id"]]))
            return row

    def delete(self, wid, cid, ids):
        self.catalog.workspace(wid)
        with self._lock(wid, cid):
            self._editable(wid, cid)
            ids = list(dict.fromkeys(ids))
            for pid in ids:
                self.store.row(wid, cid, pid)
            if ids:
                self.store.set_deleted(wid, cid, ids, True)
                self._undo[(wid, cid)].append((False, ids))
            return self.collection(wid, cid)

    def delete_collection(self, wid, cid):
        self.catalog.workspace(wid)
        # Serialize with reuse of an existing draft during H5 import.
        with self._opening, self._lock(wid, cid):
            with self._mutex:
                if cid in self._pending:
                    raise AppError("busy_retryable", "The collection is still being opened; retry", 409, True)
            self._editable(wid, cid)
            self.store.discard(wid, cid)
            self._undo.pop((wid, cid), None)
        return {"deleted": True}

    def undo(self, wid, cid):
        self.catalog.workspace(wid)
        with self._lock(wid, cid):
            self._editable(wid, cid)
            stack = self._undo[(wid, cid)]
            if not stack:
                raise AppError("undo_unavailable", "No Undo remains in this opened editing session", 409)
            deleted, ids = stack[-1]
            self.store.set_deleted(wid, cid, ids, deleted)
            stack.pop()
            return self.collection(wid, cid)

    def close_session(self, wid, cid):
        with self._lock(wid, cid):
            self.store.record(wid, cid)
            self._undo.pop((wid, cid), None)
            return {"closed": True}

    def operation(self, oid):
        with self._mutex:
            if oid not in self._operations:
                raise AppError("coordinate_operation_unavailable", "Coordinate operation not found", 404)
            return deepcopy(self._operations[oid]["public"])

    def _check(self, op):
        if op["cancel"].is_set():
            raise CoordinateCancelled()

    def _progress(self, op, processed, total=None, *, phase=None):
        with self._mutex:
            op["public"]["processed"] = processed
            if total is not None:
                op["public"]["total"] = total
            if phase is not None:
                op["public"]["phase"] = phase

    def _temporary(self, op, directory):
        directory.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".patchvis-coordinate-", suffix=".h5", dir=directory)
        os.close(fd)
        path = Path(name)
        with self._mutex:
            self._temporaries.add(path)
            op["temporaries"].add(path)
        return path

    def _remove_temp(self, path):
        path.unlink(missing_ok=True)
        with self._mutex:
            self._temporaries.discard(path)

    def _cleanup(self, op):
        for path in list(op["temporaries"]):
            self._remove_temp(path)
            op["temporaries"].discard(path)

    def _submit(self, wid, fn, *, locked=None, executor=None):
        self.catalog.workspace(wid)
        if self._closing:
            raise AppError("service_closing", "Coordinate manager is closing", 503)
        executor = executor or self.executor
        with self._mutex:
            active = sum(self._operations[oid]["executor"] is executor for oid in self._tasks)
            if active >= executor.slots + executor.waiting:
                raise AppError("busy_retryable", "Coordinate operation capacity is full; retry later", 429, True)
            # Completed progress is intentionally bounded, without a persistent job system.
            if len(self._operations) >= 256:
                for old_id, old in list(self._operations.items()):
                    if old["public"]["state"] in TERMINAL and old_id not in self._tasks and not old.get("consuming"):
                        self._cleanup(old)
                        del self._operations[old_id]
                        break
                if len(self._operations) >= 256:
                    raise AppError("busy_retryable", "Coordinate progress capacity is full; finish downloads first", 429, True)
            oid = new_id("coordinate-operation")
            op = {"public": {"operation_id": oid, "state": "queued", "processed": 0, "total": None,
                    "result": None, "error": None}, "cancel": threading.Event(), "temporaries": set(),
                    "created": [], "wid": wid, "locked": locked, "executor": executor}
            self._operations[oid] = op
            self._tasks[oid] = asyncio.create_task(self._run(op, fn))
            return deepcopy(op["public"])

    async def _run(self, op, fn):
        oid = op["public"]["operation_id"]
        def started():
            with self._mutex:
                op["public"]["state"] = "running"
        def work():
            self._check(op)
            result = fn(op)
            with self._mutex:
                self._check(op)
                op["public"].update(state="completed", result=result)
                for cid in op["created"]:
                    self._pending.pop(cid, None)
                if saved := op.get("saved_path"):
                    op["temporaries"].discard(saved)
                    self._temporaries.discard(saved)
            return result
        try:
            await op["executor"].run_scheduled(work, priority=3, on_start=started)
        except CoordinateCancelled:
            # No native worker is abandoned: this point is reached only after it returned.
            for cid in op["created"]:
                self.store.discard(op["wid"], cid)
                with self._mutex:
                    self._pending.pop(cid, None)
            self._cleanup(op)
            with self._mutex:
                op["public"].update(state="cancelled", result=None)
        except Exception as exc:
            for cid in op["created"]:
                self.store.discard(op["wid"], cid)
                with self._mutex:
                    self._pending.pop(cid, None)
            self._cleanup(op)
            with self._mutex:
                op["public"].update(state="failed", error=str(exc) or type(exc).__name__)
        finally:
            if op["locked"]:
                with self._lock(*op["locked"]):
                    self._exporting.discard(op["locked"])
            with self._mutex:
                self._tasks.pop(oid, None)

    def cancel(self, oid):
        with self._mutex:
            self.operation(oid)
            op = self._operations[oid]
            if op["public"]["state"] not in TERMINAL:
                op["cancel"].set()
            return deepcopy(op["public"])

    async def close(self):
        self._closing = True
        with self._mutex:
            for oid in self._tasks:
                if self._operations[oid]["public"]["state"] not in TERMINAL:
                    self._operations[oid]["cancel"].set()
            tasks = list(self._tasks.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.split_executor.close()
        for op in self._operations.values():
            self._cleanup(op)
        self._undo.clear()

    def _create_draft(self, wid, record, rows, next_id, op):
        cid = record["collection_id"]
        with self._mutex:
            self._check(op)
            self._pending[cid] = op["public"]["operation_id"]
        try:
            self.store.create(wid, record, rows, next_id)
        except BaseException:
            with self._mutex:
                self._pending.pop(cid, None)
            raise
        op["created"].append(cid)

    def _open_one(self, wid, wsi, h5, policy, op):
        with self._opening:
            self._check(op)
            root = self.files.root(wid)
            wsi_path, h5_path = self.files.path(root, wsi), self.files.path(root, h5)
            if wsi_path.suffix.lower() not in SLIDE_EXTENSIONS or h5_path.suffix.lower() not in H5_EXTENSIONS:
                raise AppError("invalid_input", "Choose a WSI file and coordinate H5", 422)
            slide = self.resources.register(wid, DIRECTORY_SOURCE, "slide", wsi.replace("\\", "/"))
            slide_ref = {key: slide[key] for key in ("source_id", "slide_id", "content_version")}
            metadata = self.resources.slide_metadata(wid, slide_ref)["metadata"]
            width, height = metadata["dimensions_l0"]
            source_version = fingerprint(h5_path)
            with CoordinateH5(h5_path, self.settings.upload_bytes, metadata, lambda: self._check(op)) as source:
                old_records = [r for r in self.store.records(wid) if r.get("_source_path") == str(h5_path)
                    and r.get("_slide_path") == str(wsi_path)]
                with self._mutex:
                    if any(self._pending.get(old["collection_id"]) not in {None, op["public"]["operation_id"]}
                           for old in old_records):
                        raise AppError("busy_retryable", "This coordinate source is still being opened; retry", 409, True)
                unchanged_records = [old for old in old_records
                    if old.get("_source_sha256") == source.sha256
                    and old.get("_source_stat") == list(source.initial_stat) and old["slide_ref"] == slide_ref]
                for old in unchanged_records:
                    if old.get("_anomaly_policy") == policy:
                        return self._summary(wid, old), None
                rows, diagnostics, next_id = source.read_rows(width, height, policy)
                attrs, parents, sha, stat = deepcopy(source.attrs), source.parents, source.sha256, list(source.initial_stat)
            self._check(op)
            if self.files.path(self.files.root(wid), h5) != h5_path or fingerprint(h5_path) != source_version:
                raise AppError("resource_changed", "Coordinate source changed before draft creation", 409)
            self.resources.guard(wid, "slide", slide_ref)
            cid = new_id("coordinates")
            changed = bool(old_records) and not unchanged_records
            if changed:
                attrs["source_change_notice"] = "Source changed; opened as a new collection and retained previous drafts"
            suffix = " (changed source)" if changed else f" ({policy} anomalies)" if unchanged_records else ""
            record = {"collection_id": cid, "name": h5_path.stem + suffix,
                "slide_ref": slide_ref, "slide_name": wsi_path.name, "source_h5": h5.replace("\\", "/"), "attrs": attrs,
                "width": width, "height": height, **diagnostics, "_source_path": str(h5_path),
                "_source_version": source_version, "_source_sha256": sha, "_source_stat": stat,
                "_slide_path": str(wsi_path), "_parent_names": parents, "_anomaly_policy": policy}
            self._create_draft(wid, record, rows, next_id, op)
            return self._summary(wid, record), attrs.get("source_change_notice")

    def _open_pairs(self, wid, pairs, policy, errors, op):
        collections, seen = [], set()
        root = self.files.root(wid)
        self._progress(op, 0, len(pairs))
        for index, (wsi, h5) in enumerate(pairs):
            self._check(op)
            try:
                key = self.files.path(root, h5)
                if key in seen:
                    raise AppError("duplicate_coordinate_input", "H5 was listed more than once; only one collection is opened", 422)
                seen.add(key)
                collection, notice = self._open_one(wid, wsi, h5, policy, op)
                collections.append(collection)
                if notice:
                    errors.append({"path": h5, "message": notice})
            except CoordinateCancelled:
                raise
            except (AppError, OSError, ValueError, TypeError, OverflowError) as exc:
                errors.append({"path": h5, "message": str(exc)})
            self._progress(op, index + 1, len(pairs))
        self._check(op)
        return {"collections": collections, "errors": errors}

    async def open(self, wid, wsi, h5, anomaly_policy="skip"):
        self.files.root(wid)
        if len(h5) > self.settings.discovery_files:
            raise AppError("coordinate_limit", "Too many H5 inputs; split the open request", 422)
        return self._submit(wid, lambda op: self._open_pairs(wid, [(wsi, name) for name in h5], anomaly_policy, [], op))

    async def discover(self, wid, anomaly_policy="skip"):
        self.files.root(wid)
        def work(op):
            pairs, errors = self.files.discover(wid, lambda: self._check(op))
            return self._open_pairs(wid, pairs, anomaly_policy, errors, op)
        return self._submit(wid, work)

    async def split(self, wid, options):
        return self._submit(wid, lambda op: self._split(wid, options, op), executor=self.split_executor)

    def _split(self, wid, options, op):
        self._check(op)
        ref = options["slide_ref"]
        slide = self.resources.slide_metadata(wid, ref)
        _, target = self.resources.guard(wid, "slide", ref)
        metadata = slide["metadata"]
        width, height = metadata["dimensions_l0"]
        attrs = split_scale(options["reference_size"], options["native_level"], metadata, options.get("native_mpp"))
        window = attrs["window_size_level0"]
        roi = options.get("roi") or {"x": 0, "y": 0, "width": width, "height": height}
        if (roi["x"] < 0 or roi["y"] < 0 or roi["x"] + roi["width"] > width or roi["y"] + roi["height"] > height):
            raise AppError("invalid_roi", "ROI must lie completely inside the WSI", 422)
        if options.get("stride") is not None and options.get("overlap") is not None:
            raise AppError("invalid_input", "Choose stride or overlap, not both", 422)
        stride = options.get("stride")
        if stride is None:
            stride = max(1, round(window * (1 - options.get("overlap", 0))))
        nx = max(0, (roi["width"] - window) // stride + 1)
        ny = max(0, (roi["height"] - window) // stride + 1)
        total = nx * ny
        if total > H5_MAX_ROWS:
            raise AppError("coordinate_limit", f"Split would examine {total} windows; maximum is {H5_MAX_ROWS}", 422)
        self._progress(op, 0, total, phase="tissue" if total else "windows")
        attrs.update(image_uid=options.get("image_uid") or Path(slide["relative_locator"]).stem,
            tissue_threshold=options["tissue_threshold"], parent_rule=PARENT_RULE, tissue_method=TISSUE_METHOD,
            source_slide=slide["relative_locator"], source_content_version=ref["content_version"],
            stride_level0=stride, roi_level0=dumps(roi))
        if total:
            x, y = roi["x"], roi["y"]
            scope = (x, y, x + roi["width"], y + roi["height"])
            estimator, detail = self._estimate_tissue(wid, ref, target, metadata, attrs["native_mpp_x"], scope,
                                                      check=lambda: self._check(op))
            attrs.update(tissue_refined_regions=estimator.refined_regions,
                         tissue_refinement_limited=estimator.refinement_limited)
            if detail:
                attrs.update(tissue_detail_level=detail[0], tissue_detail_downsample=detail[1])
            self._progress(op, 0, phase="windows")
        else:
            estimator = None
        rows, processed = [], 0
        for gy in range(ny):
            for gx in range(nx):
                self._check(op)
                x, y = roi["x"] + gx * stride, roi["y"] + gy * stride
                fraction = estimator.fraction(x, y, window)
                if fraction >= options["tissue_threshold"]:
                    rows.append({"patch_id": str(len(rows)), "x": x, "y": y, "source_row": None,
                        "grid_indices": [x // window, y // window], "tissue_fraction": fraction,
                        "parent_rows": {}, "warning": None})
                processed += 1
                if processed % 128 == 0 or processed == total:
                    self._progress(op, processed, total)
        self._check(op)
        _, current_target = self.resources.guard(wid, "slide", ref)
        if isinstance(target, Path) and current_target != target:
            raise AppError("resource_changed", "WSI source path changed during splitting", 409)
        cid = new_id("coordinates")
        record = {"collection_id": cid, "name": options.get("name") or f"{Path(slide['relative_locator']).stem} · {attrs['reference_mpp']} mpp",
            "slide_ref": ref, "slide_name": Path(slide["relative_locator"]).name, "source_h5": None, "attrs": attrs,
            "width": width, "height": height, "source_count": len(rows), "skipped_count": 0,
            "warning_count": 0, "warnings": [], "_parent_names": [],
            "_slide_path": str(target) if isinstance(target, Path) else None}
        self._create_draft(wid, record, rows, len(rows), op)
        return {"collection": self._summary(wid, record)}

    async def export(self, wid, cid, options):
        with self._lock(wid, cid):
            record = self._editable(wid, cid)
            safe_filename(options["filename"])
            rows = self.store.rows(wid, cid)["items"]
            if any(row["warning"] for row in rows) and not options["skip_anomalies"]:
                raise AppError("coordinate_geometry_anomaly", "Delete anomalous rows or explicitly select skip_anomalies", 422)
            reasons = extension_reasons(record["attrs"])
            if reasons and not options["extended"]:
                raise AppError("extended_export_required", "; ".join(reasons), 422)
            parent_snapshots = {}
            for name, parent_cid in options.get("parents", {}).items():
                if not PARENT_NAME.fullmatch(name) or parent_cid == cid:
                    raise AppError("invalid_parent_mapping", "Map parent_mpp_* to a different coordinate collection", 422)
                parent = self.store.record(wid, parent_cid)
                if parent["slide_ref"] != record["slide_ref"]:
                    raise AppError("invalid_parent_mapping", "Parent and child must reference the same WSI version", 422)
                parent_rows = self.store.rows(wid, parent_cid, require_collection=True)["items"]
                if any(row["warning"] for row in parent_rows):
                    raise AppError("invalid_parent_mapping", "Resolve parent boundary anomalies before choosing it as an export target", 422)
                parent_snapshots[name] = (parent, parent_rows)
            self._exporting.add((wid, cid))
            try:
                return self._submit(wid, lambda op: self._export(wid, record, rows, options, parent_snapshots, op), locked=(wid, cid))
            except BaseException:
                self._exporting.discard((wid, cid))
                raise

    def _export(self, wid, record, rows, options, parent_snapshots, op):
        self._check(op)
        # Drafts remain exportable even if their original H5 changed; WSI identity is still checked.
        _, target = self.resources.guard(wid, "slide", record["slide_ref"])
        if record.get("_slide_path") is not None and str(target) != record["_slide_path"]:
            raise AppError("resource_changed", "WSI source path changed", 409)
        original_count = len(rows)
        rows = [deepcopy(row) for row in rows if not row["warning"]]
        attrs = deepcopy(record["attrs"])
        parent_names = list(record.get("_parent_names", []))
        for name, (parent, parent_rows) in parent_snapshots.items():
            parent_names.append(name)
            window, parent_window = attrs["window_size_level0"], parent["attrs"]["window_size_level0"]
            for index, row in enumerate(rows):
                if index % 128 == 0:
                    self._check(op)
                row["parent_rows"][name] = unique_parent(row["x"], row["y"], window, parent_rows, parent_window)
            attrs[f"{name}_target"] = f"edited collection {parent['collection_id']}; row order at export"
        reasons = extension_reasons(attrs)
        if reasons:
            attrs["patchvis_extensions"] = dumps(reasons)
        else:
            attrs.pop("patchvis_extensions", None)
        self._progress(op, 0, len(rows))
        filename = options["filename"]
        root = (self.files.root(wid) if options["save"] else self.resources.allowed_root(str(self.settings.data_dir)) / "coordinate-downloads")
        if not options["save"]:
            root.mkdir(parents=True, exist_ok=True)
            root = self.resources.allowed_root(str(root))
        destination = self.files.path(root, filename) if options["save"] else None
        if destination is not None and destination.exists():
            raise AppError("export_exists", "Output already exists; choose a new filename", 409)
        temporary = self._temporary(op, root)
        write_h5(temporary, attrs, rows, lambda: self._check(op), lambda n: self._progress(op, n, len(rows)),
                 parent_names=parent_names)
        self._check(op)
        result = {"filename": filename, "skipped_count": original_count - len(rows)}
        if destination is not None:
            # Prefer atomic, exclusive publication. Filesystems without hard links
            # use an exclusive copy of the already verified file, with cancellation.
            if self.files.path(self.files.root(wid), filename) != destination:
                raise AppError("resource_changed", "Export directory changed", 409)
            output = None
            with self._mutex:
                self._check(op)
                try:
                    try:
                        os.link(temporary, destination)
                    except OSError as exc:
                        if isinstance(exc, FileExistsError) or exc.errno not in {
                                errno.EPERM, errno.EACCES, errno.EXDEV, errno.ENOTSUP, errno.ENOSYS}:
                            raise
                        output = destination.open("xb")
                except FileExistsError as exc:
                    raise AppError("export_exists", "Output already exists; choose a new filename", 409) from exc
                op["saved_path"] = destination
                op["temporaries"].add(destination)
                self._temporaries.add(destination)
            if output is not None:
                with output, temporary.open("rb") as source:
                    while block := source.read(1024 * 1024):
                        self._check(op)
                        output.write(block)
            self._remove_temp(temporary)
            op["temporaries"].discard(temporary)
            result["saved_path"] = str(destination)
        else:
            op["download"] = temporary
            result["download_url"] = f"/api/v1/coordinate-operations/{op['public']['operation_id']}/download"
        return result

    def take_download(self, oid):
        with self._mutex:
            public = self.operation(oid)
            op = self._operations[oid]
            path = op.get("download")
            if public["state"] != "completed" or not path or not path.is_file() or op.get("consuming"):
                raise AppError("coordinate_download_unavailable", "Download is unavailable or already consumed", 404)
            op["consuming"] = True
            return path, public["result"]["filename"]

    def consumed_download(self, oid):
        with self._mutex:
            op = self._operations.get(oid)
            if op is None:
                return
            path = op.pop("download", None)
            if path:
                self._remove_temp(path)
                op["temporaries"].discard(path)
