"""Fetch the optional, checksum-pinned OpenSlide M0 sample into a fresh data directory."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import urllib.request

root = Path(__file__).resolve().parents[1]
parent = root / ".downloads"
parent.mkdir(exist_ok=True)
# Each external download gets a new, empty directory; Python code lives in scripts/.
directory = Path(tempfile.mkdtemp(prefix="aperio-cmu-", dir=parent))
path = directory / "CMU-1-Small-Region.svs"
url = "https://openslide.cs.cmu.edu/download/openslide-testdata/Aperio/CMU-1-Small-Region.svs"
expected = "ed92d5a9f2e86df67640d6f92ce3e231419ce127131697fbbce42ad5e002c8a7"
with urllib.request.urlopen(url, timeout=60) as response, path.open("xb") as output:
    while block := response.read(1024 * 1024):
        output.write(block)
with path.open("rb") as stream:
    checksum = hashlib.file_digest(stream, "sha256").hexdigest()
if checksum != expected:
    raise RuntimeError(f"Sample checksum differs; inspect source before using it: {path}")
print(f"Downloaded verified OpenSlide Aperio sample: {path}")
print("Set PATCHVIS_TEST_SVS to this path to include the optional native-format test.")
