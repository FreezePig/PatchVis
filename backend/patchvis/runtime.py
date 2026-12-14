from __future__ import annotations

import asyncio
import uuid

import portalocker

from patchvis.application.catalog import Catalog
from patchvis.application.coordinates import CoordinateManager
from patchvis.application.directories import DirectoryWorkspaces
from patchvis.application.jobs import JobManager
from patchvis.application.snapshots import Snapshots
from patchvis.domain.errors import AppError
from patchvis.infrastructure.allowed_roots import AllowedRoots
from patchvis.infrastructure.cache import ImageCache
from patchvis.infrastructure.database import Database
from patchvis.infrastructure.executor import BoundedExecutor
from patchvis.infrastructure.imaging import ImageReader
from patchvis.infrastructure.image_loader import ImageLoader
from patchvis.infrastructure.resources import ResourceRegistry
from patchvis.infrastructure.servers import ServerRegistry


class Runtime:
    def __init__(self, settings):
        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.owner_lock = portalocker.Lock(str(settings.data_dir / "owner.lock"), mode="a+b", timeout=0,
                                          flags=portalocker.LOCK_EX | portalocker.LOCK_NB)
        try:
            self.owner_lock.acquire()
        except portalocker.LockException as exc:
            raise AppError("workspace_in_use", "Another API/worker already manages this workspace database", 409) from exc
        try:
            self.db = Database(settings.data_dir / "workspace.sqlite3")
            def identify(db):
                db.execute("INSERT OR IGNORE INTO settings VALUES ('service_id',?)", (f"service-{uuid.uuid4().hex}",))
                return db.execute("SELECT value FROM settings WHERE key='service_id'").fetchone()[0]
            self.service_id = self.db.write(identify)
            self.root_access = AllowedRoots(self.db, settings.directory_roots, root_file=settings.root_file)
            self.reader = ImageReader(capacity=8, tile_cache_bytes=settings.native_cache_bytes)
            self.cache = ImageCache(settings.data_dir / "cache", settings.cache_bytes, settings.encoded_memory_bytes,
                                    background_writes=True, disk_reserve=1024 ** 3)
            self.resources = ResourceRegistry(self.db, settings, self.reader, self.cache, root_access=self.root_access)
            self.catalog = Catalog(self.db, self.resources, self.service_id)
            self.snapshots = Snapshots(self.db, self.catalog, settings.data_dir)
            self.executor = BoundedExecutor(settings.interactive_slots, settings.interactive_waiting)
            self.image_io = BoundedExecutor(4, 128)
            self.image_disk = BoundedExecutor(2, 32)
            self.images = ImageLoader(self.resources, self.image_io, self.executor, disk=self.image_disk)
            self.servers = ServerRegistry(self.db)
            self.jobs = JobManager(self.db, self.catalog, settings.batch_size)
            self.directories = DirectoryWorkspaces(self.db, self.catalog, self.resources, settings, self.jobs)
            self.coordinates = CoordinateManager(self.db, self.catalog, self.resources, settings,
                                                 self.executor, self.images)
            self.jobs.start()
            self.directories.start()
        except BaseException:
            if hasattr(self, "db"):
                self.db.close()
            self.owner_lock.release()
            raise

    async def close(self):
        try:
            await asyncio.to_thread(self.directories.stop)
            await asyncio.to_thread(self.jobs.stop)
            # Cooperative cancellation must finish before image/executor shutdown.
            await self.coordinates.close()
            await self.servers.close()
            await self.images.close()
            await self.executor.close()
            await self.image_io.close()
            await self.image_disk.close()
            await asyncio.to_thread(self.cache.close)
            self.resources.close()
            self.reader.close()
        finally:
            try:
                self.db.close()
            finally:
                self.owner_lock.release()
