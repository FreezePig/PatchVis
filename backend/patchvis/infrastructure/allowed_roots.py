"""Service-owned directory grants with durable updates and lock-free snapshots."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import threading

from patchvis.domain.errors import AppError
from patchvis.infrastructure.database import dumps, loads
from patchvis.root_config import write_root_config

_KEY = "directory_roots_v1"


@dataclass(frozen=True)
class RootPolicy:
    roots: tuple[Path, ...]
    revision: int
    source: str


class AllowedRoots:
    def __init__(self, db, startup_roots, *, root_file=None):
        self.db = db
        self._lock = threading.Lock()
        self._root_file = root_file
        if root_file is not None:
            self._policy = RootPolicy(root_file.roots, root_file.revision, "file")
            return
        saved = db.read(lambda connection: connection.execute(
            "SELECT value FROM settings WHERE key=?", (_KEY,)).fetchone())
        if saved is None:
            self._policy = RootPolicy(tuple(startup_roots), 0, "startup")
        else:
            value = loads(saved[0])
            if (not isinstance(value, dict) or type(value.get("revision")) is not int
                    or value["revision"] < 1 or not isinstance(value.get("roots"), list)
                    or len(value["roots"]) > 64
                    or any(not isinstance(p, str) or not p or not Path(p).is_absolute() for p in value["roots"])):
                raise ValueError("Invalid saved directory roots; refusing to fall back to broader startup grants")
            # Keep the saved canonical names. Resolving them again at startup
            # could silently authorize a replacement symlink's new target.
            self._policy = RootPolicy(tuple(Path(p) for p in value["roots"]), value["revision"], "saved")

    @property
    def snapshot(self):
        return self._policy

    def describe(self):
        policy = self.snapshot
        return {"roots": [str(p) for p in policy.roots], "revision": policy.revision, "source": policy.source}

    @staticmethod
    def _validate(raw):
        try:
            path = Path(raw)
            if not raw.strip() or not path.is_absolute():
                raise AppError("invalid_input", "Allowed roots must be nonempty absolute directory paths", 422)
            path = path.resolve(strict=True)
            if not path.is_dir():
                raise AppError("invalid_directory", "Allowed root must be a directory", 422)
            # Check traversal/listing permissions without enumerating its content.
            with os.scandir(path):
                pass
            return path
        except PermissionError as exc:
            raise AppError("directory_not_readable", "Allowed directory is not readable by this backend", 403) from exc
        except FileNotFoundError as exc:
            raise AppError("resource_unavailable", "Allowed directory does not exist", 404) from exc
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            raise AppError("invalid_input", "Invalid allowed directory path", 422) from exc

    def grant_session(self, root, expected):
        """Add only the directory confirmed on this desktop. Never update settings."""
        with self._lock:
            if self.snapshot is not expected or expected.source not in {"startup", "session"}:
                raise AppError("allowed_roots_conflict", "Directory policy changed. Select the files again.", 409)
            if len(expected.roots) >= 64:
                raise AppError("directory_limit", "Too many allowed directories in this session", 422)
            self._policy = RootPolicy((*expected.roots, root), expected.revision + 1, "session")

    def replace(self, roots, expected_revision):
        # Filesystem validation can be slow; readers never acquire this lock.
        normalized = tuple(dict.fromkeys(self._validate(raw) for raw in roots))
        with self._lock:
            current = self.snapshot
            if expected_revision != current.revision:
                raise AppError("allowed_roots_conflict", "Allowed roots changed; fetch the current revision and retry", 409)
            updated = RootPolicy(normalized, current.revision + 1,
                                 "file" if self._root_file is not None else "saved")
            if self._root_file is not None:
                try:
                    self._root_file = write_root_config(self._root_file, normalized, updated.revision)
                except ValueError as exc:
                    raise AppError("allowed_roots_file_changed", str(exc), 409) from exc
                except OSError as exc:
                    raise AppError("configuration_write_failed", "Could not write the directory configuration file", 503) from exc
            else:
                value = dumps({"roots": [str(p) for p in updated.roots], "revision": updated.revision})
                self.db.write(lambda connection: connection.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?,?)", (_KEY, value)))
            # Publish one immutable snapshot only after persistent storage succeeds.
            self._policy = updated
            return self.describe()
