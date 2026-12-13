"""Open files on the chosen backend without a named workspace or a full scan."""
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess

from conftest import API, error, ok
from test_coordinate_collections import wait, write
from test_directory_workspaces import create, wait_scan

INPUTS = f"{API}/filesystem/inputs"
OPEN = f"{API}/workspaces/open"
PICK = f"{API}/filesystem/pick"


def files(wsi, *h5):
    return {"wsi": str(wsi), "h5": list(map(str, h5))}


def test_capabilities_and_authenticated_input_browser(api_factory, input_images, tmp_path):
    root = input_images.root
    (root / ".hidden.svs").touch()
    (root / "patchvis.json").touch()
    (root / "group").mkdir()
    (root / "A.HDF5").touch()
    with api_factory(allowed_roots=(root,), api_token="token") as api:
        client = api.client
        error(client.get(INPUTS), 401)
        error(client.post(OPEN, json=files(root / "slide.tif")), 401)
        error(client.post(PICK, json={"kind": "files"}), 401)
        client.headers["Authorization"] = "Bearer token"
        caps = ok(client.get(f"{API}/service"))["capabilities"]
        assert caps["direct_open"] is True and caps["native_picker"] is False
        roots = ok(client.get(INPUTS))
        assert roots == {"roots": [{"name": root.name, "path": str(root)}], "path": None, "parent": None,
                         "directories": [], "files": []}
        listing = ok(client.get(INPUTS, params={"path": str(root)}))
        assert listing["directories"] == [{"name": "group", "path": str(root / "group")}]
        assert listing["files"] == [
            {"name": "A.HDF5", "path": str(root / "A.HDF5"), "kind": "h5"},
            {"name": "slide.tif", "path": str(root / "slide.tif"), "kind": "slide"}]
        assert "files" not in ok(client.get(f"{API}/filesystem/directories", params={"path": str(root)}))
        for blocked in (tmp_path, api.settings.data_dir):
            error(client.get(INPUTS, params={"path": str(blocked)}), 403, "root_not_allowed")
        error(client.get(INPUTS, params={"path": str(root / "group" / "..")}), 422)
        error(client.post(PICK, json={"kind": "directory"}), 403)


def test_file_open_no_discovery_reuses_concurrently_then_directory_scans(api, input_images):
    root = input_images.root
    (root / "broken.tif").touch()
    client = api.client
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: ok(client.post(OPEN, json=files(root / "slide.tif"))), range(6)))
    assert all(result == results[0] for result in results)
    workspace = results[0]["workspace"]
    assert ok(client.get(f"{API}/workspaces"))["items"] == [workspace]
    assert workspace["name"] == root.name and workspace["directory"] == str(root)
    assert results[0] == {"workspace": workspace, "wsi": "slide.tif", "h5": []}
    wid = workspace["workspace_id"]
    base = f"{API}/workspaces/{wid}"
    assert ok(client.get(base + "/discovery"))["state"] == "idle"
    sources = base + "/sources/workspace-directory/resources"
    assert ok(client.get(sources))["items"] == []
    resource = ok(client.post(sources, json={"kind": "slide", "relative_locator": results[0]["wsi"]}))
    assert resource["metadata"]["dimensions_l0"] == [512, 384]
    directory = ok(client.post(OPEN, json={"directory": str(root) + os.sep}))
    assert directory == {"workspace": workspace, "wsi": None, "h5": []}
    assert wait_scan(api, wid)["processed"] == 2


def test_explicit_files_in_sibling_directories_reuse_named_workspace_and_drafts(api, input_images):
    root = input_images.root
    folder = root / "slides"
    folder.mkdir()
    slide = folder / "selected.tif"
    (root / "slide.tif").rename(slide)
    coordinates = [write(root / "coords" / name) for name in ("b.h5", "a.h5")]
    previous = create(api, root, name="Earlier work")["workspace"]
    wid = previous["workspace_id"]
    scan = wait_scan(api, wid)
    result = ok(api.client.post(OPEN, json=files(slide, *coordinates)))
    assert result == {"workspace": previous, "wsi": "slides/selected.tif", "h5": ["coords/b.h5", "coords/a.h5"]}
    assert wait_scan(api, wid) == scan
    endpoint = f"{API}/workspaces/{wid}/coordinate-collections/open"
    body = {k: result[k] for k in ("wsi", "h5")}
    operation = wait(api.client, ok(api.client.post(endpoint, json=body)))
    assert operation["state"] == "completed" and not operation["result"]["errors"]
    assert len(operation["result"]["collections"]) == 2


def test_bad_or_revoked_inputs_do_not_create_workspaces(api_factory, input_images, tmp_path):
    root = input_images.root
    slide = root / "slide.tif"
    h5 = write(root / "slide.h5")
    other = write(tmp_path / "other" / "private.h5")
    with api_factory(allowed_roots=(root, other.parent), admin_token="admin") as api:
        for invalid in ({}, {"directory": str(root), "h5": []}, {"directory": None, **files(slide)},
                        {"wsi": str(slide)}, {"wsi": str(slide), "h5": None}, {"directory": 0},
                        {"directory": "."}, {"directory": str(root / ".." / root.name)},
                        files(slide, h5, h5), files(slide, slide), files(root / "asset-a.png"),
                        files("slide.tif"), files(slide, "slide.h5"), files(str(slide) + "\x00")):
            error(api.client.post(OPEN, json=invalid), 422)
        for forbidden in (files(slide, other), files(tmp_path / "outside.svs"), {"directory": str(api.settings.data_dir)}):
            error(api.client.post(OPEN, json=forbidden), 403, "root_not_allowed")
        error(api.client.post(OPEN, json=files(slide, root / "missing.h5")), 404)
        ok(api.client.put(f"{API}/admin/filesystem/allowed-roots", headers={"Authorization": "Bearer admin"},
                          json={"roots": [], "expected_revision": 0}))
        error(api.client.post(OPEN, json=files(slide, h5)), 403, "root_not_allowed")
        error(api.client.get(INPUTS, params={"path": str(root)}), 403)
        assert ok(api.client.get(f"{API}/workspaces"))["items"] == []


def test_linked_inputs_cannot_escape_the_grant(api_factory, input_images, tmp_path):
    root = tmp_path / "restricted"
    root.mkdir()
    child = root / "link"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(child), str(input_images.root)], check=True, capture_output=True)
    else:
        child.symlink_to(input_images.root, target_is_directory=True)
        (root / "link.tif").symlink_to(input_images.root / "slide.tif")
    try:
        with api_factory(allowed_roots=(root,)) as api:
            listing = ok(api.client.get(INPUTS, params={"path": str(root)}))
            assert listing["files"] == listing["directories"] == []
            error(api.client.post(OPEN, json=files(child / "slide.tif")), 403)
            error(api.client.post(OPEN, json={"directory": str(child)}), 403)
            if os.name != "nt":
                error(api.client.post(OPEN, json=files(root / "link.tif")), 403)
    finally:
        if os.name == "nt":
            # A temporary junction must not outlive its target in pytest's tree.
            child.rmdir()
