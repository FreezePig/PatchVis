"""Legacy stage02 reader/canonical API contracts and explicit new H5 intake.

Strict legacy UID/parser checks remain confined to their direct API boundary;
new coordinate collections retain H5 UID as metadata and require explicit open.
No test executes the PathoDynamics pipeline.
"""
from copy import deepcopy
import hashlib
import os
import time

import h5py
import numpy as np
import pytest

from conftest import API, Workspace, error, image_array, ok
from test_directory_workspaces import wait_scan
from test_patch_workspaces import (
    assert_no_automatic_patch_intake, import_canonical, legacy_coordinate_case,
    legacy_coordinate_parts, make_patch_files as make_patch_files, open_directory_workspace, write_json,
)
from patchvis.application import pathodynamics_h5 as h5
from patchvis.application.workspace_manifests import WorkspaceManifests
from patchvis.domain.errors import AppError


def write_h5(files, *, coords=None, patch_ids=None, parents=None):
    coords = np.asarray([[0, 0]] if coords is None else coords, dtype=np.int64).reshape(-1, 2)
    ids = np.asarray([17] if patch_ids is None else patch_ids, dtype=np.int64)
    files.h5_path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(files.h5_path, "w") as target:
        target.attrs.update(files.attrs)
        target["coords"] = coords
        target["grid_indices"] = coords // files.attrs["window_size_level0"]
        target["patch_id"] = ids
        target["tissue_fraction"] = np.full(len(coords), .375, dtype=np.float32)
        for name, rows in (parents or {}).items():
            target[name] = np.asarray(rows, dtype=np.int64)


@pytest.fixture
def h5_files(patch_files):
    files = patch_files
    files.manifest["slides"][0]["image_uid"] = "TCGA-LUAD:original-slide"
    files.manifest["coordinate_sets"][0].update(id="a-mpp-0500", path="coordinates/mpp_0p500.h5", format="pathodynamics-h5")
    files.h5_path = files.root / "coordinates/mpp_0p500.h5"
    files.attrs = {"image_uid": "TCGA-LUAD:original-slide", "coordinate_system": "level0_top_left",
        "reference_mpp": .5, "reference_size": 224, "window_size_level0": 448,
        "native_mpp_x": .25, "native_mpp_y": .25, "field_um_x": 112., "field_um_y": 112.,
        "effective_reference_mpp": .5, "tissue_threshold": .1, "small_upsampling": False,
        "parent_rule": h5.PARENT_RULE}
    write_h5(files)
    write_json(files.root / "patchvis.json", files.manifest)
    return files


def wait_coordinate_operation(api, submitted):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        record = ok(api.client.get(f"{API}/coordinate-operations/{submitted['operation_id']}"))
        if record["state"] in {"completed", "failed", "cancelled"}:
            return record
        time.sleep(.01)
    pytest.fail(f"Explicit coordinate intake did not finish: {record}")


@pytest.mark.parametrize("intake", ["open", "discover"])
def test_h5_never_autoimports_and_new_intake_requires_an_explicit_request(api, h5_files, monkeypatch, intake):
    def retired(*args, **kwargs):
        pytest.fail("The new workflow must not call legacy parsing or patch job submission")
    monkeypatch.setattr(WorkspaceManifests, "load", retired)
    monkeypatch.setattr(api.runtime.jobs, "submit", retired)
    before = h5_files.h5_path.read_bytes()
    ws, scan, _ = open_directory_workspace(api, h5_files)
    assert scan["processed"] == scan["registered"] == 1
    assert_no_automatic_patch_intake(api, ws, scan)
    assert ok(api.client.get(f"{API}/service"))["capabilities"]["coordinate_collections"] is True
    base = ws.base + "/coordinate-collections"
    if intake == "discover":
        # The legacy document is ignored by directory creation but is not a new
        # batch manifest. Only the explicit discover operation diagnoses it.
        rejected = wait_coordinate_operation(api, ok(api.client.post(base + "/discover", json={})))
        assert rejected["state"] == "failed" and "requires wsi_dir and h5_dir" in rejected["error"]
        assert ws.json("GET", "/coordinate-collections")["items"] == []
        write_json(h5_files.root / "patchvis.json", {"wsi_dir": ".", "h5_dir": "coordinates", "pairs": [
            {"wsi": "slide.tif", "h5": "coordinates/mpp_0p500.h5"}]})
        ws.json("POST", "/discovery")
        assert_no_automatic_patch_intake(api, ws, wait_scan(api, ws.wid))
        body = {}
    else:
        body = {"wsi": "slide.tif", "h5": ["coordinates/mpp_0p500.h5"]}
    operation = wait_coordinate_operation(api, ok(api.client.post(base + "/" + intake, json=body)))
    assert operation["state"] == "completed" and operation["result"]["errors"] == []
    collection, = operation["result"]["collections"]
    assert collection["attrs"]["image_uid"] == "TCGA-LUAD:original-slide"
    assert collection["count"] == collection["source_count"] == 1
    rows = ws.json("GET", f"/coordinate-collections/{collection['collection_id']}/rows")["items"]
    assert rows[0]["patch_id"] == "17" and rows[0]["source_row"] == 0
    assert ws.json("GET", "/jobs")["items"] == [] and ws.query()["total"] == 0
    assert ws.json("GET", "/view-state") == {}
    assert api.runtime.db.read(lambda db: db.execute(
        "SELECT count(*) FROM view_states WHERE workspace_id=?", (ws.wid,)).fetchone()[0]) == 0
    assert h5_files.h5_path.read_bytes() == before


def test_legacy_h5_canonical_import_preserves_exact_physical_pixels_and_source_bytes(api, h5_files):
    before = h5_files.h5_path.read_bytes()
    ws, parts = legacy_coordinate_parts(api, h5_files)
    canonical, detail = parts[0]
    assert detail == {"slide_name": "slide.tif", "reference_mpp": .5,
        "source_format": "pathodynamics-h5", "part": 1, "parts": 1}
    assert canonical["collection_id"] == "a-mpp-0500"
    assert canonical["collection_name"] == "slide-a · 0.5 mpp · 224×224"
    assert import_canonical(ws, canonical)["result"]["succeeded"] == 1
    patch = ws.query()["items"][0]
    pixel = patch["pixel"]
    assert patch["external_patch_id"] == "17" and "magnification" not in pixel
    assert pixel["source"]["geometry_l0"] == {"x": 0, "y": 0, "width": 448, "height": 448}
    assert pixel["physical_scale"] == {"source": "pathodynamics-h5", "reference_mpp": .5,
        "native_mpp": [.25, .25], "effective_mpp": [.5, .5], "field_um": [112., 112.],
        "small_upsampling": False, "objective_power": 40, "objective_power_source": "workspace",
        "effective_magnification": [20., 20.]}
    np.testing.assert_array_equal(image_array(ws.image(patch["patch_id"]), size=[224, 224]), h5_files.slide[:448:2, :448:2])
    provenance = patch["input_provenance"]["original"]["input_provenance"]
    assert provenance["coordinate_file_sha256"] == hashlib.sha256(before).hexdigest()
    assert provenance["h5_attrs"] == h5_files.attrs
    assert provenance["source_row"] == 0 and provenance["patch_id"] == 17
    assert provenance["grid_indices"] == [0, 0] and provenance["tissue_fraction"] == .375
    assert h5_files.h5_path.read_bytes() == before
    assert not h5_files.h5_path.with_suffix(".json").exists()


def test_legacy_round_window_without_objective_or_slide_mpp(api, h5_files, monkeypatch):
    h5_files.manifest["slides"][0].pop("scan_magnification")
    # Stage02 stores round(224 * .5 / .3) = 373, not ceil = 374.
    h5_files.attrs.update(window_size_level0=373, native_mpp_x=.3, native_mpp_y=.301,
        field_um_x=373 * .3, field_um_y=373 * .301, effective_reference_mpp=373 * .3 / 224)
    write_h5(h5_files, coords=[[1, 2]])
    original = api.runtime.reader.inspect
    def inspect(path, kind):
        metadata = original(path, kind)
        metadata.update(objective_power=None, mpp_x=None, mpp_y=None)
        return metadata
    monkeypatch.setattr(api.runtime.reader, "inspect", inspect)
    ws, parts = legacy_coordinate_parts(api, h5_files)
    assert import_canonical(ws, parts[0][0])["result"]["succeeded"] == 1
    pixel = ws.query()["items"][0]["pixel"]
    assert pixel["source"]["geometry_l0"] == {"x": 1, "y": 2, "width": 373, "height": 373}
    scale = pixel["physical_scale"]
    assert scale["effective_mpp"] == pytest.approx([373 * .3 / 224, 373 * .301 / 224])
    assert scale["field_um"] == pytest.approx([111.9, 112.273])
    assert "objective_power" not in scale and "effective_magnification" not in scale


@pytest.mark.parametrize("fault", ["uid", "attrs", "features", "external-link", "duplicate-id"])
def test_legacy_reader_rejects_invalid_files_before_first_batch(h5_files, monkeypatch, fault):
    monkeypatch.setattr(h5, "H5_READ_ROWS", 2)
    if fault == "duplicate-id":
        # Duplicate crosses read chunks; validation must precede any yield.
        write_h5(h5_files, coords=[[0, 0], [1, 1], [2, 2]], patch_ids=[17, 200, 17])
    else:
        with h5py.File(h5_files.h5_path, "r+") as target:
            if fault == "uid":
                target.attrs["image_uid"] = "slide-a"
            elif fault == "attrs":
                target.attrs["effective_reference_mpp"] = .75
            elif fault == "features":
                target["features"] = np.ones((1, 4), dtype=np.float32)
            else:
                del target["coords"]
                target["coords"] = h5py.ExternalLink("must-not-open.h5", "/coords")
    document = h5.PathodynamicsH5(h5_files.h5_path, 1_000_000, h5_files.attrs["image_uid"])
    with pytest.raises(AppError) as failure:
        with document:
            pytest.fail("Invalid legacy H5 must fail during prescan before a batch is available")
    assert failure.value.code == "invalid_pathodynamics_h5"
    assert document.file is document.stream is None


def test_legacy_sparse_ids_parent_rows_multipart_and_explicit_import_idempotence(api, h5_files, monkeypatch):
    monkeypatch.setattr(h5, "H5_IMPORT_ROWS", 2)
    monkeypatch.setattr(h5, "H5_READ_ROWS", 2)
    write_h5(h5_files, coords=[[0, 0], [1, 1], [2, 2], [3, 3], [4, 4]],
        patch_ids=[4, 91, 2000, 8008, 12345], parents={"parent_mpp_1p000": [2, -1, 0, 8, 2]})
    with h5py.File(h5_files.h5_path, "r+") as target:
        target["tissue_fraction"][0] = .05  # Retain upstream filtering decisions.
    ws, parser, record = legacy_coordinate_case(api, h5_files)
    def parts():
        return list(parser.coordinate_imports(ws.wid, h5_files.root,
            h5_files.manifest["coordinate_sets"][0], h5_files.manifest["slides"][0], record))
    inputs = parts()
    assert [len(canonical["items"]) for canonical, _ in inputs] == [2, 2, 1]
    assert [detail["part"] for _, detail in inputs] == [1, 2, 3]
    assert all(detail["parts"] == 3 for _, detail in inputs)
    jobs = [import_canonical(ws, canonical) for canonical, _ in inputs]
    assert all(job["state"] == "succeeded" for job in jobs)
    patches = {patch["external_patch_id"]: patch for patch in ws.query()["items"]}
    assert set(patches) == {"4", "91", "2000", "8008", "12345"}
    assert patches["4"]["metadata"]["parent_rows"] == {"parent_mpp_1p000": 2}
    assert patches["4"]["metadata"]["tissue_fraction"] == pytest.approx(.05)
    assert patches["91"]["metadata"]["parent_rows"] == {"parent_mpp_1p000": -1}
    assert patches["2000"]["metadata"]["source_row"] == 2
    original = ws.export()["original_inputs"]
    assert len({item["import_id"] for item in original}) == 3
    assert {item["input_provenance"]["coordinate_file_sha256"] for item in original} == {
        hashlib.sha256(h5_files.h5_path.read_bytes()).hexdigest()}
    repeated = parts()
    assert repeated == inputs
    assert [import_canonical(ws, canonical)["job_id"] for canonical, _ in repeated] == [job["job_id"] for job in jobs]
    assert len(ws.json("GET", "/jobs")["items"]) == 3
    assert ws.query()["total"] == 5 and len(ws.export()["pixel_versions"]) == 5


@pytest.mark.parametrize("native,allowed", [(.505, True), (.51, False)])
def test_legacy_reader_one_percent_upsampling_is_explicit(h5_files, native, allowed):
    window = round(224 * .5 / native)
    h5_files.attrs.update(native_mpp_x=native, native_mpp_y=native, window_size_level0=window,
        field_um_x=window * native, field_um_y=window * native,
        effective_reference_mpp=window * native / 224, small_upsampling=True)
    write_h5(h5_files)
    document = h5.PathodynamicsH5(h5_files.h5_path, 1_000_000, h5_files.attrs["image_uid"])
    if allowed:
        with document:
            assert document.physical_scale["small_upsampling"] is True
            assert document.physical_scale["native_mpp"] == [native, native]
            assert list(document.batches())[0][0]["patch_id"] == 17
    else:
        with pytest.raises(AppError, match="1%") as failure:
            with document:
                pass
        assert failure.value.code == "invalid_pathodynamics_h5"


def test_legacy_scale_survives_location_and_snapshot_but_not_new_pixels(api, h5_files):
    ws, parts = legacy_coordinate_parts(api, h5_files)
    assert import_canonical(ws, parts[0][0])["result"]["succeeded"] == 1
    patch = ws.query()["items"][0]
    edited = ws.json("PUT", f"/patches/{patch['patch_id']}/location", json={"expected_binding": patch["current_binding"],
        "slide_ref": patch["location"]["slide_ref"], "geometry_l0": {"x": 10, "y": 20, "width": 100, "height": 80}})
    assert edited["pixel"] == patch["pixel"]
    snapshot = ws.export()
    restored = Workspace(api.client, ok(api.client.post(f"{API}/workspaces/import", json=snapshot))["workspace_id"])
    assert restored.patch(patch["patch_id"])["pixel"] == patch["pixel"]
    assert restored.export()["pixel_versions"] == snapshot["pixel_versions"]
    second = ws.json("POST", f"/patches/{patch['patch_id']}/pixel-versions", json={"expected_pixel_version": 1,
        "source": patch["pixel"]["source"], "sampling": {"output_size_px": [112, 112]}})
    assert "physical_scale" not in second["pixel"]
    for field, value in [("effective_mpp", [.75, .5]), ("native_mpp", "bad"), ("source", ["pathodynamics-h5"])]:
        tampered = deepcopy(snapshot)
        tampered["pixel_versions"][0]["physical_scale"][field] = value
        error(api.client.post(f"{API}/workspaces/import", json=tampered), 422, "invalid_snapshot")


def test_canonical_physical_scale_is_strictly_checked(local):
    scale = {"source": "pathodynamics-h5", "reference_mpp": .5, "native_mpp": [.25, .25],
        "effective_mpp": [.5, .5], "field_um": [10., 10.], "small_upsampling": False}
    row = local.coordinate_row(geometry={"x": 0, "y": 0, "width": 40, "height": 40},
        output_size=[20, 20], physical_scale=scale)
    assert local.ws.import_rows("coordinates", [row])["result"]["succeeded"] == 1
    rows = []
    for name, value in [("null", None), ("wrong-field", {**scale, "field_um": [12., 10.]})]:
        rows.append({**deepcopy(row), "external_patch_id": name, "physical_scale": value})
    rows.append({**deepcopy(row), "external_patch_id": "both-sources",
        "magnification": {"target": 20, "scan": 40, "effective": [20, 20], "scan_source": "workspace"}})
    job = local.ws.import_rows("coordinates", rows)
    assert job["result"]["failed"] == 3
    assert all(result["issues"][0]["code"] == "invalid_physical_scale" for result in job["rows"])


def test_legacy_h5_parser_requires_explicit_format_and_defaults_uid_to_slide_id(api, h5_files):
    ws, parser, record = legacy_coordinate_case(api, h5_files)
    entry, slide = h5_files.manifest["coordinate_sets"][0], h5_files.manifest["slides"][0]
    entry.pop("format")
    with pytest.raises(AppError, match="explicit format") as failure:
        list(parser.coordinate_imports(ws.wid, h5_files.root, entry, slide, record))
    assert failure.value.code == "invalid_coordinates" and ws.json("GET", "/jobs")["items"] == []
    entry["format"] = "pathodynamics-h5"
    slide.pop("image_uid")
    h5_files.attrs["image_uid"] = "slide-a"
    write_h5(h5_files)
    canonical, _ = list(parser.coordinate_imports(ws.wid, h5_files.root, entry, slide, record))[0]
    assert canonical["input_provenance"]["h5_attrs"]["image_uid"] == "slide-a"
    assert import_canonical(ws, canonical)["result"]["succeeded"] == 1


def test_empty_h5_and_input_limits(h5_files, monkeypatch):
    write_h5(h5_files, coords=[], patch_ids=[])
    with h5.PathodynamicsH5(h5_files.h5_path, 1_000_000, h5_files.attrs["image_uid"]) as document:
        assert document.nrows == 0 and list(document.batches(2)) == [[]]
    with pytest.raises(AppError, match="byte input limit"):
        with h5.PathodynamicsH5(h5_files.h5_path, 10, h5_files.attrs["image_uid"]):
            pass
    monkeypatch.setattr(h5, "H5_MAX_ROWS", 2)
    write_h5(h5_files, coords=[[0, 0], [1, 1], [2, 2]], patch_ids=[1, 4, 8])
    with pytest.raises(AppError, match="H5_MAX_ROWS=2"):
        with h5.PathodynamicsH5(h5_files.h5_path, 1_000_000, h5_files.attrs["image_uid"]):
            pass


@pytest.mark.parametrize("storage", ["soft", "virtual", "external"])
def test_legacy_reader_rejects_indirect_storage_before_reading(h5_files, storage):
    with h5py.File(h5_files.h5_path, "r+") as target:
        del target["coords"]
        if storage == "soft":
            target["coords"] = h5py.SoftLink("/grid_indices")
        elif storage == "virtual":
            layout = h5py.VirtualLayout(shape=(1, 2), dtype=np.int64)
            layout[:] = h5py.VirtualSource("missing.h5", "coords", shape=(1, 2))
            target.create_virtual_dataset("coords", layout)
        else:
            target.create_dataset("coords", shape=(1, 2), dtype=np.int64,
                external=[("must-not-read.bin", 0, h5py.h5f.UNLIMITED)])
    with pytest.raises(AppError, match="HardLink|virtual or external storage"):
        with h5.PathodynamicsH5(h5_files.h5_path, 1_000_000, h5_files.attrs["image_uid"]):
            pass


def test_legacy_reader_rejects_source_changed_during_prescan(h5_files, monkeypatch):
    original = h5.PathodynamicsH5._prescan
    def changed(document):
        original(document)
        stat = document.path.stat()
        os.utime(document.path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    monkeypatch.setattr(h5.PathodynamicsH5, "_prescan", changed)
    with pytest.raises(AppError, match="changed.*during reading"):
        with h5.PathodynamicsH5(h5_files.h5_path, 1_000_000, h5_files.attrs["image_uid"]):
            pass


@pytest.mark.parametrize("fault", ["dtype", "shape", "grid", "fraction", "parent"])
def test_legacy_reader_rejects_invalid_dataset_contracts(h5_files, fault):
    with h5py.File(h5_files.h5_path, "r+") as target:
        if fault == "dtype":
            del target["coords"]
            target["coords"] = np.array([[0, 0]], dtype=np.int32)
        elif fault == "shape":
            del target["patch_id"]
            target["patch_id"] = np.array([17, 18], dtype=np.int64)
        elif fault == "grid":
            target["grid_indices"][0] = [1, 0]
        elif fault == "fraction":
            target["tissue_fraction"][0] = float("nan")
        else:
            target["parent_mpp_1p000"] = np.array([-2], dtype=np.int64)
    with pytest.raises(AppError) as failure:
        with h5.PathodynamicsH5(h5_files.h5_path, 1_000_000, h5_files.attrs["image_uid"]):
            pass
    assert failure.value.code == "invalid_pathodynamics_h5"


def test_legacy_canonical_import_reports_bounds_error_without_clipping(api, h5_files):
    write_h5(h5_files, coords=[[0, 0], [10000, 0]], patch_ids=[17, 91])
    ws, parts = legacy_coordinate_parts(api, h5_files)
    canonical = parts[0][0]
    assert canonical["items"][1]["geometry_l0"] == {"x": 10000, "y": 0, "width": 448, "height": 448}
    job = import_canonical(ws, canonical)
    assert job["result"] == {"succeeded": 1, "skipped": 0, "conflict": 0, "failed": 1}
    bad = next(row for row in job["rows"] if row["external_patch_id"] == "91")
    assert bad["issues"][0]["code"] == "invalid_geometry"
    assert ws.query()["total"] == 1
