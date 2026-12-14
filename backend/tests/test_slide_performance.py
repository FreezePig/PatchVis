"""Regression tests for the measured WSI hot path and cache/version boundaries."""
from concurrent.futures import Future, ThreadPoolExecutor
from io import BytesIO
import os
import sqlite3
from pathlib import Path
import threading

from PIL import Image, ImageCms
import openslide
import pytest

from conftest import error
from patchvis.domain.errors import AppError
from patchvis.infrastructure.cache import ImageCache
from patchvis.infrastructure.imaging import ImageReader, _to_srgb
import patchvis.infrastructure.imaging as imaging
import patchvis.infrastructure.resources as resources


def test_encoded_cache_is_bounded_lru_in_memory_and_on_disk(tmp_path):
    cache = ImageCache(tmp_path, max_bytes=9, memory_bytes=6)
    cache.put("a", b"aaa")
    cache.put("b", b"bbb")
    cache.put("c", b"ccc")
    assert cache._disk_size == 9 and cache._memory_size == 6
    assert cache.get("a") == b"aaa"
    cache.put("d", b"ddd")
    assert cache.get("b") is None  # A was promoted by the disk hit.
    assert cache.get("a") == b"aaa"
    assert cache._disk_size <= 9 and cache._memory_size <= 6
    cache.put("a", b"aaaa")
    assert cache._disk_size <= 9 and cache._memory_size <= 6
    cache.put("large", b"x" * 10)
    assert cache.get("large") is None
    cache.clear()
    assert not list(tmp_path.iterdir())
    assert cache._disk_size == cache._memory_size == 0


def test_cache_writes_do_not_rescan_or_stat_the_directory(tmp_path, monkeypatch):
    for index in range(100):
        (tmp_path / str(index)).write_bytes(b"old")
    cache = ImageCache(tmp_path, 10000, memory_bytes=0)
    def forbidden(*args, **kwargs):
        raise AssertionError("Per-tile cache operations must not scan/stat all files")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", forbidden)
        patch.setattr(Path, "stat", forbidden)
        cache.put("new", b"pixels")
        assert cache.get("new") == b"pixels"
    assert cache._disk_size == 306


def test_memory_hit_does_not_read_or_touch_disk(tmp_path, monkeypatch):
    cache = ImageCache(tmp_path, 100, memory_bytes=100)
    cache.put("tile", b"pixels")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", lambda *a: pytest.fail("Memory hit read the file"))
        patch.setattr(Path, "touch", lambda *a: pytest.fail("Memory hit touched the file"))
        assert cache.get("tile") == b"pixels"
    restarted = ImageCache(tmp_path, 100, memory_bytes=100)
    assert restarted.get("tile") == b"pixels"
    (tmp_path / "tile").unlink()
    without_memory = ImageCache(tmp_path, 100, memory_bytes=0)
    assert without_memory.get("tile") is None


def test_tile_validation_reuses_connection_but_observes_committed_changes(local, monkeypatch):
    runtime = local.api.runtime
    registry, wid, ref = runtime.resources, local.ws.wid, local.slide_ref
    opened = []
    connect = sqlite3.connect

    def track_connect(*args, **kwargs):
        opened.append(args[0])
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", track_connect)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: registry.guard(wid, "slide", ref), range(24)))
    assert all(path == local.files.root / "slide.tif" for _, path in results)
    assert len(opened) <= 1

    # The reader may keep statements, never a snapshot or the decoded binding.
    runtime.db.write(lambda db: db.execute(
        "UPDATE sources SET config='{}' WHERE workspace_id=? AND source_id=?", (wid, ref["source_id"])))
    with pytest.raises(AppError) as failure:
        registry.guard(wid, "slide", ref)
    assert failure.value.code == "resource_unavailable"


def test_tile_304_revalidates_source_and_never_masks_changed_file(local):
    record = local.slide
    path = (f"/sources/{record['source_id']}/slides/{record['slide_id']}"
            f"/versions/{record['content_version']}/zoom_files/9/0_0.jpeg")
    first = local.ws.request("GET", path)
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert first.headers["cache-control"] == "private, max-age=0, must-revalidate"
    assert "Cookie" in first.headers["vary"] and "Authorization" in first.headers["vary"]
    cached = local.ws.request("GET", path, headers={"If-None-Match": etag})
    assert cached.status_code == 304 and cached.content == b""
    weak = local.ws.request("GET", path, headers={"If-None-Match": '"another", W/' + etag})
    assert weak.status_code == 304
    source_path = local.files.root / "slide.tif"
    stat = source_path.stat()
    os.utime(source_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    error(local.ws.request("GET", path, headers={"If-None-Match": etag}), 409, "resource_changed")


def test_conditional_image_request_cannot_bypass_auth(local):
    r = local.slide
    path = (f"/sources/{r['source_id']}/slides/{r['slide_id']}/versions/{r['content_version']}/zoom.dzi")
    first = local.ws.request("GET", path)
    assert first.status_code == 200
    local.api.settings.api_token = "test-auth-after-first-image"
    error(local.ws.request("GET", path, headers={"If-None-Match": first.headers["etag"]}), 401)
    authenticated = local.ws.request("GET", path, headers={"If-None-Match": first.headers["etag"],
        "Authorization": "Bearer test-auth-after-first-image"})
    assert authenticated.status_code == 304


def test_duplicate_tile_requests_share_work_and_failed_flight_is_retryable(local, monkeypatch):
    registry = local.api.runtime.resources
    entered, waiter, release = threading.Event(), threading.Event(), threading.Event()
    calls = []
    class ObservedFuture(Future):
        def result(self, timeout=None):
            waiter.set()
            return super().result(timeout)
    monkeypatch.setattr(resources, "Future", ObservedFuture)
    def blocked(*args):
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return b"tile pixels", {}
    monkeypatch.setattr(registry.reader, "tile", blocked)
    def read():
        return registry.image(local.ws.wid, "slide", local.slide_ref, "tile", level=9, column=0, row=0)
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(read) for _ in range(6)]
        try:
            assert entered.wait(3) and waiter.wait(3)
        finally:
            release.set()
        assert all(f.result(timeout=3) == b"tile pixels" for f in futures)
    assert len(calls) == 1 and registry._image_flights == {}
    local.api.runtime.cache.clear()
    def fail(*args):
        raise AppError("resource_unavailable", "Temporary decoder failure", 503, True)
    monkeypatch.setattr(registry.reader, "tile", fail)
    with pytest.raises(AppError):
        read()
    assert registry._image_flights == {}
    monkeypatch.setattr(registry.reader, "tile", lambda *args: (b"retried", {}))
    assert read() == b"retried"


def test_opaque_slide_tile_skips_compositing_without_changing_pixels(monkeypatch):
    with Image.new("RGBA", (8, 8), (100, 20, 150, 255)) as image:
        image.info["icc_profile"] = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        with monkeypatch.context() as patch:
            patch.setattr(Image, "composite", lambda *a: pytest.fail("Opaque tile needs no white background"))
            opaque, evidence = _to_srgb(image)
        image.putpixel((0, 0), (100, 20, 150, 0))
        edge, edge_evidence = _to_srgb(image)
        with opaque, edge:
            assert edge.getpixel((0, 0)) == (255, 255, 255)
            assert opaque.getpixel((0, 0)) == (100, 20, 150)
            assert edge.tobytes()[3:] == opaque.tobytes()[3:]
            assert evidence == edge_evidence


def test_icc_transform_is_built_once_per_handle_cache_and_preserves_pixels(monkeypatch):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    image = Image.new("RGBA", (8, 8), (100, 20, 150, 128))
    image.info["icc_profile"] = profile
    transforms, built = {}, []
    original = ImageCms.buildTransform
    def tracked(*args, **kwargs):
        built.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(ImageCms, "buildTransform", tracked)
    first, evidence = _to_srgb(image, transforms)
    second, _ = _to_srgb(image, transforms)
    assert len(built) == 1 and len(transforms) == 1
    assert first.tobytes() == second.tobytes()
    assert evidence["status"] == "converted_to_srgb"
    assert "srgb" in ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(BytesIO(first.info["icc_profile"]))).lower()
    first.close()
    second.close()
    image.close()


def test_native_handles_share_one_bounded_openslide_cache(tmp_path, monkeypatch):
    attached = []
    class Native:
        properties = {"openslide.vendor": "test"}
        dimensions = (32, 32)
        level_dimensions = ((32, 32),)
        level_downsamples = (1,)
        def set_cache(self, cache):
            attached.append(cache)
        def read_region(self, *args):
            return Image.new("RGBA", (1, 1), "white")
        def close(self):
            pass
    monkeypatch.setattr(openslide, "OpenSlide", lambda *args: Native())
    with_reader = ImageReader(capacity=2, tile_cache_bytes=1024 * 1024)
    try:
        for name in ("a.svs", "b.svs"):
            path = tmp_path / name
            path.write_bytes(b"slide")
            with_reader.inspect(path, "slide")
        assert len(attached) == 2 and attached[0] is attached[1] is with_reader._native_cache
    finally:
        with_reader.close()


def test_encoding_no_longer_holds_the_native_handle_and_change_is_still_rejected(tmp_path, monkeypatch):
    path = tmp_path / "slide.png"
    Image.new("RGB", (512, 512), "purple").save(path)
    reader = ImageReader()
    entered, release = threading.Event(), threading.Event()
    original = imaging._encode
    def encode(image, format):
        if format == "JPEG":
            entered.set()
            assert release.wait(5)
        return original(image, format)
    monkeypatch.setattr(imaging, "_encode", encode)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            tile = pool.submit(reader.tile, path, 9, 0, 0)
            try:
                assert entered.wait(3)
                inspect = pool.submit(reader.inspect, path, "slide")
                assert inspect.result(timeout=2)["dimensions_l0"] == [512, 512]
                stat = path.stat()
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
            finally:
                release.set()
            with pytest.raises(AppError) as failure:
                tile.result(timeout=3)
            assert failure.value.code == "resource_changed"
    finally:
        reader.close()
