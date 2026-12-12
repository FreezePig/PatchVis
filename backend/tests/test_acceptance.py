"""Workspace acceptance tests driven by the documented HTTP contract."""
from copy import deepcopy
import json
import os
import shutil
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest

from conftest import API, PROJECT_ROOT, Workspace, assert_no_private_config, error, image_array, ok, ref, wait_job


def identity(patch):
    return {"binding_id": patch["current_binding"]["binding_id"],
            "revision": patch["current_binding"]["revision"],
            "pixel_version": patch["current_pixel_version"]}


def assert_records_preserved(expected, actual, *, key):
    observed = {row[key]: row for row in actual}
    assert len(observed) == len(expected) == len(actual)
    for row in expected:
        assert {field: observed[row[key]][field] for field in row} == row


@pytest.mark.parametrize("locator", ["slide.tif", "small-slide.png"])
def test_independent_slide_browsing_never_creates_patches(local, locator):
    ws = local.ws
    slide = local.slide if locator == "slide.tif" else ws.register(
        local.source["source_id"], "slide", locator
    )
    source_id, slide_id, version = slide["source_id"], slide["slide_id"], slide["content_version"]
    base = f"/sources/{source_id}/slides/{slide_id}"
    metadata = ws.json("GET", base)
    assert metadata["metadata"]["dimensions_l0"] == [512, 384]
    level_zero = metadata["metadata"]["native_levels"][0]
    assert {field: level_zero[field] for field in ("level", "scale_x", "scale_y")} == {
        "level": 0, "scale_x": 1, "scale_y": 1}
    if locator.endswith(".tif"):
        assert len(metadata["metadata"]["native_levels"]) == 3
    thumb = ws.request("GET", f"{base}/versions/{version}/thumbnail")
    pixels = image_array(thumb)
    assert pixels.shape[0] > 0 and pixels.shape[1] > 0
    dzi_url = f"{base}/versions/{version}/zoom.dzi"
    response = ws.request("GET", dzi_url)
    assert response.status_code == 200, response.text
    xml = ET.fromstring(response.content)
    assert xml.attrib == {"TileSize": "254", "Overlap": "1", "Format": "jpeg"}
    size = next(element for element in xml if element.tag.endswith("Size"))
    assert size.attrib == {"Width": "512", "Height": "384"}
    # Use precisely the relative route OpenSeadragon derives from the .dzi URL.
    tile_url = dzi_url.removesuffix(".dzi") + "_files/9/0_0.jpeg"
    image_array(ws.request("GET", tile_url), format="JPEG", size=(255, 255))
    region = ws.request("POST", "/regions", json={"slide_ref": ref(slide),
        "geometry_l0": {"x": 20, "y": 12, "width": 40, "height": 32},
        "sampling": {"output_size_px": [40, 32]}})
    np.testing.assert_array_equal(image_array(region, size=(40, 32)), local.files.slide[12:44, 20:60])
    assert ws.query()["total"] == 0
    assert ws.json("GET", "/collections")["items"] == []
    snapshot = ws.export()
    for field in ("patches", "pixel_versions", "binding_revisions", "original_inputs"):
        assert snapshot[field] == []


def test_images_require_explicit_valid_location_even_with_a_slide_hint(local):
    ws = local.ws
    other_source = ws.source(local.files.root, source_id="separate-slide-source")
    other_slide = ws.register(other_source["source_id"], "slide", "small-slide.png")
    location = {"slide_ref": ref(other_slide),
                "geometry_l0": {"x": 4, "y": 5, "width": 80, "height": 64}}
    rows = [
        local.image_row("a-image-only", metadata={"existing_label": "accepted"}),
        local.image_row("b-slide-hint", input_provenance={"slide_hint": {
            "source_id": other_slide["source_id"], "slide_id": other_slide["slide_id"]}}),
        local.image_row("c-invalid-location", location={**location, "geometry_l0": {
            "x": -1, "y": 5, "width": 80, "height": 64}}),
        local.image_row("d-incomplete-location", location={"slide_ref": ref(other_slide)}),
        local.image_row("e-bound", location=location),
    ]
    manifest = ws.manifest("images", rows, import_id="image-input-modes")
    job = wait_job(ws.client, ws.submit(manifest)["job_id"])
    assert job["state"] == "succeeded"
    assert job["result"] == {"succeeded": 5, "skipped": 0, "conflict": 0, "failed": 0}
    patches = ws.query()["items"]
    assert [patch["external_patch_id"] for patch in patches] == [row["external_patch_id"] for row in rows]
    statuses = ["unbound", "unbound", "invalid", "incomplete", "bound"]
    for patch, status in zip(patches, statuses):
        assert patch["current_pixel_version"] == 1
        assert patch["location_status"] == status
        assert patch["pixel"]["source"] == {"type": "asset", "asset_ref": local.asset_ref}
        np.testing.assert_array_equal(image_array(ws.image(patch["patch_id"])), local.files.asset_a)
        if status != "bound":
            assert patch["current_binding"] is None
            assert patch["location"] is None
            assert patch["context_eligible"] is False
            error(ws.request("GET", f"/patches/{patch['patch_id']}/context", params={
                "binding_id": "an-old-cached-binding", "revision": 1, "pixel_version": 1}),
                409, "missing_coordinates")
        if status in {"invalid", "incomplete"}:
            assert patch["location_issues"]
    bound = patches[-1]
    assert bound["context_eligible"] is True
    assert bound["location"]["slide_ref"] == ref(other_slide)
    assert bound["location"]["geometry_l0"] == location["geometry_l0"]
    assert bound["location"]["patch_to_slide_l0"] == [[2, 0, 4], [0, 2, 5], [0, 0, 1]]
    assert patches[0]["metadata"] == {"existing_label": "accepted"}
    assert ws.export()["original_inputs"] == [manifest]


def test_coordinate_import_reads_expected_png_and_full_context(local):
    ws = local.ws
    row = local.coordinate_row()
    job = ws.import_rows("coordinates", [row])
    assert job["result"] == {"succeeded": 1, "skipped": 0, "conflict": 0, "failed": 0}
    patch = ws.query()["items"][0]
    assert patch["context_eligible"] is True
    assert patch["current_binding"]["revision"] == 1
    assert patch["location"]["pixel_version"] == patch["current_pixel_version"] == 1
    assert patch["pixel"]["source"] == {"type": "slide_region", "slide_ref": local.slide_ref,
                                         "geometry_l0": row["geometry_l0"]}
    assert patch["pixel"]["recipe"]["output_size_px"] == [40, 32]
    expected = local.files.slide[12:44, 20:60]
    np.testing.assert_array_equal(image_array(ws.image(patch["patch_id"]), size=(40, 32)), expected)
    context = ws.json("GET", f"/patches/{patch['patch_id']}/context", params=identity(patch))
    assert context["slide_ref"] == local.slide_ref
    assert context["geometry_l0"] == row["geometry_l0"]
    assert context["patch_to_slide_l0"] == [[1, 0, 20], [0, 1, 12], [0, 0, 1]]
    assert context["dimensions_l0"] == [512, 384]
    image_array(ws.client.get(context["thumbnail_url"]))
    np.testing.assert_array_equal(image_array(ws.client.get(context["region_url"]), size=(40, 32)), expected)


def test_duplicate_manifest_ids_fail_preflight_with_zero_business_writes(local):
    ws = local.ws
    row = local.coordinate_row()
    before = ws.export()
    response = ws.request("POST", "/imports", json=ws.manifest("coordinates", [row, deepcopy(row)]))
    error(response, 422, "duplicate_external_patch_id")
    assert ws.json("GET", "/jobs")["items"] == []
    after = ws.export()
    for field in ("collections", "patches", "pixel_versions", "binding_revisions", "original_inputs"):
        assert after[field] == before[field] == []


def test_manifest_idempotency_row_skip_and_conflict_are_distinct(local):
    ws = local.ws
    rows = [local.coordinate_row("a-coordinate"), local.coordinate_row("b-coordinate")]
    manifest = ws.manifest("coordinates", rows, import_id="fixed-import-id")
    submitted = ws.submit(manifest)
    first = wait_job(ws.client, submitted["job_id"])
    assert first["result"]["succeeded"] == 2
    original_patches = ws.query()["items"]
    # Formatting and object-key ordering do not change the canonical input digest.
    repeated = ws.json("POST", "/imports", content=json.dumps(manifest, indent=3, sort_keys=True),
                       headers={"Content-Type": "application/json"})
    assert repeated["job_id"] == submitted["job_id"]
    changed = deepcopy(manifest)
    changed["items"].reverse()
    error(ws.request("POST", "/imports", json=changed), 409, "import_conflict")
    skipped = ws.import_rows("coordinates", deepcopy(rows), import_id="new-id-same-rows")
    assert skipped["result"] == {"succeeded": 0, "skipped": 2, "conflict": 0, "failed": 0}
    conflicting = deepcopy(rows[0])
    conflicting["metadata"] = {"group": "changed-input"}
    conflict = ws.import_rows("coordinates", [conflicting], import_id="new-id-conflicting-row")
    assert conflict["result"] == {"succeeded": 0, "skipped": 0, "conflict": 1, "failed": 0}
    assert conflict["rows"][0]["status"] == "conflict"
    assert ws.query()["items"] == original_patches
    snapshot = ws.export()
    assert len(snapshot["patches"]) == len(snapshot["pixel_versions"]) == len(snapshot["binding_revisions"]) == 2
    assert len(ws.json("GET", "/jobs")["items"]) == 3


@pytest.mark.parametrize("kind", ["images", "coordinates"])
def test_partial_failure_preserves_qualified_rows_only(local, kind):
    ws = local.ws
    if kind == "images":
        missing = local.files.root / "asset-b.png"
        missing.unlink()
        rows = [local.image_row("a-good"), {"external_patch_id": "b-missing", "asset_ref": ref(local.asset_b)}]
    else:
        rows = [local.coordinate_row("a-good"), local.coordinate_row("b-outside", geometry={
            "x": 500, "y": 20, "width": 40, "height": 32})]
    job = ws.import_rows(kind, rows)
    assert job["state"] == "succeeded"
    assert job["checkpoint"] == job["total"] == 2
    assert job["result"] == {"succeeded": 1, "skipped": 0, "conflict": 0, "failed": 1}
    results = {row["external_patch_id"]: row for row in job["rows"]}
    assert results["a-good"]["status"] == "succeeded"
    assert results[rows[1]["external_patch_id"]]["status"] == "failed"
    assert results[rows[1]["external_patch_id"]]["issues"]
    assert [patch["external_patch_id"] for patch in ws.query()["items"]] == ["a-good"]
    snapshot = ws.export()
    assert len(snapshot["patches"]) == len(snapshot["pixel_versions"]) == 1
    assert len(snapshot["binding_revisions"]) == (1 if kind == "coordinates" else 0)


def test_location_revision_delete_and_rebind_never_change_historical_pixels(local):
    ws = local.ws
    ws.import_rows("coordinates", [local.coordinate_row()])
    patch = ws.query()["items"][0]
    pid, old_pointer = patch["patch_id"], deepcopy(patch["current_binding"])
    original_pixel = deepcopy(patch["pixel"])
    original_bytes = ws.image(pid).content
    corrected = {"slide_ref": local.slide_ref,
                 "geometry_l0": {"x": 140, "y": 90, "width": 40, "height": 32}}
    updated = ws.json("PUT", f"/patches/{pid}/location", json={"expected_binding": old_pointer, **corrected})
    assert updated["current_pixel_version"] == 1
    assert updated["current_binding"] == {"binding_id": old_pointer["binding_id"], "revision": 2}
    assert updated["location"]["geometry_l0"] == corrected["geometry_l0"]
    assert updated["pixel"] == original_pixel
    assert ws.image(pid).content == original_bytes
    for route in ("context", "context/image"):
        error(ws.request("GET", f"/patches/{pid}/{route}", params=identity(patch)), 409, "binding_conflict")
    error(ws.request("PUT", f"/patches/{pid}/location", json={"expected_binding": old_pointer, **corrected}),
          409, "binding_conflict")
    error(ws.request("DELETE", f"/patches/{pid}/location", json={"expected_binding": old_pointer}),
          409, "binding_conflict")
    invalid = ws.request("PUT", f"/patches/{pid}/location", json={
        "expected_binding": updated["current_binding"], "slide_ref": local.slide_ref,
        "geometry_l0": {"x": -1, "y": 90, "width": 40, "height": 32}})
    error(invalid, 400, "invalid_geometry")
    assert ws.patch(pid) == updated
    deleted = ws.json("DELETE", f"/patches/{pid}/location", json={"expected_binding": updated["current_binding"]})
    assert deleted["current_binding"] is None and deleted["location"] is None
    assert deleted["context_eligible"] is False
    assert deleted["pixel"] == original_pixel
    assert ws.image(pid).content == original_bytes
    error(ws.request("GET", f"/patches/{pid}/context/image", params=identity(updated)),
          409, "missing_coordinates")
    rebound = ws.json("PUT", f"/patches/{pid}/location", json={"expected_binding": None, **corrected})
    assert rebound["current_binding"]["revision"] == 1
    assert rebound["current_binding"]["binding_id"] != old_pointer["binding_id"]
    assert rebound["current_pixel_version"] == 1
    assert ws.image(pid).content == original_bytes
    for route in ("context", "context/image"):
        error(ws.request("GET", f"/patches/{pid}/{route}", params=identity(patch)), 409, "binding_conflict")
    context = ws.json("GET", f"/patches/{pid}/context", params=identity(rebound))
    np.testing.assert_array_equal(image_array(ws.client.get(context["region_url"])),
                                  local.files.slide[90:122, 140:180])
    snapshot = ws.export()
    assert len(snapshot["pixel_versions"]) == 1
    assert len(snapshot["binding_revisions"]) == 3
    assert snapshot["pixel_versions"][0] == original_pixel


def test_explicit_new_pixels_clear_location_and_keep_old_recipe_readable(local):
    ws = local.ws
    ws.import_rows("coordinates", [local.coordinate_row()])
    original = ws.query()["items"][0]
    pid = original["patch_id"]
    old_bytes = ws.image(pid).content
    geometry = {"x": 160, "y": 140, "width": 40, "height": 32}
    source = {"type": "slide_region", "slide_ref": local.slide_ref, "geometry_l0": geometry}
    request = {"expected_pixel_version": 1, "source": source, "sampling": {"output_size_px": [40, 32]}}
    second = ws.json("POST", f"/patches/{pid}/pixel-versions", json=request)
    assert second["current_pixel_version"] == 2
    assert second["current_binding"] is None
    assert second["location"] is None and second["context_eligible"] is False
    assert second["pixel"]["source"] == source
    np.testing.assert_array_equal(image_array(ws.image(pid, 2)), local.files.slide[140:172, 160:200])
    assert ws.image(pid, 1).content == old_bytes
    error(ws.request("POST", f"/patches/{pid}/pixel-versions", json=request), 409, "pixel_conflict")
    error(ws.request("GET", f"/patches/{pid}/context", params=identity(original)), 409, "missing_coordinates")
    third = ws.json("POST", f"/patches/{pid}/pixel-versions", json={**request,
        "expected_pixel_version": 2, "location": {"slide_ref": local.slide_ref, "geometry_l0": geometry}})
    assert third["current_pixel_version"] == 3
    assert third["location"]["pixel_version"] == 3
    assert third["context_eligible"] is True
    stale_identity = {**identity(third), "pixel_version": 2}
    error(ws.request("GET", f"/patches/{pid}/context/image", params=stale_identity), 409, "binding_conflict")
    versions = {pixel["pixel_version"]: pixel for pixel in ws.export()["pixel_versions"]}
    assert set(versions) == {1, 2, 3}
    assert versions[1] == original["pixel"]
    assert ws.image(pid, 1).content == old_bytes


@pytest.mark.parametrize("kind", ["asset", "slide"])
def test_changed_source_is_rejected_even_when_pixel_image_is_cached(local, kind):
    ws = local.ws
    if kind == "asset":
        resource, locator = local.asset_a, "asset-a.png"
        row = local.image_row()
        import_kind = "images"
    else:
        locator = "small-slide.png"
        resource = ws.register(local.source["source_id"], "slide", locator)
        row = {**local.coordinate_row(), "slide_ref": ref(resource)}
        import_kind = "coordinates"
    ws.import_rows(import_kind, [row])
    patch = ws.query()["items"][0]
    image_array(ws.image(patch["patch_id"]))
    image_array(ws.image(patch["patch_id"]))  # Prime the exact pixel cache entry.
    path = local.files.root / locator
    before = path.stat()
    changed_pixels = 255 - (local.files.asset_a if kind == "asset" else local.files.slide)
    Image.fromarray(changed_pixels).save(path)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
    detail = error(ws.image(patch["patch_id"]), 409, "resource_changed", retryable=False)
    assert detail["resource_ref"] == ref(resource)
    current = ws.register(resource["source_id"], kind, locator)
    key = "asset_id" if kind == "asset" else "slide_id"
    assert current[key] == resource[key]
    assert current["content_version"] != resource["content_version"]
    assert ws.patch(patch["patch_id"])["current_pixel_version"] == 1
    error(ws.image(patch["patch_id"]), 409, "resource_changed")


def test_local_persistence_restores_history_view_state_and_service_identity(api_factory, input_images):
    with api_factory() as first:
        ws = first.workspace("Persistent contract project")
        source = ws.source(input_images.root)
        slide = ws.register(source["source_id"], "slide", "small-slide.png")
        geometry = {"x": 20, "y": 12, "width": 40, "height": 32}
        job = ws.import_rows("coordinates", [{"external_patch_id": "persistent-coordinate",
            "slide_ref": ref(slide), "geometry_l0": geometry, "sampling": {"output_size_px": [40, 32]}}])
        patch = ws.query()["items"][0]
        updated = ws.json("PUT", f"/patches/{patch['patch_id']}/location", json={
            "expected_binding": patch["current_binding"], "slide_ref": ref(slide),
            "geometry_l0": {**geometry, "x": 60}})
        view = {"viewer_mode": "patch", "selected_patch_id": patch["patch_id"],
                "selected_collection_id": patch["collection_id"], "comparison_ids": [patch["patch_id"]],
                "slide_view": {"slide_ref": ref(slide), "viewport": [0.1, 0.2, 0.3, 0.4]}}
        assert ws.json("PUT", "/view-state", json=view) == view
        snapshot = ws.export()
        image_bytes = ws.image(patch["patch_id"]).content
        health = ok(first.client.get(f"{API}/health"))
        assert health["status"] == "ok"
        assert health["versions"]
        wid, service_id = ws.wid, health["service_id"]
    with api_factory() as reopened:
        assert ok(reopened.client.get(f"{API}/health"))["service_id"] == service_id
        saved = Workspace(reopened.client, wid)
        assert saved.patch(patch["patch_id"]) == updated
        assert saved.json("GET", "/view-state") == view
        assert saved.image(patch["patch_id"]).content == image_bytes
        assert saved.json("GET", "/sources")["items"][0]["connected"] is True
        assert ok(reopened.client.get(f"{API}/jobs/{job['job_id']}"))["state"] == "succeeded"
        restored = saved.export()
        for field in ("collections", "patches", "pixel_versions", "binding_revisions", "original_inputs", "view_state"):
            assert restored[field] == snapshot[field]


def test_only_one_runtime_can_own_a_data_directory(api_factory):
    from patchvis.api.app import create_app
    from patchvis.domain.errors import AppError

    with api_factory() as first:
        service_id = ok(first.client.get(f"{API}/health"))["service_id"]
        with pytest.raises(AppError) as caught:
            with TestClient(create_app(first.settings)):
                pytest.fail("A second API/worker runtime acquired the existing workspace lock")
        assert caught.value.code == "workspace_in_use"
        assert ok(first.client.get(f"{API}/health"))["service_id"] == service_id
    with api_factory() as reopened:
        assert ok(reopened.client.get(f"{API}/health"))["service_id"] == service_id


def test_example_snapshot_restores_an_empty_database_without_resources(api):
    example = json.loads((PROJECT_ROOT / "examples/manifests/project-export.v1.json").read_text(encoding="utf-8"))
    assert ok(api.client.get(f"{API}/workspaces"))["items"] == []
    imported = ok(api.client.post(f"{API}/workspaces/import", json=example))
    assert imported["workspace_id"] != example["workspace"]["workspace_id"]
    assert imported["name"] == "Contract example"
    ws = Workspace(api.client, imported["workspace_id"])
    sources = ws.json("GET", "/sources")["items"]
    assert len(sources) == 2 and all(source["connected"] is False for source in sources)
    assert ws.json("GET", "/jobs")["items"] == []
    assert ws.query()["total"] == 3
    assert ws.json("GET", "/collections")["items"] == [{
        "collection_id": "collection-demo", "name": "Example patches", "patch_count": 3}]
    snapshot = ws.export()
    assert len(snapshot["patches"]) == len(snapshot["pixel_versions"]) == len(snapshot["binding_revisions"]) == 3
    assert_records_preserved(example["patches"], snapshot["patches"], key="patch_id")
    assert_records_preserved(example["resources"], snapshot["resources"], key="relative_locator")
    assert snapshot["pixel_versions"] == example["pixel_versions"]
    assert snapshot["binding_revisions"] == example["binding_revisions"]
    assert snapshot["original_inputs"] == example["original_inputs"]
    assert ws.json("GET", "/view-state") == example["view_state"]
    bound = ws.patch("patch-image-001")
    assert bound["current_binding"] == {"binding_id": "binding-image-001", "revision": 2}
    assert bound["location"]["geometry_l0"]["x"] == 12200
    assert bound["pixel"]["source"]["asset_ref"]["content_version"] == "av-001"
    assert ws.patch("patch-image-002")["context_eligible"] is False
    error(ws.image("patch-image-001"), 503, "resource_unavailable", retryable=True)
    roundtrip = ok(api.client.post(f"{API}/workspaces/import", json=snapshot))
    assert roundtrip["workspace_id"] not in {ws.wid, "workspace-demo"}
    second = Workspace(api.client, roundtrip["workspace_id"])
    second_snapshot = second.export()
    for field in ("collections", "patches", "pixel_versions", "binding_revisions", "original_inputs", "view_state"):
        assert second_snapshot[field] == snapshot[field]
    assert second.query()["total"] == ws.query()["total"] == 3
    assert second.json("GET", "/jobs")["items"] == []


@pytest.mark.parametrize("dangling", ["collection", "pixel", "binding", "resource", "binding_patch"])
def test_snapshot_dangling_references_are_rejected_before_ready(api, dangling):
    snapshot = json.loads((PROJECT_ROOT / "examples/manifests/project-export.v1.json").read_text(encoding="utf-8"))
    if dangling == "collection":
        snapshot["patches"][0]["collection_id"] = "missing-collection"
    elif dangling == "pixel":
        snapshot["patches"][0]["current_pixel_version"] = 999
    elif dangling == "binding":
        snapshot["patches"][0]["current_binding"]["binding_id"] = "missing-binding"
    elif dangling == "resource":
        snapshot["resources"] = [row for row in snapshot["resources"] if row["kind"] != "slide"]
    else:
        snapshot["binding_revisions"][0]["patch_id"] = "missing-patch"
    error(api.client.post(f"{API}/workspaces/import", json=snapshot), 422, "invalid_snapshot")
    assert ok(api.client.get(f"{API}/workspaces"))["items"] == []


def test_snapshot_rebind_same_files_preserves_versions_and_historical_pixels(local, tmp_path):
    ws = local.ws
    ws.import_rows("coordinates", [local.coordinate_row()])
    ws.import_rows("images", [local.image_row()])
    originals = ws.query()["items"]
    images = {patch["patch_id"]: ws.image(patch["patch_id"]).content for patch in originals}
    exported = ws.export()
    assert_no_private_config(exported)
    assert_no_private_config(ws.json("GET", "/sources"))
    assert str(local.files.root) not in json.dumps(exported)
    rebound_root = tmp_path / "restored-inputs"
    shutil.copytree(local.files.root, rebound_root, copy_function=shutil.copy2)
    imported = ok(local.api.client.post(f"{API}/workspaces/import", json=exported))
    restored = Workspace(local.api.client, imported["workspace_id"])
    assert restored.query()["total"] == 2
    assert all(not source["connected"] for source in restored.json("GET", "/sources")["items"])
    for patch in originals:
        error(restored.image(patch["patch_id"]), 503, "resource_unavailable")
    restored.json("PUT", f"/sources/{local.source['source_id']}", json={"root_path": str(rebound_root)})
    for patch in originals:
        current = restored.patch(patch["patch_id"])
        assert current["current_pixel_version"] == patch["current_pixel_version"] == 1
        assert current["pixel"] == patch["pixel"]
        assert current["current_binding"] == patch["current_binding"]
        assert restored.image(patch["patch_id"]).content == images[patch["patch_id"]]
    after = restored.export()
    for field in ("patches", "pixel_versions", "binding_revisions", "original_inputs"):
        assert after[field] == exported[field]


@pytest.mark.parametrize("kind", ["coordinates", "images"])
def test_flat_csv_uses_explicit_refs_and_external_id(local, kind):
    ws = local.ws
    slide = local.slide_ref
    if kind == "coordinates":
        header = ("external_patch_id,slide_source_id,slide_id,slide_content_version,x0,y0,width0,height0,"
                  "output_width_px,output_height_px")
        line = f"csv-coordinate,{slide['source_id']},{slide['slide_id']},{slide['content_version']},20,12,40,32,40,32"
    else:
        asset = local.asset_ref
        header = ("external_patch_id,image_source_id,image_asset_id,image_content_version,slide_source_id,"
                  "slide_id,slide_content_version,x0,y0,width0,height0")
        line = (f"csv-image,{asset['source_id']},{asset['asset_id']},{asset['content_version']},"
                f"{slide['source_id']},{slide['slide_id']},{slide['content_version']},20,12,40,32")
    job = ws.json("POST", "/imports/csv", json={"import_id": f"csv-{kind}", "collection_id": "csv-contract",
                                              "kind": kind, "csv": f"{header}\n{line}\n"})
    final = wait_job(ws.client, job["job_id"])
    assert final["result"] == {"succeeded": 1, "skipped": 0, "conflict": 0, "failed": 0}
    patch = ws.query(collection_id="csv-contract")["items"][0]
    assert patch["external_patch_id"] == ("csv-coordinate" if kind == "coordinates" else "csv-image")
    assert patch["context_eligible"] is True
    assert patch["location"]["slide_ref"] == slide
    expected = local.files.slide[12:44, 20:60] if kind == "coordinates" else local.files.asset_a
    np.testing.assert_array_equal(image_array(ws.image(patch["patch_id"])), expected)
