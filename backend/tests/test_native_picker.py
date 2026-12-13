"""Exercise the loopback CLI and OS dialog boundary without showing UI."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import threading

from fastapi.testclient import TestClient
import pytest

from conftest import API, error, ok
from patchvis.__main__ import main

PICK = f"{API}/filesystem/pick"
ROOTS = f"{API}/filesystem/allowed-roots"
OPEN = f"{API}/workspaces/open"
ORIGIN = "http://127.0.0.1:5173"
LOCAL = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def launch(monkeypatch, tmp_path):
    for key in ("CONFIG", "ALLOWED_ROOTS", "ADMIN_TOKEN", "API_TOKEN"):
        monkeypatch.delenv("PATCHVIS_" + key, raising=False)
    start = tmp_path / "start"
    start.mkdir()
    monkeypatch.chdir(start)
    apps = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: apps.append(app))

    def run(*args, host="127.0.0.1", desktop=True, client="127.0.0.1"):
        monkeypatch.setattr("patchvis.infrastructure.native_picker.available", lambda: desktop)
        monkeypatch.setattr(sys, "argv", ["patchvis", "--host", host, "--data-dir", str(tmp_path / "db"), *args])
        main()
        return TestClient(apps[-1], base_url=ORIGIN, client=(client, 45678))

    return run


def enabled(client, **kwargs):
    return ok(client.get(f"{API}/service", **kwargs))["capabilities"]["native_picker"]


def test_picker_rejects_forged_selection_foreign_origin_and_proxy(launch, monkeypatch, tmp_path):
    with launch() as client:
        monkeypatch.setattr("patchvis.infrastructure.native_picker.dialog", lambda *_: pytest.fail("unexpected UI"))
        assert enabled(client)
        assert not enabled(client, headers={"Host": "other.test"})
        assert not enabled(client, headers={"X-PatchVis-Proxy": "1"})
        for headers in ({}, {"Origin": "null"}, {"Origin": ORIGIN + ".evil.test"},
                        {"Origin": "http://127.0.0.1:8000"}, {"Origin": "http://evil.test", "Host": "evil.test"},
                        {**LOCAL, "Sec-Fetch-Site": "cross-site"}, {**LOCAL, "X-Forwarded-For": "127.0.0.1"}):
            error(client.post(PICK, json={"kind": "files"}, headers=headers), 403)
        error(client.post(PICK, headers=LOCAL, json={"kind": "directory", "path": str(tmp_path)}), 422)
        error(client.post(PICK, params={"path": str(tmp_path)}, headers=LOCAL, json={"kind": "directory"}), 422)
        error(client.post(PICK, headers=LOCAL, json={"kind": "file"}), 422)
        error(client.post(f"{API}/servers/invalid/proxy/filesystem/pick", headers=LOCAL,
                          json={"kind": "files"}), 403, "invalid_proxy_path")
        error(client.post(OPEN, headers=LOCAL, json={"directory": str(tmp_path)}), 403)


def test_no_native_picker_on_managed_or_non_local_services(launch, tmp_path, monkeypatch):
    config = tmp_path / "roots.json"
    config.write_text(json.dumps({"allowed_roots": []}))
    for args, kwargs in [(("--config", str(config)), {}), (("--allow-root", str(tmp_path)), {}),
                         ((), {"desktop": False}), ((), {"client": "10.0.0.1"})]:
        with launch(*args, **kwargs) as client:
            assert not enabled(client)
            error(client.post(PICK, headers=LOCAL, json={"kind": "directory"}), 403)
    for variable, value in (("ALLOWED_ROOTS", "[]"), ("API_TOKEN", "viewer"), ("ADMIN_TOKEN", "admin")):
        monkeypatch.setenv(f"PATCHVIS_{variable}", value)
        with launch() as client:
            if variable == "API_TOKEN":
                client.headers["Authorization"] = "Bearer viewer"
            assert not enabled(client)
            error(client.post(PICK, headers=LOCAL, json={"kind": "directory"}), 403)
        monkeypatch.delenv(f"PATCHVIS_{variable}")
    with launch() as client:
        client.app.state.runtime.root_access.replace([], 0)
    with launch() as client:
        assert not enabled(client)
        error(client.post(PICK, headers=LOCAL, json={"kind": "directory"}), 403)


def test_native_files_grant_only_confirmed_directory_for_this_session(launch, tmp_path, input_images, monkeypatch):
    root = input_images.root
    h5 = root / "selected.H5"
    h5.touch()
    slide = root / "slide.tif"
    calls = []
    answers = [[], [str(slide)], False, [str(h5), str(slide)], True, [str(root)]]

    def dialog(kind, options):
        calls.append((kind, options))
        return answers.pop(0)

    with launch() as client:
        monkeypatch.setattr("patchvis.infrastructure.native_picker.dialog", dialog)
        before = ok(client.get(ROOTS))
        for _ in range(2):
            assert ok(client.post(PICK, headers=LOCAL, json={"kind": "files"})) is None
            assert ok(client.get(ROOTS)) == before
            assert ok(client.get(f"{API}/workspaces"))["items"] == []
        opened = ok(client.post(PICK, headers=LOCAL, json={"kind": "files"}))
        assert opened["wsi"] == "slide.tif" and opened["h5"] == ["selected.H5"]
        assert opened["workspace"]["directory"] == str(root)
        assert calls[-1] == ("confirm", str(root))
        assert ok(client.get(ROOTS))["roots"] == before["roots"] + [str(root)]
        error(client.post(OPEN, headers=LOCAL, json={"directory": str(tmp_path)}), 403)
        assert enabled(client)
        folder = ok(client.post(PICK, headers=LOCAL, json={"kind": "directory"}))
        assert folder["workspace"] == opened["workspace"] and folder["wsi"] is None
        assert [kind for kind, _ in calls] == ["files", "files", "confirm", "files", "confirm", "directory"]
    with launch() as client:
        assert ok(client.get(ROOTS)) == before
        error(client.post(OPEN, json={"directory": str(root)}), 403)


def test_bad_native_selection_never_requests_a_grant(launch, input_images, tmp_path, monkeypatch):
    root = input_images.root
    slide = str(root / "slide.tif")
    other = tmp_path / "outside.h5"
    other.touch()
    with launch() as client:
        before = ok(client.get(ROOTS))
        for selected in ([str(other)], [slide, slide], [slide, str(other)], [str(root / "asset-a.png")]):
            def select(kind, options):
                assert kind == "files"
                return selected
            monkeypatch.setattr("patchvis.infrastructure.native_picker.dialog", select)
            error(client.post(PICK, headers=LOCAL, json={"kind": "files"}), 422)
        monkeypatch.setattr("patchvis.infrastructure.native_picker.dialog", lambda *_: [root.anchor])
        error(client.post(PICK, headers=LOCAL, json={"kind": "directory"}), 403)
        assert ok(client.get(ROOTS)) == before
        assert ok(client.get(f"{API}/workspaces"))["items"] == []


def test_no_grant_if_directory_replaced_during_confirmation(launch, tmp_path, monkeypatch):
    selected = tmp_path / "selected"
    selected.mkdir()

    def dialog(kind, options):
        if kind == "directory":
            return [str(selected)]
        selected.rename(tmp_path / "original")
        selected.mkdir()
        return True

    with launch() as client:
        monkeypatch.setattr("patchvis.infrastructure.native_picker.dialog", dialog)
        before = ok(client.get(ROOTS))
        error(client.post(PICK, headers=LOCAL, json={"kind": "directory"}), 409, "resource_changed")
        assert ok(client.get(ROOTS)) == before
        assert ok(client.get(f"{API}/workspaces"))["items"] == []


def test_picker_busy_and_unavailable(launch, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def block(*args):
        started.set()
        assert release.wait(5)
        return []

    with launch() as client:
        with monkeypatch.context() as fake, ThreadPoolExecutor(max_workers=1) as pool:
            fake.setattr("patchvis.infrastructure.native_picker.dialog", block)
            first = pool.submit(client.post, PICK, headers=LOCAL, json={"kind": "files"})
            try:
                assert started.wait(3)
                error(client.post(PICK, headers=LOCAL, json={"kind": "directory"}), 409, "busy_retryable")
            finally:
                release.set()
            assert ok(first.result(timeout=5)) is None
        def unavailable(*args, **kwargs):
            raise OSError("desktop not available")
        monkeypatch.setattr(subprocess, "run", unavailable)
        error(client.post(PICK, headers=LOCAL, json={"kind": "files"}), 503, "picker_unavailable")


@pytest.mark.skipif(os.name != "nt", reason="Windows junction substitution")
def test_junction_swapped_during_native_consent_does_not_grant(launch, tmp_path, monkeypatch):
    selected, replacement = tmp_path / "selected", tmp_path / "other"
    selected.mkdir()
    replacement.mkdir()

    def swap(kind, options):
        if kind == "directory":
            return [str(selected)]
        selected.rename(tmp_path / "original")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(selected), str(replacement)], check=True, capture_output=True)
        return True

    with launch() as client:
        monkeypatch.setattr("patchvis.infrastructure.native_picker.dialog", swap)
        before = ok(client.get(ROOTS))
        try:
            error(client.post(PICK, headers=LOCAL, json={"kind": "directory"}), 403)
            assert ok(client.get(ROOTS)) == before
        finally:
            if (tmp_path / "original").exists():
                selected.rmdir()
