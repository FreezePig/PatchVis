"""Exclusive stage02 H5 writer and independent array verification."""
from __future__ import annotations

from pathlib import Path
import re

import h5py
import numpy as np

from patchvis.application.pathodynamics_h5 import PARENT_RULE
from patchvis.domain.errors import AppError
from patchvis.infrastructure.database import dumps


def safe_filename(value):
    if (not isinstance(value, str) or not value or len(value.encode("utf-8")) > 200
        or value.startswith(".") or value.endswith((" ", "."))
        or any(c in value for c in '/\\:<>"|?*') or any(ord(c) < 32 for c in value)
        or Path(value).suffix.lower() not in {".h5", ".hdf5"}
        or re.match(r"(?i)^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", value)):
        raise AppError("invalid_filename", "Use a safe H5 filename without directories or reserved characters", 422)
    return value


def unique_parent(x, y, window, parent_rows, parent_window):
    found = -1
    for index, row in enumerate(parent_rows):
        if row["warning"]:
            continue
        if (row["x"] <= x and row["y"] <= y and x + window <= row["x"] + parent_window
                and y + window <= row["y"] + parent_window):
            if found != -1:
                return -1
            found = index
    return found


def write_h5(path, attrs, rows, check=lambda: None, progress=lambda n: None, *, parent_names=()):
    n = len(rows)
    # Preserve optional parent arrays even for legitimate empty exports.
    parent_names = sorted(set(parent_names) | {name for row in rows for name in row["parent_rows"]})
    with h5py.File(path, "w") as output:
        output.create_dataset("coords", shape=(n, 2), dtype="int64")
        output.create_dataset("grid_indices", shape=(n, 2), dtype="int64")
        output.create_dataset("patch_id", shape=(n,), dtype="int64")
        output.create_dataset("tissue_fraction", shape=(n,), dtype="float32")
        for name in parent_names:
            output.create_dataset(name, shape=(n,), dtype="int64")
        for name, value in attrs.items():
            output.attrs[name] = dumps(value) if isinstance(value, dict) else value
        if parent_names:
            output.attrs["parent_rule"] = PARENT_RULE
        for start in range(0, n, 4096):
            check()
            batch = rows[start:start + 4096]
            coords = np.asarray([[r["x"], r["y"]] for r in batch], dtype=np.int64)
            end = start + len(batch)
            output["coords"][start:end] = coords
            output["grid_indices"][start:end] = coords // attrs["window_size_level0"]
            output["patch_id"][start:end] = np.asarray([int(r["patch_id"]) for r in batch], dtype=np.int64)
            output["tissue_fraction"][start:end] = np.asarray([r["tissue_fraction"] for r in batch], dtype=np.float32)
            for name in parent_names:
                output[name][start:end] = np.asarray([r["parent_rows"].get(name, -1) for r in batch], dtype=np.int64)
            progress(end)
        output.flush()
    # Independently read every actual dataset, comparing to the row snapshot by ID.
    with h5py.File(path, "r") as actual:
        check()
        assert set(actual) == {"coords", "grid_indices", "patch_id", "tissue_fraction", *parent_names}
        for name in actual:
            assert actual[name].dtype == np.dtype("float32" if name == "tissue_fraction" else "int64")
            assert actual[name].shape == ((n, 2) if name in {"coords", "grid_indices"} else (n,))
        for start in range(0, n, 4096):
            check()
            batch = rows[start:start + 4096]
            stop = start + len(batch)
            ids = actual["patch_id"][start:stop]
            coords = actual["coords"][start:stop]
            grid = actual["grid_indices"][start:stop]
            tissue = actual["tissue_fraction"][start:stop]
            parents = {name: actual[name][start:stop] for name in parent_names}
            for index, expected in enumerate(batch):
                assert int(ids[index]) == int(expected["patch_id"])
                assert coords[index].tolist() == [expected["x"], expected["y"]]
                assert grid[index].tolist() == [expected["x"] // attrs["window_size_level0"], expected["y"] // attrs["window_size_level0"]]
                assert tissue[index] == np.float32(expected["tissue_fraction"])
                for name in parent_names:
                    assert int(parents[name][index]) == expected["parent_rows"].get(name, -1)
