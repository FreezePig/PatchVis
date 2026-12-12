"""Isolated real-WSI benchmark service; never writes the user's workspace.

Launched only by the preview configuration. The reset route is test-only and is
not part of PatchVis. It empties encoded/native caches between measured actions.
"""
from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import sqlite3
import sys

import uvicorn

from patchvis.api.app import create_app
from patchvis.config import Settings
from patchvis.infrastructure.imaging import ImageReader

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".patchvis-slide-benchmark"
SOURCE = ROOT / ".patchvis" / "workspace.sqlite3"


def prepare():
    # URI mode=ro also works while the original service owns its WAL database.
    with sqlite3.connect(SOURCE.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT r.*,s.description,s.config FROM resources r JOIN sources s "
            "USING(workspace_id,source_id) WHERE r.kind='slide' AND "
            "json_extract(s.description,'$.kind')='filesystem' ORDER BY r.rowid DESC"
        ).fetchall()
    selected = max(rows, key=lambda row: math.prod(json.loads(row["record"])["metadata"]["dimensions_l0"]))
    record = json.loads(selected["record"])
    connection = json.loads(selected["config"])
    path = Path(connection["root_path"]) / record["relative_locator"]
    if not path.is_file():
        raise RuntimeError("The previously loaded WSI is unavailable")
    STATE.mkdir(exist_ok=True)
    # Use the public registration routes in an isolated database; existing input
    # metadata can be copied directly without warming the native decoder.
    from patchvis.infrastructure.database import Database, dumps
    db = Database(STATE / "workspace.sqlite3")
    wid, sid = "slide-benchmark", record["source_id"]
    def seed(conn):
        conn.execute("INSERT OR IGNORE INTO workspaces VALUES (?,?,'benchmark','ready',NULL)",
                     (wid, "WSI performance acceptance"))
        conn.execute("INSERT OR REPLACE INTO sources VALUES (?,?,?,?)",
                     (wid, sid, selected["description"], selected["config"]))
        conn.execute("INSERT OR REPLACE INTO resources VALUES (?,?,?,?,?,?,?)",
                     (wid, sid, "slide", record["slide_id"], record["content_version"],
                      record["relative_locator"], dumps(record)))
        conn.execute("DELETE FROM view_states WHERE workspace_id=?", (wid,))
    db.write(seed)
    return path


def main():
    path = prepare()
    app = create_app(Settings(data_dir=STATE, allowed_roots=(path.parent,)))

    @app.post("/_benchmark/reset")
    async def reset():
        rt = app.state.runtime
        # Tests first stop the viewer and wait for requests to settle. Also wait
        # for abandoned native threads, whose slots remain reserved until done.
        await asyncio.wait_for(rt.executor._idle.wait(), 30)
        reads = getattr(rt, "image_io", None)
        if reads is not None:
            await asyncio.wait_for(reads._idle.wait(), 30)
        await asyncio.to_thread(rt.cache.clear)
        await asyncio.to_thread(rt.reader.close)
        rt.reader = ImageReader(capacity=8, tile_cache_bytes=rt.settings.native_cache_bytes)
        rt.resources.reader = rt.reader
        return {"encoded": "cleared", "native": "recreated", "os_file_cache": "not flushed"}

    uvicorn.run(app, host="127.0.0.1", port=8002, log_level="warning")


if __name__ == "__main__":
    sys.exit(main())
