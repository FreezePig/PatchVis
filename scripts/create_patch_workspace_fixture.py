"""Create isolated synthetic inputs for PatchVis UI verification, without upstream data."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image
import tifffile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--coordinate-format", choices=("json", "pathodynamics-h5"), default="json")
    args = parser.parse_args()
    root = args.output.resolve()
    if root.exists() and any(root.iterdir()):
        raise SystemExit("Fixture output must be a new or empty directory")
    for folder in ("slides", "coordinates", "patches"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    y, x = np.mgrid[:1024, :1024]
    cells = ((x // 39 + y // 47) % 2)
    data = np.stack((170 + x % 65, 80 + cells * 55 + y % 40, 155 + (x + y) % 80), axis=-1).astype("uint8")
    with tifffile.TiffWriter(root / "slides" / "synthetic.tif") as writer:
        writer.write(data, photometric="rgb", tile=(128, 128), subifds=1, metadata=None)
        writer.write(data[::2, ::2], photometric="rgb", tile=(128, 128), subfiletype=1, metadata=None)
    Image.fromarray(data[100:356, 100:356]).save(root / "patches" / "001.png")
    manifest = {
        "format": "patchvis-workspace", "version": "1.0",
        "slides": [{"id": "synthetic-slide", "path": "slides/synthetic.tif", "scan_magnification": 40}],
        "coordinate_sets": [{"id": "synthetic-20x", "name": "合成 Slide / 20×", "slide_id": "synthetic-slide", "path": "coordinates/slide.20x.json"}],
        "image_sets": [{"id": "independent-images", "name": "独立图片", "images": [{"id": "loose-001", "path": "patches/001.png"}]}],
    }
    if args.coordinate_format == "pathodynamics-h5":
        import h5py
        uid, size, window, native, reference = "fixture:synthetic-slide", 224, 448, 0.25, 0.5
        coords = np.array([[0, 0], [0, window], [window, window]], dtype=np.int64)
        grid = coords // window
        with h5py.File(root / "coordinates" / "mpp_0p500.h5", "x") as output:
            output.create_dataset("coords", data=coords)
            output.create_dataset("grid_indices", data=grid)
            output.create_dataset("patch_id", data=grid[:, 1] * 3 + grid[:, 0])
            output.create_dataset("tissue_fraction", data=np.array([0.8, 0.5, 0.15], dtype=np.float32))
            output.create_dataset("parent_mpp_1p000", data=np.array([0, -1, 0], dtype=np.int64))
            output.attrs.update(image_uid=uid, coordinate_system="level0_top_left", reference_mpp=reference,
                reference_size=size, window_size_level0=window, native_mpp_x=native, native_mpp_y=native,
                field_um_x=window * native, field_um_y=window * native,
                effective_reference_mpp=window * native / size, tissue_threshold=0.1,
                small_upsampling=False, parent_rule="full_containment; -1 means absent or crossing a parent boundary")
        manifest["slides"] = [{"id": "synthetic-slide", "path": "slides/synthetic.tif", "image_uid": uid}]
        manifest["coordinate_sets"] = [{"id": "synthetic-mpp-0500", "name": "合成 H5 / 0.5 µm/px",
            "slide_id": "synthetic-slide", "path": "coordinates/mpp_0p500.h5", "format": "pathodynamics-h5"}]
    else:
        coordinates = {
            "format": "patchvis-coordinates", "version": "1.0", "slide_id": "synthetic-slide",
            "coordinate_space": "slide_level0", "magnification": 20, "patch_size_px": [256, 256],
            "patches": [{"id": f"coord-{i + 1:03}", "x": px, "y": py} for i, (px, py) in enumerate(((0, 0), (512, 0), (0, 512), (512, 512)))],
        }
        (root / "coordinates" / "slide.20x.json").write_text(json.dumps(coordinates, indent=2) + "\n", encoding="utf-8")
    (root / "patchvis.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Synthetic workspace: {root}")
    print("No PathoDynamics execution or source data used; source TIFF has no objective metadata.")


if __name__ == "__main__":
    main()
