"""Magnification claims belong to immutable, geometrically verified pixels."""
from __future__ import annotations

import math

from patchvis.domain.contracts import Geometry, Sampling
from patchvis.domain.errors import AppError
from patchvis.domain.geometry import normalize_geometry


def _positive(value):
    try:
        return type(value) in {int, float} and math.isfinite(value) and value > 0
    except (ValueError, OverflowError):
        return False


def scan_magnification(slide, metadata):
    if "scan_magnification" in slide:
        value, source = slide["scan_magnification"], "workspace"
    else:
        value, source = metadata.get("objective_power"), "slide_metadata"
    if not _positive(value):
        raise AppError("missing_scan_magnification",
            "A finite positive scan magnification is required: specify slides[].scan_magnification "
            "or provide slide metadata.objective_power; MPP is not used to infer magnification", 422)
    return value, source


def validate_magnification(value, geometry, size, metadata):
    """Check both the requested footprint and the effective, rounded scale."""
    def invalid(message):
        raise AppError("invalid_magnification", message, 422)
    if not isinstance(value, dict) or set(value) != {"target", "scan", "effective", "scan_source"}:
        invalid("magnification requires only target, scan, effective and scan_source")
    target, scan, effective, source = (value[k] for k in ("target", "scan", "effective", "scan_source"))
    if not _positive(target) or target > 1000 or not _positive(scan):
        invalid("Target magnification must be finite, positive and <=1000; scan must be finite and positive")
    if target > scan:
        invalid("Target magnification cannot exceed scan magnification")
    if not isinstance(source, str) or source not in {"workspace", "slide_metadata"}:
        invalid("scan_source must be workspace or slide_metadata")
    if source == "slide_metadata" and (not _positive(metadata.get("objective_power")) or scan != metadata["objective_power"]):
        invalid("Scan magnification disagrees with slide metadata.objective_power")
    if not isinstance(effective, list) or len(effective) != 2 or not all(_positive(v) for v in effective):
        invalid("effective magnification must contain two finite positive numbers")
    rect = Geometry.model_validate(geometry)
    output = Sampling(output_size_px=size).output_size_px
    if rect.x < 0 or rect.y < 0:
        invalid("Magnification coordinates require nonnegative level-0 origins")
    try:
        expected, _ = normalize_geometry({"x": rect.x, "y": rect.y,
            "width": output[0] * scan / target, "height": output[1] * scan / target})
        scales = [scan * output[0] / rect.width, scan * output[1] / rect.height]
    except (OverflowError, ValueError, AppError) as exc:
        invalid(f"Magnification has an unrepresentable footprint: {exc}")
    if expected != geometry:
        invalid("Magnification does not match the floor-origin/ceil-far-edge geometry and output dimensions")
    if not all(math.isclose(actual, wanted, rel_tol=1e-12, abs_tol=1e-9)
               for actual, wanted in zip(effective, scales)):
        invalid("Effective magnification disagrees with the immutable source geometry and output dimensions")
    return {"target": target, "scan": scan, "effective": list(effective), "scan_source": source}
