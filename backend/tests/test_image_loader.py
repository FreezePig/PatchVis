"""Regressions for async admission, shared demand and conditional responses."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import threading

import pytest

from patchvis.domain.errors import AppError
from patchvis.infrastructure.cache import ImageCache
from patchvis.infrastructure.executor import BoundedExecutor
from patchvis.infrastructure.image_loader import ImageLoader


async def wait_until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(0.001)
    await asyncio.wait_for(wait(), 3)


def run_case(local, scenario, *, slots=1, waiting=8):
    async def run():
        io, generation = BoundedExecutor(4, 32), BoundedExecutor(slots, waiting)
        loader = ImageLoader(local.api.runtime.resources, io, generation)
        def read(column=0, **options):
            return loader.read(local.ws.wid, "slide", local.slide_ref, "tile", level=9,
                               column=column, row=0, **options)
        try:
            await scenario(loader, generation, read)
        finally:
            await loader.close()
            await generation.close()
            await io.close()
    asyncio.run(run())


def test_new_tile_sampling_cannot_reuse_legacy_tile_bodies_or_etags(local):
    registry = local.api.runtime.resources
    cache = local.api.runtime.cache
    base = {"workspace_id": local.ws.wid, "kind": "slide", "ref": local.slide_ref,
            "geometry": None, "sampling": None, "recipe": None, "max_size": None,
            "identity": None, "pipeline": "display-v1-srgb-v1"}
    old_tile = cache.key({**base, "operation": "tile", "tile": [9, 0, 0]})
    cache.put(old_tile, b"old tile")
    async def scenario(loader, generation, read):
        result = await read(if_none_match=cache.etag(old_tile))
        assert result.data is not None and result.data.startswith(b"\xff\xd8")
        assert result.etag != cache.etag(old_tile)
    run_case(local, scenario)
    # Other recipes must keep their keys so an upgrade doesn't cold-start them.
    old_dzi = cache.key({**base, "operation": "dzi", "tile": [None, None, None]})
    assert registry.prepare_image(local.ws.wid, "slide", local.slide_ref, "dzi").key == old_dzi


def test_cache_and_metadata_only_304_bypass_full_native_executor(local, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    registry, cache = local.api.runtime.resources, local.api.runtime.cache
    async def scenario(loader, generation, read):
        warm = await read(1)
        assert warm.data
        request = registry.prepare_image(local.ws.wid, "slide", local.slide_ref,
                                         "tile", level=9, column=1, row=0)
        def blocked(*args):
            entered.set()
            assert release.wait(5)
            return b"new tile", {}
        monkeypatch.setattr(registry.reader, "tile", blocked)
        busy = asyncio.create_task(read(0))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            assert generation._admitted == 1
            assert (await asyncio.wait_for(read(1), 2)).data == warm.data
            # Remove ALL encoded bodies, retaining only independent metadata.
            with cache._disk_lock:
                with cache.lock:
                    cache._forget_memory(request.key)
                    (cache.directory / request.key).unlink(missing_ok=True)
                    cache._disk_size -= cache._entries.pop(request.key, 0)
            with monkeypatch.context() as patch:
                patch.setattr(cache, "get", lambda key: pytest.fail("304 read an encoded body"))
                result = await asyncio.wait_for(read(1, if_none_match="W/" + warm.etag), 2)
                assert result.data is None and result.etag == warm.etag
            stat = (local.files.root / "slide.tif").stat()
            os.utime(local.files.root / "slide.tif", ns=(stat.st_atime_ns, stat.st_mtime_ns + 1000000000))
            with pytest.raises(AppError) as exc:
                await read(1, if_none_match=warm.etag)
            assert exc.value.code == "resource_changed"
        finally:
            release.set()
            await asyncio.gather(busy, return_exceptions=True)
    run_case(local, scenario)


def test_duplicates_wait_without_slots_and_single_waiter_cancellation_is_local(local, monkeypatch):
    release, entered = threading.Event(), threading.Event()
    registry = local.api.runtime.resources
    calls = []
    def render(path, level, column, row):
        calls.append(column)
        if column == 0:
            entered.set()
            assert release.wait(5)
        return f"tile-{column}".encode(), {}
    monkeypatch.setattr(registry.reader, "tile", render)
    async def scenario(loader, generation, read):
        requests = [asyncio.create_task(read()) for _ in range(6)]
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            await wait_until(lambda: sum(f.waiters for f in registry._image_flights.values()) == 6)
            assert generation._admitted == 1
            requests[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await requests[0]
            assert (await asyncio.wait_for(read(1), 2)).data == b"tile-1"
            assert calls.count(0) == 1
        finally:
            release.set()
            results = await asyncio.gather(*requests[1:], return_exceptions=True)
        assert all(r.data == b"tile-0" for r in results)
        assert not registry._image_flights
    run_case(local, scenario, slots=2)


def test_last_queued_demand_is_removed_but_running_native_slot_is_retained(local, monkeypatch):
    release, entered = threading.Event(), threading.Event()
    registry = local.api.runtime.resources
    calls = []
    def render(path, level, column, row):
        calls.append(column)
        if column == 0:
            entered.set()
            assert release.wait(5)
        return b"tile", {}
    monkeypatch.setattr(registry.reader, "tile", render)
    async def scenario(loader, generation, read):
        first = asyncio.create_task(read(0))
        assert await asyncio.to_thread(entered.wait, 3)
        second = asyncio.create_task(read(1))
        try:
            await wait_until(lambda: generation._admitted == 2)
            second.cancel()
            with pytest.raises(asyncio.CancelledError):
                await second
            await wait_until(lambda: generation._admitted == 1)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert generation._admitted == 1
            # Reattaching to an abandoned but running flight must not spawn work.
            replacement = asyncio.create_task(read(0))
            await wait_until(lambda: loader.active == 1)
            assert generation._admitted == 1
        finally:
            release.set()
        assert (await replacement).data == b"tile"
        assert calls == [0]
    run_case(local, scenario)


def test_failed_shared_generation_cleans_up_and_can_retry(local, monkeypatch):
    registry = local.api.runtime.resources
    def fail(*args):
        raise AppError("resource_unavailable", "decoder failed", 503, True)
    monkeypatch.setattr(registry.reader, "tile", fail)
    async def scenario(loader, generation, read):
        results = await asyncio.gather(*[read() for _ in range(5)], return_exceptions=True)
        assert all(isinstance(exc, AppError) for exc in results)
        assert not registry._image_flights
        monkeypatch.setattr(registry.reader, "tile", lambda *args: (b"retry", {}))
        assert (await read()).data == b"retry"
    run_case(local, scenario)


def test_async_requests_share_sync_batch_flight_without_a_native_slot(local, monkeypatch):
    registry = local.api.runtime.resources
    entered, release = threading.Event(), threading.Event()
    def render(*args):
        entered.set()
        assert release.wait(5)
        return b"batch tile", {}
    monkeypatch.setattr(registry.reader, "tile", render)
    with ThreadPoolExecutor(1) as pool:
        batch = pool.submit(registry.image, local.ws.wid, "slide", local.slide_ref,
                            "tile", level=9, column=0, row=0)
        assert entered.wait(3)
        async def scenario(loader, generation, read):
            request = asyncio.create_task(read())
            try:
                await wait_until(lambda: sum(f.waiters for f in registry._image_flights.values()) == 2)
                assert generation._admitted == 0
            finally:
                release.set()
            assert (await request).data == b"batch tile"
        run_case(local, scenario)
        assert batch.result(3) == b"batch tile"


def test_background_disk_write_does_not_hold_memory_or_publication(monkeypatch, tmp_path):
    cache = ImageCache(tmp_path, 100, 100, background_writes=True)
    entered, release = threading.Event(), threading.Event()
    original = Path.write_bytes
    def blocked(path, data):
        entered.set()
        assert release.wait(5)
        return original(path, data)
    monkeypatch.setattr(Path, "write_bytes", blocked)
    try:
        cache.put("one", b"image")
        assert entered.wait(3)
        cache.put("two", b"second")
        assert cache.peek("one") == b"image"
        assert cache.peek("two") == b"second"
        assert cache.etag("one")
        assert len(cache._pending) <= 64 and cache._pending_bytes <= cache._write_limit
    finally:
        release.set()
        cache.close()
    cache.clear()
    assert not list(tmp_path.iterdir()) and cache.etag("one") is None


def test_clear_invalidates_pending_writes_without_resurrecting_cache(monkeypatch, tmp_path):
    cache = ImageCache(tmp_path, 1000, 1000, background_writes=True, metadata_entries=2)
    entered, release = threading.Event(), threading.Event()
    original = cache._persist
    def paused(key, data, epoch):
        entered.set()
        assert release.wait(5)
        return original(key, data, epoch)
    monkeypatch.setattr(cache, "_persist", paused)
    try:
        cache.put("old", b"old")
        assert entered.wait(3)
        cache.put("queued", b"queued")
        cache.clear()
        release.set()
        cache.close()
        assert not list(tmp_path.iterdir())
        assert cache.peek("old") is None and cache.etag("queued") is None
    finally:
        release.set()
        cache.close()


def test_disk_failure_is_best_effort_and_metadata_is_independently_bounded(monkeypatch, tmp_path):
    cache = ImageCache(tmp_path, 100, 3, background_writes=True, metadata_entries=2)
    def unavailable(*args):
        raise OSError("disk unavailable")
    monkeypatch.setattr(cache, "_persist", unavailable)
    try:
        for key in ("one", "two", "three"):
            cache.put(key, b"xxx")
        assert cache.peek("three") == b"xxx" and cache.etag("three")
        assert cache.peek("two") is None and cache.etag("two")
        assert cache.etag("one") is None and len(cache._etags) == 2
    finally:
        cache.close()
    assert cache.write_failures >= 1


def test_priority_queue_serves_coverage_before_waiting_detail():
    async def scenario():
        executor = BoundedExecutor(1, 3)
        entered, release = threading.Event(), threading.Event()
        order = []
        def blocked():
            entered.set()
            assert release.wait(5)
        first = asyncio.create_task(executor.run(blocked))
        assert await asyncio.to_thread(entered.wait, 3)
        detail = asyncio.create_task(executor.run_scheduled(lambda: order.append("detail"), priority=1))
        await asyncio.sleep(0)
        coverage = asyncio.create_task(executor.run_scheduled(lambda: order.append("coverage"), priority=0))
        try:
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, detail, coverage)
            assert order == ["coverage", "detail"]
        finally:
            release.set()
            await executor.close()
    asyncio.run(scenario())
