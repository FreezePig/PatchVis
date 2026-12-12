"""Deterministic rectangle normalization, sampling recipes, and placement."""

from copy import deepcopy
import math

from pydantic import ValidationError

from .contracts import Geometry, Sampling
from .errors import AppError

_GEOMETRY_FIELDS = {"x", "y", "width", "height"}


def _geometry(value: dict) -> Geometry:
    try:
        return Geometry.model_validate(value)
    except (ValidationError, TypeError, ValueError) as exc:
        raise AppError("invalid_geometry", f"Expected an integer level-0 rectangle: {exc}") from exc


def _sampling(value: dict) -> Sampling:
    try:
        return Sampling.model_validate(value)
    except (ValidationError, TypeError, ValueError) as exc:
        raise AppError("unsupported_sampling", f"Only bounded output_size_px=[width,height] is supported: {exc}") from exc


def _finite_number(value: object) -> bool:
    if type(value) is int:
        return True
    return type(value) is float and math.isfinite(value)


def normalize_geometry(raw: dict) -> tuple[dict, list[dict]]:
    """Convert third-party floats by flooring origins and ceiling far edges.

    Bounds belong to build_recipe, where the slide dimensions are known. A
    normalization issue retains the complete original geometry, even for an
    integral float, so an importer need never discard the source coordinates.
    """
    if not isinstance(raw, dict) or set(raw) != _GEOMETRY_FIELDS:
        raise AppError("invalid_geometry", "Geometry requires only x, y, width, and height")
    if any(not _finite_number(raw[key]) for key in _GEOMETRY_FIELDS):
        raise AppError("invalid_geometry", "Geometry values must be finite numbers, excluding booleans")
    x, y, width, height = (raw[key] for key in ("x", "y", "width", "height"))
    if width <= 0 or height <= 0:
        raise AppError("invalid_geometry", "Geometry width and height must be positive")
    try:
        right, bottom = x + width, y + height
        if not _finite_number(right) or not _finite_number(bottom):
            raise ValueError("Non-finite far edge")
        left, top = math.floor(x), math.floor(y)
        normalized = {"x": left, "y": top, "width": math.ceil(right) - left, "height": math.ceil(bottom) - top}
        result = _geometry(normalized).model_dump()
    except (OverflowError, ValueError) as exc:
        raise AppError("invalid_geometry", "Geometry has unrepresentable or empty boundaries") from exc
    issues = []
    if any(type(value) is float for value in raw.values()):
        issues.append({
            "code": "geometry_normalized",
            "message": "Floored the origin and ceiled the far edge in level-0 pixels",
            "raw_geometry": deepcopy(raw),
            "geometry_l0": result.copy(),
            "rounding": "floor_origin_ceil_far_edge",
        })
    return result, issues


def _metadata(metadata: dict) -> tuple[tuple[int, int], list[dict]]:
    """Validate scales without assuming a power-of-two native pyramid."""
    if not isinstance(metadata, dict):
        raise AppError("invalid_metadata", "Slide metadata must be an object")
    dimensions = metadata.get("dimensions_l0")
    if (
        not isinstance(dimensions, (list, tuple))
        or len(dimensions) != 2
        or any(type(value) is not int or value <= 0 for value in dimensions)
    ):
        raise AppError("invalid_metadata", "dimensions_l0 must contain two positive integers")
    levels = metadata.get("native_levels")
    if not isinstance(levels, list) or not levels:
        raise AppError("invalid_metadata", "native_levels must contain the native level-zero scale")
    parsed = []
    seen = set()
    for entry in levels:
        if not isinstance(entry, dict) or not {"level", "scale_x", "scale_y"}.issubset(entry):
            raise AppError("invalid_metadata", "Each native level requires level, scale_x, and scale_y")
        level, sx, sy = entry["level"], entry["scale_x"], entry["scale_y"]
        if type(level) is not int or level < 0 or level in seen:
            raise AppError("invalid_metadata", "Native levels must have unique nonnegative integer indices")
        try:
            valid_scale = all(_finite_number(value) and 1 <= value <= 1e15 for value in (sx, sy))
        except (TypeError, OverflowError):
            valid_scale = False
        if not valid_scale:
            raise AppError("invalid_metadata", "Native scales must be finite numbers at least one")
        seen.add(level)
        parsed.append({"level": level, "scale_x": sx, "scale_y": sy})
    parsed.sort(key=lambda entry: entry["level"])
    if parsed[0] != {"level": 0, "scale_x": 1, "scale_y": 1}:
        raise AppError("invalid_metadata", "Native level 0 must have unit x and y scales")
    if any(
        current[axis] < previous[axis]
        for previous, current in zip(parsed, parsed[1:])
        for axis in ("scale_x", "scale_y")
    ):
        raise AppError("invalid_metadata", "Native scales must not decrease at coarser levels")
    return (dimensions[0], dimensions[1]), parsed


def build_recipe(geometry: dict, sampling: dict, metadata: dict) -> dict:
    rect, sample = _geometry(geometry), _sampling(sampling)
    dimensions, levels = _metadata(metadata)
    if rect.x < 0 or rect.y < 0 or rect.x + rect.width > dimensions[0] or rect.y + rect.height > dimensions[1]:
        raise AppError("invalid_geometry", "The rectangle must lie entirely within the level-0 slide bounds")
    out_width, out_height = sample.output_size_px
    try:
        target_x, target_y = rect.width / out_width, rect.height / out_height
        candidates = [entry for entry in levels if entry["scale_x"] <= target_x and entry["scale_y"] <= target_y]
        level = candidates[-1] if candidates else levels[0]
        exact_width, exact_height = rect.width / level["scale_x"], rect.height / level["scale_y"]
        if not math.isfinite(exact_width) or not math.isfinite(exact_height):
            raise ValueError("Non-finite sampling footprint")
        read_size = [math.ceil(exact_width), math.ceil(exact_height)]
    except (OverflowError, ValueError, ZeroDivisionError) as exc:
        raise AppError("invalid_geometry", "Rectangle is too large to represent a finite sampling footprint") from exc
    return {
        "pipeline_version": "region-v1",
        "native_level": level["level"],
        "read_location_l0": [rect.x, rect.y],
        "read_size_level": read_size,
        "crop_box_level": [0, 0, exact_width, exact_height],
        "output_size_px": list(sample.output_size_px),
        "resampling": "bilinear",
        "color_policy": "srgb-v1",
        "alpha_background_rgb": [255, 255, 255],
        "out_of_bounds": "reject",
    }


def patch_transform(geometry: dict, size: list | tuple) -> list[list[int | float]]:
    rect = _geometry(geometry)
    if not isinstance(size, (list, tuple)):
        raise AppError("unsupported_sampling", "Patch size must contain two positive integers")
    sample = _sampling({"output_size_px": list(size)})
    try:
        sx, sy = rect.width / sample.output_size_px[0], rect.height / sample.output_size_px[1]
        if not math.isfinite(sx) or not math.isfinite(sy):
            raise ValueError("Non-finite transform")
    except (OverflowError, ValueError) as exc:
        raise AppError("invalid_transform", "Patch geometry is too large for a finite transform") from exc
    return [[sx, 0, rect.x], [0, sy, rect.y], [0, 0, 1]]


def validate_transform(transform: list, geometry: dict, size: list | tuple) -> None:
    expected = patch_transform(geometry, size)
    if (
        not isinstance(transform, (list, tuple))
        or len(transform) != 3
        or any(not isinstance(row, (list, tuple)) or len(row) != 3 for row in transform)
        or any(not _finite_number(value) for row in transform for value in row)
    ):
        raise AppError("invalid_transform", "Transform must be a finite numeric 3-by-3 matrix")
    if (
        transform[0][1] != 0 or transform[1][0] != 0
        or list(transform[2]) != [0, 0, 1]
        or transform[0][0] <= 0 or transform[1][1] <= 0
    ):
        raise AppError("invalid_transform", "Only positive axis-aligned scaling and translation are supported")
    try:
        matches = all(
            math.isclose(actual, wanted, rel_tol=1e-12, abs_tol=1e-9)
            for actual_row, expected_row in zip(transform, expected)
            for actual, wanted in zip(actual_row, expected_row)
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise AppError("invalid_transform", "Transform entries are outside the supported numeric range") from exc
    if not matches:
        raise AppError("invalid_transform", "Transform does not match the patch geometry and output dimensions")
