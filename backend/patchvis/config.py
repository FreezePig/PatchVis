from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from patchvis.root_config import FileRootPolicy, read_root_config


_MIB = 1024 ** 2
_CACHE_MIB = {"economy": (128, 32), "balanced": (512, 96), "performance": (1024, 192)}


def _cgroup_available(available: int, root: Path, membership: str) -> int:
    """Cap host availability by the remaining v1/v2 quota, including parent limits."""
    for line in membership.splitlines():
        hierarchy, controllers, path = line.split(":", 2)
        if hierarchy == "0" and not controllers:
            base, limit, usage = root, "memory.max", "memory.current"
        elif "memory" in controllers.split(","):
            base, limit, usage = root / "memory", "memory.limit_in_bytes", "memory.usage_in_bytes"
        else:
            continue
        # Container namespaces may expose the effective group at the mount root.
        group = base
        for part in ["", *Path(path.lstrip("/")).parts]:
            if part == "..":
                break
            group /= part
            try:
                maximum = (group / limit).read_text().strip()
            except FileNotFoundError:
                continue
            if maximum != "max":
                available = min(available, int(maximum) - int((group / usage).read_text()))
    return max(available, 0)


def _available_memory() -> int:
    try:
        import psutil  # Included by bootstrap; optional for minimal installations.
        available = psutil.virtual_memory().available
        if sys.platform == "linux":
            available = _cgroup_available(available, Path("/sys/fs/cgroup"), Path("/proc/self/cgroup").read_text())
        return available
    except (ImportError, OSError, ValueError, RuntimeError):
        return 0


def _image_budget() -> tuple[int, int]:
    mode = os.getenv("PATCHVIS_CACHE_MODE", "auto")
    if mode == "auto":
        gib = _available_memory() // 1024 ** 3
        mode = "performance" if gib >= 10 else "balanced" if gib >= 4 else "economy"
    if mode not in _CACHE_MIB:
        raise ValueError("PATCHVIS_CACHE_MODE must be auto, economy, balanced or performance")
    native, encoded = _CACHE_MIB[mode]
    return native * _MIB, encoded * _MIB


def _disk_cache_bytes() -> int:
    value = os.getenv("PATCHVIS_DISK_CACHE_MIB", "5120")
    if not value.isascii() or not value.isdecimal() or len(value) > 5 or not 1 <= int(value) <= 10240:
        raise ValueError("PATCHVIS_DISK_CACHE_MIB must be an integer from 1 to 10240")
    return int(value) * _MIB


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("PATCHVIS_DATA_DIR", ".patchvis")).resolve())
    allowed_roots: tuple[Path, ...] | None = None
    config_file: Path | None = field(default_factory=lambda: Path(os.environ["PATCHVIS_CONFIG"])
                                    if os.getenv("PATCHVIS_CONFIG") else None)
    root_file: FileRootPolicy | None = field(init=False, default=None, repr=False)
    api_token: str | None = field(default_factory=lambda: os.getenv("PATCHVIS_API_TOKEN"))
    admin_token: str | None = field(default_factory=lambda: os.getenv("PATCHVIS_ADMIN_TOKEN"), repr=False)
    service_name: str = field(default_factory=lambda: os.getenv("PATCHVIS_SERVICE_NAME", "PatchVis"))
    directory_roots: tuple[Path, ...] = field(init=False)
    native_picker: bool = field(init=False, default=False)
    discovery_files: int = 5000
    discovery_entries: int = 100_000
    discovery_depth: int = 64
    discovery_waiting: int = 32
    interactive_slots: int = field(default_factory=lambda: int(os.getenv("PATCHVIS_READ_SLOTS", "4")))
    interactive_waiting: int = field(default_factory=lambda: int(os.getenv("PATCHVIS_READ_WAITING", "16")))
    native_cache_bytes: int | None = None
    encoded_memory_bytes: int | None = None
    batch_size: int = 100
    cache_bytes: int = field(default_factory=_disk_cache_bytes)
    upload_bytes: int = 512 * 1024 * 1024
    frontend_dist: Path = field(default_factory=lambda: Path(__file__).resolve().parents[2] / "frontend" / "dist")

    def __post_init__(self):
        self.data_dir = self.data_dir.resolve()
        if self.config_file is not None:
            if self.allowed_roots is not None:
                raise ValueError("Use a configuration file or explicit allowed_roots, not both")
            self.root_file = read_root_config(Path(self.config_file))
            self.config_file = self.root_file.path
            self.directory_roots = self.root_file.roots
        else:
            roots = self.allowed_roots
            if roots is None:
                configured = json.loads(os.getenv("PATCHVIS_ALLOWED_ROOTS", "[]"))
                if not isinstance(configured, list) or any(not isinstance(p, str) for p in configured):
                    raise ValueError("PATCHVIS_ALLOWED_ROOTS must be a JSON array of paths")
                roots = tuple(Path(p) for p in configured) or (Path.cwd(),)
            self.directory_roots = tuple(dict.fromkeys(Path(p).resolve() for p in roots))
        # Internal uploads remain readable but are not extra browsing grants.
        self.allowed_roots = tuple(dict.fromkeys((*self.directory_roots, self.data_dir)))
        if self.admin_token is not None and not isinstance(self.admin_token, str):
            raise ValueError("admin_token must be a string or None")
        if self.admin_token and self.admin_token == self.api_token:
            raise ValueError("PATCHVIS_ADMIN_TOKEN must differ from PATCHVIS_API_TOKEN")
        if not isinstance(self.service_name, str) or not self.service_name.strip():
            raise ValueError("service_name must be nonempty")
        self.service_name = self.service_name.strip()
        if min(self.discovery_files, self.discovery_entries, self.discovery_depth, self.discovery_waiting) < 1:
            raise ValueError("Directory discovery limits must be positive")
        if not 1 <= self.interactive_slots <= 32 or not 0 <= self.interactive_waiting <= 128:
            raise ValueError("Read slots must be 1..32, waiting capacity 0..128")
        if self.native_cache_bytes is None or self.encoded_memory_bytes is None:
            native, encoded = _image_budget()
            if self.native_cache_bytes is None:
                self.native_cache_bytes = native
            if self.encoded_memory_bytes is None:
                self.encoded_memory_bytes = encoded
        if min(self.native_cache_bytes, self.encoded_memory_bytes, self.cache_bytes) < 0:
            raise ValueError("Image cache capacities must be nonnegative")
        if not 1 <= self.batch_size <= 100:
            raise ValueError("batch_size must be between 1 and 100")
