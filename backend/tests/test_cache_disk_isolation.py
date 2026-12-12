"""A stalled disk deletion must not prevent in-memory response validation."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import threading

from patchvis.infrastructure.cache import ImageCache


def test_eviction_does_not_block_memory_hits_or_etags(tmp_path, monkeypatch):
    cache = ImageCache(tmp_path, max_bytes=3, memory_bytes=3)
    cache.put('old', b'old')
    deleting, release = threading.Event(), threading.Event()
    unlink = Path.unlink

    def slow_unlink(path, *args, **kwargs):
        if path == tmp_path / 'old':
            deleting.set()
            assert release.wait(5)
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', slow_unlink)
    with ThreadPoolExecutor(max_workers=2) as workers:
        persist = workers.submit(cache.put, 'new', b'new')
        try:
            assert deleting.wait(2)
            memory = workers.submit(lambda: (cache.peek('new'), cache.etag('new')))
            assert memory.result(timeout=.5) == (b'new', '"' + hashlib.sha256(b'new').hexdigest() + '"')
            assert not persist.done()
        finally:
            release.set()
        persist.result(timeout=2)
    assert cache._disk_size == 3
    assert (tmp_path / 'new').read_bytes() == b'new'
    assert not (tmp_path / 'old').exists()
    cache.close()


def test_clear_fences_old_writes_without_blocking_fresh_memory(tmp_path, monkeypatch):
    (tmp_path / 'old').write_bytes(b'old')
    cache = ImageCache(tmp_path, max_bytes=30, background_writes=True)
    epoch = cache.epoch
    deleting, release = threading.Event(), threading.Event()
    unlink = Path.unlink

    def slow_unlink(path, *args, **kwargs):
        if path == tmp_path / 'old':
            deleting.set()
            assert release.wait(5)
        return unlink(path, *args, **kwargs)

    def publish():
        assert cache.epoch > epoch
        cache.put('late', b'stale', expected_epoch=epoch)
        cache.put('fresh', b'fresh', expected_epoch=cache.epoch)
        return cache.peek('fresh'), cache.etag('fresh'), cache.peek('late')

    monkeypatch.setattr(Path, 'unlink', slow_unlink)
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            clearing = workers.submit(cache.clear)
            try:
                assert deleting.wait(2)
                memory = workers.submit(publish)
                assert memory.result(timeout=.5) == (
                    b'fresh', '"' + hashlib.sha256(b'fresh').hexdigest() + '"', None)
                assert not clearing.done()
            finally:
                release.set()
            clearing.result(timeout=2)
    finally:
        release.set()
        cache.close()
    assert not (tmp_path / 'late').exists()
    assert not (tmp_path / 'old').exists()
    assert (tmp_path / 'fresh').read_bytes() == b'fresh'
