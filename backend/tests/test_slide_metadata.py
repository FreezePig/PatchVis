from copy import deepcopy
import json
import os

import openslide
from PIL import Image
import pytest

from conftest import error, ok
from patchvis.infrastructure.imaging import ImageReader


def metadata_url(record):
    return (f"/sources/{record['source_id']}/slides/{record['slide_id']}"
            f"/versions/{record['content_version']}/metadata")


def test_versioned_metadata_has_explicit_unknown_calibration_and_file_name(local):
    result = local.ws.json("GET", metadata_url(local.slide))
    assert result["source_id"] == local.slide_ref["source_id"]
    assert result["content_version"] == local.slide_ref["content_version"]
    assert result["display_name"] == "slide.tif"
    assert result["metadata"]["objective_power"] is None
    assert result["metadata"]["mpp_x"] is None
    assert result["metadata"]["calibration_version"] == 1
    original = local.files.root / "slide.tif"
    stat = original.stat()
    os.utime(original, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    error(local.ws.request("GET", metadata_url(local.slide)), 409, "resource_changed")


def test_existing_resource_metadata_is_enriched_once_without_new_resource_version(local, monkeypatch):
    runtime = local.api.runtime
    record = deepcopy(local.slide)
    for key in ("calibration_version", "objective_power", "mpp_x", "mpp_y"):
        record["metadata"].pop(key, None)
    runtime.resources._save_resource(local.ws.wid, record)
    calls = []
    original = runtime.reader.inspect
    def inspect(path, kind):
        calls.append(path)
        return {**original(path, kind), "objective_power": 40, "mpp_x": .252, "mpp_y": .252}
    monkeypatch.setattr(runtime.reader, "inspect", inspect)
    first = local.ws.json("GET", metadata_url(record))
    second = local.ws.json("GET", metadata_url(record))
    assert first == second and len(calls) == 1
    assert first["metadata"]["objective_power"] == 40
    assert first["content_version"] == record["content_version"]
    assert runtime.db.read(lambda db: db.execute("SELECT COUNT(*) FROM resources WHERE workspace_id=? AND kind='slide'", (local.ws.wid,)).fetchone()[0]) == 1


def test_upload_preserves_original_display_name_without_using_it_as_storage_path(api):
    from io import BytesIO
    encoded = BytesIO()
    Image.new("RGB", (32, 32), "purple").save(encoded, "PNG")
    ws = api.workspace()
    record = ok(ws.request("POST", "/uploads?kind=slide", files={"file": ("original-slide.png", encoded.getvalue(), "image/png")}))
    assert record["display_name"] == "original-slide.png"
    assert record["relative_locator"] != "original-slide.png"
    assert ws.json("GET", metadata_url(record))["display_name"] == "original-slide.png"
    assert ws.export()["resources"][0]["display_name"] == "original-slide.png"


@pytest.mark.parametrize("objective,expected", [("40", 40), ("20", 20), ("nan", None), ("bad", None), ("-20", None)])
def test_reader_exposes_only_valid_native_calibration(tmp_path, monkeypatch, objective, expected):
    class Native:
        properties = {"openslide.vendor": "calibration-test", "openslide.objective-power": objective,
                      "openslide.mpp-x": ".252", "openslide.mpp-y": "Infinity"}
        dimensions = (32, 32)
        level_dimensions = ((32, 32),)
        level_downsamples = (1,)
        def set_cache(self, cache):
            pass
        def read_region(self, *args):
            return Image.new("RGBA", (1, 1), "white")
        def close(self):
            pass
    monkeypatch.setattr(openslide, "OpenSlide", lambda *args: Native())
    path = tmp_path / "calibrated.svs"
    path.write_bytes(b"fixture")
    reader = ImageReader()
    try:
        metadata = reader.inspect(path, "slide")
        assert metadata["objective_power"] == expected
        assert metadata["mpp_x"] == .252 and metadata["mpp_y"] is None
        json.dumps(metadata, allow_nan=False)
    finally:
        reader.close()
