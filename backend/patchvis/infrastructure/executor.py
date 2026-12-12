"""Bounded admission for complete blocking image reads and encoding."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import heapq
import itertools
from typing import Callable, TypeVar

from patchvis.domain.errors import AppError

_T = TypeVar("_T")


class _PriorityGate:
    """FIFO within a priority; cancelled tickets never consume a worker."""

    def __init__(self, slots):
        self.slots = slots
        self.active = 0
        self.queue = []
        self.sequence = itertools.count()

    async def acquire(self, priority=0):
        if self.active < self.slots:
            self.active += 1
            return
        future = asyncio.get_running_loop().create_future()
        ticket = (priority, next(self.sequence), future)
        heapq.heappush(self.queue, ticket)
        try:
            await future
        except asyncio.CancelledError:
            if not future.cancelled():
                # A slot was handed over just before cancellation was delivered.
                self.release()
            # Remove cancelled tickets immediately: the queue stays bounded even
            # during prolonged native reads and rapid viewport cancellations.
            self.queue = [entry for entry in self.queue if entry is not ticket]
            heapq.heapify(self.queue)
            raise

    def release(self):
        while self.queue:
            _, _, future = heapq.heappop(self.queue)
            if not future.done():
                future.set_result(None)
                return
        self.active -= 1


class BoundedExecutor:
    """At most slots running calls and waiting queued calls on one event loop.

    Cancelling a queued call releases its admission immediately. Cancelling an
    already running call leaves its slot occupied until the underlying thread
    really finishes; a Python thread cannot safely interrupt a native decoder.
    """

    def __init__(self, slots: int = 2, waiting: int = 16):
        if type(slots) is not int or slots <= 0 or type(waiting) is not int or waiting < 0:
            raise AppError("invalid_capacity", "slots must be positive and waiting must be nonnegative integers")
        self.slots = slots
        self.waiting = waiting
        self._executor = ThreadPoolExecutor(max_workers=slots, thread_name_prefix="patchvis-read")
        self._semaphore = _PriorityGate(slots)
        self._idle = asyncio.Event()
        self._idle.set()
        self._admitted = 0
        self._closing = False
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._close_task: asyncio.Task | None = None

    def _bind_loop(self) -> asyncio.AbstractEventLoop:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise AppError("executor_wrong_loop", "BoundedExecutor must be used on its original event loop", status=503)
        return loop

    def _release(self, acquired: bool) -> None:
        if acquired:
            self._semaphore.release()
        self._admitted -= 1
        if self._admitted == 0:
            self._idle.set()

    def _abandoned_done(self, future: asyncio.Future) -> None:
        # Observe any exception after the requesting coroutine has gone away.
        if not future.cancelled():
            future.exception()
        self._release(acquired=True)

    async def run(self, fn: Callable[..., _T], *args, **kwargs) -> _T:
        return await self.run_scheduled(fn, *args, **kwargs)

    async def run_scheduled(self, fn: Callable[..., _T], *args, priority=0, on_start=None, **kwargs) -> _T:
        loop = self._bind_loop()
        if self._closing:
            raise AppError("executor_closed", "Image executor is closing or closed", status=503)
        if not callable(fn):
            raise AppError("invalid_callable", "The executor requires a blocking callable")
        # No await between the capacity check and reservation: admission is
        # atomic with respect to other coroutines on the owning event loop.
        if self._admitted >= self.slots + self.waiting:
            raise AppError("busy_retryable", "Image read capacity is full; retry later", status=429, retryable=True)
        self._admitted += 1
        self._idle.clear()
        acquired = False
        transferred = False
        try:
            await self._semaphore.acquire(priority)
            acquired = True
            if on_start is not None:
                on_start()
            future = loop.run_in_executor(self._executor, partial(fn, *args, **kwargs))
            try:
                return await asyncio.shield(future)
            except asyncio.CancelledError:
                # The callback owns the slot from here, including when the
                # thread finished at the same instant cancellation arrived.
                future.add_done_callback(self._abandoned_done)
                transferred = True
                raise
        finally:
            if not transferred:
                self._release(acquired)

    async def _drain(self) -> None:
        await self._idle.wait()
        await asyncio.to_thread(self._executor.shutdown, wait=True, cancel_futures=False)
        self._closed = True

    async def close(self) -> None:
        loop = self._bind_loop()
        if self._close_task is None:
            self._closing = True
            self._close_task = loop.create_task(self._drain())
        # Cancelling one close waiter must not cancel shared cleanup.
        await asyncio.shield(self._close_task)
