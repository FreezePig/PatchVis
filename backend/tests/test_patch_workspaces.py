"""Retired autointake regressions and explicit legacy parser/canonical API contracts.

The legacy parser is exercised directly; directory discovery must never invoke it.
Canonical imports below preserve scale/image/snapshot validation at the existing
lower API boundary, without restoring the removed workspace orchestration.
"""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import tifffile

from conftest import API, Workspace, error, image_array, ok, ref, wait_job
from test_directory_workspaces import create, symlink_or_skip, wait_scan
from patchvis.application.workspace_manifests import WorkspaceManifests
from patchvis.domain.errors import AppError


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


@pytest.fixture(name="patch_files")
def make_patch_files(input_images):
    # Enough height for a 512² footprint and an actual native 2x pyramid level.
    slide = np.tile(input_images.slide, (2, 1, 1))
    with tifffile.TiffWriter(input_images.root / "slide.tif") as writer:
        for level, scale in enumerate((1, 2, 4)):
            writer.write(slide[::scale, ::scale], tile=(128, 128), photometric="rgb",
                         compression=None, metadata=None, subfiletype=1 if level else 0)
    document = {"format": "patchvis-coordinates", "version": "1.0", "slide_id": "slide-a",
        "coordinate_space": "slide_level0", "magnification": 20, "patch_size_px": [256, 256],
        "patches": [{"id": "p1", "x": 0, "y": 0, "metadata": {"magnification": "user value", "label": "tumor"}}]}
    manifest = {"format": "patchvis-workspace", "version": "1.0",
        "slides": [{"id": "slide-a", "path": "slide.tif", "scan_magnification": 40}],
        "coordinate_sets": [{"id": "a20", "slide_id": "slide-a", "path": "coordinates/A.20x.json"}]}
    write_json(input_images.root / "coordinates/A.20x.json", document)
    write_json(input_images.root / "patchvis.json", manifest)
    return SimpleNamespace(root=input_images.root, slide=slide, document=document, manifest=manifest,
                           asset=input_images.asset_a)


def open_directory_workspace(api, files):
    created = create(api, files.root)
    ws = Workspace(api.client, created["workspace"]["workspace_id"])
    return ws, wait_scan(api, ws.wid), created


def assert_no_automatic_patch_intake(api, ws, scan):
    assert scan["state"] == "completed" and not scan["errors"]
    assert not {"input_format", "patch_jobs", "coordinate_sets", "image_sets"} & scan.keys()
    assert ws.json("GET", "")["input_format"] is None
    assert ws.query()["total"] == 0
    for route in ("/jobs", "/collections", "/coordinate-collections"):
        assert ws.json("GET", route)["items"] == []
    assert ws.json("GET", "/view-state") == {}
    assert api.runtime.db.read(lambda db: db.execute(
        "SELECT count(*) FROM view_states WHERE workspace_id=?", (ws.wid,)).fetchone()[0]) == 0


def legacy_coordinate_case(api, files):
    """Explicitly register a WSI for the retained parser/canonical import contract."""
    ws = api.workspace("Legacy canonical contract")
    source = ws.source(files.root)
    record = ws.register(source["source_id"], "slide", "slide.tif")
    parser = WorkspaceManifests(api.runtime.resources, api.settings.upload_bytes)
    return ws, parser, record


def legacy_coordinate_parts(api, files):
    ws, parser, record = legacy_coordinate_case(api, files)
    parts = list(parser.coordinate_imports(ws.wid, files.root,
        files.manifest["coordinate_sets"][0], files.manifest["slides"][0], record))
    return ws, parts


def import_canonical(ws, canonical):
    return wait_job(ws.client, ws.submit(canonical)["job_id"])


def loose_manifest(images=None):
    return {"format": "patchvis-workspace", "version": "1.0", "image_sets": [
        {"id": "loose", "name": "零散patch", "images": images or [
            {"id": "img1", "path": "asset-a.png"}, {"id": "img2", "path": "asset-b.png"}]}]}


@pytest.mark.parametrize("kind", ["coordinates", "images"])
def test_legacy_manifests_never_autoimport_or_write_view_state(api, patch_files, monkeypatch, kind):
    if kind == "images":
        write_json(patch_files.root / "patchvis.json", loose_manifest())
    seen, original = [], api.runtime.reader.inspect
    def inspect(path, resource_kind):
        seen.append((Path(path).name, resource_kind))
        return original(path, resource_kind)
    def retired(*args, **kwargs):
        pytest.fail("Directory discovery must not call legacy parsing or import submission")
    monkeypatch.setattr(api.runtime.reader, "inspect", inspect)
    monkeypatch.setattr(WorkspaceManifests, "load", retired)
    monkeypatch.setattr(api.runtime.jobs, "submit", retired)
    ws, scan, created = open_directory_workspace(api, patch_files)
    assert created["workspace"]["input_format"] is None and "input_format" not in created["source"]
    assert scan["processed"] == scan["total"] == scan["registered"] == 1
    assert seen == [("slide.tif", "slide")]
    assert_no_automatic_patch_intake(api, ws, scan)


@pytest.mark.parametrize("content", ["{broken JSON", "[1, 2]", "null",
    '{"format":"patchvis-workspace","version":"unsupported","slides":[{"path":"../outside.svs"}]}'])
def test_malformed_old_manifests_do_not_hijack_directory_creation(api, patch_files, content):
    (patch_files.root / "patchvis.json").write_text(content, encoding="utf-8")
    ws, scan, _ = open_directory_workspace(api, patch_files)
    assert scan["processed"] == scan["registered"] == 1
    assert_no_automatic_patch_intake(api, ws, scan)


def test_adding_changing_and_removing_old_manifest_never_changes_rescan_contract(api, patch_files):
    manifest = patch_files.root / "patchvis.json"
    manifest.unlink()
    ws, scan, _ = open_directory_workspace(api, patch_files)
    assert_no_automatic_patch_intake(api, ws, scan)
    resources = ws.json("GET", "/sources/workspace-directory/resources")["items"]
    for content in (json.dumps(patch_files.manifest), "malformed", None):
        if content is None:
            manifest.unlink()
        else:
            manifest.write_text(content, encoding="utf-8")
        ws.json("POST", "/discovery")
        scan = wait_scan(api, ws.wid)
        assert scan["registered"] == 1
        assert_no_automatic_patch_intake(api, ws, scan)
        assert ws.json("GET", "/sources/workspace-directory/resources")["items"] == resources


def test_legacy_parser_40_to_20_preserves_geometry_metadata_and_real_pixels(api, patch_files):
    ws, parts = legacy_coordinate_parts(api, patch_files)
    canonical, detail = parts[0]
    assert detail == {"slide_name": "slide.tif", "magnification": 20}
    assert canonical["collection_name"] == "slide-a · 20× · 256×256"
    assert import_canonical(ws, canonical)["result"] == {"succeeded": 1, "skipped": 0, "conflict": 0, "failed": 0}
    patch = ws.query()["items"][0]
    pixel = patch["pixel"]
    assert pixel["source"]["geometry_l0"] == {"x": 0, "y": 0, "width": 512, "height": 512}
    assert pixel["pixel_size_px"] == [256, 256] and pixel["recipe"]["native_level"] == 1
    assert pixel["magnification"] == {"target": 20, "scan": 40, "effective": [20, 20], "scan_source": "workspace"}
    assert patch["metadata"] == patch_files.document["patches"][0]["metadata"]
    provenance = patch["input_provenance"]["original"]["input_provenance"]
    assert provenance["slide"] == patch_files.manifest["slides"][0]
    assert provenance["coordinate_set"]["path"] == "coordinates/A.20x.json"
    assert provenance["patch"] == patch_files.document["patches"][0]
    assert provenance["normalization_report"][0]["rounding"] == "floor_origin_ceil_far_edge"
    np.testing.assert_array_equal(image_array(ws.image(patch["patch_id"]), size=[256, 256]), patch_files.slide[:512:2, :512:2])
    assert ws.json("GET", "/view-state") == {}


def test_legacy_parser_fractional_magnification_records_effective_scale_and_rounding(api, patch_files):
    patch_files.document.update(magnification=30, patch_size_px=[257, 255])
    patch_files.document["patches"][0].update(x=3, y=5)
    write_json(patch_files.root / "coordinates/A.20x.json", patch_files.document)
    ws, parts = legacy_coordinate_parts(api, patch_files)
    assert import_canonical(ws, parts[0][0])["result"]["succeeded"] == 1
    patch = ws.query()["items"][0]
    assert patch["pixel"]["source"]["geometry_l0"] == {"x": 3, "y": 5, "width": 343, "height": 340}
    mag = patch["pixel"]["magnification"]
    assert mag["target"] == 30 and mag["effective"] == pytest.approx([40 * 257 / 343, 30])
    assert mag["effective"][0] != mag["target"]
    image_array(ws.image(patch["patch_id"]), size=[257, 255])


def test_legacy_images_parser_requires_explicit_asset_registration(api, patch_files):
    ws = api.workspace("Legacy image parser contract")
    sid = ws.source(patch_files.root)["source_id"]
    entry = loose_manifest()["image_sets"][0]
    records = {("asset", row["path"]): ws.register(sid, "asset", row["path"]) for row in entry["images"]}
    parser = WorkspaceManifests(api.runtime.resources, api.settings.upload_bytes)
    canonical = parser.images(ws.wid, patch_files.root, entry, records)
    assert canonical["collection_name"] == "零散patch"
    assert import_canonical(ws, canonical)["result"]["succeeded"] == 2
    for patch in ws.query()["items"]:
        assert patch["location"] is None and patch["context_eligible"] is False
        assert patch["pixel"]["source"]["type"] == "asset" and "magnification" not in patch["pixel"]
        image_array(ws.image(patch["patch_id"]))


@pytest.mark.parametrize("fault", ["format", "version", "empty", "slide-id", "set-id", "cross-set-id", "image-id", "unknown-slide", "null-scan",
    "slide-traversal", "coordinates-traversal", "image-traversal", "absolute", "windows-drive", "unc"])
def test_legacy_manifest_parser_rejects_invalid_declarations_before_image_io(api, patch_files, monkeypatch, fault):
    manifest = deepcopy(patch_files.manifest)
    if fault in {"format", "version"}:
        manifest[fault] = "unsupported"
    elif fault == "empty":
        manifest.pop("coordinate_sets")
    elif fault == "null-scan":
        manifest["slides"][0]["scan_magnification"] = None
    elif fault == "slide-id":
        manifest["slides"].append(deepcopy(manifest["slides"][0]))
    elif fault == "set-id":
        manifest["coordinate_sets"].append(deepcopy(manifest["coordinate_sets"][0]))
    elif fault in {"cross-set-id", "image-id", "image-traversal"}:
        manifest["image_sets"] = loose_manifest()["image_sets"]
        if fault == "cross-set-id":
            manifest["image_sets"][0]["id"] = "a20"
        elif fault == "image-id":
            manifest["image_sets"][0]["images"][1]["id"] = "img1"
        else:
            manifest["image_sets"][0]["images"][0]["path"] = "sub/../asset-a.png"
    elif fault == "unknown-slide":
        manifest["coordinate_sets"][0]["slide_id"] = "missing"
    else:
        entry = manifest["coordinate_sets"][0] if fault == "coordinates-traversal" else manifest["slides"][0]
        entry["path"] = {"slide-traversal": "../slide.tif", "coordinates-traversal": "../coordinates.json",
            "absolute": str(patch_files.root / "slide.tif"), "windows-drive": "C:\\outside\\slide.svs",
            "unc": "\\\\server\\share\\slide.svs"}[fault]
    write_json(patch_files.root / "patchvis.json", manifest)
    def unexpected(*args):
        pytest.fail("Declaration validation must not inspect or decode images")
    monkeypatch.setattr(api.runtime.reader, "inspect", unexpected)
    parser = WorkspaceManifests(api.runtime.resources, api.settings.upload_bytes)
    with pytest.raises(AppError) as failure:
        parser.load(patch_files.root, required=True)
    is_path = fault in {"slide-traversal", "coordinates-traversal", "image-traversal", "absolute", "windows-drive", "unc"}
    assert failure.value.code == ("invalid_locator" if is_path else "invalid_workspace_manifest")
    assert failure.value.status == (403 if is_path else 422)
    assert ok(api.client.get(f"{API}/workspaces"))["items"] == []


@pytest.mark.parametrize("fault", ["missing-magnification", "zero", "negative", "too-large", "boolean", "nan", "infinity", "slide-id",
    "duplicate-id", "negative-x", "float-x", "patch-size", "pixel-count", "coordinate-space"])
def test_legacy_coordinate_parser_rejects_invalid_files_before_canonical_import(api, patch_files, fault):
    document = patch_files.document
    if fault == "missing-magnification":
        document.pop("magnification")
    elif fault in {"zero", "negative", "too-large", "boolean", "nan", "infinity"}:
        document["magnification"] = {"zero": 0, "negative": -1, "too-large": 1001, "boolean": True,
                                      "nan": float("nan"), "infinity": float("inf")}[fault]
    elif fault == "slide-id":
        document["slide_id"] = "other"
    elif fault == "duplicate-id":
        document["patches"].append(deepcopy(document["patches"][0]))
    elif fault in {"negative-x", "float-x"}:
        document["patches"][0]["x"] = -1 if fault == "negative-x" else 1.5
    elif fault in {"patch-size", "pixel-count"}:
        document["patch_size_px"] = [16385, 1] if fault == "patch-size" else [5000, 5000]
    else:
        document["coordinate_space"] = "micron"
    write_json(patch_files.root / "coordinates/A.20x.json", document)
    parser = WorkspaceManifests(api.runtime.resources, api.settings.upload_bytes)
    with pytest.raises(AppError) as failure:
        parser.coordinates("not-imported", patch_files.root, patch_files.manifest["coordinate_sets"][0],
                           patch_files.manifest["slides"][0], None)
    assert failure.value.code == "invalid_coordinates"
    assert ok(api.client.get(f"{API}/workspaces"))["items"] == []


@pytest.mark.parametrize("source", ["missing", "metadata", "override"])
def test_legacy_parser_requires_objective_or_explicit_override_and_never_guesses_mpp(api, patch_files, monkeypatch, source):
    if source != "override":
        patch_files.manifest["slides"][0].pop("scan_magnification")
    original = api.runtime.reader.inspect
    def inspect(path, kind):
        metadata = original(path, kind)
        metadata.update(mpp_x=.25, mpp_y=.25, objective_power=None if source == "missing" else 10 if source == "override" else 40)
        return metadata
    monkeypatch.setattr(api.runtime.reader, "inspect", inspect)
    ws, parser, record = legacy_coordinate_case(api, patch_files)
    def parse():
        return parser.coordinates(ws.wid, patch_files.root, patch_files.manifest["coordinate_sets"][0],
                                  patch_files.manifest["slides"][0], record)
    if source == "missing":
        with pytest.raises(AppError, match="objective_power.*MPP") as failure:
            parse()
        assert failure.value.code == "missing_scan_magnification"
        assert ws.json("GET", "/jobs")["items"] == []
    else:
        canonical, _ = parse()
        assert import_canonical(ws, canonical)["result"]["succeeded"] == 1
        mag = ws.query()["items"][0]["pixel"]["magnification"]
        assert mag["scan"] == 40 and mag["scan_source"] == ("workspace" if source == "override" else "slide_metadata")
        assert record["metadata"]["objective_power"] == (10 if source == "override" else 40)


def test_legacy_parser_rejects_target_above_scan(api, patch_files):
    patch_files.document["magnification"] = 80
    write_json(patch_files.root / "coordinates/A.20x.json", patch_files.document)
    with pytest.raises(AppError) as failure:
        legacy_coordinate_parts(api, patch_files)
    assert failure.value.code == "unsupported_magnification"


def test_legacy_magnification_survives_snapshot_and_location_edit_but_not_new_pixels(api, patch_files):
    ws, parts = legacy_coordinate_parts(api, patch_files)
    assert import_canonical(ws, parts[0][0])["result"]["succeeded"] == 1
    patch = ws.query()["items"][0]
    edited = ws.json("PUT", f"/patches/{patch['patch_id']}/location", json={"expected_binding": patch["current_binding"],
        "slide_ref": patch["location"]["slide_ref"], "geometry_l0": {"x": 10, "y": 20, "width": 100, "height": 80}})
    assert edited["pixel"] == patch["pixel"]
    snapshot = ws.export()
    restored_record = ok(api.client.post(f"{API}/workspaces/import", json=snapshot))
    restored = Workspace(api.client, restored_record["workspace_id"])
    assert restored_record["input_format"] is None
    assert restored.patch(patch["patch_id"])["pixel"] == patch["pixel"]
    assert restored.export()["pixel_versions"] == snapshot["pixel_versions"]
    second = ws.json("POST", f"/patches/{patch['patch_id']}/pixel-versions", json={"expected_pixel_version": 1,
        "source": patch["pixel"]["source"], "sampling": {"output_size_px": [128, 128]}})
    assert "magnification" not in second["pixel"]
    assert next(p for p in ws.export()["pixel_versions"] if p["pixel_version"] == 1)["magnification"] == patch["pixel"]["magnification"]


@pytest.mark.parametrize("fault", ["effective", "target", "scan", "source", "metadata-source", "asset", "null"])
def test_legacy_snapshot_rejects_magnification_inconsistent_with_pixel(api, patch_files, fault):
    ws, parts = legacy_coordinate_parts(api, patch_files)
    assert import_canonical(ws, parts[0][0])["result"]["succeeded"] == 1
    if fault == "asset":
        source_id = parts[0][0]["items"][0]["slide_ref"]["source_id"]
        asset = ws.register(source_id, "asset", "asset-a.png")
    snapshot = ws.export()
    pixel = snapshot["pixel_versions"][0]
    if fault == "effective":
        pixel["magnification"]["effective"] = [19, 20]
    elif fault == "target":
        pixel["magnification"]["target"] = 30
    elif fault == "scan":
        pixel["magnification"]["scan"] = 80
    elif fault == "source":
        pixel["magnification"]["scan_source"] = "mpp"
    elif fault == "metadata-source":
        pixel["magnification"]["scan_source"] = "slide_metadata"
    elif fault == "null":
        pixel["magnification"] = None
    else:
        pixel["source"] = {"type": "asset", "asset_ref": ref(asset)}
        pixel["pixel_size_px"] = asset["metadata"]["pixel_size_px"]
        pixel["recipe"] = {"pipeline_version": "asset-v1", "orientation": "exif_transpose", "color_policy": "srgb-v1",
            "alpha_background_rgb": [255, 255, 255], "output_size_px": pixel["pixel_size_px"]}
    detail = error(api.client.post(f"{API}/workspaces/import", json=snapshot), 422, "invalid_snapshot")
    if fault == "asset":
        assert "Only slide-region pixels can declare magnification" in detail["message"]


def test_canonical_rows_strictly_validate_magnification(local):
    claim = {"target": 20, "scan": 40, "effective": [20, 20], "scan_source": "workspace"}
    row = local.coordinate_row(geometry={"x": 0, "y": 0, "width": 40, "height": 32}, output_size=[20, 16], magnification=claim)
    good = local.ws.import_rows("coordinates", [row])
    assert good["result"]["succeeded"] == 1
    invalid = deepcopy(row)
    invalid["external_patch_id"] = "wrong-claim"
    invalid["magnification"]["effective"] = [40, 40]
    bad = local.ws.import_rows("coordinates", [invalid])
    assert bad["result"]["failed"] == 1 and bad["rows"][0]["issues"][0]["code"] == "invalid_magnification"


def test_legacy_manifest_parser_rejects_symlink_escape(api, patch_files, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    write_json(outside / "coords.json", patch_files.document)
    symlink_or_skip(patch_files.root / "escape", outside, directory=True)
    patch_files.manifest["coordinate_sets"][0]["path"] = "escape/coords.json"
    write_json(patch_files.root / "patchvis.json", patch_files.manifest)
    parser = WorkspaceManifests(api.runtime.resources, api.settings.upload_bytes)
    with pytest.raises(AppError) as failure:
        parser.load(patch_files.root, required=True)
    assert failure.value.code == "invalid_locator" and failure.value.status == 403
