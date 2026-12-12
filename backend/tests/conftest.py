"""Independent HTTP contract fixtures shared by the acceptance suites."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import time
from typing import Callable
import uuid

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest
import tifffile


API = "/api/v1"
TERMINAL_STATES = {"succeeded", "failed", "cancelled", "interrupted"}
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def ok(response):
    assert 200 <= response.status_code < 300, (response.status_code, response.text)
    return response.json()


def error(response, status, code=None, *, retryable=None):
    assert response.status_code == status, response.text
    payload = response.json()
    assert isinstance(payload, dict) and isinstance(payload.get("error"), dict), payload
    detail = payload["error"]
    assert {"code", "message", "retryable", "resource_ref"} <= detail.keys(), detail
    assert isinstance(detail["code"], str) and detail["code"]
    assert isinstance(detail["message"], str) and detail["message"]
    assert type(detail["retryable"]) is bool
    if code is not None:
        assert detail["code"] == code, detail
    if retryable is not None:
        assert detail["retryable"] is retryable, detail
    return detail


def assert_no_private_config(value):
    if isinstance(value, dict):
        assert not {"root_path", "token", "authorization", "config"} & value.keys()
        for child in value.values():
            assert_no_private_config(child)
    elif isinstance(value, list):
        for child in value:
            assert_no_private_config(child)


def image_array(response, *, format="PNG", size=None):
    assert response.status_code == 200, (response.status_code, response.text)
    assert response.headers["content-type"].split(";")[0] == (
        "image/png" if format == "PNG" else "image/jpeg"
    )
    with Image.open(BytesIO(response.content)) as image:
        assert image.format == format
        image.load()
        if size is not None:
            assert image.size == tuple(size)
        return np.asarray(image.convert("RGB")).copy()


def ref(resource):
    key = "slide_id" if resource["kind"] == "slide" else "asset_id"
    return {"source_id": resource["source_id"], key: resource[key],
            "content_version": resource["content_version"]}


def wait_job(client, job_id, *, states=None, predicate: Callable | None = None, timeout=10):
    """All worker waits are bounded, including failed/unexpected terminal states."""
    assert 0 < timeout <= 10
    wanted = TERMINAL_STATES if states is None else set(states)
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = ok(client.get(f"{API}/jobs/{job_id}"))
        if last["state"] in wanted and (predicate is None or predicate(last)):
            return last
        if last["state"] in TERMINAL_STATES and last["state"] not in wanted:
            pytest.fail(f"Job reached unexpected terminal state: {last}")
        time.sleep(0.02)
    pytest.fail(f"Job {job_id} did not reach {wanted} within {timeout}s; last={last}")


@dataclass
class Workspace:
    client: TestClient
    wid: str

    @property
    def base(self):
        return f"{API}/workspaces/{self.wid}"

    def request(self, method, path, **kwargs):
        return self.client.request(method, self.base + path, **kwargs)

    def json(self, method, path, **kwargs):
        return ok(self.request(method, path, **kwargs))

    def query(self, **body):
        return self.json("POST", "/patches/query", json=body)

    def manifest(self, kind, items, *, import_id=None, collection_id="contract-collection"):
        manifest = {"schema_version": "1.0", "workspace_id": self.wid,
                    "import_id": import_id or f"import-{uuid.uuid4().hex}",
                    "collection_id": collection_id, "kind": kind, "items": items}
        if kind == "coordinates":
            manifest["coordinate_space"] = {"name": "slide_level0", "units": "pixel",
                                            "origin": "top_left", "bounds": "half_open"}
        return manifest

    def submit(self, manifest):
        return self.json("POST", "/imports", json=manifest)

    def import_rows(self, kind, items, **kwargs):
        submitted = self.submit(self.manifest(kind, items, **kwargs))
        return wait_job(self.client, submitted["job_id"])

    def patch(self, patch_id):
        return self.json("GET", f"/patches/{patch_id}")

    def image(self, patch_id, version=1, **kwargs):
        return self.request("GET", f"/patches/{patch_id}/pixels/{version}/image", **kwargs)

    def export(self):
        return self.json("POST", "/export")

    def source(self, root, *, source_id="contract-source"):
        return self.json("POST", "/sources", json={"name": "Contract inputs", "kind": "filesystem",
                                                 "root_path": str(root), "source_id": source_id})

    def register(self, source_id, kind, locator):
        return self.json("POST", f"/sources/{source_id}/resources",
                         json={"kind": kind, "relative_locator": locator})


@dataclass
class RunningAPI:
    app: object
    client: TestClient
    settings: object

    @property
    def runtime(self):
        return self.app.state.runtime

    def workspace(self, name="Contract workspace"):
        record = ok(self.client.post(f"{API}/workspaces", json={"name": name}))
        return Workspace(self.client, record["workspace_id"])


@dataclass
class InputImages:
    root: Path
    slide: np.ndarray
    asset_a: np.ndarray
    asset_b: np.ndarray


@dataclass
class LocalCase:
    api: RunningAPI
    ws: Workspace
    files: InputImages
    source: dict
    slide: dict
    asset_a: dict
    asset_b: dict

    @property
    def slide_ref(self):
        return ref(self.slide)

    @property
    def asset_ref(self):
        return ref(self.asset_a)

    def image_row(self, external_id="image-001", **extra):
        return {"external_patch_id": external_id, "asset_ref": self.asset_ref, **extra}

    def coordinate_row(self, external_id="coordinate-001", *, geometry=None, output_size=None, **extra):
        geometry = geometry or {"x": 20, "y": 12, "width": 40, "height": 32}
        return {"external_patch_id": external_id, "slide_ref": self.slide_ref,
                "geometry_l0": geometry,
                "sampling": {"output_size_px": output_size or [geometry["width"], geometry["height"]]},
                **extra}


@pytest.fixture
def input_images(tmp_path):
    root = tmp_path / "inputs"
    root.mkdir()
    yy, xx = np.indices((384, 512), dtype=np.uint32)
    slide = np.stack(((3 * xx + yy) % 251, (xx + 5 * yy) % 253,
                      (7 * xx + 11 * yy) % 255), axis=-1).astype(np.uint8)
    asset_a = slide[70:102, 90:130].copy()
    asset_b = (255 - slide[150:182, 200:240]).copy()
    Image.fromarray(asset_a).save(root / "asset-a.png")
    Image.fromarray(asset_b).save(root / "asset-b.png")
    Image.fromarray(slide).save(root / "small-slide.png")
    # Separate tiled reduced IFDs are the generic TIFF pyramid understood by OpenSlide.
    with tifffile.TiffWriter(root / "slide.tif") as writer:
        for index, scale in enumerate((1, 2, 4)):
            writer.write(slide[::scale, ::scale], tile=(128, 128), photometric="rgb",
                         compression=None, metadata=None, subfiletype=1 if index else 0)
    return InputImages(root, slide, asset_a, asset_b)


@pytest.fixture
def api_factory(tmp_path):
    @contextmanager
    def factory(*, data_dir=None, allowed_roots=None, **settings_overrides):
        # Deferred so independent tests can be written before the API module lands.
        from patchvis.api.app import create_app
        from patchvis.config import Settings

        settings = Settings(data_dir=data_dir or tmp_path / "state",
                            allowed_roots=allowed_roots or (tmp_path,), batch_size=2,
                            **settings_overrides)
        app = create_app(settings)
        with TestClient(app) as client:
            yield RunningAPI(app, client, settings)
    return factory


@pytest.fixture
def api(api_factory):
    with api_factory() as running:
        yield running


@pytest.fixture
def local(api, input_images):
    ws = api.workspace()
    source = ws.source(input_images.root)
    sid = source["source_id"]
    return LocalCase(api, ws, input_images, source,
                     ws.register(sid, "slide", "slide.tif"),
                     ws.register(sid, "asset", "asset-a.png"),
                     ws.register(sid, "asset", "asset-b.png"))
