"""Real WSI HTTP benchmarks with explicit per-scenario application-cache resets."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
from io import BytesIO
import json
from pathlib import Path
import statistics
import time

import httpx
from PIL import Image


def stats(values):
    ordered = sorted(values)
    return {"p50_ms": statistics.median(ordered), "p95_ms": ordered[min(len(ordered)-1, int(.95*len(ordered)))]}


async def main(args):
    async with httpx.AsyncClient(base_url=args.base, trust_env=False, timeout=60) as http:
        async def get(url, **kwargs):
            response = await http.get(url, **kwargs)
            if response.status_code != 304:
                response.raise_for_status()
            return response
        async def reset():
            response = await http.post("/_benchmark/reset")
            response.raise_for_status()
        wid = "slide-benchmark"
        sid = (await get(f"/api/v1/workspaces/{wid}/sources")).json()["items"][0]["source_id"]
        record = (await get(f"/api/v1/workspaces/{wid}/sources/{sid}/resources")).json()["items"][0]
        prefix = f"/api/v1/workspaces/{wid}/sources/{sid}/slides/{record['slide_id']}/versions/{record['content_version']}/zoom_files/13"
        report = {"dimensions": record["metadata"]["dimensions_l0"], "version": record["content_version"],
                  "cold_policy": "Reset encoded memory/disk + native reader before EACH batch or contention round. HTTP client has no image cache. OS file cache not flushed.",
                  "native_batches": [], "cached_during_generation": []}
        for _ in range(args.rounds):
            await reset()
            coordinates = [(6+i%6, 4+i//6) for i in range(24)]
            semaphore = asyncio.Semaphore(4)
            async def read(coordinate):
                async with semaphore:
                    start = time.perf_counter()
                    r = await get(f"{prefix}/{coordinate[0]}_{coordinate[1]}.jpeg")
                    return (time.perf_counter()-start)*1000, r.content
            start = time.perf_counter()
            results = await asyncio.gather(*[read(c) for c in coordinates])
            wall = (time.perf_counter()-start)*1000
            digest = hashlib.sha256()
            for _, data in results:
                with Image.open(BytesIO(data)) as image:
                    digest.update(image.convert("RGB").tobytes())
            report["native_batches"].append({"wall_ms": wall, **stats([t for t,_ in results]),
                "bytes": sum(len(data) for _,data in results), "decoded_rgb_sha256": digest.hexdigest()})
        for _ in range(5):
            await reset()
            warm = await get(f"{prefix}/6_4.jpeg")
            # Four identical cold requests used to occupy all four native slots.
            busy = [asyncio.create_task(get(f"{prefix}/14_8.jpeg")) for _ in range(4)]
            await asyncio.sleep(.025)
            start = time.perf_counter()
            response = await get(f"{prefix}/6_4.jpeg", headers={"If-None-Match": warm.headers["etag"]})
            elapsed = (time.perf_counter()-start)*1000
            await asyncio.gather(*busy)
            assert response.status_code == 304
            report["cached_during_generation"].append(elapsed)
        Path(args.output).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8002")
    parser.add_argument("--output", required=True)
    parser.add_argument("--rounds", type=int, default=3)
    asyncio.run(main(parser.parse_args()))
