"""Async image admission: validate/cache/wait outside native generation slots."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib

from patchvis.domain.errors import AppError
from patchvis.infrastructure.cache import matches_etag


@dataclass(frozen=True)
class EncodedResponse:
    data: bytes | None
    etag: str


class ImageLoader:
    def __init__(self, resources, io, generation, capacity=128, *, disk=None):
        self.resources = resources
        self.cache = resources.cache
        self.io = io
        self.generation = generation
        self.disk = disk or io
        self.capacity = capacity
        self.active = 0
        self._tasks: set[asyncio.Task] = set()
        self._closing = False

    async def _produce(self, request, flight):
        try:
            await self.generation.run_scheduled(self.resources.produce_image, request, flight,
                memory_only=True, priority=request.priority, on_start=lambda: self.resources.start_image(flight))
        except asyncio.CancelledError:
            # Last-waiter cancellation is allowed only before on_start. A native
            # producer otherwise runs to completion and still fills the cache.
            if not flight.started:
                flight.future.cancel()
            raise
        except Exception as exc:
            # Includes failed admission before a blocking producer was submitted.
            self.resources.fail_image(request, flight, exc)

    @staticmethod
    def _observe(future):
        if not future.cancelled():
            future.exception()

    def _response(self, key, data, condition):
        etag = self.cache.etag(key)
        if etag is None:
            # Metadata may have been explicitly disabled or independently evicted.
            etag = '"' + hashlib.sha256(data).hexdigest() + '"'
        return EncodedResponse(None if matches_etag(condition, etag) else data, etag)

    async def read(self, wid, kind, ref, operation, *, if_none_match="", **options):
        if self._closing:
            raise AppError("executor_closed", "Image loader is closing", 503)
        if self.active >= self.capacity:
            raise AppError("busy_retryable", "Image request capacity is full; retry later", 429, True)
        self.active += 1
        try:
            request = await self.io.run(self.resources.prepare_image, wid, kind, ref, operation, **options)
            etag = self.cache.etag(request.key)
            if matches_etag(if_none_match, etag):
                # prepare_image validated workspace resource, parameters and
                # current source/version, even if the body has been evicted.
                return EncodedResponse(None, etag)
            data = self.cache.peek(request.key)
            if data is None:
                data = await self.disk.run(self.cache.get, request.key)
            if data is not None:
                await self.io.run(self.resources.guard, wid, kind, ref)
                return self._response(request.key, data, if_none_match)
            flight, owner = self.resources.claim_image(request)
            if owner:
                flight.task = asyncio.create_task(self._produce(request, flight))
                self._tasks.add(flight.task)
                flight.task.add_done_callback(self._tasks.discard)
                flight.task.add_done_callback(self._observe)
            # A sync batch producer may own the same flight. Waiting on its
            # concurrent Future consumes no native slot or IO worker thread.
            shared = asyncio.wrap_future(flight.future)
            shared.add_done_callback(self._observe)
            try:
                data = await asyncio.shield(shared)
            finally:
                self.resources.release_image(request, flight)
            # Each remaining viewer checks its own access and resource version.
            if not owner:
                await self.io.run(self.resources.guard, wid, kind, ref)
            return self._response(request.key, data, if_none_match)
        finally:
            self.active -= 1

    async def close(self):
        self._closing = True
        # Drain producers before Runtime closes native handles and HTTP clients.
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
