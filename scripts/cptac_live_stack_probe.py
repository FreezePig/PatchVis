"""Bounded, read-only sampling over SSH; retain diagnostics only on this client."""
import argparse
import datetime
import json
from pathlib import Path
import subprocess
import time

parser = argparse.ArgumentParser()
parser.add_argument('--pid', required=True, type=int)
parser.add_argument('--seconds', type=int, default=90)
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
assert 1 <= args.seconds <= 300
command = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', 'server211',
    '/root/PatchVis-slide-test-20261112_105027/.venv/bin/py-spy dump '
    f'--pid {args.pid} --nonblocking --json']
rows = []
start = time.monotonic()
started_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
previous = None
print(json.dumps(dict(state='started', pid=args.pid, output=str(args.output))), flush=True)
while time.monotonic() - start < args.seconds:
    elapsed = round(time.monotonic() - start, 3)
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', timeout=10)
        if result.returncode:
            rows.append(dict(at=elapsed, error=result.stderr.strip(), stdout=result.stdout[:300]))
            print(json.dumps(dict(at=elapsed, sample_error=result.stderr.strip()[:160])), flush=True)
            if sum('error' in row for row in rows[-3:]) == 3:
                break
            time.sleep(.5)
            continue
        threads = json.loads(result.stdout)
        rows.append(dict(at=elapsed, threads=threads))
        busy = []
        for thread in threads:
            frames = thread['frames']
            if not frames:
                continue
            if frames[0]['name'] in {'_worker', 'wait', 'run'} and not thread['active']:
                continue
            busy.append(dict(thread=thread['thread_name'], native_id=thread['os_thread_id'],
                active=thread['active'], frames=[f"{f['short_filename']}:{f['line']}:{f['name']}" for f in frames[:7]]))
        signature = json.dumps(busy, sort_keys=True)
        if busy and signature != previous:
            print(json.dumps(dict(at=elapsed, busy=busy)), flush=True)
        previous = signature
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        rows.append(dict(at=elapsed, error=str(exc)))
        print(json.dumps(dict(at=elapsed, sample_error=type(exc).__name__)), flush=True)
    args.output.write_text(json.dumps(dict(started_at=started_at,
        pid=args.pid, samples=rows), indent=2), encoding='utf-8')
    time.sleep(1)
print(json.dumps(dict(state='completed', samples=len(rows), output=str(args.output))), flush=True)
