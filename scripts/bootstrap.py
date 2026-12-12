"""Create a local test environment using locked, previously validated dependencies."""
from pathlib import Path
import os
import subprocess
import venv

root = Path(__file__).resolve().parents[1]
env = root / ".venv"
if not env.exists():
    venv.create(env, with_pip=True)
python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
subprocess.run([str(python), "-m", "pip", "install", "-r", str(root / "requirements.lock.txt")], cwd=root, check=True)
subprocess.run([str(python), "-m", "pip", "install", "--no-deps", "-e", str(root)], cwd=root, check=True)
npm = "npm.cmd" if os.name == "nt" else "npm"
subprocess.run([npm, "ci"], cwd=root / "frontend", check=True)
subprocess.run([npm, "exec", "playwright", "install", "chromium"], cwd=root / "frontend", check=True)
print("PatchVis test environment is ready. See docs/user-guide.md for launch and verification commands.")
