"""Create an isolated synthetic WSI/H5 fixture for the coordinate workbench.

No project or patient data is read. The caller owns the specified new output
folder and can remove it after stopping the preview that reads these files.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import h5py
import numpy as np
import tifffile


def make_h5(path, coords, ids, *, mpp=.5, size=224, native=.252, parents=None):
    window = round(size * mpp / native)
    coords = np.asarray(coords, dtype=np.int64).reshape(-1, 2)
    with h5py.File(path, "x") as target:
        target["coords"] = coords
        target["grid_indices"] = coords // window
        target["patch_id"] = np.asarray(ids, dtype=np.int64)
        target["tissue_fraction"] = np.linspace(.15, .95, len(coords), dtype=np.float32)
        for name, values in (parents or {}).items():
            target[name] = np.asarray(values, dtype=np.int64)
        target.attrs.update(image_uid="TCGA:synthetic-file-uuid-unrelated-to-filename",
            reference_mpp=mpp, reference_size=size, window_size_level0=window,
            native_mpp_x=native, native_mpp_y=native,
            field_um_x=window * native, field_um_y=window * native,
            effective_reference_mpp=window * native / size, coordinate_system="level0_top_left",
            tissue_threshold=.1, small_upsampling=bool(native > mpp),
            parent_rule="full_containment; -1 means absent or crossing a parent boundary")


def create(root: Path):
    root.mkdir(parents=True, exist_ok=False)
    (root / "slides").mkdir()
    (root / "coords").mkdir()
    (root / "coords" / "deep").mkdir()
    height, width = 1536, 2048
    yy, xx = np.mgrid[:height, :width]
    tissue = ((xx - 950) / 820) ** 2 + ((yy - 760) / 620) ** 2 < 1
    texture = ((xx // 13 + yy // 11) % 19).astype(np.uint8)
    image = np.full((height, width, 3), 248, dtype=np.uint8)
    for channel, base in enumerate((205, 125, 175)):
        image[..., channel][tissue] = (base + texture[tissue]).astype(np.uint8)
    # A synthetic Aperio-style description gives OpenSlide explicit calibration.
    description = ("Aperio Image Library v12.0.0\n"
                   "2048x1536 [0,0 2048x1536] (128x128) RGB|AppMag = 40|MPP = 0.252")
    with tifffile.TiffWriter(root / "slides" / "A.svs") as writer:
        for index, scale in enumerate((1, 2, 4)):
            writer.write(image[::scale, ::scale], tile=(128, 128), photometric="rgb", metadata=None,
                         description=description if index == 0 else None, subfiletype=1 if index else 0)
    window = round(224 * .5 / .252)
    make_h5(root / "coords" / "A_mpp_0p500.h5",
            [[256, 256], [700, 256], [1144, 256], [256, 700], [700, 700], [1144, 700]],
            [2, 10, 91, 2000, 8008, 9007199254740997],
            parents={"parent_" + "mpp_1p000": [0, 0, 1, 0, 0, 1]})
    make_h5(root / "coords" / "A_mpp_1p000.h5", [[0, 0], [889, 0]], [8, 999], mpp=1.)
    make_h5(root / "coords" / "edge.h5", [[0, 0], [width - window + 1, 50], [width + 15, 10]], [7, 80, 300])
    make_h5(root / "coords" / "deep" / "mpp_0p250.h5", [[256, 256]], [400], mpp=.25)
    manifest = {"wsi_dir": "slides", "h5_dir": "coords", "pairs": [
        {"wsi": "slides/A.svs", "h5": "coords/deep/mpp_0p250.h5"}]}
    (root / "patchvis.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return root


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="New empty fixture folder")
    args = parser.parse_args()
    print(create(args.root.resolve()))
