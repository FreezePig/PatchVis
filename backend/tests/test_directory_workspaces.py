"""Strict directory intake, bounded direct-WSI discovery and stable provider identities."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import subprocess
import threading
import time

import pytest

from conftest import API, Workspace, error, ok
from patchvis.infrastructure.database import dumps


def create(api, directory, name="Directory workspace"):
    return ok(api.client.post(f"{API}/workspaces/from-directory", json={"name": name, "directory": str(directory)}))


def wait_scan(api, wid, *, predicate=None, timeout=10):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = ok(api.client.get(f"{API}/workspaces/{wid}/discovery"))
        if predicate(last) if predicate else last["state"] not in {"queued", "running"}:
            return last
        time.sleep(.01)
    pytest.fail(f"Discovery did not finish: {last}")


def symlink_or_skip(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f"Host does not permit creating symlinks: {exc}")


def test_service_auth_name_and_capabilities_preserve_health(api_factory, monkeypatch):
    monkeypatch.setenv("PATCHVIS_SERVICE_NAME", "Example slides")
    with api_factory(api_token="service-token") as api:
        health = ok(api.client.get(f"{API}/health"))
        error(api.client.get(f"{API}/service"), 401, "authentication_required")
        ok(api.client.post(f"{API}/session", json={"token": "service-token"}))
        service = ok(api.client.get(f"{API}/service"))
        assert service["status"] == "ok" and service["service_id"] == health["service_id"]
        assert service["name"] == "Example slides"
        assert service["capabilities"]["directory_browser"] is True
        assert service["capabilities"]["directory_workspaces"] is True
        assert {".svs", ".tif", ".tiff", ".ndpi", ".mrxs", ".scn"} <= set(service["capabilities"]["slide_extensions"])
        assert not {".png", ".jpg", ".jpeg"} & set(service["capabilities"]["slide_extensions"])


def test_browser_lists_only_configured_roots_and_safe_visible_directories(api_factory, tmp_path):
    allowed, state = tmp_path / "allowed", tmp_path / "internal-state"
    allowed.mkdir()
    for name in ("visible", "node_modules", ".venv", "__pycache__", ".git"):
        (allowed / name).mkdir()
    (allowed / "file.tif").write_bytes(b"x")
    with api_factory(data_dir=state, allowed_roots=(allowed,)) as api:
        roots = ok(api.client.get(f"{API}/filesystem/directories"))
        assert roots == {"path": None, "parent": None, "roots": [{"name": "allowed", "path": str(allowed)}], "directories": []}
        listing = ok(api.client.get(f"{API}/filesystem/directories", params={"path": str(allowed)}))
        assert listing["path"] == str(allowed) and listing["parent"] is None
        assert listing["directories"] == [{"name": "visible", "path": str(allowed / "visible")}]
        child = ok(api.client.get(f"{API}/filesystem/directories", params={"path": str(allowed / "visible")}))
        assert child["parent"] == str(allowed)
        error(api.client.get(f"{API}/filesystem/directories", params={"path": str(state)}), 403, "root_not_allowed")
        error(api.client.get(f"{API}/filesystem/directories", params={"path": str(allowed / "..")}), 403, "root_not_allowed")
        error(api.client.get(f"{API}/filesystem/directories", params={"path": ""}), 422, "invalid_input")


def test_directory_create_is_strict_atomic_and_legacy_workspace_still_supported(api_factory, tmp_path):
    allowed, outside = tmp_path / "allowed", tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    (allowed / "file.svs").write_bytes(b"file")
    with api_factory(allowed_roots=(allowed,)) as api:
        endpoint = f"{API}/workspaces/from-directory"
        for body in ({"name": "No directory"}, {"name": "", "directory": str(allowed)},
                     {"name": "  ", "directory": str(allowed)}, {"name": "x", "directory": ""},
                     {"name": "x", "directory": "."}, {"name": "x", "directory": str(allowed), "unexpected": 1}):
            error(api.client.post(endpoint, json=body), 422, "invalid_input")
        error(api.client.post(endpoint, json={"name": "x", "directory": str(outside)}), 403, "root_not_allowed")
        error(api.client.post(endpoint, json={"name": "x", "directory": str(allowed / "missing")}), 404, "resource_unavailable")
        error(api.client.post(endpoint, json={"name": "x", "directory": str(allowed / "file.svs")}), 404, "resource_unavailable")
        assert ok(api.client.get(f"{API}/workspaces"))["items"] == []
        legacy = api.workspace("Legacy")
        old = ok(legacy.request("GET", ""))
        assert old["directory"] is None and old["directory_source_id"] is None
        assert ok(legacy.request("GET", "/discovery")) == {"job_id": None, "state": "idle", "processed": 0,
            "registered": 0, "failed": 0, "total": 0, "errors": []}
        error(legacy.request("POST", "/discovery"), 422, "directory_workspace_required")


def test_browser_and_scan_reject_symlink_escape(api_factory, tmp_path):
    allowed, outside = tmp_path / "allowed", tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    (outside / "secret.svs").write_bytes(b"unreadable")
    symlink_or_skip(allowed / "escape", outside, directory=True)
    symlink_or_skip(allowed / "linked.svs", outside / "secret.svs")
    with api_factory(allowed_roots=(allowed,)) as api:
        listing = ok(api.client.get(f"{API}/filesystem/directories", params={"path": str(allowed)}))
        assert listing["directories"] == []
        error(api.client.get(f"{API}/filesystem/directories", params={"path": str(allowed / "escape")}), 403, "root_not_allowed")
        error(api.client.post(f"{API}/workspaces/from-directory", json={"name": "escape", "directory": str(allowed / "escape")}), 403, "root_not_allowed")
        response = create(api, allowed)
        scan = wait_scan(api, response["workspace"]["workspace_id"])
        assert scan["registered"] == 0 and scan["failed"] == 1
        assert {row["code"] for row in scan["errors"]} == {"invalid_locator"}
        assert {row["relative_locator"] for row in scan["errors"]} == {"escape", "linked.svs"}


@pytest.mark.skipif(os.name != "nt", reason="Windows junction boundary test")
def test_windows_junction_escape_is_rejected_without_symlink_privilege(api_factory, tmp_path):
    allowed, outside = tmp_path / "allowed", tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    (outside / "secret.tif").write_bytes(b"must not be inspected")
    junction = allowed / "junction"
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], capture_output=True)
    if result.returncode:
        pytest.skip("Host does not permit a temporary directory junction")
    try:
        with api_factory(allowed_roots=(allowed,)) as api:
            assert ok(api.client.get(f"{API}/filesystem/directories", params={"path": str(allowed)}))["directories"] == []
            error(api.client.get(f"{API}/filesystem/directories", params={"path": str(junction)}), 403, "root_not_allowed")
            error(api.client.post(f"{API}/workspaces/from-directory", json={"name": "escape", "directory": str(junction)}), 403, "root_not_allowed")
            created = create(api, allowed)
            scan = wait_scan(api, created["workspace"]["workspace_id"])
            assert scan["registered"] == scan["processed"] == 0
            assert scan["errors"] == [{"relative_locator": "junction", "code": "invalid_locator",
                                        "message": "Resource locator must remain inside its source root"}]
    finally:
        os.rmdir(junction)


def test_background_scan_registers_only_direct_wsi_and_continues_errors_without_patches(api, input_images):
    root = input_images.root
    nested = root / "nested"
    nested.mkdir()
    shutil.copyfile(root / "slide.tif", nested / "nested.SVS")
    shutil.copyfile(root / "slide.tif", root / "direct.SVS")
    shutil.copyfile(root / "slide.tif", root / "third.tiff")
    (root / "bad.svs").write_bytes(b"not a slide")
    (root / "bad.tif").write_bytes(b"not a tiff")
    ignored = root / "node_modules"
    ignored.mkdir()
    (ignored / "ignored.svs").write_bytes(b"should not be inspected")
    created = create(api, root, name="  Native slides  ")
    workspace, source = created["workspace"], created["source"]
    wid, sid = workspace["workspace_id"], source["source_id"]
    assert workspace["name"] == "Native slides" and workspace["directory"] == str(root)
    assert workspace["directory_source_id"] == sid == "workspace-directory"
    assert created["discovery"]["state"] == "queued"
    assert ok(api.client.get(f"{API}/workspaces/{wid}/view-state")) == {}
    scan = wait_scan(api, wid)
    assert api.runtime.db.read(lambda db: db.execute(
        "SELECT count(*) FROM view_states WHERE workspace_id=?", (wid,)).fetchone()[0]) == 0
    assert scan["state"] == "completed" and scan["processed"] == scan["total"] == 5
    assert scan["registered"] == 3 and scan["failed"] == 2
    assert {row["relative_locator"] for row in scan["errors"]} == {"bad.svs", "bad.tif"}
    resources = ok(api.client.get(f"{API}/workspaces/{wid}/sources/{sid}/resources"))["items"]
    assert len(resources) == 3 and all(row["kind"] == "slide" for row in resources)
    assert {row["relative_locator"] for row in resources} == {"slide.tif", "direct.SVS", "third.tiff"}
    assert all(row["metadata"]["reader"] == "openslide" for row in resources)
    assert all(row["metadata"]["dimensions_l0"] == [512, 384] for row in resources)
    ws = Workspace(api.client, wid)
    assert ws.query()["total"] == 0 and ws.json("GET", "/collections")["items"] == []
    assert ok(api.client.get(f"{API}/workspaces"))["items"][0] == workspace
    old_ids = {r["slide_id"] for r in resources}
    rescan = ok(ws.request("POST", "/discovery"))
    assert rescan["job_id"] != scan["job_id"]
    assert wait_scan(api, wid)["registered"] == 3
    assert {r["slide_id"] for r in ws.json("GET", f"/sources/{sid}/resources")["items"]} == old_ids


def test_partial_results_readable_and_active_job_reused_without_sqlite_io_lock(api, input_images, monkeypatch):
    root = input_images.root
    shutil.copyfile(root / "slide.tif", root / "second.tif")
    started, release = threading.Event(), threading.Event()
    original = api.runtime.reader.inspect
    calls = []
    def inspect(path, kind):
        calls.append(path)
        # A separate writer must succeed during metadata IO.
        api.runtime.db.write(lambda db: db.execute("INSERT OR REPLACE INTO settings VALUES ('io-probe','ok')"))
        if len(calls) == 2:
            started.set()
            assert release.wait(10)
        return original(path, kind)
    monkeypatch.setattr(api.runtime.reader, "inspect", inspect)
    created = create(api, root)
    wid = created["workspace"]["workspace_id"]
    try:
        assert started.wait(5)
        scan = ok(api.client.get(f"{API}/workspaces/{wid}/discovery"))
        assert scan["state"] == "running" and scan["registered"] == 1 and scan["current_file"]
        assert len(ok(api.client.get(f"{API}/workspaces/{wid}/sources/workspace-directory/resources"))["items"]) == 1
        again = ok(api.client.post(f"{API}/workspaces/{wid}/discovery"))
        assert again["job_id"] == created["discovery"]["job_id"]
        assert api.client.get(f"{API}/health").status_code == 200
    finally:
        release.set()
    assert wait_scan(api, wid)["registered"] == 2


def test_discovery_limit_is_explicit_and_creation_queue_is_bounded(api_factory, input_images, tmp_path, monkeypatch):
    root = input_images.root
    shutil.copyfile(root / "slide.tif", root / "second.tif")
    with api_factory(discovery_files=1) as api:
        created = create(api, root)
        scan = wait_scan(api, created["workspace"]["workspace_id"])
        assert scan["state"] == "failed" and scan["registered"] == scan["processed"] == 1
        assert scan["total"] is None
        assert any(row["code"] == "discovery_limit" for row in scan["errors"])
    with api_factory(data_dir=tmp_path / "queue-state", discovery_waiting=1) as api:
        # Hold the actual worker at metadata inspection, without replacing queue logic.
        started, release = threading.Event(), threading.Event()
        original = api.runtime.reader.inspect
        def blocked(*args):
            started.set()
            assert release.wait(10)
            return original(*args)
        monkeypatch.setattr(api.runtime.reader, "inspect", blocked)
        created = create(api, root)
        try:
            assert started.wait(5)
            error(api.client.post(f"{API}/workspaces/from-directory", json={"name": "No orphan", "directory": str(root)}), 429, "busy_retryable")
            assert len(ok(api.client.get(f"{API}/workspaces"))["items"]) == 1
            assert ok(api.client.post(f"{API}/workspaces/{created['workspace']['workspace_id']}/discovery"))["job_id"] == created["discovery"]["job_id"]
        finally:
            release.set()
        wait_scan(api, created["workspace"]["workspace_id"])


def test_discovery_shutdown_drains_current_native_read_and_stops_before_next_file(api, input_images, monkeypatch):
    shutil.copyfile(input_images.root / "slide.tif", input_images.root / "second.tif")
    started, release = threading.Event(), threading.Event()
    original = api.runtime.reader.inspect
    calls = []
    def inspect(*args):
        calls.append(args)
        started.set()
        assert release.wait(10)
        return original(*args)
    monkeypatch.setattr(api.runtime.reader, "inspect", inspect)
    created = create(api, input_images.root)
    wid = created["workspace"]["workspace_id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            assert started.wait(5)
            stopping = pool.submit(api.runtime.directories.stop)
            assert api.runtime.directories.stopping.wait(3)
            assert not stopping.done()
        finally:
            release.set()
        stopping.result(timeout=5)
    scan = ok(api.client.get(f"{API}/workspaces/{wid}/discovery"))
    assert scan["state"] == "interrupted" and scan["processed"] == scan["registered"] == 1
    assert len(calls) == 1 and not api.runtime.directories.thread.is_alive()


def test_completed_results_persist_and_restart_interrupts_unfinished_scans(api_factory, input_images, tmp_path):
    state = tmp_path / "persistent-state"
    with api_factory(data_dir=state) as api:
        created = create(api, input_images.root)
        wid = created["workspace"]["workspace_id"]
        expected = wait_scan(api, wid)
        service_id = ok(api.client.get(f"{API}/service"))["service_id"]
    with api_factory(data_dir=state) as api:
        assert ok(api.client.get(f"{API}/workspaces/{wid}/discovery")) == expected
        assert ok(api.client.get(f"{API}/service"))["service_id"] == service_id
        # Simulate the persisted state of a process that exited between files.
        api.runtime.directories.stop()
        active = {**expected, "state": "running", "current_file": "unfinished.svs"}
        api.runtime.db.write(lambda db: db.execute("UPDATE directory_scans SET state='running',record=? WHERE workspace_id=?", (dumps(active), wid)))
        api.runtime.directories._interrupt = lambda: None  # preserve crash-like state on orderly fixture teardown
    with api_factory(data_dir=state) as api:
        interrupted = ok(api.client.get(f"{API}/workspaces/{wid}/discovery"))
        assert interrupted == {**expected, "state": "interrupted"}
        assert ok(api.client.post(f"{API}/workspaces/{wid}/discovery"))["job_id"] != expected["job_id"]
        assert wait_scan(api, wid)["state"] == "completed"


def test_same_physical_file_reuses_provider_id_without_doubling_legacy_list(api_factory, input_images, tmp_path):
    state = tmp_path / "identity-state"
    with api_factory(data_dir=state, api_token="provider-token") as api:
        api.client.headers["Authorization"] = "Bearer provider-token"
        legacy = api.workspace("Existing provider")
        source = legacy.source(input_images.root)
        old = legacy.register(source["source_id"], "slide", "slide.tif")
        old_id = old["slide_id"]
        baseline = ok(api.client.get(f"{API}/resources"))["items"]
        assert len(baseline) == 1
        # Remove only the NEW auxiliary index to exercise legacy database migration.
        api.runtime.db.write(lambda db: (db.execute("DELETE FROM filesystem_identities"),
                                         db.execute("DELETE FROM settings WHERE key='filesystem_identities_v1'")))
    with api_factory(data_dir=state, api_token="provider-token") as api:
        api.client.headers["Authorization"] = "Bearer provider-token"
        created = create(api, input_images.root)
        wid = created["workspace"]["workspace_id"]
        assert wait_scan(api, wid)["registered"] == 1
        resources = ok(api.client.get(f"{API}/workspaces/{wid}/sources/workspace-directory/resources"))["items"]
        assert resources[0]["slide_id"] == old_id
        published = ok(api.client.get(f"{API}/resources"))["items"]
        assert len(published) == 1 and published[0]["resource_id"] == old_id
        metadata = ok(api.client.get(f"{API}/resources/{old_id}/metadata"))
        assert metadata["content_version"] == old["content_version"]
        assert api.client.get(f"{API}/resources/{old_id}/versions/{old['content_version']}/zoom.dzi").status_code == 200
        retained = ok(api.client.get(f"{API}/workspaces/{legacy.wid}/sources/{source['source_id']}/resources"))["items"]
        assert retained == [old]
        # Identical bytes at a distinct path remain distinct physical resources.
        shutil.copyfile(input_images.root / "slide.tif", input_images.root / "copy.tif")
        ok(api.client.post(f"{API}/workspaces/{wid}/discovery"))
        assert wait_scan(api, wid)["registered"] == 2
        published = ok(api.client.get(f"{API}/resources"))["items"]
        assert len(published) == 2 and len({r["resource_id"] for r in published}) == 2
        # Identity lookups have the intended SQLite index, not a full resource scan.
        plan = api.runtime.db.read(lambda db: db.execute("EXPLAIN QUERY PLAN SELECT resource_id FROM filesystem_identities "
            "WHERE path_key=? AND kind=? ORDER BY rowid LIMIT 1", (str(input_images.root / "slide.tif"), "slide")).fetchall())
        assert "physical_resource" in str([tuple(row) for row in plan])
        assert json.loads(api.runtime.db.read(lambda db: db.execute("SELECT description FROM sources WHERE workspace_id=? AND source_id=?",
            (legacy.wid, source["source_id"])).fetchone()[0]))["source_id"] == source["source_id"]


def test_existing_duplicate_provider_ids_are_deduped_but_remain_addressable(api_factory, input_images, tmp_path):
    state = tmp_path / "old-duplicates"
    with api_factory(data_dir=state, api_token="token") as api:
        api.client.headers["Authorization"] = "Bearer token"
        ws = api.workspace()
        sid = ws.source(input_images.root)["source_id"]
        first = ws.register(sid, "slide", "slide.tif")
        duplicate = {**first, "slide_id": "legacy-duplicate"}
        api.runtime.resources._save_resource(ws.wid, duplicate)
        api.runtime.db.write(lambda db: (db.execute("DELETE FROM filesystem_identities"),
                                         db.execute("DELETE FROM settings WHERE key='filesystem_identities_v1'")))
    with api_factory(data_dir=state, api_token="token") as api:
        api.client.headers["Authorization"] = "Bearer token"
        items = ok(api.client.get(f"{API}/resources"))["items"]
        assert [r["resource_id"] for r in items] == [first["slide_id"]]
        assert ok(api.client.get(f"{API}/resources/legacy-duplicate/metadata"))["resource_id"] == "legacy-duplicate"
        assert len(ok(api.client.get(f"{API}/workspaces/{ws.wid}/sources/{sid}/resources"))["items"]) == 2
