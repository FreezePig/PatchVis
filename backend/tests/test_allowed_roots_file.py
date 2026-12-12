"""The JSON file is authoritative and online changes write back to that file."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

from fastapi.testclient import TestClient
import pytest

from conftest import API, RunningAPI, error, ok
from patchvis.api.app import create_app
from patchvis.config import Settings
from patchvis.infrastructure.allowed_roots import _KEY
from patchvis.root_config import read_root_config

ADMIN = f"{API}/admin/filesystem/allowed-roots"
AUTH = {"Authorization": "Bearer fixture-file-policy-admin"}


def config(path, roots, revision=0):
    path.write_text(json.dumps({"allowed_roots": [str(p) for p in roots], "revision": revision}), encoding="utf-8")
    return path


@contextmanager
def file_api(path, state):
    settings = Settings(data_dir=state, config_file=path, api_token=None,
                        admin_token="fixture-file-policy-admin")
    app = create_app(settings)
    with TestClient(app) as client:
        yield RunningAPI(app, client, settings)


def put(api, roots, revision=0):
    return api.client.put(ADMIN, headers=AUTH,
                          json={"roots": [str(p) for p in roots], "expected_revision": revision})


def test_file_wins_over_saved_database_policy_and_environment(api_factory, tmp_path, monkeypatch):
    state = tmp_path / "state"
    with api_factory(data_dir=state, admin_token="fixture-file-policy-admin") as api:
        ok(put(api, [tmp_path]))
    path = config(tmp_path / "allowed-roots.json", [])
    monkeypatch.setenv("PATCHVIS_ALLOWED_ROOTS", "invalid legacy JSON must not be parsed")
    with file_api(path, state) as api:
        assert ok(api.client.get(ADMIN, headers=AUTH)) == {
            "roots": [], "revision": 0, "source": "file", "management_enabled": True}
        assert ok(api.client.get(f"{API}/filesystem/directories"))["roots"] == []
        error(api.client.get(f"{API}/filesystem/directories", params={"path": str(tmp_path)}), 403, "root_not_allowed")


def test_online_update_writes_file_and_restart_and_manual_edits_use_it(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    path = config(tmp_path / "allowed-roots.json", [first])
    state = tmp_path / "state"
    with file_api(path, state) as api:
        result = ok(put(api, [second, second / "."]))
        assert result["roots"] == [str(second)] and result["source"] == "file" and result["revision"] == 1
        assert json.loads(path.read_text()) == {"allowed_roots": [str(second)], "revision": 1}
        assert api.runtime.db.read(lambda db: db.execute("SELECT value FROM settings WHERE key=?", (_KEY,)).fetchone()) is None
        assert ok(api.client.get(f"{API}/filesystem/directories"))["roots"] == [{"name": "second", "path": str(second)}]
    with file_api(path, state) as api:
        assert ok(api.client.get(ADMIN, headers=AUTH))["roots"] == [str(second)]
        assert ok(put(api, [], revision=1))["revision"] == 2
    with file_api(path, state) as api:
        assert ok(api.client.get(ADMIN, headers=AUTH))["roots"] == []
    config(path, [first], revision=3)
    with file_api(path, state) as api:
        assert ok(api.client.get(ADMIN, headers=AUTH))["roots"] == [str(first)]
        assert ok(api.client.get(ADMIN, headers=AUTH))["revision"] == 3


@pytest.mark.parametrize("document", [None, {}, {"allowed_roots": "wrong"},
    {"allowed_roots": ["relative"]}, {"allowed_roots": [], "revision": True},
    {"allowed_roots": [], "unknown": 1}, {"allowed_roots": [], "revision": -1}])
def test_invalid_file_fails_startup_without_fallback(tmp_path, document):
    path = tmp_path / "allowed-roots.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="Cannot load directory configuration"):
        Settings(data_dir=tmp_path / "state", config_file=path)


def test_missing_file_and_empty_json_do_not_fall_back(tmp_path):
    path = tmp_path / "missing.json"
    with pytest.raises(ValueError, match="Cannot load directory configuration"):
        Settings(config_file=path)
    path.write_text("")
    with pytest.raises(ValueError, match="Cannot load directory configuration"):
        Settings(config_file=path)


@pytest.mark.parametrize("invalid", [False, True])
def test_out_of_band_edit_is_not_overwritten_by_online_update(tmp_path, invalid):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    path = config(tmp_path / "allowed-roots.json", [first])
    with file_api(path, tmp_path / "state") as api:
        if invalid:
            path.write_text("{incomplete manual edit")
        else:
            config(path, [second])
        edited = path.read_bytes()
        error(put(api, [first]), 409, "allowed_roots_file_changed")
        assert path.read_bytes() == edited
        assert ok(api.client.get(ADMIN, headers=AUTH))["roots"] == [str(first)]


def test_failed_replace_keeps_previous_file_and_runtime_policy(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    path = config(tmp_path / "allowed-roots.json", [first])
    original = os.replace
    def denied(source, target):
        if Path(target) == path:
            raise PermissionError("fixture replacement failure")
        return original(source, target)
    with file_api(path, tmp_path / "state") as api:
        before = path.read_bytes()
        monkeypatch.setattr("patchvis.root_config.os.replace", denied)
        error(put(api, [second]), 503, "configuration_write_failed")
        assert path.read_bytes() == before
        assert ok(api.client.get(ADMIN, headers=AUTH))["roots"] == [str(first)]
        assert not list(tmp_path.glob(".allowed-roots-*.tmp"))


def test_blocked_file_write_does_not_block_policy_readers(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    path = config(tmp_path / "allowed-roots.json", [first])
    entered, release = threading.Event(), threading.Event()
    original = os.replace
    def blocked(source, target):
        if Path(target) == path:
            entered.set()
            assert release.wait(5)
        return original(source, target)
    with file_api(path, tmp_path / "state") as api:
        monkeypatch.setattr("patchvis.root_config.os.replace", blocked)
        with ThreadPoolExecutor(max_workers=2) as workers:
            saving = workers.submit(put, api, [second])
            try:
                assert entered.wait(3)
                reading = workers.submit(api.client.get, f"{API}/filesystem/allowed-roots")
                assert ok(reading.result(timeout=1))["roots"] == [str(first)]
                assert not saving.done()
            finally:
                release.set()
            assert ok(saving.result(timeout=3))["roots"] == [str(second)]


def test_file_roots_replaced_by_links_stay_revoked_after_restart(tmp_path):
    first, outside = tmp_path / "first", tmp_path / "outside"
    first.mkdir()
    outside.mkdir()
    path = config(tmp_path / "allowed-roots.json", [first])
    state = tmp_path / "state"
    with file_api(path, state) as api:
        ok(put(api, [first]))
    first.rename(tmp_path / "old-first")
    if os.name == "nt":
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(first), str(outside)], capture_output=True)
        if result.returncode:
            pytest.skip("Host does not permit a temporary directory junction")
    else:
        first.symlink_to(outside, target_is_directory=True)
    try:
        with file_api(path, state) as api:
            assert ok(api.client.get(f"{API}/filesystem/directories"))["roots"] == []
            error(api.client.get(f"{API}/filesystem/directories", params={"path": str(first)}), 403, "root_not_allowed")
    finally:
        os.rmdir(first) if os.name == "nt" else first.unlink()


@pytest.mark.parametrize("environment", [False, True])
def test_cli_file_configuration_contains_no_directory_arguments(tmp_path, monkeypatch, environment):
    from patchvis.__main__ import main
    path = config(tmp_path / "allowed-roots.json", [tmp_path])
    monkeypatch.delenv("PATCHVIS_CONFIG", raising=False)
    monkeypatch.delenv("PATCHVIS_API_TOKEN", raising=False)
    monkeypatch.delenv("PATCHVIS_ADMIN_TOKEN", raising=False)
    if environment:
        monkeypatch.setenv("PATCHVIS_CONFIG", str(path))
    monkeypatch.setattr(sys, "argv", ["patchvis", "--data-dir", str(tmp_path / "state")]
                        + ([] if environment else ["--config", str(path)]))
    captured = []
    monkeypatch.setattr("patchvis.api.app.create_app", lambda settings: captured.append(settings))
    monkeypatch.setattr("uvicorn.run", lambda *args, **kwargs: None)
    main()
    assert captured[0].directory_roots == (tmp_path,)
    assert captured[0].root_file.path == path


def test_cli_rejects_mixing_config_file_and_directory_arguments(tmp_path, monkeypatch):
    from patchvis.__main__ import main
    path = config(tmp_path / "allowed-roots.json", [tmp_path])
    monkeypatch.setattr(sys, "argv", ["patchvis", "--config", str(path), "--allow-root", str(tmp_path)])
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == 2


def test_file_loader_accepts_bom_and_defaults_revision_but_rejects_parent_steps(tmp_path):
    path = tmp_path / "allowed-roots.json"
    path.write_text(json.dumps({"allowed_roots": [str(tmp_path)]}), encoding="utf-8-sig")
    assert read_root_config(path).revision == 0
    config(path, [tmp_path / "child" / ".."])
    with pytest.raises(ValueError, match="absolute directory paths"):
        read_root_config(path)
