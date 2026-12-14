from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import BytesIO
import json
import math
import os
from pathlib import Path
import threading
import xml.etree.ElementTree as ET

import openslide
from PIL import Image, ImageCms, ImageOps, ImageStat
import pytest

from patchvis.domain.errors import AppError
from patchvis.infrastructure.imaging import ImageReader

ROOT = Path(__file__).resolve().parents[2]
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
DZI_NS = {"dzi": "http://schemas.microsoft.com/deepzoom/2008"}
REAL_SVS = Path(os.getenv("PATCHVIS_TEST_SVS", str(ROOT / ".downloads/aperio-cmu-small/CMU-1-Small-Region.svs")))
REAL_SVS_METADATA = {
    "name": "CMU-1-Small-Region.svs",
    "format": "Aperio SVS",
    "source": "https://openslide.cs.cmu.edu/download/openslide-testdata/Aperio/CMU-1-Small-Region.svs",
    "dimensions_l0": [2220, 2967],
}


@pytest.fixture
def reader():
    value = ImageReader()
    try:
        yield value
    finally:
        value.close()


def _assert_srgb(data, expected_format="PNG"):
    image = Image.open(BytesIO(data))
    image.load()
    assert image.format == expected_format
    assert image.mode == "RGB"
    assert "srgb" in ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(BytesIO(image.info["icc_profile"]))).lower()
    return image


def _png(path, size=(600, 300), color=(30, 80, 140), profile=None):
    with Image.new("RGB", size, color) as image:
        options = {"icc_profile": profile} if profile is not None else {}
        image.save(path, **options)
    return path


def test_no_profile_alpha_is_composited_in_srgb_onto_white(reader, tmp_path):
    path = tmp_path / "alpha.png"
    with Image.new("RGBA", (2, 1)) as image:
        image.putdata([(255, 0, 0, 128), (0, 255, 0, 0)])
        image.save(path)
    data, info = reader.asset(path)
    with _assert_srgb(data) as image:
        assert image.getpixel((0, 0)) == (255, 127, 127)
        assert image.getpixel((1, 0)) == (255, 255, 255)
    assert info["color_evidence"]["status"] == "assumed_srgb"
    assert info["color_evidence"]["input_profile"] == "missing"
    assert info["pixel_size_px"] == [2, 1]
    assert info["output_size_px"] == [2, 1]


def test_embedded_icc_is_converted_and_output_is_explicit_srgb(reader, tmp_path):
    path = _png(tmp_path / "profiled.png", size=(10, 20), profile=SRGB)
    data, info = reader.asset(path)
    with _assert_srgb(data) as image:
        assert image.getpixel((0, 0)) == (30, 80, 140)
    evidence = info["color_evidence"]
    assert evidence["status"] == "converted_to_srgb"
    assert evidence["assumed_srgb"] is False
    assert evidence["source_icc_sha256"]
    assert evidence["warnings"] == []


def test_non_srgb_lab_asset_really_converts_pixels(reader, tmp_path):
    path = tmp_path / "lab-asset.tif"
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB"))
    target = ImageCms.ImageCmsProfile(BytesIO(SRGB))
    with Image.new("LAB", (4, 3), (140, 160, 100)) as source:
        source.save(path, icc_profile=profile.tobytes())
        with ImageCms.profileToProfile(source, profile, target, outputMode="RGB", renderingIntent=0) as expected:
            expected_pixel = expected.getpixel((0, 0))
    data, info = reader.asset(path)
    with _assert_srgb(data) as image:
        assert image.getpixel((0, 0)) == expected_pixel
        assert image.info["icc_profile"] != profile.tobytes()
    assert info["color_evidence"]["status"] == "converted_to_srgb"


@pytest.mark.parametrize("profile,warning", [
    (b"broken ICC bytes", "invalid_icc_profile"),
    (ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes(), "icc_conversion_failed"),
])
def test_profile_failures_report_assumptions_instead_of_calibration(reader, tmp_path, profile, warning):
    path = _png(tmp_path / "bad-profile.png", size=(10, 10), profile=profile)
    data, info = reader.asset(path)
    with _assert_srgb(data) as image:
        assert image.size == (10, 10)
    evidence = info["color_evidence"]
    assert evidence["status"] == "assumed_srgb"
    assert evidence["assumed_srgb"] is True
    assert evidence["warnings"][0]["code"] == warning


def test_asset_and_small_slide_fallback_apply_exif_before_dimensions(reader, tmp_path):
    path = tmp_path / "oriented.jpg"
    with Image.new("RGB", (12, 20), (10, 30, 80)) as image:
        for x in range(6):
            for y in range(20):
                image.putpixel((x, y), (200, 80, 20))
        exif = Image.Exif()
        exif[274] = 6
        image.save(path, exif=exif, quality=95)
    metadata = reader.inspect(path, "asset")
    assert metadata["pixel_size_px"] == [20, 12]
    assert reader.inspect(path, "slide")["dimensions_l0"] == [20, 12]
    data, info = reader.asset(path)
    with _assert_srgb(data) as image, Image.open(path) as original:
        with ImageOps.exif_transpose(original) as expected:
            assert image.tobytes() == expected.convert("RGB").tobytes()
        assert image.getexif().get(274) is None
    assert info["pixel_size_px"] == [20, 12]
    thumb, thumb_info = reader.asset(path, max_size=10)
    with _assert_srgb(thumb) as image:
        assert image.size == (10, 6)
    assert thumb_info["pixel_size_px"] == [20, 12]
    assert thumb_info["output_size_px"] == [10, 6]


def test_png_slide_region_exact_recipe_roundtrip_and_rejection(reader, tmp_path):
    path = _png(tmp_path / "slide.png")
    geometry = {"x": 17, "y": 23, "width": 129, "height": 65}
    sampling = {"output_size_px": [64, 32]}
    metadata = reader.inspect(path, "slide")
    assert metadata["reader"] == "pillow"
    assert "small PNG/JPEG" in metadata["format_support"]
    data, info = reader.region(path, geometry, sampling)
    with _assert_srgb(data) as image:
        assert image.size == (64, 32)
        assert image.getpixel((32, 16)) == (30, 80, 140)
    saved = deepcopy(info["recipe"])
    # Integer-valued JSON numbers in the published fixture remain acceptable,
    # and the reader returns the supplied saved representation unchanged.
    saved["crop_box_level"][2] = 129
    saved["crop_box_level"][3] = 65
    again, again_info = reader.region(path, geometry, sampling, recipe=saved)
    assert again == data
    assert json.dumps(again_info["recipe"]) == json.dumps(saved)
    for key, value in [("native_level", 1), ("resampling", "nearest"), ("native_level", False), ("unexpected", 1)]:
        wrong = {**saved, key: value}
        with pytest.raises(AppError) as error:
            reader.region(path, geometry, sampling, recipe=wrong)
        assert error.value.code == "recipe_mismatch"
    for bad in [{**geometry, "x": 17.0}, {**geometry, "x": -1}, {**geometry, "width": 700}]:
        with pytest.raises(AppError) as error:
            reader.region(path, bad, sampling)
        assert error.value.code == "invalid_geometry"


def test_thumbnail_and_standard_deepzoom_tile_dimensions(reader, tmp_path):
    path = _png(tmp_path / "zoom.png")
    thumbnail, info = reader.thumbnail(path, 128)
    with _assert_srgb(thumbnail) as image:
        assert image.size == (128, 64)
    assert info["recipe"]["pipeline_version"] == "region-v1"
    descriptor = ET.fromstring(reader.dzi(path))
    assert descriptor.attrib == {"TileSize": "254", "Overlap": "1", "Format": "jpeg"}
    assert descriptor.find("dzi:Size", DZI_NS).attrib == {"Width": "600", "Height": "300"}
    largest = math.ceil(math.log2(600))
    for address, expected in [((0, 0), (255, 255)), ((1, 0), (256, 255)), ((2, 1), (93, 47))]:
        tile, tile_info = reader.tile(path, largest, *address)
        with _assert_srgb(tile, "JPEG") as image:
            assert image.size == expected
        assert tile_info["recipe"]["limit_bounds"] is False
        assert tile_info["recipe"]["quality"] == 90
    tile, _ = reader.tile(path, 0, 0, 0)
    with _assert_srgb(tile, "JPEG") as image:
        assert image.size == (1, 1)
    # The descriptor's jpeg format is the extension used by the standard
    # zoom.dzi -> zoom_files/{level}/{column}_{row}.jpeg URL convention.
    descriptor_url = "/api/v1/workspaces/w/sources/s/slides/i/versions/v/zoom.dzi"
    tile_url = descriptor_url.removesuffix(".dzi") + f"_files/{largest}/2_1.{descriptor.attrib['Format']}"
    assert tile_url.endswith("/zoom_files/10/2_1.jpeg")


@pytest.mark.parametrize("address", [(-1, 0, 0), (100, 0, 0), (1, 100, 0), (1.0, 0, 0), (True, 0, 0)])
def test_invalid_deepzoom_addresses_are_application_errors(reader, tmp_path, address):
    path = _png(tmp_path / "small.png", size=(10, 10))
    with pytest.raises(AppError) as error:
        reader.tile(path, *address)
    assert error.value.code == "invalid_tile"


def test_generic_pyramidal_tiff_uses_real_openslide_nonpower_levels(reader, tmp_path):
    np = pytest.importorskip("numpy")
    tifffile = pytest.importorskip("tifffile")
    path = tmp_path / "native-pyramid.tif"
    with tifffile.TiffWriter(path) as writer:
        for index, (width, height, color) in enumerate([
            (960, 720, (10, 30, 90)), (300, 225, (80, 100, 120)), (120, 90, (160, 180, 200)),
        ]):
            data = np.empty((height, width, 3), dtype=np.uint8)
            data[:] = color
            writer.write(
                data, tile=(128, 128), photometric="rgb", subfiletype=1 if index else 0, metadata=None,
                extratags=[(34675, "B", len(SRGB), SRGB, False)],
            )
    metadata = reader.inspect(path, "slide")
    assert metadata["reader"] == "openslide"
    assert metadata["format"] == "generic-tiff"
    assert metadata["dimensions_l0"] == [960, 720]
    assert [entry["scale_x"] for entry in metadata["native_levels"]] == pytest.approx([1, 3.2, 8])
    geometry = {"x": 37, "y": 41, "width": 643, "height": 323}
    png, info = reader.region(path, geometry, {"output_size_px": [200, 100]})
    assert info["recipe"]["native_level"] == 1
    assert info["recipe"]["read_size_level"] == [201, 101]
    assert info["recipe"]["crop_box_level"] == [0, 0, 643 / 3.2, 323 / 3.2]
    with _assert_srgb(png) as image:
        assert image.size == (200, 100)
        assert image.getpixel((100, 50)) == (80, 100, 120)
    assert info["color_evidence"]["status"] == "converted_to_srgb"
    # The 38/12 sampling ratio falls short of the 3.2 native downsample by
    # less than one level-0 pixel. The explicit level must still be read.
    rect = {"x": 37, "y": 41, "width": 38, "height": 38}
    with _assert_srgb(reader.native_patch(path, rect, 1, [12, 12]), "PNG") as image:
        assert image.size == (12, 12)
        assert image.getpixel((5, 5)) == (80, 100, 120)
    assert reader.detail_level(path, target_downsample=8, overview_downsample=16) == (2, 8)
    with pytest.raises(AppError, match="do not match"):
        reader.native_patch(path, rect, 2, [12, 12])
    assert ET.fromstring(reader.dzi(path)).find("dzi:Size", DZI_NS).attrib == {"Width": "960", "Height": "720"}
    jpeg, _ = reader.tile(path, 10, 0, 0)
    with _assert_srgb(jpeg, "JPEG") as image:
        assert image.size == (255, 255)


@pytest.mark.skipif(not REAL_SVS.is_file(), reason="Optional official Aperio test sample is not downloaded")
def test_official_aperio_svs_native_pixels_profile_and_dzi(reader, record_property):
    """M0 sample: official CMU Aperio small region, 2220x2967, one native level.

    Run the suite with python -I -m pytest when this external sample is present.
    The original source is read in place; no decoder runs from its directory.
    """
    record_property("native_sample_metadata", json.dumps(REAL_SVS_METADATA, sort_keys=True))
    metadata = reader.inspect(REAL_SVS, "slide")
    assert metadata["reader"] == "openslide"
    assert metadata["format"] == "aperio"
    assert metadata["dimensions_l0"] == REAL_SVS_METADATA["dimensions_l0"]
    assert metadata["native_levels"][0]["scale_x"] == 1
    png, info = reader.region(
        REAL_SVS, {"x": 500, "y": 500, "width": 1024, "height": 768}, {"output_size_px": [256, 192]}
    )
    with _assert_srgb(png) as image:
        assert image.size == (256, 192)
        assert max(ImageStat.Stat(image).var) > 1
    assert info["color_evidence"]["output_profile"] == "sRGB"
    assert info["color_evidence"]["status"] in {"assumed_srgb", "converted_to_srgb"}
    dzi = ET.fromstring(reader.dzi(REAL_SVS))
    assert dzi.attrib["Format"] == "jpeg"
    assert dzi.find("dzi:Size", DZI_NS).attrib == {"Width": "2220", "Height": "2967"}
    jpeg, _ = reader.tile(REAL_SVS, math.ceil(math.log2(2967)), 0, 0)
    with _assert_srgb(jpeg, "JPEG") as image:
        assert image.size == (255, 255)


class _FakeSlide:
    dimensions = (64, 64)
    level_dimensions = ((64, 64),)
    level_downsamples = (1.0,)
    properties = {"openslide.vendor": "test-native"}

    def __init__(self, *, fail=False, gate=None, entered=None):
        self.fail = fail
        self.gate = gate
        self.entered = entered
        self.closed = False
        self.closed_while_active = False
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()

    def read_region(self, location, level, size):
        with self.lock:
            assert not self.closed
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.entered:
                self.entered.set()
            if self.gate:
                assert self.gate.wait(5), "Test failed to release fake image read"
            if self.fail:
                raise openslide.OpenSlideError("latched test failure")
            return Image.new("RGBA", size, (10, 20, 30, 255))
        finally:
            with self.lock:
                self.active -= 1

    def get_best_level_for_downsample(self, downsample):
        return 0

    def close(self):
        with self.lock:
            self.closed_while_active = self.active != 0
            self.closed = True


@pytest.mark.parametrize("level,native,step", [(15, 1, 4), (13, 2, 16), (12, 3, 32)])
def test_rounded_native_tile_reads_one_output_tile_and_preserves_overlap(
    reader, monkeypatch, tmp_path, level, native, step,
):
    # The scanner truncates dimensions. Computing a scalar downsample from
    # both axes gives 4.000043, 16.001755 and 32.003510 instead of 4, 16, 32.
    slide = _FakeSlide()
    slide.dimensions = (70984, 46885)
    slide.level_dimensions = (slide.dimensions, (17746, 11721), (4436, 2930), (2218, 1465))
    slide.level_downsamples = tuple((70984 / w + 46885 / h) / 2 for w, h in slide.level_dimensions)
    slide.get_best_level_for_downsample = lambda d: max(i for i, v in enumerate(slide.level_downsamples) if v <= d)
    calls = []
    def read(location, index, size):
        calls.append((location, index, size))
        result = Image.new("RGBA", size, (27, 98, 122, 255))
        result.info["icc_profile"] = SRGB
        return result
    slide.read_region = read
    monkeypatch.setattr(openslide, "OpenSlide", lambda path: slide)
    path = tmp_path / "rounded.svs"
    path.touch()
    for column in (1, 2):
        data, info = reader.tile(path, level, column, 1)
        with _assert_srgb(data, "JPEG") as image:
            assert image.size == (256, 256)
        assert info["color_evidence"]["status"] == "converted_to_srgb"
    assert calls == [((x * step, 253 * step), native, (256, 256)) for x in (253, 507)]


def test_rounded_native_tile_preserves_partial_edge_and_other_sampling(reader, tmp_path):
    import numpy as np
    import tifffile

    path = tmp_path / "rounded.tif"
    with tifffile.TiffWriter(path) as writer:
        for i, (w, h, color) in enumerate([(3073, 2065, (202, 5, 5)), (768, 516, (5, 5, 202))]):
            pixels = np.full((h, w, 3), color, dtype=np.uint8)
            if i:
                # A horizontal intensity ramp crossing the two-tile overlap.
                pixels[:, 500:516] = np.arange(16, dtype=np.uint8)[None, :, None] * 12
            writer.write(pixels, tile=(128, 128), photometric="rgb", subfiletype=i, metadata=None)
    # The 769 x 517 DZI level has one extra column and row. Its corner must
    # neither turn white nor switch back to the other (red) pyramid level.
    tile, _ = reader.tile(path, 10, 3, 2)
    with _assert_srgb(tile, "JPEG") as image:
        assert image.size == (8, 10)
        assert image.getextrema()[2][0] >= 195 and image.getextrema()[0][1] <= 10
    left, _ = reader.tile(path, 10, 1, 1)
    right, _ = reader.tile(path, 10, 2, 1)
    with _assert_srgb(left, "JPEG") as a, _assert_srgb(right, "JPEG") as b:
        for offset, expected in enumerate((84, 96)):
            # A small tolerance allows native subpixel sampling and JPEG.
            assert a.getpixel((254 + offset, 128))[1] == pytest.approx(expected, abs=9)
            assert b.getpixel((offset, 128))[1] == pytest.approx(expected, abs=9)
    _, info = reader.region(path, {"x": 0, "y": 0, "width": 512, "height": 512},
                            {"output_size_px": [128, 128]})
    assert info["recipe"]["native_level"] == 0


@pytest.mark.parametrize("dimensions,scale", [
    ((17746, 11719), 4.00038),  # only one axis fits
    ((17746, 11721), 4.003),    # inconsistent downsample accumulates many pixels of drift
    ((17570, 11605), 4.04),     # genuinely non-dyadic level
])
def test_irregular_native_tile_keeps_deepzoom_sampling(reader, monkeypatch, tmp_path, dimensions, scale):
    slide = _FakeSlide()
    slide.dimensions = (70984, 46885)
    slide.level_dimensions = (slide.dimensions, dimensions)
    slide.level_downsamples = (1., scale)
    calls = []
    def read(location, index, size):
        calls.append((location, index, size))
        return Image.new("RGBA", size)
    slide.read_region = read
    monkeypatch.setattr(openslide, "OpenSlide", lambda path: slide)
    path = tmp_path / "irregular.svs"
    path.touch()
    reader.tile(path, 15, 2, 1)
    assert calls == [((2028, 1012), 0, (1024, 1024))]


def test_native_handle_cache_is_bounded_and_lru(monkeypatch, tmp_path):
    handles = []
    max_live = 0

    def open_slide(path):
        nonlocal max_live
        handle = _FakeSlide()
        handles.append(handle)
        max_live = max(max_live, sum(not item.closed for item in handles))
        return handle

    monkeypatch.setattr(openslide, "OpenSlide", open_slide)
    reader = ImageReader(capacity=2)
    paths = [tmp_path / f"slide-{index}.svs" for index in range(3)]
    for path in paths:
        path.write_bytes(b"test slide")
    try:
        reader.inspect(paths[0], "slide")
        reader.inspect(paths[1], "slide")
        reader.inspect(paths[0], "slide")  # Touch A so B is the least recently used.
        reader.inspect(paths[2], "slide")
        assert len(reader._handles) == 2
        assert handles[1].closed
        assert not handles[0].closed
        assert max_live == 2
    finally:
        reader.close()
    assert all(handle.closed and not handle.closed_while_active for handle in handles)


def test_latching_native_error_evicts_handle(monkeypatch, tmp_path):
    handles = []

    def open_slide(path):
        handle = _FakeSlide(fail=not handles)
        handles.append(handle)
        return handle

    monkeypatch.setattr(openslide, "OpenSlide", open_slide)
    path = tmp_path / "broken.svs"
    path.write_bytes(b"test slide")
    reader = ImageReader(capacity=1)
    try:
        with pytest.raises(AppError) as error:
            reader.inspect(path, "slide")
        assert error.value.code == "resource_unavailable"
        assert handles[0].closed
        assert not reader._handles
        assert reader.inspect(path, "slide")["reader"] == "openslide"
        assert len(handles) == 2
    finally:
        reader.close()


def test_new_handle_metadata_failure_is_closed_before_cache_admission(monkeypatch, tmp_path):
    class BrokenMetadata(_FakeSlide):
        @property
        def properties(self):
            raise openslide.OpenSlideError("latched metadata failure")

    handle = BrokenMetadata()
    monkeypatch.setattr(openslide, "OpenSlide", lambda path: handle)
    path = tmp_path / "bad-metadata.svs"
    path.write_bytes(b"test slide")
    reader = ImageReader()
    try:
        with pytest.raises(AppError) as error:
            reader.inspect(path, "slide")
        assert error.value.code == "resource_unavailable"
        assert handle.closed
        assert not reader._handles
    finally:
        reader.close()


def test_one_handle_is_serialized_and_close_waits_for_native_read(monkeypatch, tmp_path):
    gate, entered = threading.Event(), threading.Event()
    handle = _FakeSlide(gate=gate, entered=entered)
    monkeypatch.setattr(openslide, "OpenSlide", lambda path: handle)
    path = tmp_path / "slow.svs"
    path.write_bytes(b"test slide")
    reader = ImageReader(capacity=1)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(reader.inspect, path, "slide")
        try:
            assert entered.wait(3)
            second = pool.submit(reader.inspect, path, "slide")
            closing = pool.submit(reader.close)
            assert not closing.done()
            assert not handle.closed
        finally:
            gate.set()
        assert first.result(timeout=3)["dimensions_l0"] == [64, 64]
        try:
            second.result(timeout=3)
        except AppError as error:
            assert error.code == "reader_closed"
        closing.result(timeout=3)
    assert handle.max_active == 1
    assert handle.closed and not handle.closed_while_active


def test_cached_small_slide_reopens_when_file_changes(reader, tmp_path):
    path = _png(tmp_path / "changing.png", size=(10, 10), color=(255, 0, 0))
    region = {"x": 0, "y": 0, "width": 10, "height": 10}
    first, _ = reader.region(path, region, {"output_size_px": [10, 10]})
    old = path.stat()
    _png(path, size=(10, 10), color=(0, 0, 255))
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 1_000_000_000))
    second, _ = reader.region(path, region, {"output_size_px": [10, 10]})
    with _assert_srgb(first) as red, _assert_srgb(second) as blue:
        assert red.getpixel((5, 5)) == (255, 0, 0)
        assert blue.getpixel((5, 5)) == (0, 0, 255)


def test_changed_during_native_read_discards_result_and_evicts(monkeypatch, tmp_path):
    path = tmp_path / "changed.svs"
    path.write_bytes(b"before")
    handle = _FakeSlide()
    original = handle.read_region

    def changing_read(*args):
        result = original(*args)
        path.write_bytes(b"changed while reading")
        return result

    handle.read_region = changing_read
    monkeypatch.setattr(openslide, "OpenSlide", lambda path: handle)
    reader = ImageReader()
    try:
        with pytest.raises(AppError) as error:
            reader.inspect(path, "slide")
        assert error.value.code == "resource_changed"
        assert handle.closed
        assert not reader._handles
    finally:
        reader.close()


def test_closed_reader_and_bad_arguments_report_application_errors(tmp_path):
    path = _png(tmp_path / "small.png", size=(10, 10))
    reader = ImageReader()
    with pytest.raises(AppError):
        reader.inspect(path, "other")
    for value in [0, -1, True, 1.0, 20000]:
        with pytest.raises(AppError):
            reader.asset(path, max_size=value)
    reader.close()
    reader.close()
    for read in [lambda: reader.inspect(path, "slide"), lambda: reader.asset(path), lambda: reader.dzi(path)]:
        with pytest.raises(AppError) as error:
            read()
        assert error.value.code == "reader_closed"
    for capacity in [0, -1, 1.0, True]:
        with pytest.raises(AppError):
            ImageReader(capacity)
