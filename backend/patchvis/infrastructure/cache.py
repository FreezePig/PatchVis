"""Bounded encoded-image caches with independent ETags and optional write-behind.

Memory hits never wait for a disk operation. A single bounded writer persists
rebuildable images atomically; clearing invalidates queued writes as well.
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import os
import shutil
import threading
from time import monotonic
import uuid
from pathlib import Path

from patchvis.infrastructure.database import dumps


def matches_etag(condition: str, etag: str | None) -> bool:
    candidates = [tag.strip().removeprefix("W/") for tag in condition.split(",")]
    return etag is not None and (etag in candidates or "*" in candidates)


class ImageCache:
    def __init__(self, directory: Path, max_bytes: int, memory_bytes: int = 32 * 1024 * 1024,
                 *, background_writes: bool = False, metadata_entries: int = 8192, disk_reserve: int = 0):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self.memory_limit = min(memory_bytes, max_bytes)
        if min(max_bytes, memory_bytes, metadata_entries, disk_reserve) < 0:
            raise ValueError("Cache capacities must be nonnegative")
        self._disk_reserve = disk_reserve
        self._next_space_check = 0.0
        self._writable_bytes = 0
        self.lock = threading.Lock()
        self._disk_lock = threading.Lock()
        self._memory: OrderedDict[str, bytes] = OrderedDict()
        self._memory_size = 0
        self._etags: OrderedDict[str, str] = OrderedDict()
        self._metadata_limit = metadata_entries
        existing = []
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.startswith(".") or not entry.is_file():
                    continue
                stat = entry.stat()
                existing.append((stat.st_mtime_ns, entry.name, stat.st_size))
        self._entries: OrderedDict[str, int] = OrderedDict(
            (name, size) for _, name, size in sorted(existing)
        )
        self._disk_size = sum(self._entries.values())
        self._evict_disk()
        self._condition = threading.Condition(self.lock)
        self._pending: OrderedDict[str, tuple[bytes, int]] = OrderedDict()
        self._pending_bytes = 0
        self._write_limit = min(max_bytes, 32 * 1024 * 1024)
        self._epoch = 0
        self._closing = False
        self.write_failures = 0
        self._writer = None
        if background_writes:
            self._writer = threading.Thread(target=self._write_loop, name="patchvis-cache", daemon=True)
            self._writer.start()

    @property
    def epoch(self) -> int:
        with self.lock:
            return self._epoch

    def key(self, identity) -> str:
        return hashlib.sha256(dumps(identity).encode()).hexdigest()

    def _forget_memory(self, key):
        previous = self._memory.pop(key, None)
        if previous is not None:
            self._memory_size -= len(previous)

    def _remember(self, key, data):
        self._forget_memory(key)
        if len(data) > self.memory_limit:
            return
        self._memory[key] = data
        self._memory_size += len(data)
        while self._memory_size > self.memory_limit:
            _, removed = self._memory.popitem(last=False)
            self._memory_size -= len(removed)

    def _remember_etag(self, key, etag):
        self._etags[key] = etag
        self._etags.move_to_end(key)
        while len(self._etags) > self._metadata_limit:
            self._etags.popitem(last=False)

    def etag(self, key: str) -> str | None:
        with self.lock:
            value = self._etags.get(key)
            if value is not None:
                self._etags.move_to_end(key)
            return value

    def _evict_disk(self):
        # Caller holds the disk lock (or is still constructing). Keep filesystem
        # work outside the memory lock: async response validation uses that lock.
        while True:
            with self.lock:
                if self._disk_size <= self.max_bytes or not self._entries:
                    return
                key, size = self._entries.popitem(last=False)
                self._disk_size -= size
                self._forget_memory(key)
            (self.directory / key).unlink(missing_ok=True)

    def peek(self, key: str) -> bytes | None:
        with self.lock:
            data = self._memory.get(key)
            if data is not None:
                self._memory.move_to_end(key)
                if key in self._entries:
                    self._entries.move_to_end(key)
            return data

    def get(self, key: str) -> bytes | None:
        data = self.peek(key)
        if data is not None:
            return data
        with self.lock:
            # The startup/runtime index is authoritative for this owned cache.
            # A definite miss must not wait behind an unrelated disk write.
            if key not in self._entries:
                return None
        with self._disk_lock:
            # Another lookup/writer may already have published the image.
            data = self.peek(key)
            if data is not None:
                return data
            try:
                data = (self.directory / key).read_bytes()
            except FileNotFoundError:
                with self.lock:
                    self._disk_size -= self._entries.pop(key, 0)
                return None
            etag = '"' + hashlib.sha256(data).hexdigest() + '"'
            with self.lock:
                if key not in self._entries:
                    self._entries[key] = len(data)
                    self._disk_size += len(data)
                self._entries.move_to_end(key)
                self._remember(key, data)
                self._remember_etag(key, etag)
            self._evict_disk()
            return data

    def _persist(self, key: str, data: bytes, epoch: int):
        with self._disk_lock:
            with self.lock:
                if epoch != self._epoch:
                    return
            # Check space off the request path. Do not shrink the LRU or discard
            # existing files just because another process temporarily needs disk.
            if self._disk_reserve:
                now = monotonic()
                if now >= self._next_space_check:
                    self._next_space_check = now + 1.0
                    try:
                        self._writable_bytes = shutil.disk_usage(self.directory).free - self._disk_reserve
                    except OSError:
                        self._writable_bytes = 0
                if self._writable_bytes < len(data):
                    return
                self._writable_bytes -= len(data)
            temp = self.directory / f".{key}.{uuid.uuid4().hex}.tmp"
            try:
                temp.write_bytes(data)
                os.replace(temp, self.directory / key)
                with self.lock:
                    self._disk_size -= self._entries.pop(key, 0)
                    self._entries[key] = len(data)
                    self._disk_size += len(data)
                self._evict_disk()
            finally:
                temp.unlink(missing_ok=True)

    def put(self, key: str, data: bytes, *, expected_epoch: int | None = None):
        etag = '"' + hashlib.sha256(data).hexdigest() + '"'
        with self._condition:
            if expected_epoch is not None and expected_epoch != self._epoch:
                return
            # Publish before waking image-flight waiters or scheduling disk IO.
            self._remember_etag(key, etag)
            if len(data) > self.max_bytes:
                return
            self._remember(key, data)
            epoch = self._epoch
            if self._writer is not None:
                if self._closing:
                    return
                previous = self._pending.pop(key, None)
                if previous is not None:
                    self._pending_bytes -= len(previous[0])
                if len(self._pending) < 64 and self._pending_bytes + len(data) <= self._write_limit:
                    self._pending[key] = (data, epoch)
                    self._pending_bytes += len(data)
                    self._condition.notify()
                return
        self._persist(key, data, epoch)

    def _write_loop(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._pending or self._closing)
                if not self._pending:
                    return
                key, (data, epoch) = self._pending.popitem(last=False)
                self._pending_bytes -= len(data)
            try:
                self._persist(key, data, epoch)
            except OSError:
                # Disk caching is best effort. The published image stays usable.
                with self.lock:
                    self.write_failures += 1

    def clear(self):
        with self._disk_lock:
            with self._condition:
                self._epoch += 1
                self._pending.clear()
                self._pending_bytes = 0
                self._entries.clear()
                self._memory.clear()
                self._etags.clear()
                self._disk_size = self._memory_size = 0
            # Old writes are fenced before deletion. Fresh memory publication is
            # allowed; its disk writer waits until this disk lock is released.
            for path in self.directory.iterdir():
                if path.is_file():
                    path.unlink(missing_ok=True)

    def close(self):
        with self._condition:
            self._closing = True
            self._condition.notify_all()
        if self._writer is not None:
            self._writer.join()
