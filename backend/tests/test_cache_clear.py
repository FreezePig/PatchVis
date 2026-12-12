"""Cache clearing fences late encoders and drains native leases in place."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import threading
from types import SimpleNamespace

import openslide
from PIL import Image
import pytest

from conftest import API, error, ok
from patchvis.domain.errors import AppError
from patchvis.infrastructure.cache import ImageCache
from patchvis.infrastructure.imaging import ImageReader
import patchvis.infrastructure.imaging as imaging


@pytest.fixture
def native_reader(tmp_path, monkeypatch):
    path = tmp_path / "slide.svs"
    path.write_bytes(b"native fixture")
    handles, caches = [], []

    class Cache:
        def __init__(self, capacity):
            self.capacity = capacity
            caches.append(self)

    class Native:
        properties = {"openslide.vendor": "fixture"}
        dimensions = (32, 32)
        level_dimensions = ((32, 32),)
        level_downsamples = (1,)

        def __init__(self, *args):
            self.closed = False
            handles.append(self)

        def set_cache(self, cache):
            self.cache = cache

        def read_region(self, *args):
            assert not self.closed
            return Image.new("RGBA", (1, 1), "white")

        def close(self):
            assert not self.closed
            self.closed = True

    monkeypatch.setattr(openslide, "OpenSlide", Native)
    monkeypatch.setattr(openslide, "OpenSlideCache", Cache)
    reader = ImageReader(capacity=3, handles_per_slide=2, tile_cache_bytes=12345)
    try:
        yield SimpleNamespace(reader=reader, path=path, handles=handles, caches=caches)
    finally:
        reader.close()


def observe_waits(reader, monkeypatch):
    events = SimpleNamespace(draining=threading.Event(), lease=threading.Event(), closing=threading.Event())
    original = reader._condition.wait

    def wait(timeout=None):
        if reader._closed:
            events.closing.set()
        elif reader._clearing:
            (events.lease if timeout is None else events.draining).set()
        return original(timeout)

    monkeypatch.setattr(reader._condition, "wait", wait)
    return events


def test_native_clear_drains_active_handles_blocks_new_leases_and_reopens(native_reader, monkeypatch):
    reader, path = native_reader.reader, native_reader.path
    events = observe_waits(reader, monkeypatch)
    original_cache = reader._native_cache
    with ThreadPoolExecutor(max_workers=2) as pool:
        with reader._lease(path) as active:
            clearing = pool.submit(reader.clear_cache)
            assert events.draining.wait(3)
            next_read = pool.submit(reader.inspect, path, "slide")
            assert events.lease.wait(3)
            assert active.busy and not active.slide.closed
            assert len(native_reader.handles) == 1
            with pytest.raises(AppError) as failure:
                reader.clear_cache(timeout=0)
            assert failure.value.code == "busy_retryable" and failure.value.retryable
        clearing.result(timeout=3)
        assert next_read.result(timeout=3)["dimensions_l0"] == [32, 32]
    assert active.slide.closed
    assert reader._native_cache is not original_cache
    assert native_reader.handles[-1].cache is reader._native_cache
    assert reader.capacity == 3 and reader.handles_per_slide == 2 and not reader._closed
    second_cache = reader._native_cache
    reader.clear_cache()
    assert reader._native_cache is not second_cache and not reader._handles
    assert all(handle.closed for handle in native_reader.handles)
    assert [cache.capacity for cache in native_reader.caches] == [12345] * 3
    assert reader.inspect(path, "slide")["dimensions_l0"] == [32, 32]


def test_native_clear_timeout_preserves_active_handle_and_allows_retry(native_reader):
    reader, path = native_reader.reader, native_reader.path
    original_cache = reader._native_cache
    with reader._lease(path) as active:
        with pytest.raises(AppError) as failure:
            reader.clear_cache(timeout=0)
        assert failure.value.code == "busy_retryable" and failure.value.retryable
        assert active.busy and not active.slide.closed
        assert reader._native_cache is original_cache and not reader._clearing
    assert reader.inspect(path, "slide")["dimensions_l0"] == [32, 32]
    reader.clear_cache()
    assert active.slide.closed and not reader._closed


def test_concurrent_close_aborts_clear_without_closing_a_leased_handle(native_reader, monkeypatch):
    reader, path = native_reader.reader, native_reader.path
    events = observe_waits(reader, monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with reader._lease(path) as active:
            clearing = pool.submit(reader.clear_cache)
            assert events.draining.wait(3)
            closing = pool.submit(reader.close)
            assert events.closing.wait(3)
            assert not active.slide.closed
            with pytest.raises(AppError) as failure:
                reader.inspect(path, "slide")
            assert failure.value.code == "reader_closed"
        closing.result(timeout=3)
        with pytest.raises(AppError) as failure:
            clearing.result(timeout=3)
        assert failure.value.code == "reader_closed"
    assert reader._closed and not reader._clearing and not reader._handles
    assert active.slide.closed and len(native_reader.caches) == 1
    with pytest.raises(AppError):
        reader.clear_cache()


@pytest.mark.parametrize("tile_cache_bytes", [0, 1024])
def test_pillow_handles_reopen_and_active_assets_prevent_clear(tmp_path, monkeypatch, tile_cache_bytes):
    path = tmp_path / "small.png"
    with Image.new("RGB", (32, 24), "purple") as source:
        source.save(path)

    def unsupported(*args):
        raise openslide.OpenSlideUnsupportedFormatError("Pillow fixture")

    monkeypatch.setattr(openslide, "OpenSlide", unsupported)
    reader = ImageReader(tile_cache_bytes=tile_cache_bytes)
    try:
        metadata = reader.inspect(path, "slide")
        old = next(iter(reader._handles.values()))
        reader.clear_cache()
        with pytest.raises(ValueError):
            old.image.getpixel((0, 0))
        assert reader.inspect(path, "slide") == metadata
        assert next(iter(reader._handles.values())) is not old
        with reader._asset_image(path):
            with pytest.raises(AppError) as failure:
                reader.clear_cache(timeout=0)
            assert failure.value.retryable
        reader.clear_cache()
        assert reader.asset(path)[0]
    finally:
        reader.close()


@pytest.mark.parametrize("background_writes", [False, True])
def test_epoch_rejects_late_memory_disk_and_etag_publication(tmp_path, background_writes):
    cache = ImageCache(tmp_path, 64, background_writes=background_writes)
    try:
        epoch = cache.epoch
        cache.put("tile", b"before", expected_epoch=epoch)
        cache.clear()
        assert cache.epoch > epoch
        cache.put("tile", b"late", expected_epoch=epoch)
        assert cache.get("tile") is cache.etag("tile") is None
        assert not cache._pending and not list(tmp_path.iterdir())
        cache.put("tile", b"fresh", expected_epoch=cache.epoch)
        cache.put("tile", b"late", expected_epoch=epoch)
        assert cache.get("tile") == b"fresh"
        assert cache.etag("tile") == '"' + hashlib.sha256(b"fresh").hexdigest() + '"'
    finally:
        cache.close()
    assert (tmp_path / "tile").read_bytes() == b"fresh"


@pytest.mark.parametrize("old_sync", [False, True])
@pytest.mark.parametrize("include_native", [False, True])
def test_late_encoder_and_flight_are_isolated_across_clear(local, monkeypatch, old_sync, include_native):
    registry = local.api.runtime.resources
    entered, release = threading.Event(), threading.Event()
    calls, lock = [], threading.Lock()
    options = {"level": 9, "column": 0, "row": 0}
    record = local.slide
    route = (f"/sources/{record['source_id']}/slides/{record['slide_id']}"
             f"/versions/{record['content_version']}/zoom_files/9/0_0.jpeg")

    def encode(*args):
        with lock:
            calls.append(1)
            first = len(calls) == 1
        if first:
            entered.set()
            assert release.wait(5)
        return b"old pixels" if first else b"new pixels"

    def sync_read():
        return registry.image(local.ws.wid, "slide", local.slide_ref, "tile", **options)

    def async_read():
        response = local.ws.request("GET", route)
        assert response.status_code == 200, response.text
        return response.content

    monkeypatch.setattr(imaging, "_encode", encode)
    old_request = registry.prepare_image(local.ws.wid, "slide", local.slide_ref, "tile", **options)
    with ThreadPoolExecutor(max_workers=2) as pool:
        old = pool.submit(sync_read if old_sync else async_read)
        try:
            assert entered.wait(3)
            assert all(not entry.busy for entry in registry.reader._handles.values())
            registry.clear_cache(include_native=include_native)
            fresh = registry.prepare_image(local.ws.wid, "slide", local.slide_ref, "tile", **options)
            assert fresh.key == old_request.key and fresh.flight_key != old_request.flight_key
            new = pool.submit(async_read if old_sync else sync_read)
            assert new.result(timeout=3) == b"new pixels"
        finally:
            release.set()
        assert old.result(timeout=3) == b"old pixels"
    assert len(calls) == 2 and not registry._image_flights
    assert registry.cache.get(fresh.key) == b"new pixels"
    assert registry.cache.etag(fresh.key) == '"' + hashlib.sha256(b"new pixels").hexdigest() + '"'


@pytest.mark.parametrize("finish", ["produce", "fail", "release"])
def test_old_flight_cleanup_cannot_remove_fresh_demand(local, monkeypatch, finish):
    registry = local.api.runtime.resources
    options = {"level": 9, "column": 0, "row": 0}
    old = registry.prepare_image(local.ws.wid, "slide", local.slide_ref, "tile", **options)
    old_flight, owner = registry.claim_image(old)
    assert owner
    registry.clear_cache()
    fresh = registry.prepare_image(local.ws.wid, "slide", local.slide_ref, "tile", **options)
    fresh_flight, owner = registry.claim_image(fresh)
    assert owner and fresh_flight is not old_flight
    monkeypatch.setattr(registry, "_read_image", lambda *args, **kwargs: b"pixels")
    if finish == "produce":
        registry.produce_image(old, old_flight)
    elif finish == "fail":
        registry.fail_image(old, old_flight, RuntimeError("old generation failed"))
        assert old_flight.future.exception() is not None
    else:
        old_flight.task = SimpleNamespace(cancel=lambda: None)
        registry.release_image(old, old_flight)
        assert old_flight.future.cancelled()
    assert registry._image_flights[fresh.flight_key] is fresh_flight
    assert registry.cache.get(fresh.key) is registry.cache.etag(fresh.key) is None
    registry.produce_image(fresh, fresh_flight)
    registry.release_image(fresh, fresh_flight)
    if finish != "release":
        registry.release_image(old, old_flight)
    assert not registry._image_flights and registry.cache.get(fresh.key) == b"pixels"


@pytest.mark.parametrize("finish_before_clear", [False, True])
def test_native_clear_fences_work_prepared_during_clear(local, monkeypatch, finish_before_clear):
    registry = local.api.runtime.resources
    entered, release = threading.Event(), threading.Event()
    native_clear = registry.reader.clear_cache

    def blocked_clear():
        entered.set()
        assert release.wait(5)
        native_clear()

    monkeypatch.setattr(registry.reader, "clear_cache", blocked_clear)
    monkeypatch.setattr(registry, "_read_image", lambda *args, **kwargs: b"during clear")
    with ThreadPoolExecutor(max_workers=1) as pool:
        clearing = pool.submit(registry.clear_cache, include_native=True)
        try:
            assert entered.wait(3)
            with pytest.raises(AppError) as failure:
                registry.clear_cache()
            assert failure.value.code == "busy_retryable" and failure.value.retryable
            request = registry.prepare_image(local.ws.wid, "slide", local.slide_ref, "tile",
                                             level=9, column=0, row=0)
            flight, owner = registry.claim_image(request)
            assert owner
            if finish_before_clear:
                registry.produce_image(request, flight)
                assert registry.cache.get(request.key) == b"during clear"
        finally:
            release.set()
        clearing.result(timeout=3)
    if not finish_before_clear:
        registry.produce_image(request, flight)
    registry.release_image(request, flight)
    assert request.epoch < registry.cache.epoch
    assert registry.cache.get(request.key) is registry.cache.etag(request.key) is None
    assert not list(registry.cache.directory.iterdir()) and not registry._image_flights


@pytest.mark.parametrize("include_native", [None, False, True])
def test_cache_clear_retains_auth_and_validates_boolean(api_factory, include_native):
    with api_factory(api_token="cache-secret") as api:
        params = {} if include_native is None else {"include_native": str(include_native).lower()}
        api.runtime.cache.put("sentinel", b"cached")
        error(api.client.delete(f"{API}/cache", params=params), 401, "authentication_required")
        assert api.runtime.cache.get("sentinel") == b"cached"
        headers = {"Authorization": "Bearer cache-secret"}
        expected = {"cleared": True, "native_cleared": True} if include_native else {"cleared": True}
        assert ok(api.client.delete(f"{API}/cache", params=params, headers=headers)) == expected
        assert api.runtime.cache.get("sentinel") is None
        ok(api.client.post(f"{API}/session", json={"token": "cache-secret"}))
        assert ok(api.client.delete(f"{API}/cache", params=params)) == expected
        epoch = api.runtime.cache.epoch
        error(api.client.delete(f"{API}/cache?include_native=invalid"), 422, "invalid_input")
        assert api.runtime.cache.epoch == epoch


@pytest.mark.parametrize("failure_kind", ["busy", "rebuild"])
def test_native_clear_api_reports_failures_and_can_retry(local, monkeypatch, failure_kind):
    runtime = local.api.runtime
    reader = runtime.reader
    native_clear = reader.clear_cache
    with monkeypatch.context() as patch:
        if failure_kind == "busy":
            patch.setattr(reader, "clear_cache", lambda: native_clear(timeout=0))
        else:
            def fail():
                raise RuntimeError("cache allocation failed")
            patch.setattr(reader, "_make_native_cache", fail)
        with reader._lease(local.files.root / "slide.tif") as active:
            if failure_kind == "rebuild":
                # Rebuild failure is reached only with no active leases.
                pass
            else:
                response = local.api.client.delete(f"{API}/cache?include_native=true")
                error(response, 503, "busy_retryable", retryable=True)
                assert active.busy and not reader._closed
        if failure_kind == "rebuild":
            response = local.api.client.delete(f"{API}/cache?include_native=true")
            error(response, 503, "cache_clear_failed", retryable=True)
        assert not runtime.cache._memory and not runtime.cache._etags
        assert reader.inspect(local.files.root / "slide.tif", "slide")["dimensions_l0"] == [512, 384]
    assert ok(local.api.client.delete(f"{API}/cache?include_native=true")) == {
        "cleared": True, "native_cleared": True}
    assert runtime.reader is runtime.resources.reader is reader and not reader._closed
