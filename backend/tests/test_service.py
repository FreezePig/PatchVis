"""Service-facing intake, access boundaries, caches and isolated admission paths."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import threading
import time

from PIL import Image
import pytest

from conftest import API, error, image_array, ok, ref
from patchvis.domain.errors import AppError
from patchvis.infrastructure.database import Database


def test_managed_upload_is_reopenable_and_snapshot_excludes_root(api, tmp_path):
    ws = api.workspace("Uploaded input")
    image = BytesIO()
    Image.new("RGBA", (64, 32), (100, 20, 120, 128)).save(image, "PNG")
    resource = ok(ws.request("POST", "/uploads?kind=asset", files={"file": ("a.png", image.getvalue(), "image/png")}))
    assert resource["metadata"]["pixel_size_px"] == [64, 32]
    job = ws.import_rows("images", [{"external_patch_id": "uploaded", "asset_ref": ref(resource)}])
    assert job["result"]["succeeded"] == 1
    patch = ws.query()["items"][0]
    image_array(ws.image(patch["patch_id"]), size=(64, 32))
    snapshot = ws.export()
    assert all("root_path" not in source and "config" not in source for source in snapshot["sources"])
    assert str(api.settings.data_dir) not in str(snapshot["sources"])
    assert list((api.settings.data_dir / "uploads" / ws.wid).glob("*.png"))


def test_upload_rejects_corrupt_and_over_limit_files_without_partial_file(api_factory):
    with api_factory(upload_bytes=16) as api:
        ws = api.workspace()
        error(ws.request("POST", "/uploads", files={"file": ("bad.png", b"x" * 17, "image/png")}), 413, "upload_too_large")
        assert not list((api.settings.data_dir / "uploads" / ws.wid).iterdir())
        response = ws.request("POST", "/uploads", files={"file": ("bad.png", b"notpng", "image/png")})
        assert 400 <= response.status_code < 500, response.text
        assert not list((api.settings.data_dir / "uploads" / ws.wid).iterdir())


def test_source_discovery_reports_corrupt_inputs_and_never_guesses_locations(api, input_images):
    ws = api.workspace()
    sid = ws.source(input_images.root)["source_id"]
    (input_images.root / "broken.png").write_bytes(b"not an image")
    discovered = ws.json("POST", f"/sources/{sid}/discover")
    assert len(discovered["items"]) == 4
    assert any(row["relative_locator"] == "broken.png" for row in discovered["errors"])
    assert ws.query()["total"] == 0
    again = ws.json("POST", f"/sources/{sid}/discover")
    assert {r.get("asset_id", r.get("slide_id")) for r in again["items"]} == {
        r.get("asset_id", r.get("slide_id")) for r in discovered["items"]}


def test_source_root_boundary_and_locator_traversal(api, input_images, tmp_path):
    ws = api.workspace()
    sid = ws.source(input_images.root)["source_id"]
    error(ws.request("POST", f"/sources/{sid}/resources", json={"kind": "asset", "relative_locator": "../escape.png"}), 403, "invalid_locator")
    error(ws.request("POST", "/sources", json={"kind": "filesystem", "root_path": str(tmp_path.parent), "name": "outside"}), 403, "root_not_allowed")


def test_session_auth_covers_image_routes_and_provider_requires_bearer(api_factory):
    with api_factory(api_token="private-service-token") as api:
        assert api.client.get(f"{API}/health").status_code == 200
        error(api.client.get(f"{API}/workspaces"), 401, "authentication_required")
        error(api.client.post(f"{API}/session", json={"token": "wrong"}), 401, "authentication_required")
        response = api.client.post(f"{API}/session", json={"token": "private-service-token"})
        assert response.status_code == 200
        assert "HttpOnly" in response.headers["set-cookie"]
        assert api.client.get(f"{API}/workspaces").status_code == 200
        error(api.client.get(f"{API}/resources/service"), 401, "authentication_required")
        assert api.client.get(f"{API}/resources/service", headers={"Authorization": "Bearer private-service-token"}).status_code == 200


@pytest.mark.parametrize("include_native", [None, False, True])
def test_cache_clear_preserves_business_versions(local, include_native):
    job = local.ws.import_rows("coordinates", [local.coordinate_row()])
    assert job["result"]["succeeded"] == 1
    patch = local.ws.query()["items"][0]
    before = local.ws.image(patch["patch_id"]).content
    patch_before = local.ws.patch(patch["patch_id"])
    runtime = local.api.runtime
    reader, native = runtime.reader, runtime.reader._native_cache
    handles = tuple(reader._handles.values())
    # Encoded bytes are published before the optional background disk write.
    assert runtime.cache._memory_size > 0
    params = {} if include_native is None else {"include_native": str(include_native).lower()}
    expected = {"cleared": True, "native_cleared": True} if include_native else {"cleared": True}
    assert ok(local.api.client.delete(f"{API}/cache", params=params)) == expected
    assert not list(runtime.cache.directory.iterdir())
    assert not runtime.cache._etags and not runtime.cache._memory
    assert runtime.reader is runtime.resources.reader is reader and not reader._closed
    if include_native:
        assert not reader._handles
        if native is not None:
            assert reader._native_cache is not native
    else:
        assert reader._native_cache is native and tuple(reader._handles.values()) == handles
    assert local.ws.patch(patch["patch_id"]) == patch_before
    assert local.ws.image(patch["patch_id"]).content == before


def test_api_read_queue_saturation_keeps_health_responsive(local, monkeypatch):
    started, release = threading.Event(), threading.Event()
    lock, calls = threading.Lock(), []
    slots = local.api.runtime.executor.slots
    capacity = slots + local.api.runtime.executor.waiting
    def blocked(*args, **kwargs):
        with lock:
            calls.append(1)
            if len(calls) == slots:
                started.set()
        assert release.wait(10)
        return b"test-image"
    monkeypatch.setattr(local.api.runtime.resources, "_read_image", blocked)
    # Saturate with distinct render identities. Identical requests intentionally
    # share ONE producer now and must not fill native execution capacity.
    def body(index):
        return {"slide_ref": local.slide_ref,
                "geometry_l0": {"x": index, "y": 0, "width": 32, "height": 32},
                "sampling": {"output_size_px": [16, 16]}}
    endpoint = local.ws.base + "/regions"
    with ThreadPoolExecutor(max_workers=capacity + 1) as pool:
        futures = [pool.submit(local.api.client.post, endpoint, json=body(index)) for index in range(capacity)]
        try:
            assert started.wait(5)
            deadline = time.monotonic() + 5
            while local.api.runtime.executor._admitted < capacity and time.monotonic() < deadline:
                time.sleep(.01)
            assert local.api.runtime.executor._admitted == capacity
            response = local.api.client.post(endpoint, json=body(capacity))
            error(response, 429, "busy_retryable", retryable=True)
            assert local.api.client.get(f"{API}/health").status_code == 200
        finally:
            release.set()
        assert all(f.result(timeout=5).status_code == 200 for f in futures)


def test_database_busy_retries_complete_transactions_and_reports_retryable(tmp_path, monkeypatch):
    database = Database(tmp_path / "busy.sqlite3")
    original = database.connect
    calls = []
    def quick_connection():
        connection = original()
        connection.execute("PRAGMA busy_timeout=1")
        calls.append(connection)
        return connection
    monkeypatch.setattr(database, "connect", quick_connection)
    holder = original()
    holder.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(AppError) as exc:
            database.write(lambda db: db.execute("INSERT INTO settings VALUES ('not-committed','x')"))
        assert exc.value.code == "busy_retryable" and exc.value.retryable
        assert len(calls) == 3
    finally:
        holder.rollback()
        holder.close()
    assert database.read(lambda db: db.execute("SELECT COUNT(*) FROM settings").fetchone()[0]) == 0
    database.write(lambda db: db.execute("INSERT INTO settings VALUES ('committed','x')"))
    assert database.read(lambda db: db.execute("SELECT COUNT(*) FROM settings").fetchone()[0]) == 1
