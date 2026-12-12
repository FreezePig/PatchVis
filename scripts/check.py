"""Repeatable backend, browser-state and production-build checks; optionally live e2e."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--e2e", action="store_true", help="Also run Playwright against already running API/web")
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
(root / "reports").mkdir(exist_ok=True)
commands = [
    ([sys.executable, "-m", "ruff", "check", "backend"], root),
    ([sys.executable, "-I", "-m", "pytest", "--cov=patchvis", "--cov-report=term-missing", "--cov-report=xml:reports/coverage.xml",
      "--junitxml=reports/backend-tests.xml"], root),
    (["npm.cmd" if os.name == "nt" else "npm", "test"], root / "frontend"),
    (["npm.cmd" if os.name == "nt" else "npm", "run", "build"], root / "frontend"),
]
if args.e2e:
    commands.append((["npm.cmd" if os.name == "nt" else "npm", "run", "test:e2e"], root / "frontend"))
for command, folder in commands:
    print("Running:", " ".join(command), flush=True)
    subprocess.run(command, cwd=folder, check=True)
print("All requested checks passed.")
