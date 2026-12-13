"""Use the tunnel's local client command without opening SSH, sockets or dialogs."""
from io import BytesIO
import json
import sys
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from conftest import API, PROJECT_ROOT, ok
from patchvis.__main__ import main


@pytest.mark.parametrize("managed", [False, True])
def test_tunnel_client_uses_local_picker_policy(tmp_path, monkeypatch, managed):
    monkeypatch.syspath_prepend(str(PROJECT_ROOT / "scripts"))
    import remote_slide_tunnel as launcher

    for key in ("CONFIG", "ALLOWED_ROOTS", "ADMIN_TOKEN", "API_TOKEN"):
        monkeypatch.delenv("PATCHVIS_" + key, raising=False)
    if managed:
        monkeypatch.setenv("PATCHVIS_ALLOWED_ROOTS", json.dumps([str(tmp_path)]))

    config = tmp_path / "deployment.json"
    config.write_text(json.dumps({"ssh_alias": "test", "local_port": 18011,
                                  "remote_port": 18011, "client_port": 8003}))
    monkeypatch.setattr(sys, "argv", ["launcher", "--config", str(config), "--client", "--existing-service"])
    monkeypatch.setattr(launcher, "signal", Mock())
    processes = Mock()
    processes.Popen.side_effect = [Mock(poll=lambda: None), Mock(poll=lambda: 0, returncode=0)]
    monkeypatch.setattr(launcher, "subprocess", processes)
    opener = Mock()
    opener.open.return_value = BytesIO(b'{"status":"ok","service_id":"test"}')
    monkeypatch.setattr(launcher, "build_opener", Mock(return_value=opener))
    assert launcher.main() == 0

    command = processes.Popen.call_args.args[0]
    assert command[:3] == [sys.executable, "-m", "patchvis"]
    assert processes.Popen.call_args.kwargs == {"cwd": PROJECT_ROOT}
    assert command[command.index("--data-dir") + 1] == str(tmp_path / "client-data")
    monkeypatch.chdir(PROJECT_ROOT)
    monkeypatch.setattr(sys, "argv", command[2:])
    monkeypatch.setattr("patchvis.infrastructure.native_picker.available", lambda: True)
    serve = Mock()
    monkeypatch.setattr("uvicorn.run", serve)
    main()
    assert serve.call_args.kwargs == {"host": "127.0.0.1", "port": 8003}
    app = serve.call_args.args[0]
    with TestClient(app, base_url="http://127.0.0.1:8003", client=("127.0.0.1", 45678)) as api:
        assert ok(api.get(f"{API}/service"))["capabilities"]["native_picker"] is (not managed)
        roots = ok(api.get(f"{API}/filesystem/allowed-roots"))["roots"]
        assert roots == [str(tmp_path if managed else PROJECT_ROOT)]
