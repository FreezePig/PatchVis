"""Read and atomically replace the operator's JSON directory policy file."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile


@dataclass(frozen=True)
class FileRootPolicy:
    path: Path
    roots: tuple[Path, ...]
    revision: int
    fingerprint: str


class RootConfigChanged(ValueError):
    pass


def _payload(path):
    with path.open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("Directory configuration exceeds 1 MiB")
    return data


def read_root_config(path: Path) -> FileRootPolicy:
    try:
        path = path.resolve(strict=True)
        data = _payload(path)
        value = json.loads(data.decode("utf-8-sig"))
        if not isinstance(value, dict) or set(value) - {"allowed_roots", "revision"}:
            raise ValueError("Expected allowed_roots and optional revision")
        roots, revision = value.get("allowed_roots"), value.get("revision", 0)
        if not isinstance(roots, list) or len(roots) > 64 or type(revision) is not int or revision < 0:
            raise ValueError("allowed_roots must be a list (at most 64), revision a nonnegative integer")
        if any(not isinstance(p, str) or not p.strip() or len(p) > 4096 or "\0" in p
               or not Path(p).is_absolute() or ".." in Path(p).parts for p in roots):
            raise ValueError("allowed_roots must contain absolute directory paths without '..'")
        # Stored names must not automatically follow a root replaced by a link.
        return FileRootPolicy(path, tuple(dict.fromkeys(Path(p) for p in roots)), revision,
                              hashlib.sha256(data).hexdigest())
    except (OSError, ValueError, RuntimeError) as exc:
        raise ValueError(f"Cannot load directory configuration {path}: {exc}") from exc


def write_root_config(current: FileRootPolicy, roots: tuple[Path, ...], revision: int) -> FileRootPolicy:
    data = (json.dumps({"allowed_roots": [str(p) for p in roots], "revision": revision},
                       ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if hashlib.sha256(_payload(current.path)).hexdigest() != current.fingerprint:
        raise RootConfigChanged("Configuration file changed outside this service; reload it by restarting")
    mode = stat.S_IMODE(current.path.stat().st_mode)
    descriptor, name = tempfile.mkstemp(prefix=".allowed-roots-", suffix=".tmp", dir=current.path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        if hashlib.sha256(_payload(current.path)).hexdigest() != current.fingerprint:
            raise RootConfigChanged("Configuration file changed outside this service; reload it by restarting")
        os.replace(temporary, current.path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass  # Cleanup must not hide a failed write or an already committed replacement.
    return FileRootPolicy(current.path, roots, revision, hashlib.sha256(data).hexdigest())
