"""Directory grants: admin authority, persistence, revocation, and lost updates."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
from types import SimpleNamespace
import sys

import pytest

from conftest import API, error, ok
from patchvis.config import Settings
from patchvis.domain.errors import AppError

PUBLIC = f"{API}/filesystem/allowed-roots"
ADMIN = f"{API}/admin/filesystem/allowed-roots"
ADMIN_TOKEN = "test-directory-admin"
AUTH = {"Authorization": f"Bearer {ADMIN_TOKEN}"}


def update(api, roots, revision=0, headers=AUTH):
    return api.client.put(ADMIN, headers=headers,
                          json={"roots": [str(p) for p in roots], "expected_revision": revision})


def test_read_roots_obeys_service_auth_and_management_is_disabled_by_default(api_factory, tmp_path):
    allowed, state = tmp_path / "inputs", tmp_path / "state"
    allowed.mkdir()
    with api_factory(data_dir=state, allowed_roots=(allowed,), api_token="viewer", admin_token=None) as api:
        error(api.client.get(PUBLIC), 401, "authentication_required")
        ok(api.client.post(f"{API}/session", json={"token": "viewer"}))
        response = api.client.get(PUBLIC)
        assert response.headers["cache-control"] == "no-store"
        assert ok(response) == {"roots": [str(allowed)], "revision": 0,
                                "source": "startup", "management_enabled": False}
        error(update(api, [tmp_path]), 403, "admin_not_configured")
        assert str(state) not in api.client.get(PUBLIC).json()["roots"]


@pytest.mark.parametrize("api_token", [None, "viewer"])
def test_only_explicit_admin_bearer_can_manage_roots(api_factory, tmp_path, api_token):
    with api_factory(api_token=api_token, admin_token=ADMIN_TOKEN) as api:
        if api_token:
            ok(api.client.post(f"{API}/session", json={"token": api_token}))
        for headers in ({}, {"Authorization": "Bearer viewer"}, {"Authorization": "Bearer wrong"}):
            error(update(api, [tmp_path], headers=headers), 401, "admin_authentication_required")
            error(api.client.get(ADMIN, headers=headers), 401, "admin_authentication_required")
        before = ok(api.client.get(ADMIN, headers=AUTH))
        assert before["revision"] == 0 and before["management_enabled"]
        assert ok(update(api, [tmp_path]))["revision"] == 1
        assert ADMIN_TOKEN not in api.client.get(ADMIN, headers=AUTH).text
        spec = api.app.openapi()
        assert spec["paths"][ADMIN]["put"]["security"] == [{"PatchVisAdmin": []}]
        assert spec["components"]["securitySchemes"]["PatchVisAdmin"]["scheme"] == "bearer"


def test_admin_token_must_differ_from_service_token(tmp_path):
    with pytest.raises(ValueError, match="must differ"):
        Settings(data_dir=tmp_path, api_token="same", admin_token="same")


def test_update_is_canonical_immediate_durable_and_saved_roots_override_startup(api_factory, tmp_path):
    first, second, third = (tmp_path / name for name in ("first", "second", "third"))
    for path in (first, second, third):
        path.mkdir()
    state = tmp_path / "state"
    with api_factory(data_dir=state, allowed_roots=(first,), admin_token=ADMIN_TOKEN) as api:
        error(api.client.get(f"{API}/filesystem/directories", params={"path": str(second)}), 403, "root_not_allowed")
        result = ok(update(api, [first, second / ".", second]))
        assert result == {"roots": [str(first), str(second)], "revision": 1,
                          "source": "saved", "management_enabled": True}
        listing = ok(api.client.get(f"{API}/filesystem/directories"))
        assert {r["path"] for r in listing["roots"]} == {str(first), str(second)}
        assert ok(api.client.get(f"{API}/filesystem/directories", params={"path": str(second)}))["path"] == str(second)
        created = ok(api.client.post(f"{API}/workspaces/from-directory",
                                    json={"name": "Newly granted", "directory": str(second)}))
        assert created["workspace"]["directory"] == str(second)
    with api_factory(data_dir=state, allowed_roots=(third,), admin_token=ADMIN_TOKEN) as api:
        assert ok(api.client.get(ADMIN, headers=AUTH))["roots"] == [str(first), str(second)]
        error(api.client.get(f"{API}/filesystem/directories", params={"path": str(third)}), 403, "root_not_allowed")
        assert ok(update(api, [], revision=1))["revision"] == 2
    with api_factory(data_dir=state, allowed_roots=(third,), admin_token=ADMIN_TOKEN) as api:
        assert ok(api.client.get(ADMIN, headers=AUTH))["roots"] == []
        assert ok(api.client.get(f"{API}/filesystem/directories"))["roots"] == []


def test_revoking_root_blocks_warm_images_and_304_without_deleting_resources(api_factory, input_images):
    root = input_images.root
    with api_factory(allowed_roots=(root,), admin_token=ADMIN_TOKEN) as api:
        ws = api.workspace()
        source = ws.source(root)
        record = ws.register(source["source_id"], "slide", "slide.tif")
        route = (f"/sources/{source['source_id']}/slides/{record['slide_id']}"
                 f"/versions/{record['content_version']}/zoom_files/9/0_0.jpeg")
        image = ws.request("GET", route)
        assert image.status_code == 200 and image.headers["etag"]
        assert api.runtime.cache._memory
        ok(update(api, []))
        error(ws.request("GET", route, headers={"If-None-Match": image.headers["etag"]}), 403, "root_not_allowed")
        error(api.client.post(f"{API}/workspaces/from-directory", json={"name": "revoked", "directory": str(root)}),
              403, "root_not_allowed")
        assert ws.json("GET", f"/sources/{source['source_id']}/resources")["items"] == [record]
        assert (root / "slide.tif").is_file()
        error(api.client.get(f"{API}/filesystem/directories", params={"path": str(api.settings.data_dir)}),
              403, "root_not_allowed")
        ok(update(api, [root], revision=1))
        assert ws.request("GET", route, headers={"If-None-Match": image.headers["etag"]}).status_code == 304


def test_invalid_updates_are_atomic_and_revision_is_strict(api_factory, tmp_path):
    missing, regular = tmp_path / "missing", tmp_path / "file.txt"
    regular.write_text("not a directory")
    with api_factory(admin_token=ADMIN_TOKEN) as api:
        for roots, status, code in ((["relative"], 422, "invalid_input"), ([str(missing)], 404, "resource_unavailable"),
                                    ([str(regular)], 422, "invalid_directory"), ([" "], 422, "invalid_input")):
            error(api.client.put(ADMIN, headers=AUTH, json={"roots": roots, "expected_revision": 0}), status, code)
        for body in ({"roots": [str(tmp_path)]}, {"roots": None, "expected_revision": 0},
                     {"roots": [123], "expected_revision": 0}, {"roots": [str(tmp_path)], "expected_revision": True},
                     {"roots": [str(tmp_path)], "expected_revision": "0"},
                     {"roots": [str(tmp_path)] * 65, "expected_revision": 0},
                     {"roots": [str(tmp_path)], "expected_revision": 0, "extra": True}):
            error(api.client.put(ADMIN, headers=AUTH, json=body), 422, "invalid_input")
        assert ok(api.client.get(ADMIN, headers=AUTH))["revision"] == 0


def test_concurrent_stale_writes_cannot_overwrite_a_newer_grant(api_factory, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    with api_factory(admin_token=ADMIN_TOKEN) as api:
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda root: update(api, [root]), (first, second)))
        assert sorted(r.status_code for r in results) == [200, 409]
        latest = ok(api.client.get(ADMIN, headers=AUTH))
        assert latest["revision"] == 1
        assert latest["roots"] == next(r.json()["roots"] for r in results if r.status_code == 200)


def test_failed_durable_write_does_not_publish_new_grants(api_factory, tmp_path, monkeypatch):
    child = tmp_path / "child"
    child.mkdir()
    with api_factory(admin_token=ADMIN_TOKEN) as api:
        access = api.runtime.resources.root_access
        before = access.describe()
        def fail(*args):
            raise AppError("storage_unavailable", "Test durable write failure", 503)
        monkeypatch.setattr(access, "db", SimpleNamespace(write=fail))
        error(update(api, [child]), 503, "storage_unavailable")
        assert access.describe() == before


@pytest.mark.parametrize("explicit", [False, True])
def test_cli_uses_env_roots_unless_flags_are_explicit(tmp_path, monkeypatch, explicit):
    from patchvis.__main__ import main
    environment, flag = tmp_path / "environment", tmp_path / "flag"
    monkeypatch.setenv("PATCHVIS_ALLOWED_ROOTS", json.dumps([str(environment)]))
    monkeypatch.delenv("PATCHVIS_API_TOKEN", raising=False)
    monkeypatch.delenv("PATCHVIS_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["patchvis", "--data-dir", str(tmp_path / "state")]
                        + (["--allow-root", str(flag)] if explicit else []))
    captured = []
    monkeypatch.setattr("patchvis.api.app.create_app", lambda settings: captured.append(settings))
    monkeypatch.setattr("uvicorn.run", lambda *args, **kwargs: None)
    main()
    assert captured[0].directory_roots == ((flag if explicit else environment).resolve(),)


def test_empty_grants_keep_managed_uploads_readable(api_factory, input_images):
    from conftest import ref
    with api_factory(admin_token=ADMIN_TOKEN) as api:
        ws = api.workspace()
        ok(update(api, []))
        resource = ok(ws.request("POST", "/uploads?kind=asset", files={
            "file": ("uploaded.png", (input_images.root / "asset-a.png").read_bytes(), "image/png")}))
        job = ws.import_rows("images", [{"external_patch_id": "upload", "asset_ref": ref(resource)}])
        assert job["state"] == "succeeded"
        patch = ws.query()["items"][0]
        assert ws.image(patch["patch_id"]).status_code == 200
        assert ok(api.client.get(f"{API}/filesystem/directories"))["roots"] == []


def test_unreadable_directory_is_not_persisted(api_factory, tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    original = os.scandir
    def denied(path):
        if str(path) == str(blocked):
            raise PermissionError("fixture denied")
        return original(path)
    with api_factory(admin_token=ADMIN_TOKEN) as api:
        monkeypatch.setattr("patchvis.infrastructure.allowed_roots.os.scandir", denied)
        error(update(api, [blocked]), 403, "directory_not_readable")
        assert ok(api.client.get(ADMIN, headers=AUTH))["revision"] == 0


def test_saved_root_replaced_by_link_is_not_reauthorized_on_restart(api_factory, tmp_path):
    granted, outside, state = tmp_path / "granted", tmp_path / "outside", tmp_path / "state"
    granted.mkdir()
    outside.mkdir()
    with api_factory(data_dir=state, allowed_roots=(granted,), admin_token=ADMIN_TOKEN) as api:
        ok(update(api, [granted]))
    granted.rename(tmp_path / "original-granted")
    if os.name == "nt":
        linked = subprocess.run(["cmd", "/c", "mklink", "/J", str(granted), str(outside)], capture_output=True)
        if linked.returncode:
            pytest.skip("Host does not permit a temporary directory junction")
    else:
        granted.symlink_to(outside, target_is_directory=True)
    try:
        with api_factory(data_dir=state, allowed_roots=(outside,), admin_token=ADMIN_TOKEN) as api:
            assert ok(api.client.get(ADMIN, headers=AUTH))["roots"] == [str(granted)]
            assert ok(api.client.get(f"{API}/filesystem/directories"))["roots"] == []
            error(api.client.get(f"{API}/filesystem/directories", params={"path": str(granted)}), 403, "root_not_allowed")
    finally:
        if os.name == "nt":
            os.rmdir(granted)
        else:
            granted.unlink()


def test_invalid_saved_policy_does_not_restore_broader_startup_roots(api_factory, tmp_path):
    state = tmp_path / "state"
    with api_factory(data_dir=state, admin_token=ADMIN_TOKEN) as api:
        api.runtime.db.write(lambda db: db.execute("INSERT INTO settings VALUES (?,?)",
            ("directory_roots_v1", json.dumps({"roots": ["relative"], "revision": 1}))))
    with pytest.raises(ValueError, match="Invalid saved directory roots"):
        with api_factory(data_dir=state, allowed_roots=(tmp_path,), admin_token=ADMIN_TOKEN):
            pytest.fail("Invalid saved grants must not be replaced by broader startup roots")
