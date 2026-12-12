"""Physical calibration claims attached to immutable PathoDynamics pixels."""
from __future__ import annotations

from copy import deepcopy
import math

from pydantic import ValidationError

from patchvis.domain.contracts import Geometry, Sampling
from patchvis.domain.errors import AppError


def _positive(value):
    try:
        return type(value) in {int, float} and math.isfinite(value) and value > 0
    except (ValueError, OverflowError):
        return False


def _close(actual, expected):
    return math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-12)


def objective_power(slide, metadata):
    """An optional objective comes from explicit workspace/slide metadata only."""
    if "scan_magnification" in slide:
        value, source = slide["scan_magnification"], "workspace"
    else:
        value, source = metadata.get("objective_power"), "slide_metadata"
    if value is None:
        return {}
    if not _positive(value):
        raise AppError("invalid_physical_scale", "Objective power must be finite and positive when provided", 422)
    return {"objective_power": value, "objective_power_source": source}


def validate_physical_scale(value, geometry, size, metadata):
    """Validate round-based coverage without consulting slide MPP or guessing an objective."""
    def invalid(message):
        raise AppError("invalid_physical_scale", message, 422)

    required = {"source", "reference_mpp", "native_mpp", "effective_mpp", "field_um", "small_upsampling"}
    optional = {"objective_power", "objective_power_source", "effective_magnification"}
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - required - optional:
        invalid("physical_scale requires source, reference_mpp, native_mpp, effective_mpp, field_um and small_upsampling")
    if value["source"] != "pathodynamics-h5" or not _positive(value["reference_mpp"]):
        invalid("physical_scale must declare pathodynamics-h5 and a finite positive reference_mpp")
    for field in ("native_mpp", "effective_mpp", "field_um"):
        pair = value[field]
        if not isinstance(pair, list) or len(pair) != 2 or not all(_positive(v) for v in pair):
            invalid(f"{field} must contain two finite positive numbers")
    try:
        rect = Geometry.model_validate(geometry)
        output = Sampling(output_size_px=size).output_size_px
    except (ValidationError, TypeError, ValueError) as exc:
        invalid(f"Invalid physical-scale geometry or sampling: {exc}")
    if rect.x < 0 or rect.y < 0 or rect.width != rect.height or output[0] != output[1]:
        invalid("PathoDynamics requires nonnegative origins, square coverage and square output")
    native_x, native_y = value["native_mpp"]
    reference = value["reference_mpp"]
    try:
        if abs(native_y / native_x - 1) > .01 + 1e-12:
            invalid("Native x/y MPP must agree within 1%")
        if native_x / reference > 1.01 + 1e-12:
            invalid("PathoDynamics permits at most 1% native-MPP upsampling")
        if type(value["small_upsampling"]) is not bool or value["small_upsampling"] != (native_x > reference):
            invalid("small_upsampling must state whether native_mpp_x exceeds reference_mpp")
        if rect.width != round(output[0] * reference / native_x):
            invalid("Coverage must equal round(reference_size * reference_mpp / native_mpp_x)")
        fields = [rect.width * native_x, rect.height * native_y]
        effective = [fields[axis] / output[axis] for axis in (0, 1)]
        if not all(_positive(v) for v in fields + effective):
            invalid("Physical coverage is outside the finite numeric range")
        if not all(_close(v, expected) for v, expected in zip(value["field_um"], fields)):
            invalid("field_um disagrees with immutable geometry and native MPP")
        if not all(_close(v, expected) for v, expected in zip(value["effective_mpp"], effective)):
            invalid("effective_mpp disagrees with immutable geometry and output dimensions")
        present = optional & value.keys()
        if present:
            if present != optional:
                invalid("Objective power, its source and effective magnification must be provided together")
            objective, source = value["objective_power"], value["objective_power_source"]
            if not _positive(objective) or not isinstance(source, str) or source not in {"workspace", "slide_metadata"}:
                invalid("Objective power requires a finite positive value and workspace or slide_metadata source")
            if source == "slide_metadata" and (not _positive(metadata.get("objective_power")) or objective != metadata["objective_power"]):
                invalid("Objective power disagrees with slide metadata.objective_power")
            pair = value["effective_magnification"]
            expected = [objective * output[0] / rect.width, objective * output[1] / rect.height]
            if (not isinstance(pair, list) or len(pair) != 2 or not all(_positive(v) for v in pair)
                    or not all(_positive(v) for v in expected)
                    or not all(_close(v, wanted) for v, wanted in zip(pair, expected))):
                invalid("Effective magnification disagrees with objective power, coverage and output dimensions")
    except (OverflowError, ValueError, ZeroDivisionError) as exc:
        invalid(f"Physical scale is outside the supported numeric range: {exc}")
    return deepcopy(value)
