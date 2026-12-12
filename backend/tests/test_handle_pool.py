from concurrent.futures import ThreadPoolExecutor
import threading

import openslide
from PIL import Image
import pytest

from patchvis.domain.errors import AppError
from patchvis.infrastructure.imaging import ImageReader


@pytest.mark.parametrize("changed", [False, True])
def test_native_pool_reads_in_parallel_but_each_instance_is_exclusive(tmp_path, monkeypatch, changed):
    path = tmp_path / "pooled.svs"
    path.write_bytes(b"original")
    lock, entered, release = threading.Lock(), threading.Event(), threading.Event()
    handles, live = [], {"active": 0, "peak": 0}
    class Native:
        properties = {"openslide.vendor": "pool-fixture"}
        dimensions = (32, 32)
        level_dimensions = ((32, 32),)
        level_downsamples = (1,)
        def __init__(self):
            self.active = 0
            self.max_active = 0
            self.closed = False
        def set_cache(self, cache):
            self.cache = cache
        def read_region(self, *args):
            with lock:
                assert not self.closed
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                live["active"] += 1
                live["peak"] = max(live["peak"], live["active"])
                if live["active"] == 2:
                    entered.set()
            try:
                assert release.wait(5)
                return Image.new("RGBA", (1, 1), "white")
            finally:
                with lock:
                    self.active -= 1
                    live["active"] -= 1
        def close(self):
            assert self.active == 0
            self.closed = True
    def factory(*args):
        instance = Native()
        handles.append(instance)
        return instance
    monkeypatch.setattr(openslide, "OpenSlide", factory)
    reader = ImageReader(capacity=3, handles_per_slide=2)
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = [pool.submit(reader.inspect, path, "slide") for _ in range(2)]
            try:
                assert entered.wait(3)
                assert len(handles) == 2 and live["peak"] == 2
                if changed:
                    path.write_bytes(b"resource changed")
                    last = None
                else:
                    last = pool.submit(reader.inspect, path, "slide")
                    assert not last.done()  # Per-slide capacity is already occupied.
            finally:
                release.set()
            for result in first:
                if changed:
                    with pytest.raises(AppError) as failure:
                        result.result(timeout=3)
                    assert failure.value.code == "resource_changed"
                else:
                    assert result.result(timeout=3)["dimensions_l0"] == [32, 32]
            if last:
                assert last.result(timeout=3)["dimensions_l0"] == [32, 32]
        assert len(handles) == 2 and all(h.max_active == 1 for h in handles)
        assert handles[0].cache is handles[1].cache
        if changed:
            assert not reader._handles and all(h.closed for h in handles)
    finally:
        reader.close()
    assert all(h.closed for h in handles)
