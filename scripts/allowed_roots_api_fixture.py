"""Loopback-only API verification fixture with explicitly public test credentials."""
import json
from pathlib import Path

from patchvis.api.app import create_app
from patchvis.config import Settings
import uvicorn

root = Path(__file__).resolve().parents[1] / '.patchvis-qa' / 'allowed-roots-file-20261114'
for name in ('inputs-a', 'inputs-b'):
    (root / name).mkdir(parents=True, exist_ok=True)
policy = root / 'allowed-roots.json'
if not policy.exists():
    policy.write_text(json.dumps({'allowed_roots': [str(root / 'inputs-a')], 'revision': 0}), encoding='utf-8')
settings = Settings(data_dir=root / 'state', config_file=policy,
    api_token='patchvis-allowed-roots-fixture-service', admin_token='patchvis-allowed-roots-fixture-admin')
uvicorn.run(create_app(settings), host='127.0.0.1', port=8004)
