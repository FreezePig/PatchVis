"""ICC reuse must survive slide eviction, remain bounded, and preserve pixels."""
from concurrent.futures import ThreadPoolExecutor
import threading

from PIL import Image, ImageCms
import pytest

from patchvis.infrastructure import imaging
from patchvis.infrastructure.imaging import ImageReader, _TransformCache, _to_srgb


def test_reader_reuses_profile_across_slides_and_evicted_handles(tmp_path, monkeypatch):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    built = []
    original = ImageCms.buildTransform

    def tracked(*args, **kwargs):
        built.append(1)
        return original(*args, **kwargs)

    class Native:
        properties = {'openslide.vendor': 'test'}
        dimensions = (32, 32)
        level_dimensions = ((32, 32),)
        level_downsamples = (1,)

        def read_region(self, *args):
            image = Image.new('RGBA', (1, 1), (100, 20, 150, 255))
            image.info['icc_profile'] = profile
            return image

        def close(self):
            pass

    monkeypatch.setattr(imaging.openslide, 'OpenSlide', lambda *args: Native())
    monkeypatch.setattr(ImageCms, 'buildTransform', tracked)
    first, second = tmp_path / 'first.svs', tmp_path / 'second.svs'
    first.write_bytes(b'first')
    second.write_bytes(b'second')
    reader = ImageReader(capacity=1)
    try:
        records = [reader.inspect(path, 'slide') for path in (first, second, first)]
        assert len(built) == 1
        assert all(row['color_evidence']['status'] == 'converted_to_srgb' for row in records)
        assert len(reader._handles) == 1
        reader.clear_cache()
        reader.inspect(first, 'slide')
        assert len(built) == 2  # Explicit native-cache cleanup also clears ICC reuse.
    finally:
        reader.close()


def test_shared_transform_preserves_pixels_profile_and_alpha_compositing():
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    with Image.new('RGBA', (8, 8), (100, 20, 150, 128)) as image:
        image.info['icc_profile'] = profile
        baseline, evidence = _to_srgb(image, {})
        cached, cached_evidence = _to_srgb(image, _TransformCache())
        try:
            assert cached.tobytes() == baseline.tobytes()
            assert cached.info['icc_profile'] == baseline.info['icc_profile']
            assert cached_evidence == evidence
        finally:
            baseline.close()
            cached.close()


def test_transform_cache_lru_is_bounded_and_evicts_old_profiles(monkeypatch):
    built = []

    def build(profile, *args, **kwargs):
        built.append(profile)
        return object()

    monkeypatch.setattr(ImageCms, 'buildTransform', build)
    cache = _TransformCache(capacity=2)
    for key in (b'a', b'b', b'a', b'c', b'a', b'b'):
        with cache.lease(key, 'RGB', key):
            assert len(cache._entries) <= 2
    assert built == [b'a', b'b', b'c', b'b']


def test_single_slot_transform_pool_serializes_uses(monkeypatch):
    built = []
    entered = threading.Event()
    transform = object()

    def build(*args, **kwargs):
        built.append(1)
        return transform

    monkeypatch.setattr(ImageCms, 'buildTransform', build)
    cache = _TransformCache(per_profile=1)

    def second_use():
        with cache.lease(b'profile', 'RGB', None) as result:
            entered.set()
            return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        with cache.lease(b'profile', 'RGB', None) as first:
            waiting = pool.submit(second_use)
            assert not entered.wait(.05)
        assert waiting.result(timeout=2) is first is transform
    assert entered.is_set() and len(built) == 1


def test_pool_allows_distinct_parallel_transforms_and_waits_at_capacity(monkeypatch):
    built, entered = [], threading.Event()

    def build(*args, **kwargs):
        result = object()
        built.append(result)
        return result

    monkeypatch.setattr(ImageCms, 'buildTransform', build)
    cache = _TransformCache(per_profile=2)

    def third_use():
        with cache.lease(b'profile', 'RGB', None) as result:
            entered.set()
            return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        with cache.lease(b'profile', 'RGB', None) as first:
            with cache.lease(b'profile', 'RGB', None) as second:
                assert first is not second  # Concurrent use never shares one CMS object.
                waiting = pool.submit(third_use)
                assert not entered.wait(.05)
            assert waiting.result(timeout=2) is second
        with cache.lease(b'profile', 'RGB', None):
            assert len(built) == 2  # Reuses the compiled objects after contention.


def test_failed_pool_build_releases_capacity_and_can_retry(monkeypatch):
    built = []
    transform = object()

    def build(*args, **kwargs):
        built.append(1)
        if len(built) == 1:
            raise RuntimeError('temporary compiler failure')
        return transform

    monkeypatch.setattr(ImageCms, 'buildTransform', build)
    cache = _TransformCache(per_profile=1)
    with pytest.raises(RuntimeError, match='temporary compiler failure'):
        with cache.lease(b'profile', 'RGB', None):
            pytest.fail('A failed build cannot yield a transform')
    with cache.lease(b'profile', 'RGB', None) as result:
        assert result is transform
    assert len(built) == 2
