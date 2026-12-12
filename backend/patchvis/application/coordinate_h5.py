"""Read-only stage02 intake with row-level geometry diagnostics.

The legacy reader remains strict for its existing callers. This wrapper reuses
its closed-file/hash guards, but trusts the H5 UID and handles geometry per row.
"""
from __future__ import annotations

import hashlib
import math
import re

import h5py
import numpy as np

from patchvis.application.pathodynamics_h5 import (
    H5_MAX_ROWS, H5_READ_ROWS, PARENT_RULE, PathodynamicsH5, _invalid, _json_attr, _positive,
)
from patchvis.domain.contracts import Sampling
from patchvis.domain.physical_scale import validate_physical_scale

PARENT_NAME = re.compile(r"parent_mpp_\d+p\d+\Z")


class CoordinateCancelled(Exception):
    """Cooperative cancellation, never a successful empty collection."""


def geometry_warning(x, y, window, width, height):
    excess = max(0, -x, -y, x + window - width, y + window - height)
    if not excess:
        return None
    severity = "minor" if excess <= 1 else "major"
    return f"{severity} boundary anomaly: {excess} level-0 pixel(s) outside WSI; original coordinates retained"


def calibrated_attrs(attrs, metadata):
    """Fill absent physical measurements only from known native calibration."""
    attrs = dict(attrs)
    native_source = "h5"
    for axis in ("x", "y"):
        key = f"native_mpp_{axis}"
        if key not in attrs:
            value = metadata.get(f"mpp_{axis}")
            if type(value) in {int, float} and math.isfinite(value) and value > 0:
                attrs[key] = value
                native_source = "slide_metadata"
    if all(f"native_mpp_{axis}" in attrs for axis in ("x", "y")):
        for axis in ("x", "y"):
            native = _positive(attrs, f"native_mpp_{axis}")
            attrs.setdefault(f"field_um_{axis}", attrs["window_size_level0"] * native)
        attrs.setdefault("effective_reference_mpp", attrs["field_um_x"] / attrs["reference_size"])
        attrs.setdefault("small_upsampling", attrs["native_mpp_x"] > attrs["reference_mpp"])
        if native_source != "h5":
            attrs["calibration_source"] = native_source
    return attrs


def extension_reasons(attrs):
    missing = [name for name in ("native_mpp_x", "native_mpp_y", "field_um_x", "field_um_y",
        "effective_reference_mpp", "small_upsampling") if name not in attrs]
    reasons = ["Missing physical calibration: " + ", ".join(missing)] if missing else []
    return reasons


class CoordinateH5(PathodynamicsH5):
    def __init__(self, path, max_bytes, metadata, check=lambda: None):
        super().__init__(path, max_bytes, None)
        self.metadata, self.check = metadata, check

    def _hash(self):
        self.stream.seek(0)
        checksum, total = hashlib.sha256(), 0
        while block := self.stream.read(1024 * 1024):
            self.check()
            total += len(block)
            if total > self.max_bytes:
                _invalid(f"HDF5 exceeds the {self.max_bytes}-byte input limit")
            checksum.update(block)
        return checksum.hexdigest()

    def __enter__(self):
        try:
            return super().__enter__()
        except BaseException:
            self.close()
            raise

    def _structure(self):
        names = set(self.file.keys())
        # Resolve no links before inspecting ALL names, even unknown datasets.
        for name in names:
            if not isinstance(self.file.get(name, getlink=True), h5py.HardLink):
                _invalid(f"Dataset {name} must be an internal HardLink; indirect links are forbidden")
        required = {"coords", "grid_indices", "tissue_fraction"}
        extra = names - required - {"patch_id"}
        if not required <= names or any(not PARENT_NAME.fullmatch(n) for n in extra):
            _invalid("Expected root coords, grid_indices, tissue_fraction, optional patch_id and parent_mpp_* datasets")
        self.parents = sorted(extra)
        self.derived_ids = "patch_id" not in names
        self.datasets = {}
        for name in sorted(names):
            dataset = self.file[name]
            if not isinstance(dataset, h5py.Dataset):
                _invalid(f"{name} must be a root dataset")
            if dataset.is_virtual or dataset.id.get_create_plist().get_external_count():
                _invalid(f"Dataset {name} cannot use virtual or external storage")
            kind, width = ("f", 4) if name == "tissue_fraction" else ("i", 8)
            if dataset.dtype.kind != kind or dataset.dtype.itemsize != width:
                _invalid(f"Dataset {name} must have {'float32' if kind == 'f' else 'int64'} dtype")
            self.datasets[name] = dataset
        coords = self.datasets["coords"]
        if len(coords.shape) != 2 or coords.shape[1] != 2:
            _invalid("coords must have shape [N,2]")
        self.nrows = coords.shape[0]
        if self.nrows > H5_MAX_ROWS:
            _invalid(f"HDF5 exceeds the {H5_MAX_ROWS}-row limit; no truncation is performed")
        for name, dataset in self.datasets.items():
            shape = (self.nrows, 2) if name in {"coords", "grid_indices"} else (self.nrows,)
            if dataset.shape != shape:
                _invalid(f"Dataset {name} must have shape {list(shape)} and the same N as coords")

    def _attributes(self):
        self.attrs = {name: _json_attr(value) for name, value in self.file.attrs.items()}
        if not isinstance(self.attrs.get("image_uid"), str) or not self.attrs["image_uid"].strip():
            _invalid("HDF5 attrs.image_uid must be nonempty metadata")
        # The UID passed to legacy validation is the ACTUAL attribute, never a WSI name.
        self.image_uid = self.attrs["image_uid"]
        if self.attrs.get("coordinate_system") != "level0_top_left":
            _invalid("coordinate_system must be level0_top_left")
        for name in ("reference_size", "window_size_level0"):
            if _positive(self.attrs, name, integer=True) > 2**63 - 1:
                _invalid(f"Attribute {name} exceeds int64")
        _positive(self.attrs, "reference_mpp")
        for name in ("native_mpp_x", "native_mpp_y", "field_um_x", "field_um_y", "effective_reference_mpp"):
            if name in self.attrs:
                _positive(self.attrs, name)
        if "small_upsampling" in self.attrs and type(self.attrs["small_upsampling"]) is not bool:
            _invalid("small_upsampling must be a boolean")
        Sampling(output_size_px=[self.attrs["reference_size"]] * 2)
        threshold = self.attrs.get("tissue_threshold")
        if type(threshold) not in {int, float} or not math.isfinite(threshold) or not 0 <= threshold <= 1:
            _invalid("tissue_threshold must be a finite number in [0,1]")
        if (self.parents or "parent_rule" in self.attrs) and self.attrs.get("parent_rule") != PARENT_RULE:
            _invalid(f"parent_rule must be {PARENT_RULE!r}")
        self.attrs = calibrated_attrs(self.attrs, self.metadata)
        if all(key in self.attrs for key in ("native_mpp_x", "native_mpp_y", "field_um_x", "field_um_y",
                "effective_reference_mpp", "small_upsampling")):
            attrs = self.attrs
            validate_physical_scale({"source": "pathodynamics-h5", "reference_mpp": attrs["reference_mpp"],
                "native_mpp": [attrs["native_mpp_x"], attrs["native_mpp_y"]],
                "effective_mpp": [attrs["effective_reference_mpp"], attrs["field_um_y"] / attrs["reference_size"]],
                "field_um": [attrs["field_um_x"], attrs["field_um_y"]],
                "small_upsampling": attrs["small_upsampling"]},
                {"x": 0, "y": 0, "width": attrs["window_size_level0"], "height": attrs["window_size_level0"]},
                [attrs["reference_size"]] * 2, {})
        if self.derived_ids:
            self.attrs["patch_id_source"] = "derived from zero-based source row"

    def _chunks(self, start, stop):
        for offset in range(start, stop, H5_READ_ROWS):
            self.check()
            self._unchanged()
            end = min(offset + H5_READ_ROWS, stop)
            chunk = {name: dataset[offset:end] for name, dataset in self.datasets.items()}
            if self.derived_ids:
                chunk["patch_id"] = np.arange(offset, end, dtype=np.int64)
            yield offset, chunk
            self._unchanged()

    def _prescan(self):
        seen = set()
        window = self.attrs["window_size_level0"]
        for offset, chunk in self._chunks(0, self.nrows):
            if not np.array_equal(chunk["grid_indices"], chunk["coords"] // window):
                _invalid(f"grid_indices must equal coords // window_size_level0 (source row {offset})")
            fractions = chunk["tissue_fraction"]
            if not np.all(np.isfinite(fractions) & (fractions >= 0) & (fractions <= 1)):
                _invalid(f"tissue_fraction must be finite in [0,1] (source row {offset})")
            for name in self.parents:
                if np.any(chunk[name] < -1):
                    _invalid(f"{name} must contain coarse-HDF5 row indices >= -1")
            for value in chunk["patch_id"]:
                key = int(value)
                if key < 0 or key in seen:
                    _invalid(f"Negative or duplicate patch_id {key}; no rows from this file were opened")
                seen.add(key)

    def read_rows(self, width, height, policy):
        rows, warnings, skipped, warning_count, max_id = [], [], 0, 0, -1
        window = self.attrs["window_size_level0"]
        for batch in self.batches():
            self.check()
            for original in batch:
                pid = original["patch_id"]
                max_id = max(max_id, pid)
                x, y = original["coords"]
                warning = geometry_warning(x, y, window, width, height)
                if warning:
                    warning_count += 1
                    if len(warnings) < 20:
                        warnings.append({"patch_id": str(pid), "source_row": original["source_row"], "reason": warning})
                    if policy == "skip":
                        skipped += 1
                        continue
                rows.append({"patch_id": str(pid), "x": x, "y": y, "source_row": original["source_row"],
                    "grid_indices": original["grid_indices"], "tissue_fraction": original["tissue_fraction"],
                    "parent_rows": original["parent_rows"], "warning": warning})
        return rows, {"source_count": self.nrows, "skipped_count": skipped,
            "warning_count": warning_count, "warnings": warnings}, max_id + 1
