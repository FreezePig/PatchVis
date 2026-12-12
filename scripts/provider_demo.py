"""Loopback-only resource provider for repeatable two-service integration checks.

Uses an explicitly public development token. Never use this token for deployed data.
"""
from pathlib import Path

from fastapi import FastAPI
import uvicorn

from patchvis.api.app import create_app
from patchvis.config import Settings

root = Path(__file__).resolve().parents[1]
settings = Settings(data_dir=root / ".patchvis-provider", allowed_roots=(root,), api_token="patchvis-local-test-token")
app = create_app(settings)
original_lifespan = app.router.lifespan_context


from contextlib import asynccontextmanager  # noqa: E402


@asynccontextmanager
async def seeded_lifespan(app: FastAPI):
    async with original_lifespan(app):
        rt = app.state.runtime
        workspaces = rt.catalog.workspaces()
        if not workspaces:
            workspace = rt.catalog.create_workspace("Local provider integration fixture")
            wid = workspace["workspace_id"]
            import os
            sample = Path(os.getenv("PATCHVIS_TEST_SVS", str(root / ".downloads" / "aperio-cmu-small" / "CMU-1-Small-Region.svs")))
            folder = sample.parent
            if not sample.exists():
                raise RuntimeError("Download the documented Aperio sample before running the provider fixture")
            source = rt.resources.add_source(wid, {"name": "Official Aperio sample", "kind": "filesystem", "root_path": str(folder)})
            rt.resources.register(wid, source["source_id"], "slide", sample.name)
        yield


app.router.lifespan_context = seeded_lifespan

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001)
