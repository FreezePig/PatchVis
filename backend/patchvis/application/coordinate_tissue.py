"""Estimate patch tissue fractions from an overview and optional native detail."""
from __future__ import annotations

from collections.abc import Callable
import math

import numpy as np

from patchvis.domain.errors import AppError

try:
    import cv2
except ImportError:
    cv2 = None

if cv2 is not None:
    cv2.setNumThreads(1)

TISSUE_METHOD = "sRGB HSV saturation Otsu, morphology, and native boundary refinement v2"

_SATURATION_FLOOR = 20  # OpenCV scales HSV saturation and value to 0–255.
_MIN_VALUE = 20  # Exclude black scanner voids from thresholding and hole filling.
_ELLIPSE = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)) if cv2 is not None else None
_MAX_HOLE_AREA = 64
_MIN_COMPONENT_AREA = 12
_MAX_BLOCK_SIDE = 64  # In overview cells.
_MAX_DETAIL_SIDE = 768  # In native pixels, including the halo.
_DETAIL_PIXEL_BUDGET = 32_000_000

_Bounds = tuple[int, int, int, int]


def _saturation(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    return hsv[:, :, 1], hsv[:, :, 2] >= _MIN_VALUE


def _otsu_threshold(samples: np.ndarray) -> int:
    threshold, _ = cv2.threshold(samples, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    return max(_SATURATION_FLOOR, int(threshold) + 1)


def _clean_mask(saturation: np.ndarray, valid: np.ndarray, threshold: int, check) -> np.ndarray:
    check()
    mask = ((saturation >= threshold) & valid).astype(np.uint8)
    if cv2.countNonZero(mask) in (0, mask.size):
        return mask

    # The default morphology border is neutral, so tissue can reach the slide edge.
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _ELLIPSE)
    mask &= valid
    check()
    _, labels, stats, _ = cv2.connectedComponentsWithStats(1 - mask, connectivity=8)
    # Fill only small enclosed holes. Any background label touching an edge is exterior.
    fill = stats[:, cv2.CC_STAT_AREA] <= _MAX_HOLE_AREA
    fill[0] = False
    fill[labels[0, :]] = fill[labels[-1, :]] = False
    fill[labels[:, 0]] = fill[labels[:, -1]] = False
    mask |= fill[labels]
    mask &= valid
    del labels

    check()
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, _ELLIPSE)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    # Scale down the area cutoff for very small inputs.
    minimum = max(1, min(_MIN_COMPONENT_AREA, mask.size // 16))
    keep = stats[:, cv2.CC_STAT_AREA] >= minimum
    keep[0] = False
    return keep[labels].astype(np.uint8)


def _mixed(foreground: int, total: int) -> bool:
    return .10 < foreground / total < .90


def _detail_threshold(samples: np.ndarray) -> int | None:
    if samples.size < 64 or int(samples.max()) - int(samples.min()) < 24:
        return None
    split = _otsu_threshold(samples)
    histogram = np.bincount(samples, minlength=256)
    smooth = np.convolve(histogram, [1, 2, 3, 4, 5, 4, 3, 2, 1], mode="same")
    previous, following = np.r_[0, smooth[:-1]], np.r_[smooth[1:], 0]
    peaks = (smooth >= previous) & (smooth >= following) & ((smooth > previous) | (smooth > following))
    peak_heights = np.where(peaks, smooth, 0)
    low = int(peak_heights[:split].argmax())
    high = split + int(peak_heights[split:].argmax())
    lower_peak = min(peak_heights[low], peak_heights[high])
    if lower_peak == 0 or high - low < 24:
        return None

    # Otsu always splits a histogram. Require two separated peaks with a broad,
    # low valley and enough support on each side before accepting a new split.
    start = max(_SATURATION_FLOOR, low + 4)
    valley = smooth[start:high - 3] <= .55 * lower_peak
    if np.count_nonzero(valley) < 3 or not _mixed(int(histogram[:split].sum()), samples.size):
        return None
    return split


def _area_fractions(mask: np.ndarray, x_edges: np.ndarray, y_edges: np.ndarray) -> np.ndarray:
    """Area-average native pixels within the central cells' fractional pixel edges."""
    height, width = mask.shape
    x = np.clip(x_edges, 0, width)
    y = np.clip(y_edges, 0, height)
    ix, iy = x.astype(np.intp), y.astype(np.intp)
    # A binary pixel contributes in proportion to its overlap. Bilinear
    # interpolation of the prefix sums gives the exact area at subpixel edges.
    ii = cv2.integral(mask, sdepth=cv2.CV_32S)
    columns = ii[:, ix]
    along_x = columns + (ii[:, np.minimum(ix + 1, width)] - columns) * (x - ix)
    rows = along_x[iy, :]
    corners = rows + (along_x[np.minimum(iy + 1, height), :] - rows) * (y - iy)[:, None]
    area = np.diff(x) * np.diff(y)[:, None]
    return np.clip(np.diff(np.diff(corners, axis=0), axis=1) / area, 0, 1)


def _ceil_div(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


class TissueEstimator:
    """Score square level-0 windows against a grid spanning the full slide.

    ``read_detail`` returns native sRGB pixels for half-open level-0 bounds.
    ``scope`` selects refinement tiles and leaves their grid and halos anchored
    to the slide. ``refinement_limited`` indicates that the read budget was
    exhausted or could not accommodate the next eligible tile.
    """

    def __init__(
        self,
        rgb: np.ndarray,
        width: int,
        height: int,
        *,
        read_detail: Callable[[_Bounds], np.ndarray] | None = None,
        detail_downsample: float | None = None,
        scope: _Bounds | None = None,
        check: Callable[[], None] = lambda: None,
    ):
        if cv2 is None:
            raise AppError(
                "tissue_estimation_unavailable",
                "Install opencv-python-headless in the PatchVis backend environment to enable tissue estimation.",
                status=503,
            )
        self.height, self.width = rgb.shape[:2]
        self.scale_x, self.scale_y = self.width / width, self.height / height
        self.refined_regions = 0
        self.refinement_limited = False

        check()
        saturation, valid = _saturation(rgb)
        samples = saturation[valid]
        threshold = _SATURATION_FLOOR
        # A narrow range can be uniformly stained tissue or uniform background.
        if samples.size and int(samples.max()) - int(samples.min()) >= 12:
            threshold = _otsu_threshold(samples)
        coarse = _clean_mask(saturation, valid, threshold, check)
        coverage = coarse
        if (read_detail is not None and detail_downsample is not None
                and 0 < detail_downsample < max(width / self.width, height / self.height)
                and 0 < cv2.countNonZero(coarse) < coarse.size):
            check()
            candidates = cv2.morphologyEx(coarse, cv2.MORPH_GRADIENT, _ELLIPSE).astype(bool)
            candidates |= valid & (saturation >= threshold - 8) & (saturation <= min(255, threshold + 8))
            coverage = self._refine(coarse, candidates, width, height, read_detail,
                                    detail_downsample, scope, check)

        check()
        self.integral = cv2.integral(coverage, sdepth=cv2.CV_64F)

    def _refine(self, coarse, candidates, width, height, read_detail, downsample, scope, check):
        sx0, sy0, sx1, sy1 = scope if scope is not None else (0, 0, width, height)
        sx0, sy0, sx1, sy1 = max(0, sx0), max(0, sy0), min(width, sx1), min(height, sy1)
        if sx0 >= sx1 or sy0 >= sy1:
            return coarse

        # A quarter-block halo gives an aligned boundary over 10% coverage on
        # either side. Leave room for rounding both the halo and read bounds.
        pixels_per_cell = max(width / self.width, height / self.height) / downsample
        available_cells = int((_MAX_DETAIL_SIDE - 2) / pixels_per_cell)
        block = max(1, min(_MAX_BLOCK_SIDE, (available_cells - 2) * 2 // 3))
        halo = _ceil_div(block, 4)
        first_col, first_row = sx0 * self.width // (width * block), sy0 * self.height // (height * block)
        last_col = _ceil_div(sx1 * self.width, width * block)
        last_row = _ceil_div(sy1 * self.height, height * block)

        active = np.logical_or.reduceat(candidates, np.arange(0, self.height, block), axis=0)
        active = np.logical_or.reduceat(active, np.arange(0, self.width, block), axis=1)
        ii = cv2.integral(coarse, sdepth=cv2.CV_32S)
        coverage = coarse.astype(np.float32)
        pixels_read = 0
        for row in range(first_row, last_row):
            check()
            top, bottom = row * block, min(self.height, (row + 1) * block)
            padded_top, padded_bottom = max(0, top - halo), min(self.height, bottom + halo)
            for col in np.flatnonzero(active[row, first_col:last_col]) + first_col:
                left = int(col) * block
                right = min(self.width, left + block)
                padded_left, padded_right = max(0, left - halo), min(self.width, right + halo)
                padded_area = (padded_bottom - padded_top) * (padded_right - padded_left)
                foreground = int(
                    ii[padded_bottom, padded_right] - ii[padded_top, padded_right]
                    - ii[padded_bottom, padded_left] + ii[padded_top, padded_left]
                )
                if not _mixed(foreground, padded_area):
                    continue

                x0 = padded_left * width // self.width
                y0 = padded_top * height // self.height
                x1 = _ceil_div(padded_right * width, self.width)
                y1 = _ceil_div(padded_bottom * height, self.height)
                read_width = math.ceil((x1 - x0) / downsample)
                read_height = math.ceil((y1 - y0) / downsample)
                if max(read_width, read_height) > _MAX_DETAIL_SIDE:
                    continue
                pixels_read += read_width * read_height
                if pixels_read > _DETAIL_PIXEL_BUDGET:
                    self.refinement_limited = True
                    return coverage
                self.refinement_limited = pixels_read == _DETAIL_PIXEL_BUDGET
                check()
                detail = read_detail((x0, y0, x1, y1))
                check()
                saturation, valid = _saturation(detail)
                threshold = _detail_threshold(saturation[valid])
                if threshold is None:
                    continue

                fine = _clean_mask(saturation, valid, threshold, check)
                x_edges = (np.arange(left, right + 1, dtype=np.float64) * width / self.width - x0) / downsample
                y_edges = (np.arange(top, bottom + 1, dtype=np.float64) * height / self.height - y0) / downsample
                fraction = _area_fractions(fine, x_edges, y_edges)
                region = coverage[top:bottom, left:right]
                replace = candidates[top:bottom, left:right] & (np.abs(fraction - region) > 1e-6)
                if replace.any():
                    region[replace] = fraction[replace]
                    self.refined_regions += 1
        return coverage

    def fraction(self, x, y, window):
        left = max(0, min(self.width - 1, math.floor(x * self.scale_x)))
        top = max(0, min(self.height - 1, math.floor(y * self.scale_y)))
        right = max(left + 1, min(self.width, math.ceil((x + window) * self.scale_x)))
        bottom = max(top + 1, min(self.height, math.ceil((y + window) * self.scale_y)))
        ii = self.integral
        count = ii[bottom, right] - ii[top, right] - ii[bottom, left] + ii[top, left]
        return min(1., max(0., float(count / ((bottom - top) * (right - left)))))
