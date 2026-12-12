"""Synthetic regression cases for the coordinate tissue estimator."""
from __future__ import annotations

import math

import numpy as np
import pytest

from patchvis.application import coordinate_tissue
from patchvis.application.coordinate_tissue import TissueEstimator
from patchvis.domain.errors import AppError


_TISSUE = (170, 60, 130)


def _split(width, height, foreground_columns):
    rgb = np.full((height, width, 3), 255, dtype=np.uint8)
    rgb[:, :foreground_columns] = _TISSUE
    return rgb


def _reader(native, downsample, calls):
    def read(bounds):
        calls.append(bounds)
        left, top, right, bottom = bounds
        x, y = math.floor(left / downsample), math.floor(top / downsample)
        width = math.ceil((right - left) / downsample)
        height = math.ceil((bottom - top) / downsample)
        return np.ascontiguousarray(native[y:y + height, x:x + width])
    return read


def test_missing_opencv_leaves_an_actionable_tissue_error(monkeypatch):
    monkeypatch.setattr(coordinate_tissue, "cv2", None)
    with pytest.raises(AppError, match="opencv-python-headless") as caught:
        TissueEstimator(_split(16, 16, 8), 16, 16)
    assert caught.value.code == "tissue_estimation_unavailable"
    assert caught.value.status == 503


@pytest.mark.parametrize("color,expected", [(255, 0), ((250, 248, 244), 0), ((10, 2, 6), 0), (_TISSUE, 1)])
def test_uniform_slide_scores_without_detail_reads(color, expected):
    rgb = np.empty((32, 48, 3), dtype=np.uint8)
    rgb[:] = color
    if expected:
        rgb[:, ::2] = (170, 65, 130)  # A narrow saturation range is still solid tissue.

    def read(bounds):
        pytest.fail(f"A uniform overview should never request detail at {bounds}")

    result = TissueEstimator(rgb, 192, 128, read_detail=read, detail_downsample=2)
    assert result.fraction(0, 0, 192) == expected
    assert result.refined_regions == 0
    assert not result.refinement_limited


def test_coarse_cleanup_keeps_edge_tissue_and_removes_small_artifacts():
    rgb = _split(104, 96, 0)
    rgb[10:70, :64] = _TISSUE
    rgb[10:20, 28] = 255  # Narrow slit connected to the exterior.
    rgb[24:29, 12:17] = 255  # Small enclosed hole.
    rgb[36:52, 34:50] = 255  # Large enclosed hole.
    rgb[40:48, :7] = 255  # Exterior background on the slide edge.
    rgb[28, 64:70] = _TISSUE  # Thin protrusion attached to tissue.
    rgb[12:15, 76:79] = _TISSUE  # Small isolated component.
    rgb[22:28, 77:83] = _TISSUE  # Large enough to keep after opening.
    rgb[55:60, 26:31] = (10, 2, 6)  # Dark scanner void inside tissue.
    result = TissueEstimator(rgb, 104, 96)

    for x, y in [(0, 25), (28, 15), (14, 26), (80, 24)]:
        assert result.fraction(x, y, 1) == 1, (x, y)
    for x, y in [(42, 42), (2, 44), (68, 28), (77, 13), (28, 57)]:
        assert result.fraction(x, y, 1) == 0, (x, y)


def test_fraction_uses_existing_window_clipping_and_inclusive_coarse_cells():
    result = TissueEstimator(_split(128, 64, 64), 256, 128)
    assert result.fraction(-8, 16, 12) == 1
    assert result.fraction(123, 40, 8) == .6
    assert result.fraction(300, 130, 12) == 0


@pytest.mark.parametrize("foreground_columns,reads", [(6, 0), (30, 1), (54, 0)])
def test_only_strictly_mixed_coarse_tiles_are_eligible(foreground_columns, reads):
    overview = _split(60, 48, foreground_columns)
    calls = []
    result = TissueEstimator(overview, 240, 192, detail_downsample=1,
                             read_detail=_reader(_split(240, 192, 0), 1, calls))
    assert len(calls) == reads
    assert result.refined_regions == 0


@pytest.mark.parametrize("pattern", ["unimodal", "weak_second_mode"])
def test_local_histogram_must_support_two_distinct_classes(pattern):
    if pattern == "unimodal":
        # A broad unimodal histogram still has an Otsu split and high variance.
        sat = np.random.default_rng(29).normal(110, 19, (192, 240)).clip(0, 255).astype(np.uint8)
        native = _split(240, 192, 0)
        native[:, :, 1:] = (255 - sat)[:, :, None]
    else:
        native = _split(240, 192, 12)
    overview = _split(60, 48, 30)
    calls = []
    result = TissueEstimator(overview, 240, 192, detail_downsample=1,
                             read_detail=_reader(native, 1, calls))
    assert calls == [(0, 0, 240, 192)]
    assert result.refined_regions == 0
    assert result.fraction(116, 44, 4) == 1
    assert result.fraction(120, 44, 4) == 0


def test_aligned_boundary_gets_fractional_refinement_with_globally_anchored_scope():
    overview = _split(128, 64, 64)
    native = _split(512, 256, 257)
    native[:, 257:] = (255, 215, 215)  # The dominant low peak can be above the coarse floor.
    native[40:96, 28:56] = 255  # Detail away from the boundary should be left coarse.
    calls = []
    result = TissueEstimator(overview, 1024, 512, detail_downsample=2,
                             read_detail=_reader(native, 2, calls))
    assert calls == [(0, 0, 640, 512), (384, 0, 1024, 512)]
    assert result.refined_regions == 1
    assert not result.refinement_limited
    assert result.fraction(504, 192, 8) == 1
    assert result.fraction(512, 192, 8) == .25
    assert result.fraction(520, 192, 8) == 0
    assert result.fraction(80, 112, 8) == 1

    scoped_calls = []
    scoped = TissueEstimator(overview, 1024, 512, detail_downsample=2, scope=(512, 192, 520, 200),
                             read_detail=_reader(native, 2, scoped_calls))
    assert scoped_calls == [calls[1]]
    assert scoped.refined_regions == 1
    assert scoped.fraction(512, 192, 8) == scoped.fraction(512, 320, 8) == .25


def test_fractional_native_downsample_preserves_level_zero_alignment():
    calls = []
    result = TissueEstimator(_split(12, 10, 6), 53, 43, detail_downsample=2.5,
                             read_detail=_reader(_split(22, 18, 11), 2.5, calls))
    assert calls == [(0, 0, 53, 43)]
    assert result.refined_regions == 1
    # The native boundary is x=27.5. The scored overview cell starts at x=26.5.
    assert result.fraction(27, 20, 1) == pytest.approx(12 / 53)


def test_total_native_pixel_budget_preserves_refinement_already_done(monkeypatch):
    monkeypatch.setattr(coordinate_tissue, "_DETAIL_PIXEL_BUDGET", 320 * 256 + 1)
    calls = []
    result = TissueEstimator(_split(128, 64, 64), 1024, 512, detail_downsample=2,
                             read_detail=_reader(_split(512, 256, 255), 2, calls))
    assert calls == [(0, 0, 640, 512)]
    assert result.refinement_limited
    assert result.refined_regions == 1
    assert result.fraction(504, 192, 8) == .75


def test_large_native_scale_shrinks_the_tile_reads():
    calls = []

    def read(bounds):
        left, top, right, bottom = bounds
        assert 0 < right - left <= 768
        assert 0 < bottom - top <= 768
        calls.append(bounds)
        return _split(right - left, bottom - top, 0)

    TissueEstimator(_split(128, 64, 64), 8192, 4096, detail_downsample=1, read_detail=read,
                    scope=(4090, 1200, 4102, 1201))
    assert calls


def test_cancellation_after_detail_read_skips_fine_processing(monkeypatch):
    class Cancelled(Exception):
        pass

    def check():
        if calls:
            raise Cancelled

    def unexpected_threshold(samples):
        pytest.fail("Cancelled reads must not enter local histogram processing")

    monkeypatch.setattr(coordinate_tissue, "_detail_threshold", unexpected_threshold)
    calls = []
    with pytest.raises(Cancelled):
        TissueEstimator(_split(128, 64, 64), 1024, 512, detail_downsample=2, check=check,
                        read_detail=_reader(_split(512, 256, 257), 2, calls))
    assert calls == [(0, 0, 640, 512)]
