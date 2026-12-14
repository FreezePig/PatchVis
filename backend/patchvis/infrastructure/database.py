"""Short, retryable SQLite transactions; no image or network IO under write locks."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Callable, TypeVar

from patchvis.domain.errors import AppError

T = TypeVar("T")


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def loads(value: str | None, default=None):
    return json.loads(value) if value is not None else default


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workspaces (
 workspace_id TEXT PRIMARY KEY, name TEXT NOT NULL, owner_service_id TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'ready', original_workspace_id TEXT);
CREATE TABLE IF NOT EXISTS sources (
 workspace_id TEXT NOT NULL REFERENCES workspaces, source_id TEXT NOT NULL,
 description TEXT NOT NULL, config TEXT NOT NULL, PRIMARY KEY(workspace_id,source_id));
CREATE TABLE IF NOT EXISTS resources (
 workspace_id TEXT NOT NULL, source_id TEXT NOT NULL, kind TEXT NOT NULL,
 resource_id TEXT NOT NULL, content_version TEXT NOT NULL, relative_locator TEXT NOT NULL,
 record TEXT NOT NULL, PRIMARY KEY(workspace_id,source_id,kind,resource_id,content_version),
 FOREIGN KEY(workspace_id,source_id) REFERENCES sources(workspace_id,source_id));
CREATE INDEX IF NOT EXISTS resource_locator ON resources(workspace_id,source_id,kind,relative_locator);
CREATE TABLE IF NOT EXISTS filesystem_identities (
 workspace_id TEXT NOT NULL, source_id TEXT NOT NULL, kind TEXT NOT NULL, resource_id TEXT NOT NULL,
 path_key TEXT NOT NULL, PRIMARY KEY(workspace_id,source_id,kind,resource_id));
CREATE INDEX IF NOT EXISTS physical_resource ON filesystem_identities(path_key,kind);
CREATE TABLE IF NOT EXISTS collections (
 workspace_id TEXT NOT NULL REFERENCES workspaces, collection_id TEXT NOT NULL, name TEXT NOT NULL,
 PRIMARY KEY(workspace_id,collection_id));
CREATE TABLE IF NOT EXISTS patches (
 workspace_id TEXT NOT NULL, patch_id TEXT NOT NULL, collection_id TEXT NOT NULL,
 external_patch_id TEXT NOT NULL, row_digest TEXT NOT NULL,
 current_pixel_version INTEGER NOT NULL, current_binding TEXT,
 input_provenance TEXT NOT NULL, metadata TEXT NOT NULL,
 location_status TEXT NOT NULL, location_issues TEXT NOT NULL,
 PRIMARY KEY(workspace_id,patch_id), UNIQUE(workspace_id,collection_id,external_patch_id),
 FOREIGN KEY(workspace_id,collection_id) REFERENCES collections(workspace_id,collection_id));
CREATE INDEX IF NOT EXISTS patch_page ON patches(workspace_id,collection_id,external_patch_id,patch_id);
CREATE TABLE IF NOT EXISTS pixels (
 workspace_id TEXT NOT NULL, patch_id TEXT NOT NULL, pixel_version INTEGER NOT NULL,
 record TEXT NOT NULL, PRIMARY KEY(workspace_id,patch_id,pixel_version),
 FOREIGN KEY(workspace_id,patch_id) REFERENCES patches(workspace_id,patch_id));
CREATE TABLE IF NOT EXISTS bindings (
 workspace_id TEXT NOT NULL, binding_id TEXT NOT NULL, revision INTEGER NOT NULL,
 patch_id TEXT NOT NULL, record TEXT NOT NULL,
 PRIMARY KEY(workspace_id,binding_id,revision),
 FOREIGN KEY(workspace_id,patch_id) REFERENCES patches(workspace_id,patch_id));
CREATE TABLE IF NOT EXISTS import_operations (
 workspace_id TEXT NOT NULL REFERENCES workspaces, import_id TEXT NOT NULL, digest TEXT NOT NULL,
 manifest TEXT NOT NULL, PRIMARY KEY(workspace_id,import_id));
CREATE TABLE IF NOT EXISTS original_inputs (
 workspace_id TEXT NOT NULL REFERENCES workspaces, import_id TEXT NOT NULL, manifest TEXT NOT NULL,
 PRIMARY KEY(workspace_id,import_id));
CREATE TABLE IF NOT EXISTS jobs (
 job_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, import_id TEXT NOT NULL,
 state TEXT NOT NULL, run_id TEXT, checkpoint INTEGER NOT NULL DEFAULT 0,
 total INTEGER NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0,
 result TEXT NOT NULL, error TEXT,
 UNIQUE(workspace_id,import_id),
 FOREIGN KEY(workspace_id,import_id) REFERENCES import_operations(workspace_id,import_id));
CREATE TABLE IF NOT EXISTS import_rows (
 workspace_id TEXT NOT NULL, import_id TEXT NOT NULL, external_patch_id TEXT NOT NULL,
 status TEXT NOT NULL, issues TEXT NOT NULL, patch_id TEXT,
 PRIMARY KEY(workspace_id,import_id,external_patch_id),
 FOREIGN KEY(workspace_id,import_id) REFERENCES import_operations(workspace_id,import_id));
CREATE TABLE IF NOT EXISTS view_states (
 workspace_id TEXT PRIMARY KEY REFERENCES workspaces, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS directory_scans (
 workspace_id TEXT PRIMARY KEY REFERENCES workspaces, state TEXT NOT NULL, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS servers (
 server_id TEXT PRIMARY KEY, name TEXT NOT NULL, endpoint TEXT NOT NULL UNIQUE,
 token TEXT NOT NULL, service_id TEXT NOT NULL UNIQUE, verified INTEGER NOT NULL DEFAULT 0);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lookup_lock = threading.Lock()
        self._reader: sqlite3.Connection | None = None
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=3, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=3000")
        return db

    def lookup(self, sql: str, params: tuple) -> sqlite3.Row | None:
        """Single-row lookups on the tile path. Never hold the lock for file or network IO."""
        with self._lookup_lock:
            if self._reader is None:
                reader = sqlite3.connect(self.path, timeout=3, isolation_level=None, check_same_thread=False)
                reader.row_factory = sqlite3.Row
                reader.execute("PRAGMA query_only=ON")
                self._reader = reader
            # Closing the cursor ends this statement's read snapshot before
            # another thread reuses the connection, even on a failed fetch.
            with closing(self._reader.execute(sql, params)) as cursor:
                return cursor.fetchone()

    def close(self) -> None:
        with self._lookup_lock:
            if self._reader is not None:
                self._reader.close()
                self._reader = None

    def read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        db = self.connect()
        try:
            db.execute("BEGIN")
            result = fn(db)
            db.commit()
            return result
        finally:
            db.close()

    def write(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        for attempt in range(3):
            db = self.connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                result = fn(db)
                db.commit()
                return result
            except sqlite3.OperationalError as exc:
                db.rollback()
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                if attempt == 2:
                    raise AppError("busy_retryable", "Database busy; retry the operation", 503, True) from exc
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()
        raise AssertionError("unreachable")
