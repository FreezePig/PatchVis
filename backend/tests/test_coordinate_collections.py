"""New coordinate workflow: independent synthetic H5 expectations and real WSI IO."""
from __future__ import annotations

import asyncio
import json
import shutil
import threading
import time

import h5py
import numpy as np
import pytest

from conftest import API, error, image_array, ok
from patchvis.application.coordinate_h5 import CoordinateH5
from patchvis.application.coordinates import split_scale
from patchvis.application.pathodynamics_h5 import PARENT_RULE, PathodynamicsH5
from patchvis.domain.errors import AppError

PARENT = "parent_mpp_1p000"
BIG = 2**53 + 101


def attrs(**changes):
    return {"image_uid": "unrelated-original:uid", "coordinate_system": "level0_top_left",
        "reference_mpp": .5, "reference_size": 16, "window_size_level0": 32,
        "native_mpp_x": .25, "native_mpp_y": .25, "field_um_x": 8., "field_um_y": 8.,
        "effective_reference_mpp": .5, "tissue_threshold": .1, "small_upsampling": False,
        "parent_rule": PARENT_RULE, **changes}


def write(path, coordinates=((0, 0), (32, 0), (64, 0)), ids=(BIG, 9, 72), fractions=(.125, .375, .75),
          parents=(11, -1, 5), attributes=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    coordinates = np.asarray(coordinates, dtype=np.int64).reshape(-1, 2)
    attributes = attributes or attrs()
    with h5py.File(path, "w") as target:
        target.attrs.update(attributes)
        target["coords"] = coordinates
        target["grid_indices"] = coordinates // attributes["window_size_level0"]
        target["patch_id"] = np.asarray(ids, dtype=np.int64)
        target["tissue_fraction"] = np.asarray(fractions, dtype=np.float32)
        if parents is not None:
            target[PARENT] = np.asarray(parents, dtype=np.int64)
    return path


def wait(client, submitted, timeout=10):
    oid = submitted["operation_id"] if isinstance(submitted, dict) else submitted
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        record = ok(client.get(f"{API}/coordinate-operations/{oid}"))
        if record["state"] in {"completed", "failed", "cancelled"}:
            return record
        time.sleep(.01)
    pytest.fail(f"Coordinate operation did not terminate: {record}")


@pytest.fixture
def coordinate_case(api, input_images):
    result = ok(api.client.post(f"{API}/workspaces/from-directory", json={"name": "Coordinates", "directory": str(input_images.root)}))
    wid = result["workspace"]["workspace_id"]
    base = f"{API}/workspaces/{wid}"
    write(input_images.root / "slide.h5")
    return api, input_images.root, wid, base


def opened(case, name="slide.h5", policy="skip"):
    api, root, wid, base = case
    submitted = ok(api.client.post(base + "/coordinate-collections/open", json={"wsi": "slide.tif", "h5": [name], "anomaly_policy": policy}))
    op = wait(api.client, submitted)
    assert op["state"] == "completed", op
    assert not op["result"]["errors"], op
    assert len(op["result"]["collections"]) == 1, op
    return op["result"]["collections"][0]


def export(case, collection, **options):
    api, root, wid, base = case
    options = {"filename": "edited.h5", "save": False, "skip_anomalies": False, "extended": False, **options}
    submitted = ok(api.client.post(base + f"/coordinate-collections/{collection['collection_id']}/export", json=options))
    return wait(api.client, submitted)


def test_open_edit_undo_export_independent_rows_and_reference_images(coordinate_case, tmp_path):
    api, root, wid, base = coordinate_case
    source = (root / "slide.h5").read_bytes()
    collection = opened(coordinate_case)
    cid = collection["collection_id"]
    path = base + "/coordinate-collections/" + cid
    assert collection["attrs"]["image_uid"] == "unrelated-original:uid"
    assert collection["count"] == collection["source_count"] == 3
    rows = ok(api.client.get(path + "/rows"))["items"]
    assert [r["patch_id"] for r in rows] == [str(BIG), "9", "72"]
    assert rows[0]["parent_rows"] == {PARENT: 11}
    assert rows[1]["tissue_fraction"] == .375
    image_array(api.client.get(path + f"/rows/{BIG}/image"), size=[16, 16])
    added = ok(api.client.post(path + "/rows", json={"x": 120, "y": 70}))
    assert added["patch_id"] == str(BIG + 1)
    assert added["source_row"] is None and added["grid_indices"] == [3, 2]
    assert 0 <= added["tissue_fraction"] <= 1 and added["parent_rows"] == {PARENT: -1}
    image_array(api.client.get(path + f"/rows/{BIG + 1}/image"), size=[16, 16])
    ok(api.client.post(path + "/delete", json={"ids": ["9", "72"]}))
    assert ok(api.client.get(path))["count"] == 2
    assert ok(api.client.post(path + "/undo", json={}))["count"] == 4
    ok(api.client.post(path + "/delete", json={"ids": ["9"]}))
    operation = export(coordinate_case, collection)
    assert operation["state"] == "completed", operation
    result = operation["result"]
    download = api.client.get(result["download_url"])
    assert download.status_code == 200
    output = tmp_path / "downloaded.h5"
    output.write_bytes(download.content)
    with h5py.File(output, "r") as actual:
        assert set(actual) == {"coords", "grid_indices", "patch_id", "tissue_fraction", PARENT}
        assert actual["patch_id"].dtype == np.dtype("int64")
        assert actual["coords"].dtype == actual["grid_indices"].dtype == np.dtype("int64")
        assert actual["tissue_fraction"].dtype == np.dtype("float32")
        assert actual["patch_id"][:].tolist() == [BIG, 72, BIG + 1]
        assert actual["coords"][:].tolist() == [[0, 0], [64, 0], [120, 70]]
        assert actual["grid_indices"][:].tolist() == [[0, 0], [2, 0], [3, 2]]
        assert actual[PARENT][:].tolist() == [11, 5, -1]
        np.testing.assert_array_equal(actual["tissue_fraction"][:2], [.125, .75])
        assert actual["tissue_fraction"][2] == np.float32(added["tissue_fraction"])
        for key, value in attrs().items():
            assert actual.attrs[key] == value
        assert "format" not in actual.attrs and "patchvis_extensions" not in actual.attrs
    # Execute only the PatchVis reader; PathoDynamics remains static reference.
    with PathodynamicsH5(output, 1_000_000, "unrelated-original:uid") as reader:
        assert reader.nrows == 3
    assert (root / "slide.h5").read_bytes() == source
    assert not api.runtime.coordinates._temporaries
    error(api.client.get(result["download_url"]), 404, "coordinate_download_unavailable")


def test_delete_collection_discards_only_the_workspace_draft(coordinate_case):
    api, root, wid, base = coordinate_case
    source = (root / "slide.h5").read_bytes()
    slide = (root / "slide.tif").read_bytes()
    write(root / "other.h5")
    collection = opened(coordinate_case)
    other = opened(coordinate_case, "other.h5")
    cid = collection["collection_id"]
    path = base + f"/coordinate-collections/{cid}"
    ok(api.client.post(path + "/delete", json={"ids": ["9"]}))
    assert api.runtime.coordinates._undo[(wid, cid)]
    assert ok(api.client.get(f"{API}/service"))["capabilities"]["coordinate_collection_delete"] is True

    assert ok(api.client.delete(path)) == {"deleted": True}
    error(api.client.get(path), 404, "coordinate_collection_unavailable")
    error(api.client.get(path + "/rows"), 404, "coordinate_collection_unavailable")
    error(api.client.delete(path), 404, "coordinate_collection_unavailable")
    remaining = ok(api.client.get(base + "/coordinate-collections"))["items"]
    assert [row["collection_id"] for row in remaining] == [other["collection_id"]]
    assert (wid, cid) not in api.runtime.coordinates._undo
    assert (root / "slide.h5").read_bytes() == source
    assert (root / "slide.tif").read_bytes() == slide
    reopened = opened(coordinate_case)
    assert reopened["collection_id"] != cid and reopened["count"] == 3


@pytest.mark.parametrize("policy,remaining", [("skip", 1), ("keep", 4)])
def test_geometry_anomaly_masks_and_exact_counters(coordinate_case, policy, remaining):
    api, root, wid, base = coordinate_case
    write(root / "bad-edge.h5", coordinates=((0, 0), (481, 0), (-1, 4), (900, 10)),
          ids=(101, 202, 303, 404), fractions=(.1, .2, .3, .4), parents=(9, 8, 7, 6))
    collection = opened(coordinate_case, "bad-edge.h5", policy)
    path = base + "/coordinate-collections/" + collection["collection_id"]
    assert collection["source_count"] == 4 and collection["count"] == remaining
    assert collection["warning_count"] == 3
    assert collection["skipped_count"] == (3 if policy == "skip" else 0)
    assert collection["source_count"] == collection["count"] + collection["skipped_count"]
    assert [r["patch_id"] for r in collection["warnings"]] == ["202", "303", "404"]
    assert "minor" in collection["warnings"][0]["reason"] and "major" in collection["warnings"][2]["reason"]
    rows = ok(api.client.get(path + "/rows"))["items"]
    assert rows[0]["source_row"] == 0 and rows[0]["parent_rows"] == {PARENT: 9}
    if policy == "keep":
        assert rows[1]["x"] == 481 and rows[2]["x"] == -1
        assert rows[3]["source_row"] == 3 and rows[3]["parent_rows"] == {PARENT: 6}
        error(api.client.get(path + "/rows/202/image"), 422, "coordinate_geometry_anomaly")
        error(api.client.post(path + "/export", json={"filename": "bad.h5"}), 422, "coordinate_geometry_anomaly")
        operation = export(coordinate_case, collection, skip_anomalies=True, save=True)
        assert operation["result"]["skipped_count"] == 3
        with h5py.File(root / "edited.h5") as actual:
            assert actual["patch_id"][:].tolist() == [101]
            assert actual[PARENT][:].tolist() == [9]
        ok(api.client.post(path + "/delete", json={"ids": ["202", "303", "404"]}))
        assert ok(api.client.post(path + "/undo", json={}))["count"] == 4


def test_legitimate_empty_differs_from_all_skipped(coordinate_case):
    api, root, wid, base = coordinate_case
    write(root / "empty.h5", coordinates=(), ids=(), fractions=(), parents=())
    empty = opened(coordinate_case, "empty.h5")
    write(root / "all-skipped.h5", coordinates=((9999, 9999),), ids=(45,), fractions=(.2,), parents=(1,))
    skipped = opened(coordinate_case, "all-skipped.h5")
    assert empty["count"] == skipped["count"] == 0
    assert empty["source_count"] == empty["warning_count"] == empty["skipped_count"] == 0
    assert skipped["source_count"] == skipped["warning_count"] == skipped["skipped_count"] == 1
    result = export(coordinate_case, empty, save=True)
    assert result["state"] == "completed", result
    with h5py.File(root / "edited.h5") as actual:
        assert actual["coords"].shape == (0, 2) and actual[PARENT].shape == (0,)


@pytest.mark.parametrize("fault", ["soft", "external", "group", "virtual", "storage", "dtype", "length", "duplicates", "uid", "grid", "tissue", "attrs", "negative-parent", "invalid-physical"])
def test_structural_errors_fail_one_file_without_partial_draft(coordinate_case, fault):
    api, root, wid, base = coordinate_case
    path = write(root / "structural.h5")
    with h5py.File(path, "r+") as target:
        if fault in {"soft", "external", "group", "virtual", "storage", "dtype"}:
            del target["coords"]
            if fault == "soft":
                target["coords"] = h5py.SoftLink("/grid_indices")
            elif fault == "external":
                target["coords"] = h5py.ExternalLink("must-never-open.h5", "/coords")
            elif fault == "group":
                target.create_group("coords")
            elif fault == "virtual":
                target.create_virtual_dataset("coords", h5py.VirtualLayout(shape=(3, 2), dtype="int64"))
            elif fault == "storage":
                target.create_dataset("coords", shape=(3, 2), dtype="int64", external=[("must-never-read.bin", 0, h5py.h5f.UNLIMITED)])
            else:
                target["coords"] = np.zeros((3, 2), dtype="float64")
        elif fault == "length":
            del target["tissue_fraction"]
            target["tissue_fraction"] = np.zeros(2, dtype="float32")
        elif fault == "duplicates":
            target["patch_id"][2] = BIG
        elif fault == "uid":
            target.attrs["image_uid"] = "  "
        elif fault == "grid":
            target["grid_indices"][1] = [7, 8]
        elif fault == "attrs":
            del target.attrs["reference_mpp"]
        elif fault == "negative-parent":
            target[PARENT][1] = -2
        elif fault == "invalid-physical":
            target.attrs["field_um_x"] = 999
        else:
            target["tissue_fraction"][1] = np.nan
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/open",
        json={"wsi": "slide.tif", "h5": ["structural.h5", "slide.h5"], "anomaly_policy": "keep"})))
    assert operation["state"] == "completed", operation
    assert len(operation["result"]["collections"]) == len(operation["result"]["errors"]) == 1
    assert operation["result"]["errors"][0]["path"] == "structural.h5"
    assert len(ok(api.client.get(base + "/coordinate-collections"))["items"]) == 1


def test_derived_ids_and_missing_calibration_require_extended_export(coordinate_case):
    api, root, wid, base = coordinate_case
    path = write(root / "uncalibrated.h5")
    with h5py.File(path, "r+") as target:
        del target["patch_id"]
        for key in ("native_mpp_x", "native_mpp_y", "field_um_x", "field_um_y", "effective_reference_mpp", "small_upsampling"):
            del target.attrs[key]
    collection = opened(coordinate_case, "uncalibrated.h5")
    assert collection["extension_reasons"] and "patch_id_source" in collection["attrs"]
    path = base + "/coordinate-collections/" + collection["collection_id"]
    assert [r["patch_id"] for r in ok(api.client.get(path + "/rows"))["items"]] == ["0", "1", "2"]
    error(api.client.post(path + "/export", json={"filename": "standard.h5"}), 422, "extended_export_required")
    operation = export(coordinate_case, collection, extended=True, save=True)
    assert operation["state"] == "completed", operation
    with h5py.File(root / "edited.h5") as actual:
        assert "patchvis_extensions" in actual.attrs and "native_mpp_x" not in actual.attrs


def test_duplicate_open_reuses_edited_draft_and_changed_source_creates_new(coordinate_case):
    api, root, wid, base = coordinate_case
    first = opened(coordinate_case)
    path = base + "/coordinate-collections/" + first["collection_id"]
    ok(api.client.post(path + "/delete", json={"ids": ["9"]}))
    second = opened(coordinate_case)
    assert second["collection_id"] == first["collection_id"] and second["count"] == 2
    with h5py.File(root / "slide.h5", "r+") as target:
        target["coords"][0] = [1, 1]
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/open",
        json={"wsi": "slide.tif", "h5": ["slide.h5"]})))
    assert operation["state"] == "completed"
    assert operation["result"]["collections"][0]["collection_id"] != first["collection_id"]
    assert "retained previous" in operation["result"]["errors"][0]["message"]
    assert ok(api.client.get(path))["count"] == 2
    error(api.client.get(path + f"/rows/{BIG}/image"), 409, "resource_changed")


@pytest.mark.parametrize("first_policy,other_policy", [("skip", "keep"), ("keep", "skip")])
def test_policy_specific_drafts_preserve_edits_and_distinguish_changed_source(coordinate_case, first_policy, other_policy):
    api, root, wid, base = coordinate_case
    write(root / "policy-edge.h5", coordinates=((0, 0), (32, 0), (481, 0)))
    first = opened(coordinate_case, "policy-edge.h5", first_policy)
    first_path = base + f"/coordinate-collections/{first['collection_id']}"
    ok(api.client.post(first_path + "/delete", json={"ids": ["9"]}))
    added = ok(api.client.post(first_path + "/rows", json={"x": 100, "y": 70}))
    edited_rows = ok(api.client.get(first_path + "/rows"))["items"]
    assert edited_rows[-1]["patch_id"] == added["patch_id"] == str(BIG + 1)
    assert "9" not in {row["patch_id"] for row in edited_rows}
    same = opened(coordinate_case, "policy-edge.h5", first_policy)
    assert same["collection_id"] == first["collection_id"] and same["undo_available"]
    assert ok(api.client.get(first_path + "/rows"))["items"] == edited_rows

    other = opened(coordinate_case, "policy-edge.h5", other_policy)
    other_path = base + f"/coordinate-collections/{other['collection_id']}"
    assert other["collection_id"] != first["collection_id"]
    assert f"({other_policy} anomalies)" in other["name"] and "changed source" not in other["name"]
    assert "source_change_notice" not in other["attrs"]
    assert other["source_count"] == 3 and other["warning_count"] == 1
    assert other["skipped_count"] == (1 if other_policy == "skip" else 0)
    other_rows = ok(api.client.get(other_path + "/rows"))["items"]
    assert [row["patch_id"] for row in other_rows] == ([str(BIG), "9"] if other_policy == "skip" else [str(BIG), "9", "72"])
    if other_policy == "keep":
        assert other_rows[-1]["x"] == 481 and other_rows[-1]["warning"]
        assert other_rows[-1]["parent_rows"] == {PARENT: 5}
    assert ok(api.client.get(first_path + "/rows"))["items"] == edited_rows
    assert opened(coordinate_case, "policy-edge.h5", first_policy)["collection_id"] == first["collection_id"]
    assert opened(coordinate_case, "policy-edge.h5", other_policy)["collection_id"] == other["collection_id"]
    assert len(ok(api.client.get(base + "/coordinate-collections"))["items"]) == 2

    with h5py.File(root / "policy-edge.h5", "r+") as source:
        source["coords"][0] = [1, 1]
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/open",
        json={"wsi": "slide.tif", "h5": ["policy-edge.h5"], "anomaly_policy": other_policy})))
    assert operation["state"] == "completed", operation
    changed = operation["result"]["collections"][0]
    assert changed["collection_id"] not in {first["collection_id"], other["collection_id"]}
    assert "changed source" in changed["name"] and "source_change_notice" in changed["attrs"]
    assert "Source changed" in operation["result"]["errors"][0]["message"]
    assert ok(api.client.get(first_path + "/rows"))["items"] == edited_rows
    assert ok(api.client.get(other_path + "/rows"))["items"] == other_rows


def test_parent_remap_unique_full_containment_and_edited_order(coordinate_case):
    api, root, wid, base = coordinate_case
    fine = opened(coordinate_case)
    write(root / "coarse.h5", coordinates=((0, 0), (64, 0)), ids=(901, 902), fractions=(.3, .4),
        parents=None, attributes=attrs(reference_size=32, window_size_level0=64, reference_mpp=.5,
            field_um_x=16., field_um_y=16.))
    coarse = opened(coordinate_case, "coarse.h5")
    ok(api.client.post(base + f"/coordinate-collections/{coarse['collection_id']}/delete", json={"ids": ["901"]}))
    added = ok(api.client.post(base + f"/coordinate-collections/{fine['collection_id']}/rows", json={"x": 70, "y": 1}))
    assert added["parent_rows"] == {PARENT: -1}
    operation = export(coordinate_case, fine, parents={PARENT: coarse["collection_id"]}, save=True)
    assert operation["state"] == "completed", operation
    with h5py.File(root / "edited.h5") as actual:
        assert actual[PARENT][:].tolist() == [-1, -1, 0, 0]
    # Two identical containing parents are ambiguous; they must not pick the first.
    ok(api.client.post(base + f"/coordinate-collections/{coarse['collection_id']}/rows", json={"x": 64, "y": 0}))
    operation = export(coordinate_case, fine, filename="ambiguous.h5", parents={PARENT: coarse["collection_id"]}, save=True)
    with h5py.File(root / "ambiguous.h5") as actual:
        assert actual[PARENT][:].tolist() == [-1, -1, -1, -1]


def test_nonrecursive_manifest_pairs_exact_stems_and_errors(coordinate_case):
    api, root, wid, base = coordinate_case
    slides, h5s = root / "slides", root / "h5"
    slides.mkdir()
    h5s.mkdir()
    for name in ("A.tif", "A_mpp_0p500.tif", "dup.tif", "dup.tiff", "lonely.tif"):
        shutil.copyfile(root / "slide.tif", slides / name)
    (slides / "deep").mkdir()
    shutil.copyfile(root / "slide.tif", slides / "deep" / "chosen.tif")
    for name in ("A.h5", "A_mpp_0p500.h5", "dup.h5", "mpp_0p500.h5"):
        write(h5s / name)
    write(h5s / "deep" / "explicit.h5")
    write(h5s / "deep" / "duplicate.h5")
    write(h5s / "deep" / "ignored.h5")
    manifest = {"wsi_dir": "slides", "h5_dir": "h5", "pairs": [
        {"wsi": "slides/deep/chosen.tif", "h5": "h5/deep/explicit.h5"},
        {"wsi": "slides/deep/chosen.tif", "h5": "h5/deep/duplicate.h5"},
        {"wsi": "slides/A.tif", "h5": "h5/deep/duplicate.h5"}]}
    (root / "patchvis.json").write_text(json.dumps(manifest), encoding="utf-8")
    listing = ok(api.client.get(base + "/coordinate-files"))
    assert {entry["kind"] for entry in listing["files"]} == {"slide", "h5", "manifest"}
    assert not any("deep" in entry["path"] for entry in listing["files"])
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/discover", json={})))
    assert operation["state"] == "completed", operation
    collections, errors = operation["result"]["collections"], operation["result"]["errors"]
    assert len(collections) == 3
    assert [c["source_h5"] for c in collections] == ["h5/deep/explicit.h5", "h5/A.h5", "h5/A_mpp_0p500.h5"]
    assert collections[2]["slide_name"] == "A_mpp_0p500.tif"
    messages = " ".join(e["message"] for e in errors)
    assert "duplicate" in messages and "Ambiguous" in messages and "No matching" in messages and "Unpaired" in messages
    assert not any("ignored.h5" in e["path"] for e in errors)
    assert ok(api.client.get(base + "/jobs"))["items"] == []
    # Directory registration is direct only, regardless of patchvis.json contents.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        scan = ok(api.client.get(base + "/discovery"))
        if scan["state"] in {"completed", "failed"}:
            break
        time.sleep(.01)
    assert scan["registered"] == 1 and "patch_jobs" not in scan


def test_files_traversal_and_export_filename_are_rejected(coordinate_case):
    api, root, wid, base = coordinate_case
    error(api.client.get(base + "/coordinate-files", params={"path": "../"}), 403, "invalid_locator")
    collection = opened(coordinate_case)
    path = base + f"/coordinate-collections/{collection['collection_id']}/export"
    for name in ("../escape.h5", "a/b.h5", "CON.h5", "bad.txt", "a\\b.h5", "x:y.h5"):
        error(api.client.post(path, json={"filename": name}), 422, "invalid_filename")


def test_exclusive_save_keeps_original_and_refuses_overwrite(coordinate_case):
    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    before = (root / "slide.h5").read_bytes()
    operation = export(coordinate_case, collection, filename="slide.h5", save=True)
    assert operation["state"] == "failed" and "already exists" in operation["error"]
    assert (root / "slide.h5").read_bytes() == before
    assert not api.runtime.coordinates._temporaries
    operation = export(coordinate_case, collection, save=True)
    assert operation["state"] == "completed" and (root / "edited.h5").is_file()
    reopened = opened(coordinate_case, "edited.h5")
    assert reopened["count"] == 3 and not reopened["extension_reasons"]


def test_split_native_level_roi_stride_and_compatible_export(coordinate_case):
    import openslide

    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    options = {"slide_ref": collection["slide_ref"], "native_level": 1, "reference_size": 32,
        "native_mpp": .252, "image_uid": "user-selected-uid", "tissue_threshold": 0,
        "stride": 30, "roi": {"x": 5, "y": 7, "width": 140, "height": 130}}
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/split", json=options)))
    assert operation["state"] == "completed", operation
    result = operation["result"]["collection"]
    attributes = result["attrs"]
    assert attributes["window_size_level0"] == 64 and attributes["reference_mpp"] == .504
    assert attributes["patchvis_native_level"] == 1 and attributes["patchvis_native_downsample"] == 2
    assert attributes["image_uid"] == "user-selected-uid" and attributes["small_upsampling"] is False
    assert attributes["calibration_source"] == "explicit native_mpp"
    assert not result["extension_reasons"]
    path = base + f"/coordinate-collections/{result['collection_id']}"
    rows = ok(api.client.get(path + "/rows"))["items"]
    expected = [[x, y] for y in range(7, 74, 30) for x in range(5, 82, 30)]
    assert [[r["x"], r["y"]] for r in rows] == expected
    with openslide.OpenSlide(root / "slide.tif") as slide, slide.read_region((5, 7), 1, (32, 32)) as image:
        expected_pixels = np.asarray(image.convert("RGB"))
    np.testing.assert_array_equal(image_array(api.client.get(path + "/rows/0/image"), size=(32, 32)), expected_pixels)
    image_array(api.client.get(path + "/rows/0/image?max_size=16"), size=(16, 16))
    added = ok(api.client.post(path + "/rows", json={"x": 5, "y": 7}))
    assert added["tissue_fraction"] == rows[0]["tissue_fraction"]
    output = export(coordinate_case, result, save=True)
    assert output["state"] == "completed", output
    with PathodynamicsH5(root / "edited.h5", 1_000_000, "user-selected-uid") as reader:
        assert reader.nrows == len(expected) + 1
    reopened = opened(coordinate_case, "edited.h5")
    path = base + f"/coordinate-collections/{reopened['collection_id']}"
    np.testing.assert_array_equal(image_array(api.client.get(path + "/rows/0/image"), size=(32, 32)), expected_pixels)


def test_native_round_calibration_and_split_empty(coordinate_case):
    metadata = {"dimensions_l0": [500, 400], "mpp_x": .25, "mpp_y": .25,
        "native_levels": [{"level": 0, "scale_x": 1, "scale_y": 1}, {"level": 1, "scale_x": 2.5, "scale_y": 2.5}]}
    assert split_scale(5, 1, metadata)["window_size_level0"] == 12
    assert split_scale(3, 1, metadata)["window_size_level0"] == 8
    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    options = {"slide_ref": collection["slide_ref"], "native_level": 1, "reference_size": 224, "tissue_threshold": .1}
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/split", json=options)))
    assert operation["state"] == "failed" and "calibration" in operation["error"]
    options.update(native_mpp=.25, roi={"x": 0, "y": 0, "width": 10, "height": 10})
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/split", json=options)))
    assert operation["state"] == "completed" and operation["processed"] == operation["total"] == 0
    assert operation["result"]["collection"]["count"] == 0
    assert operation["result"]["collection"]["attrs"]["image_uid"] == "slide"


def test_image_full_reference_size_and_preview(coordinate_case):
    api, root, wid, base = coordinate_case
    write(root / "large-output.h5", coordinates=((0, 0),), ids=(1,), fractions=(.5,), parents=None,
          attributes=attrs(reference_size=600, window_size_level0=600, native_mpp_x=.25, native_mpp_y=.25,
              reference_mpp=.25, field_um_x=150., field_um_y=150., effective_reference_mpp=.25, small_upsampling=False))
    # An enlarged synthetic WSI exercises full output without a preview cap.
    import tifffile
    pixels = np.full((768, 768, 3), [180, 70, 140], dtype=np.uint8)
    tifffile.imwrite(root / "large.tif", pixels, tile=(128, 128), photometric="rgb", metadata=None)
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/open",
        json={"wsi": "large.tif", "h5": ["large-output.h5"]})))
    assert not operation["result"]["errors"], operation
    collection = operation["result"]["collections"][0]
    path = base + f"/coordinate-collections/{collection['collection_id']}"
    image_array(api.client.get(path + "/rows/1/image"), size=[600, 600])
    image_array(api.client.get(path + "/rows/1/image?max_size=512"), size=[512, 512])
    added = ok(api.client.post(path + "/rows", json={"x": 10, "y": 10}))
    image_array(api.client.get(path + f"/rows/{added['patch_id']}/image"), size=[600, 600])


def test_undo_bound_and_monotonic_id_after_undo_and_close(coordinate_case):
    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    path = base + f"/coordinate-collections/{collection['collection_id']}"
    for index in range(22):
        added = ok(api.client.post(path + "/rows", json={"x": index, "y": 1}))
        assert added["patch_id"] == str(BIG + index + 1)
    for _ in range(20):
        ok(api.client.post(path + "/undo", json={}))
    error(api.client.post(path + "/undo", json={}), 409, "undo_unavailable")
    added = ok(api.client.post(path + "/rows", json={"x": 2, "y": 2}))
    assert added["patch_id"] == str(BIG + 23)
    assert ok(api.client.post(path + "/close-session", json={})) == {"closed": True}
    error(api.client.post(path + "/undo", json={}), 409, "undo_unavailable")
    assert ok(api.client.get(path))["count"] == 6


def test_persistent_draft_restart_preserves_ids_but_clears_undo(api_factory, input_images, tmp_path):
    root = input_images.root
    write(root / "slide.h5")
    state = tmp_path / "restart-state"
    with api_factory(data_dir=state) as api:
        result = ok(api.client.post(f"{API}/workspaces/from-directory", json={"name": "Persistent", "directory": str(root)}))
        wid = result["workspace"]["workspace_id"]
        base = f"{API}/workspaces/{wid}"
        collection = opened((api, root, wid, base))
        path = base + f"/coordinate-collections/{collection['collection_id']}"
        ok(api.client.post(path + "/delete", json={"ids": ["9"]}))
        ok(api.client.post(path + "/rows", json={"x": 80, "y": 50}))
        assert ok(api.client.get(path))["undo_available"]
    with api_factory(data_dir=state) as api:
        result = ok(api.client.get(path))
        assert result["count"] == 3 and result["undo_available"] is False
        ids = [r["patch_id"] for r in ok(api.client.get(path + "/rows"))["items"]]
        assert ids == [str(BIG), "72", str(BIG + 1)]
        assert opened((api, root, wid, base))["collection_id"] == collection["collection_id"]
        assert ok(api.client.post(path + "/rows", json={"x": 81, "y": 51}))["patch_id"] == str(BIG + 2)
        with api.runtime.db.connect() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'") if r[0].startswith("coordinate_")}
        assert tables == {"coordinate_collections", "coordinate_rows"}


def test_cancel_running_export_unlocks_and_cleans_temp(coordinate_case, monkeypatch):
    import patchvis.application.coordinates as module
    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    path = base + f"/coordinate-collections/{collection['collection_id']}"
    started, release = threading.Event(), threading.Event()
    original = module.write_h5
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(module, "write_h5", slow)
    operation = ok(api.client.post(path + "/export", json={"filename": "cancelled.h5", "save": True}))
    assert started.wait(5)
    error(api.client.delete(path), 409, "coordinate_export_locked")
    error(api.client.post(path + "/delete", json={"ids": ["9"]}), 409, "coordinate_export_locked")
    error(api.client.post(path + "/rows", json={"x": 5, "y": 5}), 409, "coordinate_export_locked")
    error(api.client.post(path + "/undo", json={}), 409, "coordinate_export_locked")
    ok(api.client.post(f"{API}/coordinate-operations/{operation['operation_id']}/cancel", json={}))
    release.set()
    assert wait(api.client, operation)["state"] == "cancelled"
    assert not (root / "cancelled.h5").exists() and not api.runtime.coordinates._temporaries
    assert not list(root.glob(".patchvis-coordinate-*"))
    ok(api.client.post(path + "/delete", json={"ids": ["9"]}))


def test_cancel_open_and_split_do_not_create_successful_empty_drafts(coordinate_case, monkeypatch):
    api, root, wid, base = coordinate_case
    started, release = threading.Event(), threading.Event()
    original = CoordinateH5.read_rows
    def slow(self, *args):
        started.set()
        assert release.wait(5)
        return original(self, *args)
    monkeypatch.setattr(CoordinateH5, "read_rows", slow)
    operation = ok(api.client.post(base + "/coordinate-collections/open", json={"wsi": "slide.tif", "h5": ["slide.h5"]}))
    assert started.wait(5)
    ok(api.client.post(f"{API}/coordinate-operations/{operation['operation_id']}/cancel", json={}))
    release.set()
    assert wait(api.client, operation)["state"] == "cancelled"
    assert ok(api.client.get(base + "/coordinate-collections"))["items"] == []


def test_bounded_queue_queued_cancel_and_shutdown_drain(coordinate_case, monkeypatch):
    api, root, wid, base = coordinate_case
    manager = api.runtime.coordinates
    started, release = threading.Event(), threading.Event()
    def blocker(op):
        started.set()
        assert release.wait(5)
        manager._check(op)
        return {"collections": []}
    async def run():
        from patchvis.infrastructure.executor import BoundedExecutor
        original_executor = manager.executor
        manager.executor = BoundedExecutor(1, 1)
        try:
            one = manager._submit(wid, blocker)
            assert await asyncio.to_thread(started.wait, 5)
            two = manager._submit(wid, blocker)
            with pytest.raises(AppError, match="capacity"):
                manager._submit(wid, blocker)
            assert manager.operation(two["operation_id"])["state"] == "queued"
            manager.cancel(two["operation_id"])
            release.set()
            await manager.close()
            assert manager.operation(one["operation_id"])["state"] == "cancelled"
            assert manager.operation(two["operation_id"])["state"] == "cancelled"
            assert not manager._tasks and not manager._temporaries
        finally:
            await manager.executor.close()
            manager.executor = original_executor
    api.client.portal.call(run)


def test_maximum_int64_id_never_wraps_or_reuses(coordinate_case):
    api, root, wid, base = coordinate_case
    write(root / "max-id.h5", coordinates=((0, 0),), ids=(2**63 - 1,), fractions=(.5,), parents=(8,))
    collection = opened(coordinate_case, "max-id.h5")
    path = base + f"/coordinate-collections/{collection['collection_id']}"
    assert ok(api.client.get(path + "/rows"))["items"][0]["patch_id"] == str(2**63 - 1)
    error(api.client.post(path + "/rows", json={"x": 1, "y": 1}), 422, "patch_id_overflow")
    ok(api.client.post(path + "/delete", json={"ids": [str(2**63 - 1)]}))
    error(api.client.post(path + "/rows", json={"x": 1, "y": 1}), 422, "patch_id_overflow")
    ok(api.client.post(path + "/undo", json={}))
    assert ok(api.client.get(path))["count"] == 1


def test_exact_suffix_pairing_and_default_nonrecursive_manifest(coordinate_case):
    api, root, wid, base = coordinate_case
    slides, h5s = root / "slides", root / "coords"
    slides.mkdir()
    h5s.mkdir()
    shutil.copyfile(root / "slide.tif", slides / "slide-a.tif")
    for name in ("slide-a_mpp_0p500.h5", "slide-a_mpp_1p000.h5", "slide-a_extra.h5"):
        write(h5s / name)
    write(h5s / "hidden" / "slide-a.h5")
    (root / "patchvis.json").write_text(json.dumps({"wsi_dir": "slides", "h5_dir": "coords"}), encoding="utf-8")
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/discover", json={})))
    assert operation["state"] == "completed", operation
    assert {c["source_h5"] for c in operation["result"]["collections"]} == {
        "coords/slide-a_mpp_0p500.h5", "coords/slide-a_mpp_1p000.h5"}
    assert [e["path"] for e in operation["result"]["errors"]] == ["coords/slide-a_extra.h5"]


def test_split_overlap_and_real_tissue_threshold(coordinate_case):
    import tifffile
    api, root, wid, base = coordinate_case
    # Left half is saturated tissue-like color, right half is white background.
    pixels = np.full((128, 128, 3), 255, dtype=np.uint8)
    pixels[:, :64] = [170, 60, 130]
    tifffile.imwrite(root / "threshold.tif", pixels, tile=(128, 128), photometric="rgb", metadata=None)
    slide = ok(api.client.post(base + "/sources/workspace-directory/resources", json={"kind": "slide", "relative_locator": "threshold.tif"}))
    ref = {key: slide[key] for key in ("source_id", "slide_id", "content_version")}
    options = {"slide_ref": ref, "native_level": 0, "reference_size": 32, "native_mpp": .25,
        "tissue_threshold": .9, "overlap": .5}
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/split", json=options)))
    assert operation["state"] == "completed", operation
    collection = operation["result"]["collection"]
    path = base + f"/coordinate-collections/{collection['collection_id']}"
    rows = ok(api.client.get(path + "/rows"))["items"]
    assert len(rows) == 21 and all(r["x"] in {0, 16, 32} and r["tissue_fraction"] == 1 for r in rows)
    assert operation["processed"] == operation["total"] == 49
    assert collection["attrs"]["stride_level0"] == 16 and "HSV saturation Otsu" in collection["attrs"]["tissue_method"]
    added = ok(api.client.post(path + "/rows", json={"x": 96, "y": 0}))
    assert added["tissue_fraction"] == 0
    options.update(tissue_threshold=1, roi={"x": 64, "y": 0, "width": 64, "height": 128})
    empty = wait(api.client, ok(api.client.post(base + "/coordinate-collections/split", json=options)))
    assert empty["state"] == "completed" and empty["result"]["collection"]["count"] == 0


def test_split_refines_with_native_detail_on_a_real_pyramid(coordinate_case):
    import tifffile

    api, root, wid, base = coordinate_case
    width, height = 12_288, 512
    pixels = np.full((height, width, 3), 255, dtype=np.uint8)
    pixels[:, :width // 2 + 2] = [170, 60, 130]
    with tifffile.TiffWriter(root / "refine.tif") as writer:
        for scale in (1, 4, 16):
            writer.write(pixels[::scale, ::scale], tile=(128, 128), photometric="rgb",
                         subfiletype=0 if scale == 1 else 1, metadata=None)
    slide = ok(api.client.post(base + "/sources/workspace-directory/resources",
                              json={"kind": "slide", "relative_locator": "refine.tif"}))
    ref = {key: slide[key] for key in ("source_id", "slide_id", "content_version")}
    options = {"slide_ref": ref, "native_level": 1, "reference_size": 24, "native_mpp": .5,
        "tissue_threshold": .3, "roi": {"x": width // 2 - 192, "y": 0, "width": 384, "height": 192}}
    operation = wait(api.client, ok(api.client.post(base + "/coordinate-collections/split", json=options)))
    assert operation["state"] == "completed", operation
    result = operation["result"]["collection"]
    assert result["count"] == 4 and operation["total"] == 8
    assert result["attrs"]["tissue_detail_level"] == 1
    assert result["attrs"]["tissue_detail_downsample"] == 4
    assert result["attrs"]["tissue_refined_regions"] > 0
    assert result["attrs"]["tissue_refinement_limited"] is False


def test_missing_h5_calibration_uses_actual_slide_metadata(coordinate_case, monkeypatch):
    api, root, wid, base = coordinate_case
    path = write(root / "metadata-calibration.h5")
    with h5py.File(path, "r+") as target:
        for key in ("native_mpp_x", "native_mpp_y", "field_um_x", "field_um_y", "effective_reference_mpp", "small_upsampling"):
            del target.attrs[key]
    original = api.runtime.resources.slide_metadata
    def calibrated(*args):
        slide = original(*args)
        return {**slide, "metadata": {**slide["metadata"], "mpp_x": .25, "mpp_y": .25}}
    monkeypatch.setattr(api.runtime.resources, "slide_metadata", calibrated)
    collection = opened(coordinate_case, "metadata-calibration.h5")
    assert not collection["extension_reasons"]
    assert collection["attrs"]["native_mpp_x"] == .25
    assert collection["attrs"]["calibration_source"] == "slide_metadata"
    assert collection["attrs"]["field_um_x"] == 8


def test_warm_image_checks_changed_wsi_and_rebound_source_path(coordinate_case, tmp_path):
    import os
    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    path = base + f"/coordinate-collections/{collection['collection_id']}/rows/{BIG}/image"
    first = api.client.get(path)
    image_array(first, size=[16, 16])
    assert api.client.get(path, headers={"If-None-Match": first.headers["etag"]}).status_code == 304
    rebound = tmp_path / "rebound"
    rebound.mkdir()
    shutil.copy2(root / "slide.tif", rebound / "slide.tif")
    shutil.copy2(root / "slide.h5", rebound / "slide.h5")
    ok(api.client.put(base + "/sources/workspace-directory", json={"root_path": str(rebound)}))
    error(api.client.get(path), 409, "resource_changed")
    ok(api.client.put(base + "/sources/workspace-directory", json={"root_path": str(root)}))
    stat = (root / "slide.tif").stat()
    os.utime(root / "slide.tif", ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    error(api.client.get(path, headers={"If-None-Match": first.headers["etag"]}), 409, "resource_changed")


def test_cancel_split_in_foreground_stage_without_occupying_image_workers(coordinate_case, monkeypatch):
    api, root, wid, base = coordinate_case
    ref = opened(coordinate_case)["slide_ref"]
    started, release = threading.Event(), threading.Event()

    def wait_for_cancellation(*args, check):
        started.set()
        assert release.wait(5)
        check()
        pytest.fail("The worker should have observed cancellation")

    monkeypatch.setattr(api.runtime.coordinates, "_estimate_tissue", wait_for_cancellation)
    operation = ok(api.client.post(base + "/coordinate-collections/split", json={"slide_ref": ref,
        "native_level": 0, "reference_size": 16, "native_mpp": .25, "tissue_threshold": 0}))
    try:
        assert started.wait(5)
        url = f"{API}/coordinate-operations/{operation['operation_id']}"
        assert ok(api.client.get(url))["phase"] == "tissue"
        assert api.runtime.executor._admitted == 0
        slide_url = f"{base}/sources/{ref['source_id']}/slides/{ref['slide_id']}/versions/{ref['content_version']}"
        image_array(api.client.get(slide_url + "/thumbnail"), size=(512, 384))
        ok(api.client.post(url + "/cancel", json={}))
    finally:
        release.set()
    assert wait(api.client, operation)["state"] == "cancelled"
    assert len(ok(api.client.get(base + "/coordinate-collections"))["items"]) == 1


def test_proxy_auth_full_image_and_consumed_download(api_factory, input_images, tmp_path):
    import httpx
    write(input_images.root / "slide.h5")
    with api_factory(data_dir=tmp_path / "target", api_token="coordinate-secret") as target:
        headers = {"Authorization": "Bearer coordinate-secret"}
        record = ok(target.client.post(f"{API}/workspaces/from-directory", json={"name": "Remote", "directory": str(input_images.root)}, headers=headers))
        base = f"{API}/workspaces/{record['workspace']['workspace_id']}"
        error(target.client.get(base + "/coordinate-files"), 401, "authentication_required")
        with api_factory(data_dir=tmp_path / "gateway") as gateway:
            calls = []
            async def forward(request):
                calls.append(request)
                response = await asyncio.to_thread(target.client.request, request.method,
                    str(request.url.copy_with(scheme="http", host="testserver")),
                    headers={"Authorization": request.headers.get("authorization", ""),
                             "Content-Type": request.headers.get("content-type", "application/json")},
                    content=request.content)
                return httpx.Response(response.status_code, content=response.content, headers=dict(response.headers))
            gateway.client.portal.call(gateway.runtime.servers.http.aclose)
            gateway.runtime.servers.http = httpx.AsyncClient(transport=httpx.MockTransport(forward), trust_env=False)
            server = ok(gateway.client.post(f"{API}/servers", json={"name": "Remote", "endpoint": "https://coordinate.test", "token": "coordinate-secret"}))
            proxy = f"{API}/servers/{server['server_id']}/proxy"
            opened_op = ok(gateway.client.post(proxy + base.removeprefix(API) + "/coordinate-collections/open",
                json={"wsi": "slide.tif", "h5": ["slide.h5"]}))
            # Poll through the authenticated target; then verify proxy state and binary routes.
            def target_wait(oid):
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    operation = ok(target.client.get(f"{API}/coordinate-operations/{oid}", headers=headers))
                    if operation["state"] in {"completed", "failed", "cancelled"}:
                        return operation
                    time.sleep(.01)
                pytest.fail("Remote operation timeout")
            operation = target_wait(opened_op["operation_id"])
            collection = operation["result"]["collections"][0]
            cid = collection["collection_id"]
            image_array(gateway.client.get(proxy + base.removeprefix(API) + f"/coordinate-collections/{cid}/rows/{BIG}/image"), size=[16, 16])
            exported = ok(gateway.client.post(proxy + base.removeprefix(API) + f"/coordinate-collections/{cid}/export", json={"filename": "remote.h5"}))
            exported = target_wait(exported["operation_id"])
            response = gateway.client.get(proxy + exported["result"]["download_url"].removeprefix(API))
            assert response.status_code == 200 and response.content.startswith(b"\x89HDF")
            assert "remote.h5" in response.headers["content-disposition"]
            assert not target.runtime.coordinates._temporaries
            assert all(call.headers["authorization"] == "Bearer coordinate-secret" for call in calls)
            assert all("cookie" not in call.headers for call in calls)


def test_shutdown_cleans_unconsumed_download_but_keeps_saved_output(api_factory, input_images, tmp_path):
    root = input_images.root
    write(root / "slide.h5")
    state = tmp_path / "shutdown-state"
    with api_factory(data_dir=state) as api:
        created = ok(api.client.post(f"{API}/workspaces/from-directory", json={"name": "Cleanup", "directory": str(root)}))
        wid = created["workspace"]["workspace_id"]
        base = f"{API}/workspaces/{wid}"
        case = (api, root, wid, base)
        collection = opened(case)
        assert export(case, collection)["state"] == "completed"
        assert export(case, collection, save=True)["state"] == "completed"
        leftovers = set(api.runtime.coordinates._temporaries)
        assert len(leftovers) == 1 and all(path.is_file() for path in leftovers)
    assert all(not path.exists() for path in leftovers)
    assert (root / "edited.h5").is_file()


def test_saved_export_falls_back_without_hardlinks_and_stays_exclusive(coordinate_case, monkeypatch):
    import errno
    import patchvis.application.coordinates as module
    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    def unsupported(*args):
        raise OSError(errno.ENOTSUP, "Synthetic filesystem has no hard links")
    monkeypatch.setattr(module.os, "link", unsupported)
    operation = export(coordinate_case, collection, filename="fallback.h5", save=True)
    assert operation["state"] == "completed", operation
    with h5py.File(root / "fallback.h5") as actual:
        assert actual["patch_id"][:].tolist() == [BIG, 9, 72]
    before = (root / "fallback.h5").read_bytes()
    operation = export(coordinate_case, collection, filename="fallback.h5", save=True)
    assert operation["state"] == "failed" and "already exists" in operation["error"]
    assert (root / "fallback.h5").read_bytes() == before
    assert not api.runtime.coordinates._temporaries


def test_cancel_between_export_publication_and_completion_removes_owned_output(coordinate_case, monkeypatch):
    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    published, release = threading.Event(), threading.Event()
    manager = api.runtime.coordinates
    original = manager._remove_temp
    def paused(path):
        if path.name.startswith(".patchvis-coordinate-") and (root / "publication.h5").exists():
            published.set()
            assert release.wait(5)
        return original(path)
    monkeypatch.setattr(manager, "_remove_temp", paused)
    path = base + f"/coordinate-collections/{collection['collection_id']}"
    operation = ok(api.client.post(path + "/export", json={"filename": "publication.h5", "save": True}))
    assert published.wait(5)
    ok(api.client.post(f"{API}/coordinate-operations/{operation['operation_id']}/cancel", json={}))
    release.set()
    assert wait(api.client, operation)["state"] == "cancelled"
    assert not (root / "publication.h5").exists() and not manager._temporaries


def test_tissue_estimation_does_not_wait_for_queued_browser_thumbnail(coordinate_case):
    from concurrent.futures import ThreadPoolExecutor
    from io import BytesIO
    from PIL import Image
    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    registry = api.runtime.resources
    request = registry.prepare_image(wid, "slide", collection["slide_ref"], "thumbnail", max_size=2048)
    flight, owner = registry.claim_image(request)
    assert owner
    fallback = BytesIO()
    Image.new("RGB", (128, 96), "white").save(fallback, format="PNG")
    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(api.runtime.coordinates.add, wid, collection["collection_id"], 2, 2)
        try:
            added = future.result(timeout=5)
            assert not flight.future.done() and added["tissue_fraction"] > 0
        finally:
            if not flight.future.done():
                flight.future.set_result(fallback.getvalue())
            registry.release_image(request, flight)
            with registry._image_lock:
                registry._image_flights.pop(request.flight_key, None)


def test_api_rejects_numeric_ids_and_conflicting_split_stride(coordinate_case):
    api, root, wid, base = coordinate_case
    collection = opened(coordinate_case)
    path = base + f"/coordinate-collections/{collection['collection_id']}"
    error(api.client.post(path + "/delete", json={"ids": [BIG]}), 422, "invalid_input")
    assert ok(api.client.get(path))["count"] == 3
    url = base + "/coordinate-collections/split"
    split = {"slide_ref": collection["slide_ref"], "native_level": 0, "reference_size": 32,
        "native_mpp": .25, "tissue_threshold": 0, "stride": 16, "overlap": .5}
    operation = wait(api.client, ok(api.client.post(url, json=split)))
    assert operation["state"] == "failed" and "stride or overlap" in operation["error"]
    split.pop("stride")
    error(api.client.post(url, json={**split, "image_uid": "   "}), 422, "invalid_input")
    error(api.client.post(url, json={**split, "native_level": 1.5}), 422, "invalid_input")
    error(api.client.post(url, json={**split, "reference_mpp": .3}), 422, "invalid_input")
    operation = wait(api.client, ok(api.client.post(url, json={**split, "native_level": 99})))
    assert operation["state"] == "failed" and "native pyramid" in operation["error"]
