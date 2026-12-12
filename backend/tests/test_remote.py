"""Two-service resource gateway acceptance, without real sockets or shared business state."""
from dataclasses import dataclass, field
import os
import xml.etree.ElementTree as ET

import httpx
import numpy as np
from PIL import Image
import pytest

from conftest import API, Workspace, assert_no_private_config, error, image_array, ok, ref


TOKEN = "remote-provider-contract-token"
ENDPOINT = "https://provider.patchvis.test"


@dataclass
class RemotePair:
    provider: object
    owner: object
    provider_ws: Workspace
    ws: Workspace
    files: object
    slide: dict
    asset: dict
    provider_patch: dict
    calls: list = field(default_factory=list)
    control: dict = field(default_factory=lambda: {"offline": False, "identity": None})

    def connect(self, *, source_id="remote-inputs", endpoint=ENDPOINT, token=TOKEN):
        source = self.ws.json("POST", "/sources", json={"source_id": source_id,
            "name": "Remote provider", "kind": "patchvis", "endpoint": endpoint, "token": token})
        items = self.ws.json("GET", f"/sources/{source_id}/resources")["items"]
        return source, {item["kind"]: item for item in items}

    def assert_read_only_calls(self):
        assert self.calls
        for call in self.calls:
            path, method = call["path"], call["method"]
            assert path == f"{API}/resources" or path.startswith(f"{API}/resources/")
            assert method == "GET" or (method == "POST" and path.endswith("/region"))
            assert call["authorization"] == f"Bearer {TOKEN}"


@pytest.fixture
def remote(api_factory, input_images, tmp_path):
    with api_factory(data_dir=tmp_path / "provider-state", api_token=TOKEN) as provider:
        # The configured provider token also protects its ordinary workspace API.
        provider.client.headers["Authorization"] = f"Bearer {TOKEN}"
        provider_ws = provider.workspace("Provider-owned business metadata")
        source = provider_ws.source(input_images.root)
        slide = provider_ws.register(source["source_id"], "slide", "slide.tif")
        asset = provider_ws.register(source["source_id"], "asset", "asset-a.png")
        job = provider_ws.import_rows("images", [{"external_patch_id": "provider-own-patch", "asset_ref": ref(asset),
            "metadata": {"existing_label": "provider-original"}, "location": {"slide_ref": ref(slide),
            "geometry_l0": {"x": 20, "y": 12, "width": 40, "height": 32}}}])
        assert job["result"]["succeeded"] == 1
        provider_patch = provider_ws.query()["items"][0]
        with api_factory(data_dir=tmp_path / "owner-state") as owner:
            pair = RemotePair(provider, owner, provider_ws, owner.workspace("Gateway workspace"),
                              input_images, slide, asset, provider_patch)

            def handler(request):
                path = request.url.path
                pair.calls.append({"path": path, "method": request.method, "host": request.url.host,
                                   "authorization": request.headers.get("authorization")})
                # Requests forwarded to a source must never target project/business endpoints.
                assert path == f"{API}/resources" or path.startswith(f"{API}/resources/")
                assert request.method == "GET" or (request.method == "POST" and path.endswith("/region"))
                if pair.control["offline"]:
                    raise httpx.ConnectError("Simulated provider disconnect", request=request)
                if pair.control["identity"] and path == f"{API}/resources/service":
                    return httpx.Response(200, json={"service_id": pair.control["identity"]}, request=request)
                headers = {"Authorization": request.headers.get("authorization", "")}
                if request.headers.get("content-type"):
                    headers["Content-Type"] = request.headers["content-type"]
                response = provider.client.request(request.method, path, params=request.url.params,
                                                   content=request.content, headers=headers)
                return httpx.Response(response.status_code, content=response.content,
                                      headers=dict(response.headers), request=request)

            owner.runtime.resources.http.close()
            owner.runtime.resources.http = httpx.Client(transport=httpx.MockTransport(handler))
            yield pair


def business(snapshot):
    return {field: snapshot[field] for field in ("collections", "patches", "pixel_versions",
                                                "binding_revisions", "original_inputs", "view_state")}


def test_remote_import_uses_owner_ids_and_never_writes_provider_business_state(remote):
    baseline = business(remote.provider_ws.export())
    source, resources = remote.connect()
    assert source["provider_service_id"] == ok(remote.provider.client.get(f"{API}/resources/service"))["service_id"]
    slide_ref, asset_ref = ref(resources["slide"]), ref(resources["asset"])
    assert asset_ref["source_id"] == slide_ref["source_id"] == "remote-inputs"
    assert asset_ref["asset_id"] == remote.asset["asset_id"]
    image_job = remote.ws.import_rows("images", [{"external_patch_id": "provider-own-patch", "asset_ref": asset_ref,
        "location": {"slide_ref": slide_ref, "geometry_l0": {"x": 20, "y": 12, "width": 40, "height": 32}}}])
    coordinate_job = remote.ws.import_rows("coordinates", [{"external_patch_id": "remote-coordinate",
        "slide_ref": slide_ref, "geometry_l0": {"x": 20, "y": 12, "width": 40, "height": 32},
        "sampling": {"output_size_px": [40, 32]}}])
    assert image_job["result"]["succeeded"] == coordinate_job["result"]["succeeded"] == 1
    patches = {patch["external_patch_id"]: patch for patch in remote.ws.query()["items"]}
    image_patch = patches["provider-own-patch"]
    assert image_patch["patch_id"] != remote.provider_patch["patch_id"]
    assert image_patch["pixel"]["source"] == {"type": "asset", "asset_ref": asset_ref}
    np.testing.assert_array_equal(image_array(remote.ws.image(image_patch["patch_id"])), remote.files.asset_a)
    coordinate = patches["remote-coordinate"]
    np.testing.assert_array_equal(image_array(remote.ws.image(coordinate["patch_id"])),
                                  remote.files.slide[12:44, 20:60])
    # Editing a linked location belongs entirely to the owning workspace.
    remote.ws.json("PUT", f"/patches/{image_patch['patch_id']}/location", json={
        "expected_binding": image_patch["current_binding"], "slide_ref": slide_ref,
        "geometry_l0": {"x": 100, "y": 70, "width": 40, "height": 32}})
    assert remote.provider_ws.query()["total"] == 1
    assert remote.provider_ws.patch(remote.provider_patch["patch_id"]) == remote.provider_patch
    assert business(remote.provider_ws.export()) == baseline
    remote.assert_read_only_calls()
    assert any(call["method"] == "POST" and call["path"].endswith("/region") for call in remote.calls)
    assert any(call["path"].endswith("/image") for call in remote.calls)


def test_provider_and_gateway_reject_invalid_bearer_auth_without_writes(remote):
    provider_path = f"{API}/resources/service"
    # An empty explicit header replaces the fixture client's default bearer header.
    for token in ("", "Bearer wrong-token"):
        error(remote.provider.client.get(provider_path, headers={"Authorization": token}),
              401, "authentication_required", retryable=False)
        error(remote.provider.client.get(f"{API}/workspaces", headers={"Authorization": token}),
              401, "authentication_required")
    assert ok(remote.provider.client.get(provider_path))["service_id"]
    error(remote.ws.request("POST", "/sources", json={"name": "Bad authentication", "kind": "patchvis",
        "endpoint": ENDPOINT, "token": "wrong-token"}), 401, "authentication_required")
    assert remote.ws.json("GET", "/sources")["items"] == []
    assert remote.ws.query()["total"] == 0
    assert remote.provider_ws.query()["total"] == 1


def test_gateway_preserves_standard_full_slide_dzi_relative_tile_routes(remote):
    baseline = business(remote.provider_ws.export())
    source, resources = remote.connect()
    slide = resources["slide"]
    prefix = (f"/sources/{source['source_id']}/slides/{slide['slide_id']}"
              f"/versions/{slide['content_version']}")
    metadata = remote.ws.json("GET", f"/sources/{source['source_id']}/slides/{slide['slide_id']}")
    assert metadata["metadata"]["dimensions_l0"] == [512, 384]
    image_array(remote.ws.request("GET", prefix + "/thumbnail"))
    dzi_url = prefix + "/zoom.dzi"
    response = remote.ws.request("GET", dzi_url)
    assert response.status_code == 200, response.text
    xml = ET.fromstring(response.content)
    assert xml.attrib == {"TileSize": "254", "Overlap": "1", "Format": "jpeg"}
    size = next(element for element in xml if element.tag.endswith("Size"))
    assert size.attrib == {"Width": "512", "Height": "384"}
    # Derive the sibling path from the descriptor, as a standard DZI client does.
    tiles = dzi_url.removesuffix(".dzi") + "_files"
    image_array(remote.ws.request("GET", tiles + "/9/0_0.jpeg"), format="JPEG", size=(255, 255))
    image_array(remote.ws.request("GET", tiles + "/9/1_1.jpeg"), format="JPEG", size=(256, 131))
    region = remote.ws.request("POST", "/regions", json={"slide_ref": ref(slide),
        "geometry_l0": {"x": 20, "y": 12, "width": 40, "height": 32},
        "sampling": {"output_size_px": [40, 32]}})
    np.testing.assert_array_equal(image_array(region), remote.files.slide[12:44, 20:60])
    assert remote.ws.query()["total"] == 0
    assert remote.ws.json("GET", "/collections")["items"] == []
    assert business(remote.provider_ws.export()) == baseline
    version_path = f"{API}/resources/{remote.slide['slide_id']}/versions/{remote.slide['content_version']}"
    assert any(call["path"] == version_path + "/zoom.dzi" for call in remote.calls)
    assert any(call["path"] == version_path + "/zoom_files/9/1_1.jpeg" for call in remote.calls)
    remote.assert_read_only_calls()


def test_cached_remote_pixels_fail_offline_then_reconnect_without_new_versions(remote):
    source, resources = remote.connect()
    remote.ws.import_rows("images", [{"external_patch_id": "remote-image", "asset_ref": ref(resources["asset"])}])
    patch = remote.ws.query()["items"][0]
    before = remote.ws.image(patch["patch_id"])
    image_array(before)
    remote.control["offline"] = True
    try:
        error(remote.ws.image(patch["patch_id"]), 503, "resource_unavailable", retryable=True)
        error(remote.ws.request("GET", f"/sources/{source['source_id']}/resources"),
              503, "resource_unavailable", retryable=True)
        assert remote.ws.patch(patch["patch_id"])["pixel"] == patch["pixel"]
        assert remote.ws.query()["total"] == 1
        assert len(remote.ws.export()["resources"]) == 2
    finally:
        remote.control["offline"] = False
    rebound = remote.ws.json("PUT", f"/sources/{source['source_id']}", json={
        "endpoint": "https://provider-relocated.patchvis.test", "token": TOKEN})
    assert rebound["provider_service_id"] == source["provider_service_id"]
    assert remote.ws.image(patch["patch_id"]).content == before.content
    assert remote.ws.patch(patch["patch_id"])["current_pixel_version"] == 1
    assert any(call["host"] == "provider-relocated.patchvis.test" for call in remote.calls)
    remote.assert_read_only_calls()


def test_source_rebind_rejects_a_different_provider_identity(remote):
    source, resources = remote.connect()
    expected_service = source["provider_service_id"]
    assert ok(remote.provider.client.get(f"{API}/health"))["service_id"] == expected_service
    remote.control["identity"] = "a-different-persistent-service-id"
    try:
        error(remote.ws.request("PUT", f"/sources/{source['source_id']}", json={
            "endpoint": "https://different-provider.patchvis.test", "token": TOKEN}),
            409, "provider_changed", retryable=False)
    finally:
        remote.control["identity"] = None
    persisted = remote.ws.json("GET", "/sources")["items"][0]
    assert persisted == source
    assert remote.ws.json("GET", f"/sources/{source['source_id']}/resources")["items"]
    assert remote.calls[-1]["host"] == "provider.patchvis.test"
    assert ref(resources["slide"])["content_version"] == remote.slide["content_version"]
    remote.assert_read_only_calls()


def test_remote_fingerprint_change_rejects_cached_old_pixels_until_explicit_refresh(remote):
    baseline = business(remote.provider_ws.export())
    source, resources = remote.connect()
    remote.ws.import_rows("images", [{"external_patch_id": "versioned-remote-image", "asset_ref": ref(resources["asset"])}])
    patch = remote.ws.query()["items"][0]
    image_array(remote.ws.image(patch["patch_id"]))
    path = remote.files.root / "asset-a.png"
    stat = path.stat()
    changed = 255 - remote.files.asset_a
    Image.fromarray(changed).save(path)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    error(remote.ws.image(patch["patch_id"]), 409, "resource_changed", retryable=False)
    assert remote.ws.patch(patch["patch_id"])["pixel"] == patch["pixel"]
    refreshed = remote.provider_ws.register(remote.asset["source_id"], "asset", "asset-a.png")
    assert refreshed["asset_id"] == remote.asset["asset_id"]
    assert refreshed["content_version"] != remote.asset["content_version"]
    discovered = remote.ws.json("GET", f"/sources/{source['source_id']}/resources")["items"]
    new_asset = next(item for item in discovered if item["kind"] == "asset")
    assert new_asset["content_version"] == refreshed["content_version"]
    assert remote.ws.patch(patch["patch_id"])["current_pixel_version"] == 1
    updated = remote.ws.json("POST", f"/patches/{patch['patch_id']}/pixel-versions", json={
        "expected_pixel_version": 1, "source": {"type": "asset", "asset_ref": ref(new_asset)}})
    assert updated["current_pixel_version"] == 2
    assert updated["current_binding"] is None
    np.testing.assert_array_equal(image_array(remote.ws.image(patch["patch_id"], 2)), changed)
    error(remote.ws.image(patch["patch_id"], 1), 409, "resource_changed")
    assert business(remote.provider_ws.export()) == baseline
    remote.assert_read_only_calls()


def test_remote_snapshot_omits_credentials_and_rebinds_retained_metadata(remote):
    source, resources = remote.connect()
    remote.ws.import_rows("images", [{"external_patch_id": "portable-remote", "asset_ref": ref(resources["asset"])}])
    patch = remote.ws.query()["items"][0]
    before = remote.ws.image(patch["patch_id"]).content
    snapshot = remote.ws.export()
    assert_no_private_config(snapshot)
    assert_no_private_config(remote.ws.json("GET", "/sources"))
    assert TOKEN not in str(snapshot)
    assert str(remote.files.root) not in str(snapshot)
    imported = ok(remote.owner.client.post(f"{API}/workspaces/import", json=snapshot))
    restored = Workspace(remote.owner.client, imported["workspace_id"])
    retained = restored.json("GET", "/sources")["items"][0]
    assert retained["provider_service_id"] == source["provider_service_id"]
    assert retained["connected"] is False
    assert restored.patch(patch["patch_id"])["pixel"] == patch["pixel"]
    error(restored.image(patch["patch_id"]), 503, "resource_unavailable")
    restored.json("PUT", f"/sources/{source['source_id']}", json={"endpoint": ENDPOINT, "token": TOKEN})
    assert restored.image(patch["patch_id"]).content == before
    assert restored.patch(patch["patch_id"])["current_pixel_version"] == 1
    remote.assert_read_only_calls()
