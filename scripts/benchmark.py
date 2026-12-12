"""Reproducible ASGI/SQLite baseline. OS disk caches are deliberately not claimed cold."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import tempfile
import time

from fastapi.testclient import TestClient
from PIL import Image

from patchvis.api.app import create_app
from patchvis.config import Settings


def summary(values):
    values = sorted(values)
    return {"n": len(values), "p50_ms": round(statistics.median(values), 3),
            "p95_ms": round(values[min(len(values) - 1, int(len(values) * .95))], 3)}


def timed(fn):
    start = time.perf_counter()
    result = fn()
    return (time.perf_counter() - start) * 1000, result


def memory_gib():
    if os.name != "nt":
        try:
            return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30, 2)
        except (ValueError, OSError):
            return None
    import ctypes
    class Memory(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (key, ctypes.c_ulonglong) for key in ("total_phys", "avail_phys", "total_page", "avail_page", "total_virtual", "avail_virtual", "reserved")]
    state = Memory()
    state.length = ctypes.sizeof(state)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state))
    return round(state.total_phys / 2 ** 30, 2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--slide", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("reports/performance.json"))
    args = parser.parse_args()
    slide = args.slide.resolve()
    root = Path(tempfile.mkdtemp(prefix="patchvis-benchmark-"))
    Image.new("RGB", (256, 256), "#bb88aa").save(root / "asset.png")
    settings = Settings(data_dir=root / "state", allowed_roots=(root, slide.parent))
    report = {"hardware": {"os": platform.platform(), "logical_cpus": os.cpu_count(), "ram_gib": memory_gib(),
                           "disk": "local workspace disk; SSD status not independently verified"},
              "transport": "FastAPI TestClient ASGI, includes HTTP serialization, excludes TCP and browser",
              "load": {"metadata_rows": args.rows, "page_size": 100, "patch_output": [256, 256]},
              "temporary_workspace": str(root),
              "cache_note": "cold = application derivative cache cleared; OS/native decoder caches not flushed"}
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        report["versions"] = client.get("/api/v1/health").json()["versions"]
        wid = rt.catalog.create_workspace("Benchmark")["workspace_id"]
        sid = rt.resources.add_source(wid, {"kind": "filesystem", "name": "benchmark", "root_path": str(root)})["source_id"]
        asset = rt.resources.register(wid, sid, "asset", "asset.png")
        ref = {key: asset[key] for key in ("source_id", "asset_id", "content_version")}
        cid = rt.catalog.create_collection(wid, {"name": "100k metadata", "collection_id": "bench"})["collection_id"]
        prepared = rt.catalog.prepare_row(wid, {"kind": "images", "import_id": "bench"}, {"external_patch_id": "template", "asset_ref": ref})
        start = time.perf_counter()
        for offset in range(0, args.rows, 100):
            def batch(db):
                for index in range(offset, min(offset + 100, args.rows)):
                    pid = f"benchmark-{index:06d}"
                    value = {**prepared, "patch_id": pid, "pixel": {**prepared["pixel"], "patch_id": pid},
                             "metadata": {"group": "baseline", "existing_label": f"group-{index % 10}"}}
                    rt.catalog.insert_prepared(db, wid, cid, pid, value)
            rt.db.write(batch)
        report["seed_seconds"] = round(time.perf_counter() - start, 3)
        endpoint = f"/api/v1/workspaces/{wid}/patches/query"
        for name, body in [("pagination", {"collection_id": cid, "limit": 100}),
                           ("filtered_pagination", {"collection_id": cid, "metadata": {"existing_label": "group-3"}, "limit": 100})]:
            values = []
            for index in range(100):
                body["offset"] = (index % 10) * 100
                elapsed, response = timed(lambda: client.post(endpoint, json=body))
                assert response.status_code == 200, response.text
                assert len(response.json()["items"]) == min(100, response.json()["total"] - body["offset"])
                values.append(elapsed)
            report[name] = summary(values)
        source = rt.resources.add_source(wid, {"kind": "filesystem", "name": "native slide", "root_path": str(slide.parent)})
        resource = rt.resources.register(wid, source["source_id"], "slide", slide.name)
        sr = {key: resource[key] for key in ("source_id", "slide_id", "content_version")}
        report["sample"] = {"name": slide.name, "sha256": hashlib.file_digest(slide.open("rb"), "sha256").hexdigest(),
                            "bytes": slide.stat().st_size, "metadata": resource["metadata"]}
        width, height = resource["metadata"]["dimensions_l0"]
        body = {"slide_ref": sr, "geometry_l0": {"x": 100, "y": 100, "width": min(1024, width - 100), "height": min(1024, height - 100)},
                "sampling": {"output_size_px": [256, 256]}}
        region_endpoint = f"/api/v1/workspaces/{wid}/regions"
        def region():
            elapsed, response = timed(lambda: client.post(region_endpoint, json=body))
            assert response.status_code == 200, response.text
            return elapsed
        def measure():
            results = {}
            with ThreadPoolExecutor(max_workers=2) as pool:
                for state in ("cold", "warm"):
                    values = []
                    for _ in range(20):
                        if state == "cold":
                            rt.cache.clear()
                        values.extend(pool.map(lambda _: region(), range(2)))
                    results[state] = summary(values)
            return results
        report["interactive_import_off"] = measure()
        items = []
        for index in range(2000):
            geometry = {"x": (index * 37) % max(1, width - 512), "y": (index * 71) % max(1, height - 512),
                        "width": min(512, width), "height": min(512, height)}
            items.append({"external_patch_id": f"background-{index:05d}", "slide_ref": sr, "geometry_l0": geometry,
                          "sampling": {"output_size_px": [256, 256]}})
        job = rt.jobs.submit(wid, {"schema_version": "1.0", "import_id": "background", "workspace_id": wid,
                                   "collection_id": "background", "kind": "coordinates", "items": items})
        deadline = time.monotonic() + 10
        while rt.jobs.job(job["job_id"])["state"] == "queued" and time.monotonic() < deadline:
            time.sleep(.01)
        report["interactive_import_on"] = measure()
        report["background_state_during_end"] = rt.jobs.job(job["job_id"])["state"]
        rt.jobs.cancel(job["job_id"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in {"sample"}}, indent=2))


if __name__ == "__main__":
    main()
