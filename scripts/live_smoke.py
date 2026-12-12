"""Drive two already-running services over TCP, including metadata migration/rebinding."""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import statistics
import time
import xml.etree.ElementTree as ET

import httpx
from PIL import Image


def checked(response):
    assert response.is_success, (response.status_code, response.text)
    return response


def percentile(values):
    values = sorted(values)
    return {"n": len(values), "p50_ms": round(statistics.median(values), 3),
            "p95_ms": round(values[min(len(values)-1, int(len(values)*.95))], 3)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--owner", default="http://127.0.0.1:8000")
    parser.add_argument("--provider", default="http://127.0.0.1:8001")
    parser.add_argument("--output", type=Path, default=Path("reports/live-remote.json"))
    args = parser.parse_args()
    with httpx.Client(base_url=args.owner + "/api/v1", timeout=30) as owner, httpx.Client(
        base_url=args.provider + "/api/v1", timeout=30, headers={"Authorization": "Bearer patchvis-local-test-token"}
    ) as provider:
        pworkspaces = checked(provider.get("/workspaces")).json()["items"]
        assert pworkspaces
        original = checked(provider.post(f"/workspaces/{pworkspaces[0]['workspace_id']}/patches/query", json={})).json()["total"]
        workspace = checked(owner.post("/workspaces", json={"name": "TCP 远程资源验收"})).json()
        wid = workspace["workspace_id"]
        base = f"/workspaces/{wid}"
        source = checked(owner.post(base + "/sources", json={"kind": "patchvis", "name": "独立 Aperio 资源服务",
            "endpoint": args.provider, "token": "patchvis-local-test-token"})).json()
        sid = source["source_id"]
        resources = checked(owner.get(base + f"/sources/{sid}/resources")).json()["items"]
        slide = next(r for r in resources if r["kind"] == "slide")
        ref = {k: slide[k] for k in ("source_id", "slide_id", "content_version")}
        geometry = {"x": 100, "y": 200, "width": 512, "height": 512}
        manifest = {"schema_version": "1.0", "workspace_id": wid, "import_id": "tcp-native-v1", "collection_id": "native",
                    "kind": "coordinates", "items": [{"external_patch_id": "aperio-region", "slide_ref": ref,
                        "geometry_l0": geometry, "sampling": {"output_size_px": [256, 256]}}]}
        job = checked(owner.post(base + "/imports", json=manifest)).json()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = checked(owner.get(f"/jobs/{job['job_id']}")).json()
            if job["state"] not in {"queued", "running"}:
                break
            time.sleep(.02)
        assert job["state"] == "succeeded" and job["result"]["succeeded"] == 1, job
        patch = checked(owner.post(base + "/patches/query", json={})).json()["items"][0]
        image_url = base + f"/patches/{patch['patch_id']}/pixels/1/image"
        image = checked(owner.get(image_url)).content
        with Image.open(BytesIO(image)) as decoded:
            assert decoded.size == (256, 256) and decoded.info.get("icc_profile")
        identity = {**patch["current_binding"], "pixel_version": 1}
        identity["binding_id"] = identity.pop("binding_id")
        params = {"binding_id": identity["binding_id"], "revision": identity["revision"], "pixel_version": 1}
        context = checked(owner.get(base + f"/patches/{patch['patch_id']}/context", params=params)).json()
        for url in (context["thumbnail_url"], context["region_url"]):
            checked(owner.get(args.owner + url))
        slide_url = base + f"/sources/{sid}/slides/{slide['slide_id']}/versions/{slide['content_version']}"
        dzi = checked(owner.get(slide_url + "/zoom.dzi"))
        descriptor = ET.fromstring(dzi.content)
        assert descriptor.attrib["TileSize"] == "254" and descriptor.attrib["Overlap"] == "1"
        tile = checked(owner.get(slide_url + "/zoom_files/12/0_0.jpeg"))
        assert Image.open(BytesIO(tile.content)).format == "JPEG"
        snapshot = checked(owner.post(base + "/export")).json()
        assert "patchvis-local-test-token" not in json.dumps(snapshot)
        restored = checked(owner.post("/workspaces/import", json=snapshot)).json()["workspace_id"]
        restored_base = f"/workspaces/{restored}"
        missing = owner.get(restored_base + f"/patches/{patch['patch_id']}/pixels/1/image")
        assert missing.status_code == 503 and missing.json()["error"]["code"] == "resource_unavailable"
        checked(owner.put(restored_base + f"/sources/{sid}", json={"endpoint": args.provider, "token": "patchvis-local-test-token"}))
        restored_image = checked(owner.get(restored_base + f"/patches/{patch['patch_id']}/pixels/1/image")).content
        assert image == restored_image
        assert checked(provider.post(f"/workspaces/{pworkspaces[0]['workspace_id']}/patches/query", json={})).json()["total"] == original
        rtt, reading, bytes_total = [], [], 0
        for _ in range(30):
            start = time.perf_counter()
            checked(provider.get("/resources/service"))
            rtt.append((time.perf_counter() - start) * 1000)
            start = time.perf_counter()
            response = checked(owner.get(image_url))
            reading.append((time.perf_counter() - start) * 1000)
            bytes_total += len(response.content)
        report = {"transport": "two independent Uvicorn processes over HTTP loopback TCP",
            "network_scope": "Local host only; no external RTT, physical bandwidth or HTTPS deployment measured",
            "owner": args.owner, "provider": args.provider, "workspace_id": wid, "restored_workspace_id": restored,
            "provider_service_id": source["provider_service_id"], "slide": {"dimensions_l0": slide["metadata"]["dimensions_l0"],
                "format": slide["metadata"]["format"], "content_version": slide["content_version"]},
            "image_sha256": hashlib.sha256(image).hexdigest(), "output_size_px": [256, 256],
            "provider_patch_count_unchanged": original, "rtt": percentile(rtt), "cached_gateway_read": percentile(reading),
            "observed_payload_bytes_per_second": round(bytes_total / (sum(reading) / 1000)), "encoding": "PNG sRGB", "concurrency": 1,
            "migration_rebind_image_equal": True, "result": "passed"}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
