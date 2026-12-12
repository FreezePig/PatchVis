"""Profile the selected real slide without changing its workspace or original pixels."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import cProfile
import io
import json
import math
from pathlib import Path
import pstats
import sqlite3
import statistics
import tempfile
import time

from patchvis.config import Settings
from patchvis.infrastructure.cache import ImageCache
from patchvis.infrastructure.database import Database
from patchvis.infrastructure.imaging import ImageReader
from patchvis.infrastructure.resources import ResourceRegistry


def stats(values):
    ordered = sorted(values)
    return {"n": len(ordered), "p50_ms": round(statistics.median(ordered), 3),
            "p95_ms": round(ordered[min(len(ordered)-1, int(.95 * len(ordered)))], 3)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, default=Path(".patchvis"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache-files", type=int, default=2000)
    parser.add_argument("--dzi-level", type=int, default=None)
    args = parser.parse_args()
    original = sqlite3.connect(f"file:{(args.state / 'workspace.sqlite3').resolve().as_posix()}?mode=ro", uri=True)
    original.row_factory = sqlite3.Row
    candidates = original.execute("SELECT r.*,s.description,s.config FROM resources r JOIN sources s USING(workspace_id,source_id) "
        "WHERE r.kind='slide' AND json_extract(s.description,'$.kind')='filesystem' ORDER BY r.rowid DESC").fetchall()
    selected = max(candidates, key=lambda row: math.prod(json.loads(row["record"])["metadata"]["dimensions_l0"]))
    record, connection = json.loads(selected["record"]), json.loads(selected["config"])
    path = Path(connection["root_path"]) / record["relative_locator"]
    original.close()
    with tempfile.TemporaryDirectory(prefix="patchvis-slide-profile-") as temporary:
        root = Path(temporary)
        settings = Settings(data_dir=root, allowed_roots=(path.parent,))
        db = Database(root / "metadata.sqlite3")
        wid, sid = "profile-workspace", record["source_id"]
        db.write(lambda conn: conn.execute("INSERT INTO workspaces VALUES (?,?,'profile','ready',NULL)", (wid, "Profile")))
        db.write(lambda conn: conn.execute("INSERT INTO sources VALUES (?,?,?,?)", (wid, sid, selected["description"], selected["config"])))
        db.write(lambda conn: conn.execute("INSERT INTO resources VALUES (?,?,?,?,?,?,?)", (
            wid,sid,"slide",record["slide_id"],record["content_version"],record["relative_locator"],json.dumps(record))))
        directory = root / "cache"
        directory.mkdir()
        for index in range(args.cache_files):
            (directory / f"{index:064x}").write_bytes(b"existing cache entry" * 50)
        cache = ImageCache(directory, settings.cache_bytes)
        reader = ImageReader(capacity=8)
        registry = ResourceRegistry(db, settings, reader, cache)
        ref = {key: record[key] for key in ("source_id", "slide_id", "content_version")}
        width, height = record["metadata"]["dimensions_l0"]
        top_level = math.ceil(math.log2(max(width,height)))
        level = args.dzi_level if args.dzi_level is not None else top_level - 1
        downsample = 2 ** (top_level - level)
        nx, ny = math.ceil(width / downsample / 254), math.ceil(height / downsample / 254)
        coordinates = [(max(0, nx//2 - 3) + i % 6, max(0, ny//2 - 2) + i // 6) for i in range(24)]
        report = {"slide": {"dimensions_l0": [width,height], "native_levels": record["metadata"]["native_levels"],
                            "bytes": path.stat().st_size}, "cache_seed_files": args.cache_files, "dzi_level": level,
                  "notes": "Same real input, source untouched; cold means new derivative cache keys and native handle, OS file cache not flushed"}
        def request(address):
            start = time.perf_counter()
            data = registry.image(wid,"slide",ref,"tile",level=level,column=address[0],row=address[1])
            return (time.perf_counter()-start)*1000, len(data)
        profile = cProfile.Profile()
        profile.enable()
        first = request(coordinates[0])
        profile.disable()
        stream = io.StringIO()
        pstats.Stats(profile,stream=stream).sort_stats("cumulative").print_stats(25)
        report["first_tile_ms"] = round(first[0],3)
        report["first_tile_profile"] = stream.getvalue()
        reader.close()
        reader = ImageReader(capacity=8)
        registry.reader = reader
        with ThreadPoolExecutor(max_workers=4) as pool:
            start = time.perf_counter()
            results = list(pool.map(request,coordinates[1:]))
            report["uncached_batch"] = {**stats([r[0] for r in results]),"wall_ms":round((time.perf_counter()-start)*1000,3)}
            start = time.perf_counter()
            results = list(pool.map(request,coordinates))
            report["cached_batch"] = {**stats([r[0] for r in results]),"wall_ms":round((time.perf_counter()-start)*1000,3)}
        registry.close()
        reader.close()
        args.output.parent.mkdir(exist_ok=True,parents=True)
        args.output.write_text(json.dumps(report,indent=2),encoding="utf-8")
        print(json.dumps(report,indent=2))


if __name__ == "__main__":
    main()
