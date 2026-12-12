"""Measure old per-handle and shared ICC reuse on data-only profile files.

Run with python -I from the trusted project, never from an input directory.
This isolates transform construction and conversion; it is not browser timing.
"""
import argparse
import hashlib
import json
from pathlib import Path
import time

from PIL import Image
from patchvis.infrastructure.imaging import _TransformCache, _to_srgb


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profiles', nargs='+', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    assert 1 <= args.repeats <= 20
    results = []
    for path in args.profiles:
        profile = path.read_bytes()
        assert 0 < len(profile) <= 4 * 1024 * 1024
        with Image.new('RGBA', (256, 256), (100, 20, 150, 128)) as image:
            image.info['icc_profile'] = profile
            phases = []
            pixels = []
            for label in ('per_handle_recreated', 'reader_shared'):
                shared = _TransformCache()
                times = []
                for _ in range(args.repeats):
                    cache = {} if label == 'per_handle_recreated' else shared
                    start = time.perf_counter()
                    rgb, evidence = _to_srgb(image, cache)
                    times.append(round((time.perf_counter() - start) * 1000, 3))
                    try:
                        pixels.append(hashlib.sha256(rgb.tobytes()).hexdigest())
                        assert evidence['status'] == 'converted_to_srgb', evidence
                    finally:
                        rgb.close()
                phases.append({'mode': label, 'milliseconds': times})
            assert len(set(pixels)) == 1
            results.append({'profile_file': str(path), 'icc_sha256': hashlib.sha256(profile).hexdigest(),
                            'dimensions': [256, 256], 'rgba': [100, 20, 150, 128],
                            'phases': phases, 'pixel_hash': pixels[0], 'pixels_unchanged': True})
    report = {'scope': 'Local ICC conversion microbenchmark on real CPTAC profiles; no native I/O, network, browser timing, or cold disk claim',
              'results': results}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
