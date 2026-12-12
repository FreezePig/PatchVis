"""Read-only, bounded intake of completed PathoDynamics stage02 coordinates.

All structural and row validation precedes the first import batch. HDF5 is
opened without SWMR and source identity/stat/hash checks detect changing input;
these checks are not a producer completion receipt.
"""
from __future__ import annotations

import hashlib
import math
import os
import re

import h5py
import numpy as np

from patchvis.domain.contracts import Sampling
from patchvis.domain.errors import AppError
from patchvis.domain.physical_scale import validate_physical_scale

H5_MAX_ROWS = 1_000_000
H5_IMPORT_ROWS = 10_000
H5_READ_ROWS = 4096
PARENT_RULE = "full_containment; -1 means absent or crossing a parent boundary"
_REQUIRED = {"coords", "grid_indices", "patch_id", "tissue_fraction"}
_PARENT = re.compile(r"parent_mpp_\d+p\d+\Z")


def _invalid(message):
    raise AppError("invalid_pathodynamics_h5", message, 422)


def _json_attr(value):
    if isinstance(value, np.ndarray):
        return _json_attr(value.tolist())
    if isinstance(value, np.generic):
        return _json_attr(value.item())
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if isinstance(value, (list, tuple)):
        return [_json_attr(v) for v in value]
    if type(value) in {str, bool, int}:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    _invalid("HDF5 attributes must contain finite JSON-compatible values")


def _positive(attrs, name, *, integer=False):
    value = attrs.get(name)
    valid = type(value) is int if integer else type(value) in {int, float}
    try:
        valid = valid and value > 0 and math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        valid = False
    if not valid:
        _invalid(f"Attribute {name} must be a finite positive {'integer' if integer else 'number'}")
    return value


class PathodynamicsH5:
    def __init__(self, path, max_bytes, image_uid):
        self.path, self.max_bytes, self.image_uid = path, max_bytes, image_uid
        self.stream = self.file = None

    @staticmethod
    def _stat(stat):
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    def _unchanged(self, *, rehash=False):
        try:
            changed = (self._stat(os.fstat(self.stream.fileno())) != self.initial_stat
                       or self._stat(self.path.stat()) != self.initial_stat)
        except OSError:
            changed = True
        if changed:
            _invalid("HDF5 source changed or became unavailable during reading; choose a closed, completed stage02 file and rescan")
        if rehash and self._hash() != self.sha256:
            _invalid("HDF5 source bytes changed during reading; choose a closed, completed stage02 file and rescan")
        # A writer could run while the hash was being calculated.
        if rehash:
            self._unchanged()

    def _hash(self):
        self.stream.seek(0)
        checksum, total = hashlib.sha256(), 0
        while block := self.stream.read(1024 * 1024):
            total += len(block)
            if total > self.max_bytes:
                _invalid(f"HDF5 exceeds the {self.max_bytes}-byte input limit")
            checksum.update(block)
        return checksum.hexdigest()

    def __enter__(self):
        try:
            self.stream = self.path.open("rb")
            self.initial_stat = self._stat(os.fstat(self.stream.fileno()))
            if self.initial_stat[2] > self.max_bytes:
                _invalid(f"HDF5 exceeds the {self.max_bytes}-byte input limit")
            self._unchanged()
            self.sha256 = self._hash()
            self._unchanged()
            self.file = h5py.File(self.stream, "r")
            self._structure()
            self._attributes()
            self._prescan()
            self._unchanged(rehash=True)
            return self
        except AppError:
            self.close()
            raise
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError) as exc:
            self.close()
            _invalid(f"Cannot read a valid stage02 coordinate HDF5: {exc}")

    def close(self):
        if self.file is not None:
            self.file.close()
            self.file = None
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self._unchanged(rehash=True)
        finally:
            self.close()

    def _structure(self):
        names = set(self.file.keys())
        # Inspect links before resolving any object, including unexpected names.
        for name in names:
            if not isinstance(self.file.get(name, getlink=True), h5py.HardLink):
                _invalid(f"Dataset {name} must be an internal HardLink; soft/external links are forbidden")
        unexpected = names - _REQUIRED
        if any(not _PARENT.fullmatch(name) for name in unexpected):
            _invalid("Expected only stage02 coordinate datasets and optional parent_mpp_* row indices; feature/mask HDF5 is not supported")
        if not _REQUIRED <= names:
            _invalid("Stage02 HDF5 requires coords, grid_indices, patch_id and tissue_fraction; feature/mask HDF5 is not coordinate input")
        self.parents = sorted(unexpected)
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
            _invalid(f"HDF5 has {self.nrows} rows; H5_MAX_ROWS={H5_MAX_ROWS} is a hard limit, without truncation")
        for name, dataset in self.datasets.items():
            shape = (self.nrows, 2) if name in {"coords", "grid_indices"} else (self.nrows,)
            if dataset.shape != shape:
                _invalid(f"Dataset {name} must have shape {list(shape)} and the same N as coords")

    def _attributes(self):
        self.attrs = {name: _json_attr(value) for name, value in self.file.attrs.items()}
        attrs = self.attrs
        if not isinstance(attrs.get("image_uid"), str) or attrs["image_uid"] != self.image_uid:
            _invalid("HDF5 attrs.image_uid must exactly match slide.image_uid (or slide.id when omitted)")
        if attrs.get("coordinate_system") != "level0_top_left":
            _invalid("coordinate_system must be level0_top_left")
        reference = _positive(attrs, "reference_mpp")
        size = _positive(attrs, "reference_size", integer=True)
        window = _positive(attrs, "window_size_level0", integer=True)
        native = [_positive(attrs, "native_mpp_x"), _positive(attrs, "native_mpp_y")]
        fields = [_positive(attrs, "field_um_x"), _positive(attrs, "field_um_y")]
        effective = _positive(attrs, "effective_reference_mpp")
        threshold = attrs.get("tissue_threshold")
        if type(threshold) not in {int, float} or not math.isfinite(threshold) or not 0 <= threshold <= 1:
            _invalid("tissue_threshold must be a finite number in [0,1]")
        if (self.parents or "parent_rule" in attrs) and attrs.get("parent_rule") != PARENT_RULE:
            _invalid(f"parent_rule must be {PARENT_RULE!r}; parent values are coarse-HDF5 row indices, not patch IDs")
        try:
            Sampling(output_size_px=[size, size])
            self.physical_scale = validate_physical_scale({"source": "pathodynamics-h5",
                "reference_mpp": reference, "native_mpp": native,
                "effective_mpp": [effective, window * native[1] / size], "field_um": fields,
                "small_upsampling": attrs.get("small_upsampling")},
                {"x": 0, "y": 0, "width": window, "height": window}, [size, size], {})
        except (AppError, ValueError, TypeError, OverflowError) as exc:
            _invalid(f"Inconsistent stage02 physical attributes: {exc}")

    def _chunks(self, start, stop):
        for offset in range(start, stop, H5_READ_ROWS):
            self._unchanged()
            end = min(offset + H5_READ_ROWS, stop)
            yield offset, {name: dataset[offset:end] for name, dataset in self.datasets.items()}
            self._unchanged()

    def _prescan(self):
        seen = set()
        window = self.attrs["window_size_level0"]
        for offset, chunk in self._chunks(0, self.nrows):
            if np.any(chunk["coords"] < 0) or np.any(chunk["grid_indices"] < 0) or np.any(chunk["patch_id"] < 0):
                _invalid(f"Coordinates, grid indices and patch IDs must be nonnegative (chunk starting row {offset})")
            if not np.array_equal(chunk["grid_indices"], chunk["coords"] // window):
                _invalid(f"grid_indices must equal coords // window_size_level0 (chunk starting row {offset})")
            fractions = chunk["tissue_fraction"]
            if not np.all(np.isfinite(fractions) & (fractions >= 0) & (fractions <= 1)):
                _invalid(f"tissue_fraction must be finite in [0,1] (chunk starting row {offset})")
            for name in self.parents:
                if np.any(chunk[name] < -1):
                    _invalid(f"{name} must contain coarse-HDF5 row indices >= -1")
            for patch_id in chunk["patch_id"]:
                key = int(patch_id)
                if key in seen:
                    _invalid(f"Duplicate patch_id {key}; no patches from this file were submitted")
                seen.add(key)

    def batches(self, rows=H5_IMPORT_ROWS):
        """Retain at most one canonical import's source rows, never all datasets."""
        if type(rows) is not int or not 1 <= rows <= 100_000:
            _invalid("H5_IMPORT_ROWS must be between 1 and 100000")
        for start in range(0, max(1, self.nrows), rows):
            stop = min(start + rows, self.nrows)
            batch = []
            try:
                for offset, chunk in self._chunks(start, stop):
                    for i in range(len(chunk["patch_id"])):
                        batch.append({"source_row": offset + i, "coords": [int(v) for v in chunk["coords"][i]],
                            "grid_indices": [int(v) for v in chunk["grid_indices"][i]],
                            "patch_id": int(chunk["patch_id"][i]), "tissue_fraction": float(chunk["tissue_fraction"][i]),
                            "parent_rows": {name: int(chunk[name][i]) for name in self.parents}})
                self._unchanged(rehash=stop == self.nrows)
            except (OSError, ValueError, RuntimeError) as exc:
                _invalid(f"HDF5 could not be read consistently: {exc}")
            yield batch
