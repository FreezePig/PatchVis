import json
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from patchvis.domain.contracts import AssetRef, Geometry, Sampling, SlideRef
from patchvis.domain.errors import AppError
from patchvis.domain.geometry import build_recipe, normalize_geometry, patch_transform, validate_transform

ROOT = Path(__file__).resolve().parents[2]
METADATA = {
    "dimensions_l0": [40000, 30000],
    "native_levels": [
        {"level": 0, "scale_x": 1, "scale_y": 1},
        {"level": 1, "scale_x": 2, "scale_y": 2},
        {"level": 2, "scale_x": 4, "scale_y": 4},
    ],
}
RECT = {"x": 100, "y": 200, "width": 1024, "height": 513}


def test_published_sampling_fixture():
    fixture = json.loads((ROOT / "examples/contracts/sampling-case.v1.json").read_text(encoding="utf-8"))
    raw = fixture["raw_import"]
    geometry, issues = normalize_geometry(raw["geometry_l0"])
    assert geometry == fixture["expected"]["geometry_l0"]
    assert issues[0]["raw_geometry"] == raw["geometry_l0"]
    assert issues[0]["geometry_l0"] == geometry
    assert build_recipe(geometry, raw["sampling"], fixture["source_metadata"]) == fixture["expected"]["recipe"]
    transform = patch_transform(geometry, raw["sampling"]["output_size_px"])
    assert transform == fixture["expected"]["patch_to_slide_l0"]
    validate_transform(transform, geometry, raw["sampling"]["output_size_px"])


def test_native_scales_are_not_assumed_to_be_powers_of_two():
    metadata = {
        "dimensions_l0": [4000, 3000],
        "native_levels": [
            {"level": 0, "scale_x": 1, "scale_y": 1},
            {"level": 1, "scale_x": 3.2, "scale_y": 3.1},
            {"level": 2, "scale_x": 6.5, "scale_y": 6.25},
        ],
    }
    recipe = build_recipe({"x": 1, "y": 2, "width": 650, "height": 320}, {"output_size_px": [200, 100]}, metadata)
    assert recipe["native_level"] == 1
    assert recipe["read_location_l0"] == [1, 2]
    assert recipe["read_size_level"] == [204, 104]
    assert recipe["crop_box_level"] == [0, 0, 650 / 3.2, 320 / 3.1]


def test_upscaling_uses_level_zero():
    recipe = build_recipe(RECT, {"output_size_px": [2048, 1026]}, METADATA)
    assert recipe["native_level"] == 0
    assert recipe["read_size_level"] == [1024, 513]


@pytest.mark.parametrize("field,value", [("x", 1.0), ("y", True), ("width", 2.0), ("height", 0)])
def test_core_geometry_is_strict(field, value):
    geometry = {**RECT, field: value}
    with pytest.raises(ValidationError):
        Geometry.model_validate(geometry)
    with pytest.raises(AppError) as error:
        build_recipe(geometry, {"output_size_px": [256, 128]}, METADATA)
    assert error.value.code == "invalid_geometry"


@pytest.mark.parametrize("geometry", [
    {**RECT, "x": -1}, {**RECT, "y": -1}, {**RECT, "x": 39999}, {**RECT, "y": 29999},
    {**RECT, "rotation": 90}, {**RECT, "units": "microns"}, None, [],
])
def test_out_of_bounds_and_unsupported_geometries_are_app_errors(geometry):
    with pytest.raises(AppError) as error:
        build_recipe(geometry, {"output_size_px": [256, 128]}, METADATA)
    assert error.value.code == "invalid_geometry"


@pytest.mark.parametrize("sampling", [
    {"output_size_px": [256.0, 128]}, {"output_size_px": [True, 128]},
    {"output_size_px": [0, 128]}, {"output_size_px": [1]}, {"output_size_px": [1, 2, 3]},
    {"output_size_px": [256, 128], "target_mpp": 0.5},
    {"output_size_px": [256, 128], "native_level": 2},
    {"output_size_px": [16384, 16384]}, {"output_size_px": [16385, 1]},
    {"output_size_px": (256, 128)}, {"target_mpp": 0.5}, None,
])
def test_competing_or_unbounded_sampling_is_rejected(sampling):
    with pytest.raises(AppError) as error:
        build_recipe(RECT, sampling, METADATA)
    assert error.value.code == "unsupported_sampling"


def test_normalization_keeps_negative_bounds_for_explicit_bounds_validation():
    raw = {"x": -0.25, "y": 2.75, "width": 1.5, "height": 2.25}
    geometry, issues = normalize_geometry(raw)
    assert geometry == {"x": -1, "y": 2, "width": 3, "height": 3}
    assert issues[0]["raw_geometry"] == raw
    with pytest.raises(AppError):
        build_recipe(geometry, {"output_size_px": [2, 2]}, METADATA)
    assert normalize_geometry(RECT) == (RECT, [])
    assert normalize_geometry({**RECT, "x": 100.0})[1]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), "1", True, None])
def test_non_finite_or_nonnumeric_normalization_is_rejected(value):
    with pytest.raises(AppError):
        normalize_geometry({**RECT, "width": value})


@pytest.mark.parametrize("metadata", [
    None, {}, {"dimensions_l0": [True, 2], "native_levels": []},
    {"dimensions_l0": [40000, 30000], "native_levels": [{"level": 1, "scale_x": 2, "scale_y": 2}]},
    {"dimensions_l0": [40000, 30000], "native_levels": [{"level": 0, "scale_x": math.nan, "scale_y": 1}]},
    {"dimensions_l0": [40000, 30000], "native_levels": [{"level": 0, "scale_x": True, "scale_y": 1}]},
])
def test_invalid_reader_metadata_is_an_app_error(metadata):
    with pytest.raises(AppError) as error:
        build_recipe(RECT, {"output_size_px": [256, 128]}, metadata)
    assert error.value.code == "invalid_metadata"


@pytest.mark.parametrize("transform", [
    [[0, -4, 100], [4, 0, 200], [0, 0, 1]],
    [[-4, 0, 100], [0, 4.0078125, 200], [0, 0, 1]],
    [[4, 0, 100], [0, 4.0078125, 200], [0.1, 0, 1]],
    [[4, 0, 101], [0, 4.0078125, 200], [0, 0, 1]],
    [[4, 0, 100], [0, 4, 200], [0, 0, 1]],
    [[4, 0, 100], [0, math.nan, 200], [0, 0, 1]],
    [[4, 0, 100], [0, True, 200], [0, 0, 1]],
    [[1, 0], [0, 1]], None,
])
def test_unsupported_and_inconsistent_transforms_are_rejected(transform):
    with pytest.raises(AppError) as error:
        validate_transform(transform, RECT, [256, 128])
    assert error.value.code == "invalid_transform"


def test_resource_refs_are_required_nonempty_strict_and_forbid_extras():
    for model, id_field in [(SlideRef, "slide_id"), (AssetRef, "asset_id")]:
        ref = {"source_id": "local", id_field: "image-1", "content_version": "v1"}
        assert model.model_validate(ref).model_dump() == ref
        for malformed in [{**ref, id_field: " "}, {**ref, "source_id": 1}, {**ref, "extra": 1}, {}]:
            with pytest.raises(ValidationError):
                model.model_validate(malformed)
    assert Sampling(output_size_px=[256, 128]).output_size_px == [256, 128]


def test_app_error_keeps_the_shared_interface():
    ref = {"source_id": "local", "slide_id": "s1", "content_version": "v1"}
    error = AppError("busy_retryable", "full", 429, True, ref)
    assert (error.code, error.message, error.status, error.retryable, error.resource_ref) == (
        "busy_retryable", "full", 429, True, ref,
    )
    assert str(error) == "full"
