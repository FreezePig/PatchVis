"""One batch worker. Data, per-row outcomes and checkpoints commit atomically."""
from __future__ import annotations

import csv
import io
import threading
import traceback

from patchvis.application.catalog import digest
from patchvis.domain.errors import AppError
from patchvis.domain.geometry import normalize_geometry
from patchvis.infrastructure.database import dumps, loads
from patchvis.infrastructure.resources import new_id, required_string


class JobManager:
    def __init__(self, db, catalog, batch_size=100):
        self.db, self.catalog, self.batch_size = db, catalog, batch_size
        self.run_id = new_id("run")
        self.wake, self.stopping = threading.Event(), threading.Event()
        self.thread = None
        # Test instrumentation only, never controlled by requests.
        self.before_commit = None
        self.after_commit = None

    def start(self):
        self.db.write(lambda db: db.execute("UPDATE jobs SET state='interrupted' WHERE state='running'"))
        self.thread = threading.Thread(target=self._loop, name="patchvis-batch-worker", daemon=True)
        self.thread.start()
        self.wake.set()

    def stop(self):
        self.stopping.set()
        self.wake.set()
        if self.thread:
            self.thread.join()  # Let the current batch finish before releasing the owner lock.

    def submit(self, wid, manifest):
        self.catalog.workspace(wid)
        if manifest.get("schema_version") != "1.0" or manifest.get("kind") not in {"coordinates", "images"}:
            raise AppError("invalid_manifest", "Expected schema_version 1.0 and kind coordinates or images", 422)
        if manifest.get("workspace_id") != wid:
            raise AppError("invalid_manifest", "Manifest workspace_id must match the request workspace", 422)
        iid, cid = required_string(manifest, "import_id"), required_string(manifest, "collection_id")
        collection_name = required_string(manifest, "collection_name") if "collection_name" in manifest else None
        items = manifest.get("items")
        if not isinstance(items, list) or len(items) > 100_000:
            raise AppError("invalid_manifest", "items must be a list of at most 100,000 rows", 422)
        ids = []
        for row in items:
            if not isinstance(row, dict):
                raise AppError("invalid_manifest", "Every row must be an object", 422)
            ids.append(required_string(row, "external_patch_id"))
            if not isinstance(row.get("metadata", {}), dict):
                raise AppError("invalid_manifest", "Row metadata must be an object", 422)
        if len(set(ids)) != len(ids):
            raise AppError("duplicate_external_patch_id", "Duplicate external_patch_id in manifest; nothing imported", 422)
        coordinate_space = manifest.get("coordinate_space")
        if coordinate_space is not None and coordinate_space != {
            "name": "slide_level0", "units": "pixel", "origin": "top_left", "bounds": "half_open"
        }:
            raise AppError("invalid_geometry", "Normalize coordinate units to integer slide level-0 pixels first", 422)
        checksum, jid = digest(manifest), new_id("job")
        def save(db):
            old = db.execute("SELECT digest FROM import_operations WHERE workspace_id=? AND import_id=?", (wid, iid)).fetchone()
            if old:
                if old[0] != checksum:
                    raise AppError("import_conflict", "import_id is already bound to different input", 409)
                return db.execute("SELECT job_id FROM jobs WHERE workspace_id=? AND import_id=?", (wid, iid)).fetchone()[0]
            db.execute("INSERT OR IGNORE INTO collections VALUES (?,?,?)", (wid, cid, collection_name or cid))
            if collection_name is not None:
                db.execute("UPDATE collections SET name=? WHERE workspace_id=? AND collection_id=?", (collection_name, wid, cid))
            db.execute("INSERT INTO import_operations VALUES (?,?,?,?)", (wid, iid, checksum, dumps(manifest)))
            db.execute("INSERT OR REPLACE INTO original_inputs VALUES (?,?,?)", (wid, iid, dumps(manifest)))
            db.execute("INSERT INTO jobs VALUES (?,?,?,'queued',NULL,0,?,0,?,NULL)",
                       (jid, wid, iid, len(items), dumps({"succeeded": 0, "skipped": 0, "conflict": 0, "failed": 0})))
            return jid
        jid = self.db.write(save)
        self.wake.set()
        return self.job(jid)

    def job(self, jid):
        def read(db):
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (jid,)).fetchone()
            if not row:
                raise AppError("job_unavailable", "Job does not exist", 404)
            job = dict(row)
            job["result"], job["cancel_requested"] = loads(job["result"]), bool(job["cancel_requested"])
            job["rows"] = [{**dict(r), "issues": loads(r["issues"])} for r in db.execute(
                "SELECT external_patch_id,status,issues,patch_id FROM import_rows WHERE workspace_id=? AND import_id=? ORDER BY rowid",
                (job["workspace_id"], job["import_id"]))]
            return job
        return self.db.read(read)

    def list(self, wid):
        ids = self.db.read(lambda db: [r[0] for r in db.execute("SELECT job_id FROM jobs WHERE workspace_id=? ORDER BY rowid DESC", (wid,))])
        return [self.job(jid) for jid in ids]

    def cancel(self, jid):
        self.job(jid)
        def save(db):
            db.execute("UPDATE jobs SET cancel_requested=1,state=CASE WHEN state='queued' THEN 'cancelled' ELSE state END "
                       "WHERE job_id=? AND state IN ('queued','running')", (jid,))
        self.db.write(save)
        self.wake.set()
        return self.job(jid)

    def resume(self, jid, mode):
        if mode not in {"continue", "retry_errors"}:
            raise AppError("invalid_input", "resume mode must be continue or retry_errors", 422)
        def save(db):
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (jid,)).fetchone()
            if not row:
                raise AppError("job_unavailable", "Job does not exist", 404)
            if row["state"] in {"queued", "running"}:
                raise AppError("job_conflict", "Job is already active", 409)
            if mode == "continue" and row["state"] not in {"interrupted", "cancelled", "failed"}:
                raise AppError("job_conflict", "Completed job requires explicit retry_errors", 409)
            if mode == "retry_errors":
                # Successful rows are scanned again and skipped using the patch unique key.
                db.execute("DELETE FROM import_rows WHERE workspace_id=? AND import_id=?", (row["workspace_id"], row["import_id"]))
                db.execute("UPDATE jobs SET checkpoint=0,result=? WHERE job_id=?",
                           (dumps({"succeeded": 0, "skipped": 0, "conflict": 0, "failed": 0}), jid))
            db.execute("UPDATE jobs SET state='queued',run_id=NULL,cancel_requested=0,error=NULL WHERE job_id=?", (jid,))
        self.db.write(save)
        self.wake.set()
        return self.job(jid)

    def _loop(self):
        while not self.stopping.is_set():
            def claim(db):
                row = db.execute("SELECT job_id FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
                if not row:
                    return None
                updated = db.execute("UPDATE jobs SET state='running',run_id=? WHERE job_id=? AND state='queued'",
                                     (self.run_id, row[0])).rowcount
                return row[0] if updated else None
            jid = self.db.write(claim)
            if jid is None:
                self.wake.wait(0.25)
                self.wake.clear()
                continue
            try:
                self._run(jid)
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                traceback.print_exc()
                error_message = str(exc)
                self.db.write(lambda db: db.execute("UPDATE jobs SET state='failed',error=? WHERE job_id=?",
                                                   (error_message, jid)))

    def _run(self, jid):
        job = self.job(jid)
        wid, iid = job["workspace_id"], job["import_id"]
        manifest = self.db.read(lambda db: loads(db.execute(
            "SELECT manifest FROM import_operations WHERE workspace_id=? AND import_id=?", (wid, iid)).fetchone()[0]))
        items, cid = manifest["items"], manifest["collection_id"]
        checkpoint = job["checkpoint"]
        while checkpoint < len(items):
            current = self.job(jid)
            if self.stopping.is_set() or current["cancel_requested"]:
                state = "cancelled" if current["cancel_requested"] else "interrupted"
                self.db.write(lambda db: db.execute("UPDATE jobs SET state=? WHERE job_id=?", (state, jid)))
                return
            batch = items[checkpoint:checkpoint + self.batch_size]
            prepared = []
            for row in batch:
                previous = self.db.read(lambda db: db.execute(
                    "SELECT patch_id,row_digest FROM patches WHERE workspace_id=? AND collection_id=? AND external_patch_id=?",
                    (wid, cid, row["external_patch_id"])).fetchone())
                if previous:
                    status = "skipped" if previous["row_digest"] == digest(row) else "conflict"
                    prepared.append((row, status, None, previous["patch_id"], []))
                    continue
                try:
                    value = self.catalog.prepare_row(wid, manifest, row)
                    prepared.append((row, "succeeded", value, value["patch_id"], value["location_issues"]))
                except (AppError, ValueError, TypeError, KeyError, AttributeError) as exc:
                    prepared.append((row, "failed", None, None,
                                     [{"code": getattr(exc, "code", "invalid_input"), "message": str(exc)}]))
            end = checkpoint + len(batch)
            def commit(db):
                for row, status, value, pid, issues in prepared:
                    if value:
                        # Unique constraint in this same write transaction is the final authority.
                        existing = db.execute("SELECT patch_id,row_digest FROM patches WHERE workspace_id=? AND collection_id=? AND external_patch_id=?",
                                              (wid, cid, row["external_patch_id"])).fetchone()
                        if existing:
                            status, pid = ("skipped" if existing["row_digest"] == value["row_digest"] else "conflict"), existing["patch_id"]
                        else:
                            self.catalog.insert_prepared(db, wid, cid, row["external_patch_id"], value)
                    db.execute("INSERT OR REPLACE INTO import_rows VALUES (?,?,?,?,?,?)",
                               (wid, iid, row["external_patch_id"], status, dumps(issues), pid))
                result = {"succeeded": 0, "skipped": 0, "conflict": 0, "failed": 0}
                for row in db.execute("SELECT status,COUNT(*) FROM import_rows WHERE workspace_id=? AND import_id=? GROUP BY status", (wid, iid)):
                    result[row[0]] = row[1]
                db.execute("UPDATE jobs SET checkpoint=?,result=? WHERE job_id=? AND run_id=?",
                           (end, dumps(result), jid, self.run_id))
                if self.before_commit:
                    self.before_commit(jid, end)
            self.db.write(commit)
            checkpoint = end
            if self.after_commit:
                self.after_commit(jid, end)
        self.db.write(lambda db: db.execute("UPDATE jobs SET state=CASE WHEN cancel_requested=1 THEN 'cancelled' ELSE 'succeeded' END WHERE job_id=?", (jid,)))


def csv_manifest(wid, body):
    kind = body.get("kind")
    if kind not in {"images", "coordinates"}:
        raise AppError("invalid_manifest", "CSV kind must be images or coordinates", 422)
    text = required_string(body, "csv").lstrip("﻿")
    rows = list(csv.DictReader(io.StringIO(text)))
    items = []
    for row in rows:
        item = {"external_patch_id": required_string(row, "external_patch_id")}
        if kind == "images":
            item["asset_ref"] = {"source_id": row.get("image_source_id"), "asset_id": row.get("image_asset_id"),
                                 "content_version": row.get("image_content_version")}
        has_location = kind == "coordinates" or any(row.get(k) for k in (
            "slide_source_id", "slide_id", "slide_content_version", "x0", "y0", "width0", "height0"))
        if has_location:
            location = {"slide_ref": {"source_id": row.get("slide_source_id"), "slide_id": row.get("slide_id"),
                                      "content_version": row.get("slide_content_version")}}
            try:
                raw = {k: float(row[col]) for k, col in [("x", "x0"), ("y", "y0"), ("width", "width0"), ("height", "height0")]}
                geometry, report = normalize_geometry(raw)
                location["geometry_l0"] = geometry
                item["input_provenance"] = {"raw_geometry": raw, "normalization_report": report}
            except (KeyError, ValueError, TypeError, AppError):
                location["geometry_l0"] = {k: row.get(col) for k, col in [("x", "x0"), ("y", "y0"), ("width", "width0"), ("height", "height0")]}
            if kind == "coordinates":
                item.update(location)
                try:
                    item["sampling"] = {"output_size_px": [int(row["output_width_px"]), int(row["output_height_px"])]}
                except (KeyError, ValueError, TypeError):
                    item["sampling"] = {"output_size_px": [row.get("output_width_px"), row.get("output_height_px")]}
            else:
                item["location"] = location
        items.append(item)
    return {"schema_version": "1.0", "workspace_id": wid, "kind": kind,
            "import_id": required_string(body, "import_id"), "collection_id": required_string(body, "collection_id"), "items": items}
