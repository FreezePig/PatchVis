"""Allowed-root directory intake and bounded, nonrecursive WSI registration.

Coordinate discovery is explicit through CoordinateManager. patchvis.json is
never sent through the legacy manifest/job importer by this workflow.
"""
from __future__ import annotations

import os
from pathlib import Path
import threading

from patchvis.application.inputs import input_kind, input_path, pick_inputs, select_inputs
from patchvis.domain.errors import AppError
from patchvis.infrastructure.database import dumps, loads
from patchvis.infrastructure.imaging import SLIDE_EXTENSIONS
from patchvis.infrastructure.resources import new_id

DIRECTORY_SOURCE = "workspace-directory"
ACTIVE = {"queued", "running"}
HIDDEN_DIRECTORIES = {"node_modules", "__pycache__", "venv", "env", "$recycle.bin", "system volume information"}


def hidden_directory(name):
    return name.startswith(".") or name.casefold() in HIDDEN_DIRECTORIES


def idle_scan():
    return {"job_id": None, "state": "idle", "processed": 0, "registered": 0,
            "failed": 0, "total": 0, "errors": []}


class DirectoryWorkspaces:
    def __init__(self, db, catalog, resources, settings, jobs):
        self.db, self.catalog, self.resources, self.settings = db, catalog, resources, settings
        self.jobs = jobs
        self.wake, self.stopping = threading.Event(), threading.Event()
        self.thread = None
        self._picker = threading.Lock()

    def directory(self, raw):
        if not isinstance(raw, str) or not raw.strip():
            raise AppError("invalid_input", "directory must be a nonempty absolute path", 422)
        try:
            absolute = Path(raw).is_absolute()
        except (ValueError, OSError) as exc:
            raise AppError("invalid_input", "Invalid directory path", 422) from exc
        if not absolute:
            raise AppError("invalid_input", "directory must be an absolute path", 422)
        root = self.resources.allowed_root(raw)
        if not any(root.is_relative_to(parent) for parent in self.resources.root_access.snapshot.roots):
            raise AppError("root_not_allowed", "Directory must be inside a configured allowed data root", 403)
        return root

    def browse(self, path=None, *, inputs=False):
        roots = []
        for configured in self.resources.root_access.snapshot.roots:
            try:
                root = self.directory(str(configured))
            except AppError:
                continue
            roots.append({"name": root.name or str(root), "path": str(root)})
        result = {"path": None, "parent": None, "roots": roots, "directories": []}
        if inputs:
            result["files"] = []
        if path is None:
            return result
        root = input_path(path, self.resources.root_access.snapshot.roots) if inputs else self.directory(path)
        parent = root.parent
        result.update(path=str(root), parent=str(parent) if parent != root and any(
            parent.is_relative_to(allowed) for allowed in self.resources.root_access.snapshot.roots) else None)
        try:
            with os.scandir(root) as entries:
                for index, entry in enumerate(entries):
                    if index >= self.settings.discovery_entries:
                        raise AppError("directory_limit", "Directory contains too many entries to browse", 422)
                    if hidden_directory(entry.name):
                        continue
                    try:
                        if inputs and entry.is_file(follow_symlinks=False):
                            child = Path(entry.path)
                            kind = input_kind(child)
                            if kind:
                                result["files"].append({"name": entry.name, "path": str(child), "kind": kind})
                            continue
                        if not entry.is_dir():
                            continue
                        child = self.directory(entry.path)
                        if inputs and child != Path(entry.path):
                            continue
                    except (AppError, OSError):
                        continue
                    result["directories"].append({"name": entry.name, "path": str(child)})
        except OSError as exc:
            raise AppError("resource_unavailable", "Directory cannot be listed", 403) from exc
        for items in (result["directories"], result.get("files", [])):
            items.sort(key=lambda item: (item["name"].casefold(), item["path"]))
        return result

    @staticmethod
    def _name(name):
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise AppError("invalid_input", "Workspace name must contain 1..200 characters", 422)
        return name.strip()

    def _queue(self, db, wid):
        old = db.execute("SELECT state,record FROM directory_scans WHERE workspace_id=?", (wid,)).fetchone()
        if old and old["state"] in ACTIVE:
            return loads(old["record"])
        count = db.execute("SELECT count(*) FROM directory_scans WHERE state IN ('queued','running')").fetchone()[0]
        if count >= self.settings.discovery_waiting:
            raise AppError("busy_retryable", "Directory discovery queue is full; retry later", 429, True)
        scan = {**idle_scan(), "job_id": new_id("discovery"), "state": "queued", "total": None}
        db.execute("INSERT OR REPLACE INTO directory_scans VALUES (?,?,?)", (wid, "queued", dumps(scan)))
        return scan

    def _insert(self, db, name, root):
        wid = new_id("workspace")
        source = {"source_id": DIRECTORY_SOURCE, "name": root.name or str(root),
                  "kind": "filesystem", "root_alias": root.name}
        db.execute("INSERT INTO workspaces VALUES (?,?,?,'ready',NULL)", (wid, name, self.catalog.service_id))
        db.execute("INSERT INTO sources VALUES (?,?,?,?)",
                   (wid, DIRECTORY_SOURCE, dumps(source), dumps({"root_path": str(root)})))
        return wid, source

    def create(self, name, raw):
        name, root = self._name(name), self.directory(raw)
        def save(db):
            wid, source = self._insert(db, name, root)
            return wid, source, self._queue(db, wid)
        wid, source, scan = self.db.write(save)
        self.wake.set()
        return {"workspace": self.catalog.workspace(wid), "source": {**source, "connected": True}, "discovery": scan}

    def open(self, **body):
        selection = select_inputs(self.resources.root_access.snapshot.roots, self.settings.discovery_files, **body)
        return self._open(selection)

    def pick(self, kind):
        if not self._picker.acquire(blocking=False):
            raise AppError("busy_retryable", "A native dialog is already open", 409, True)
        try:
            selection = pick_inputs(kind, self.resources.root_access, self.settings.discovery_files)
            return self._open(selection) if selection else None
        finally:
            self._picker.release()

    def _open(self, selection):
        root = selection.root
        def save(db):
            # BEGIN IMMEDIATE serializes lookup and insert, including concurrent
            # first opens. Only compare stored canonical paths under this lock.
            if not any(root.is_relative_to(parent) for parent in self.resources.root_access.snapshot.roots):
                raise AppError("root_not_allowed", "Directory is no longer allowed", 403)
            rows = db.execute(self.catalog._workspace_select() + " WHERE w.state='ready' ORDER BY w.rowid")
            wid = next((r["workspace_id"] for r in rows if r["directory"] and Path(r["directory"]) == root), None)
            if wid is None:
                wid, _ = self._insert(db, (root.name or str(root))[:200], root)
            if selection.wsi is None:
                self._queue(db, wid)
            return wid

        wid = self.db.write(save)
        if selection.wsi is None:
            self.wake.set()
        return {"workspace": self.catalog.workspace(wid), "wsi": selection.wsi, "h5": selection.h5}

    def get(self, wid):
        self.catalog.workspace(wid)
        row = self.db.read(lambda db: db.execute("SELECT record FROM directory_scans WHERE workspace_id=?", (wid,)).fetchone())
        return loads(row[0]) if row else idle_scan()

    def rescan(self, wid):
        workspace = self.catalog.workspace(wid)
        if not workspace.get("directory_source_id") or not workspace.get("directory"):
            raise AppError("directory_workspace_required", "Workspace has no connected directory source", 422)
        self.directory(workspace["directory"])
        scan = self.db.write(lambda db: self._queue(db, wid))
        self.wake.set()
        return scan

    def start(self):
        self._interrupt()
        self.thread = threading.Thread(target=self._loop, name="patchvis-directory-worker", daemon=True)
        self.thread.start()

    def _interrupt(self):
        def save(db):
            for row in db.execute("SELECT workspace_id,record FROM directory_scans WHERE state IN ('queued','running')").fetchall():
                scan = loads(row["record"])
                scan.update(state="interrupted")
                scan.pop("current_file", None)
                db.execute("UPDATE directory_scans SET state=?,record=? WHERE workspace_id=?",
                           ("interrupted", dumps(scan), row["workspace_id"]))
        self.db.write(save)

    def stop(self):
        self.stopping.set()
        self.wake.set()
        if self.thread:
            self.thread.join()
        self._interrupt()

    def _save(self, wid, scan):
        self.db.write(lambda db: db.execute("UPDATE directory_scans SET state=?,record=? WHERE workspace_id=?",
                                           (scan["state"], dumps(scan), wid)))

    def _loop(self):
        while not self.stopping.is_set():
            row = self.db.read(lambda db: db.execute(
                "SELECT workspace_id,record FROM directory_scans WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone())
            if row is None:
                self.wake.wait(0.25)
                self.wake.clear()
                continue
            wid, scan = row["workspace_id"], loads(row["record"])
            scan["state"] = "running"
            self._save(wid, scan)
            try:
                self._run(wid, scan)
            except Exception as exc:
                scan["state"] = "failed"
                self._error(scan, "", exc.code if isinstance(exc, AppError) else "discovery_failed",
                            str(exc) if isinstance(exc, AppError) else "Directory discovery could not complete")
                scan.pop("current_file", None)
                self._save(wid, scan)

    @staticmethod
    def _error(scan, locator, code, message):
        scan["errors"].append({"relative_locator": locator, "code": code, "message": message})

    def _candidates(self, root, scan):
        candidates, truncated = [], False
        try:
            with os.scandir(root) as entries:
                for index, entry in enumerate(entries):
                    if self.stopping.is_set():
                        break
                    if index >= self.settings.discovery_entries:
                        self._error(scan, "", "discovery_limit", "Filesystem entry limit exceeded")
                        truncated = True
                        break
                    if hidden_directory(entry.name):
                        continue
                    try:
                        # Inspect directory boundaries even though discovery never descends.
                        if entry.is_dir():
                            self.resources.safe_path(str(root), entry.name)
                            continue
                        if Path(entry.name).suffix.lower() not in SLIDE_EXTENSIONS or not entry.is_file():
                            continue
                        if len(candidates) >= self.settings.discovery_files:
                            self._error(scan, entry.name, "discovery_limit", "Slide discovery file limit exceeded")
                            truncated = True
                            break
                        candidates.append(entry.name)
                    except (AppError, OSError) as exc:
                        self._error(scan, entry.name, exc.code if isinstance(exc, AppError) else "directory_unavailable", str(exc))
        except OSError as exc:
            raise AppError("resource_unavailable", "Directory cannot be listed", 403) from exc
        return sorted(candidates), truncated

    def _run(self, wid, scan):
        workspace = self.catalog.workspace(wid)
        root = self.directory(workspace.get("directory"))
        candidates, truncated = self._candidates(root, scan)
        scan["total"] = None if truncated or self.stopping.is_set() else len(candidates)
        self._save(wid, scan)
        for locator in candidates:
            if self.stopping.is_set():
                break
            scan["current_file"] = locator
            self._save(wid, scan)
            try:
                self.resources.register(wid, DIRECTORY_SOURCE, "slide", locator)
                scan["registered"] += 1
            except Exception as exc:
                scan["failed"] += 1
                self._error(scan, locator, exc.code if isinstance(exc, AppError) else "image_unreadable",
                            str(exc) if isinstance(exc, AppError) else "Slide metadata could not be read")
            scan["processed"] += 1
            self._save(wid, scan)
        scan["state"] = "interrupted" if self.stopping.is_set() else "failed" if truncated else "completed"
        scan.pop("current_file", None)
        self._save(wid, scan)
