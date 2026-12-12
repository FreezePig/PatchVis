"""Hard process exit proves OS lock release and WAL batch/checkpoint atomicity."""
import json
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from patchvis.api.app import create_app
from patchvis.config import Settings


CHILD = r'''
import json, os, sys, threading
from pathlib import Path
from patchvis.config import Settings
from patchvis.runtime import Runtime
root, phase = Path(sys.argv[1]), sys.argv[2]
rt = Runtime(Settings(data_dir=root/'state', allowed_roots=(root,), batch_size=2))
w = rt.catalog.create_workspace('Crash fixture')['workspace_id']
s = rt.resources.add_source(w, {'kind':'filesystem','root_path':str(root),'name':'inputs'})['source_id']
a = rt.resources.register(w,s,'asset','patch.png')
ref = {k:a[k] for k in ('source_id','asset_id','content_version')}
gate = threading.Event()
def crash(jid,end):
    if not gate.wait(10):
        os._exit(74)
    os._exit(73)
setattr(rt.jobs, phase+'_commit', crash)
j = rt.jobs.submit(w, {'schema_version':'1.0','workspace_id':w,'import_id':'hard-crash',
 'collection_id':'crash','kind':'images','items':[{'external_patch_id':f'p-{i}','asset_ref':ref} for i in range(4)]})
(root/'identity.json').write_text(json.dumps({'wid':w,'jid':j['job_id']}))
gate.set()
rt.jobs.thread.join(15)
os._exit(75)
'''


@pytest.mark.parametrize("phase,expected", [("before", 0), ("after", 2)])
def test_hard_exit_at_commit_boundary(tmp_path, phase, expected):
    Image.new("RGB", (256, 256), "purple").save(tmp_path / "patch.png")
    result = subprocess.run([sys.executable, "-I", "-c", CHILD, str(tmp_path), phase],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 73, result.stdout + result.stderr
    identity = json.loads((tmp_path / "identity.json").read_text())
    wid, jid = identity["wid"], identity["jid"]
    # A new process owns no lock; the old OS lock must already be gone, even after os._exit.
    with TestClient(create_app(Settings(data_dir=tmp_path / "state", allowed_roots=(tmp_path,), batch_size=2))) as client:
        job = client.get(f"/api/v1/jobs/{jid}").json()
        assert job["state"] == "interrupted"
        assert job["checkpoint"] == expected
        page = client.post(f"/api/v1/workspaces/{wid}/patches/query", json={}).json()
        assert page["total"] == expected
        assert client.post(f"/api/v1/jobs/{jid}/resume", json={"mode": "continue"}).status_code == 200
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = client.get(f"/api/v1/jobs/{jid}").json()
            if job["state"] not in {"queued", "running"}:
                break
            time.sleep(0.02)
        assert job["state"] == "succeeded", job
        assert job["checkpoint"] == 4
        assert client.post(f"/api/v1/workspaces/{wid}/patches/query", json={}).json()["total"] == 4
        assert len(job["rows"]) == 4
