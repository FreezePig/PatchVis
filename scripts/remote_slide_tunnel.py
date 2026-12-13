"""Start an existing remote slide deployment and keep its SSH tunnel open.

The deployment JSON contains paths and ports, never the API token. Closing this
process stops the tunnel and optional local client; the remote screen stays running.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


REMOTE_START = """
import json, pathlib, socket, subprocess, sys
root, name, port = pathlib.Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
status = json.loads((root / 'logs/setup.status.json').read_text())
if status.get('exit_code') != 0:
    raise SystemExit('Remote setup is incomplete; inspect ' + str(root / 'logs/setup.stderr.log'))
screens = subprocess.run(['screen', '-ls'], capture_output=True, text=True).stdout
if any(line.split()[0].partition('.')[2] == name for line in screens.splitlines() if line.split()):
    print('Remote screen already running: ' + name, flush=True)
else:
    with socket.socket() as probe:
        if probe.connect_ex(('127.0.0.1', port)) == 0:
            raise SystemExit('Remote port is already occupied; refusing to start another service')
    subprocess.run(['screen', '-dmS', name, str(root / '.venv/bin/python'), '-I',
                    str(root / 'control/run_service.py')], check=True)
    print('Started remote screen: ' + name, flush=True)
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--client', action='store_true', help='Also serve the isolated local workspace')
    parser.add_argument('--existing-service', action='store_true',
                        help='Only connect to an already running API; do not execute remote shell commands')
    args = parser.parse_args()
    config_path = args.config.resolve()
    config = json.loads(config_path.read_text(encoding='utf-8'))
    client = None
    ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15']
    if not args.existing_service:
        remote_command = shlex.join(['python3', '-c', REMOTE_START, config['remote_root'],
                                     config['screen_name'], str(config['remote_port'])])
        subprocess.run([*ssh, config['ssh_alias'], remote_command], check=True, timeout=30)
    local_port, remote_port = config['local_port'], config['remote_port']
    tunnel = subprocess.Popen([
        *ssh, '-N', '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=30',
        '-o', 'ServerAliveCountMax=3', '-L', f'127.0.0.1:{local_port}:127.0.0.1:{remote_port}',
        config['ssh_alias'],
    ])

    def stop(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    opener = build_opener(ProxyHandler({}))
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if tunnel.poll() is not None:
                raise RuntimeError(f'SSH tunnel exited with status {tunnel.returncode}')
            try:
                with opener.open(f'http://127.0.0.1:{local_port}/api/v1/health', timeout=2) as response:
                    health = json.load(response)
                if health.get('status') == 'ok':
                    print(f'PatchVis tunnel ready: http://127.0.0.1:{local_port} '
                          f"({health['service_id']})", flush=True)
                    if not args.client:
                        return tunnel.wait()
                    repo = Path(__file__).resolve().parents[1]
                    # cwd supplies the default root. An explicit grant would disable local dialogs.
                    client = subprocess.Popen([
                        sys.executable, '-m', 'patchvis', '--host', '127.0.0.1',
                        '--port', str(config['client_port']), '--data-dir',
                        str(config_path.parent / 'client-data'),
                    ], cwd=repo)
                    while client.poll() is None and tunnel.poll() is None:
                        time.sleep(0.5)
                    if client.poll() is not None:
                        return client.returncode
                    raise RuntimeError(f'SSH tunnel exited with status {tunnel.returncode}')
            except (URLError, TimeoutError, OSError, ValueError):
                time.sleep(0.5)
        raise RuntimeError('Remote service did not become healthy; inspect remote service logs')
    except KeyboardInterrupt:
        return 0
    finally:
        for process in (client, tunnel):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr, flush=True)
        sys.exit(1)
