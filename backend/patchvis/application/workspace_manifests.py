"""Explicit, root-relative PatchVis workspace and coordinate file intake."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import PureWindowsPath
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from patchvis.application.catalog import digest
from patchvis.domain.contracts import NonemptyString, OutputDimension, Sampling
from patchvis.domain.errors import AppError
from patchvis.domain.geometry import normalize_geometry
from patchvis.domain.magnification import scan_magnification
from patchvis.domain.physical_scale import objective_power, validate_physical_scale

INPUT_FORMAT = "patchvis-workspace/1.0"
MANIFEST_FILE = "patchvis.json"
PositiveNumber = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]
TargetMagnification = Annotated[float, Field(strict=True, gt=0, le=1000, allow_inf_nan=False)]


def _unique(items, label):
    ids = [item.id for item in items]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate {label} id")


class _Document(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @model_validator(mode="after")
    def omitted_not_null(self):
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Optional fields may be omitted but cannot be null")
        return self


class Slide(_Document):
    id: NonemptyString
    path: NonemptyString
    scan_magnification: PositiveNumber | None = None
    image_uid: Annotated[str, Field(strict=True, min_length=1)] | None = None


class CoordinateSet(_Document):
    id: NonemptyString
    name: NonemptyString | None = None
    slide_id: NonemptyString
    path: NonemptyString
    format: Literal["patchvis-json", "pathodynamics-h5"] | None = None


class Image(_Document):
    id: NonemptyString
    path: NonemptyString


class ImageSet(_Document):
    id: NonemptyString
    name: NonemptyString | None = None
    images: list[Image] = Field(max_length=100_000)

    @model_validator(mode="after")
    def unique_images(self):
        _unique(self.images, "image")
        return self


class WorkspaceManifest(_Document):
    format: Literal["patchvis-workspace"]
    version: Literal["1.0"]
    slides: list[Slide] = Field(default_factory=list)
    coordinate_sets: list[CoordinateSet] = Field(default_factory=list)
    image_sets: list[ImageSet] = Field(default_factory=list)

    @model_validator(mode="after")
    def references(self):
        _unique(self.slides, "slide")
        _unique([*self.coordinate_sets, *self.image_sets], "collection")
        if not self.coordinate_sets and not self.image_sets:
            raise ValueError("At least one coordinate_set or image_set is required")
        slide_ids = {slide.id for slide in self.slides}
        for entry in self.coordinate_sets:
            if entry.slide_id not in slide_ids:
                raise ValueError(f"Coordinate set {entry.id} references unknown slide_id {entry.slide_id}")
        return self


class Coordinate(_Document):
    id: NonemptyString
    x: Annotated[int, Field(strict=True, ge=0)]
    y: Annotated[int, Field(strict=True, ge=0)]
    metadata: dict[str, Any] = Field(default_factory=dict)


class Coordinates(_Document):
    format: Literal["patchvis-coordinates"]
    version: Literal["1.0"]
    slide_id: NonemptyString
    coordinate_space: Literal["slide_level0"]
    magnification: TargetMagnification
    patch_size_px: Annotated[list[OutputDimension], Field(min_length=2, max_length=2)]
    patches: list[Coordinate] = Field(max_length=100_000)

    @model_validator(mode="after")
    def bounds_and_ids(self):
        Sampling(output_size_px=self.patch_size_px)
        _unique(self.patches, "patch")
        return self


def _validate(model, data, code):
    try:
        return model.model_validate(data).model_dump(exclude_none=True)
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'document'}: {e['msg']}"
                            for e in exc.errors(include_input=False, include_url=False)[:5])
        raise AppError(code, details, 422) from exc


def resource_ref(record):
    key = "slide_id" if record["kind"] == "slide" else "asset_id"
    return {"source_id": record["source_id"], key: record[key], "content_version": record["content_version"]}


class WorkspaceManifests:
    def __init__(self, resources, max_bytes):
        self.resources, self.max_bytes = resources, max_bytes

    def path(self, root, locator):
        # Reject traversal lexically too, including Windows absolute/drive paths
        # when a workspace is being opened on another platform.
        relative = locator.replace("\\", "/")
        if relative.startswith("/") or PureWindowsPath(locator).drive or ".." in relative.split("/"):
            raise AppError("invalid_locator", f"Workspace path {locator!r} must be relative without '..'", 403)
        return self.resources.safe_path(str(root), relative)

    def _read(self, root, locator, code):
        path = self.path(root, locator)
        try:
            with path.open("rb") as stream:
                content = stream.read(self.max_bytes + 1)
            if len(content) > self.max_bytes:
                raise AppError(code, f"JSON file exceeds the {self.max_bytes}-byte input limit", 422)
            def invalid_constant(value):
                raise ValueError(f"Non-finite JSON number {value}")
            return json.loads(content.decode("utf-8-sig"), parse_constant=invalid_constant), hashlib.sha256(content).hexdigest()
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise AppError(code, f"{locator} must contain valid finite JSON: {exc}", 422) from exc
        except OSError as exc:
            raise AppError("resource_unavailable", f"Workspace input file is unavailable: {locator}", 404, True) from exc

    def load(self, root, *, required=False):
        path = self.path(root, MANIFEST_FILE)
        if not path.exists() and not (root / MANIFEST_FILE).is_symlink():
            if required:
                raise AppError("invalid_workspace_manifest", "patchvis.json is missing from this Patch workspace", 422)
            return None
        raw, _ = self._read(root, MANIFEST_FILE, "invalid_workspace_manifest")
        manifest = _validate(WorkspaceManifest, raw, "invalid_workspace_manifest")
        # This is declaration validation only: no directory traversal or image IO.
        for entry in [*manifest["slides"], *manifest["coordinate_sets"],
                      *(image for group in manifest["image_sets"] for image in group["images"])]:
            self.path(root, entry["path"])
        return manifest

    @staticmethod
    def _canonical(wid, root, entry, kind, name, items, provenance):
        manifest = {"schema_version": "1.0", "workspace_id": wid, "collection_id": entry["id"],
                    "collection_name": name, "kind": kind, "items": items, "input_provenance": provenance}
        if kind == "coordinates":
            manifest["coordinate_space"] = {"name": "slide_level0", "units": "pixel",
                                             "origin": "top_left", "bounds": "half_open"}
        manifest["import_id"] = "directory-" + digest({"root": str(root), "manifest": manifest})
        return manifest

    def coordinate_imports(self, wid, root, entry, slide, record):
        """Yield one JSON import or bounded HDF5 parts in the same collection."""
        detail = {"slide_name": PureWindowsPath(slide["path"].replace("/", "\\")).name}
        if entry.get("format", "patchvis-json") != "pathodynamics-h5":
            canonical, target = self.coordinates(wid, root, entry, slide, record)
            yield canonical, {**detail, "magnification": target}
            return
        if record is None:
            raise AppError("resource_unavailable", f"Slide {entry['slide_id']} could not be registered", 422)
        from patchvis.application import pathodynamics_h5

        path = self.path(root, entry["path"])
        with pathodynamics_h5.PathodynamicsH5(path, self.max_bytes, slide.get("image_uid", slide["id"])) as document:
            attrs = document.attrs
            size, window = attrs["reference_size"], attrs["window_size_level0"]
            scale = deepcopy(document.physical_scale)
            objective = objective_power(slide, record["metadata"])
            if objective:
                scale.update(objective)
                scale["effective_magnification"] = [objective["objective_power"] * size / window] * 2
            scale = validate_physical_scale(scale, {"x": 0, "y": 0, "width": window, "height": window},
                                            [size, size], record["metadata"])
            rows_per_part = pathodynamics_h5.H5_IMPORT_ROWS
            if type(rows_per_part) is not int or not 1 <= rows_per_part <= 100_000:
                raise AppError("invalid_pathodynamics_h5", "H5_IMPORT_ROWS must be between 1 and 100000", 422)
            parts = max(1, (document.nrows + rows_per_part - 1) // rows_per_part)
            name = entry.get("name") or f"{entry['slide_id']} · {attrs['reference_mpp']:g} mpp · {size}×{size}"
            provenance = {"workspace_manifest": MANIFEST_FILE, "coordinate_set": deepcopy(entry),
                "slide": deepcopy(slide), "coordinate_format": "pathodynamics-h5",
                "coordinate_file_sha256": document.sha256, "h5_attrs": attrs,
                "slide_ref": resource_ref(record)}
            for part, batch in enumerate(document.batches(rows_per_part), 1):
                items = []
                for row in batch:
                    x, y = row["coords"]
                    source_row = {key: value for key, value in row.items() if key != "coords"}
                    items.append({"external_patch_id": str(row["patch_id"]), "slide_ref": resource_ref(record),
                        "geometry_l0": {"x": x, "y": y, "width": window, "height": window},
                        "sampling": {"output_size_px": [size, size]}, "physical_scale": deepcopy(scale),
                        "metadata": deepcopy(source_row),
                        "input_provenance": {**deepcopy(provenance), **deepcopy(source_row), "coords": row["coords"]}})
                canonical = self._canonical(wid, root, entry, "coordinates", name, items,
                    {**provenance, "part": part, "parts": parts,
                     "source_row_start": (part - 1) * rows_per_part,
                     "source_row_stop": min(part * rows_per_part, document.nrows)})
                yield canonical, {**detail, "reference_mpp": attrs["reference_mpp"],
                    "source_format": "pathodynamics-h5", "part": part, "parts": parts}

    def coordinates(self, wid, root, entry, slide, record):
        if PureWindowsPath(entry["path"]).suffix.lower() in {".h5", ".hdf5"}:
            raise AppError("invalid_coordinates", "HDF5 coordinate input requires explicit format: pathodynamics-h5; file semantics are never inferred", 422)
        raw, checksum = self._read(root, entry["path"], "invalid_coordinates")
        document = _validate(Coordinates, raw, "invalid_coordinates")
        if document["slide_id"] != entry["slide_id"]:
            raise AppError("invalid_coordinates", "Coordinate file slide_id must match its workspace coordinate_set", 422)
        if record is None:
            raise AppError("resource_unavailable", f"Slide {entry['slide_id']} could not be registered", 422)
        scan, scan_source = scan_magnification(slide, record["metadata"])
        target, size = document["magnification"], document["patch_size_px"]
        if target > scan:
            raise AppError("unsupported_magnification", f"Target magnification {target:g}× exceeds scan {scan:g}×; upsampling is unsupported", 422)
        header = {key: deepcopy(value) for key, value in raw.items() if key != "patches"}
        items = []
        for patch, original in zip(document["patches"], raw["patches"]):
            geometry, rounding = normalize_geometry({"x": patch["x"], "y": patch["y"],
                "width": size[0] * scan / target, "height": size[1] * scan / target})
            items.append({"external_patch_id": patch["id"], "slide_ref": resource_ref(record),
                "geometry_l0": geometry, "sampling": {"output_size_px": size}, "metadata": patch["metadata"],
                "magnification": {"target": target, "scan": scan, "scan_source": scan_source,
                    "effective": [scan * size[0] / geometry["width"], scan * size[1] / geometry["height"]]},
                "input_provenance": {"workspace_manifest": MANIFEST_FILE, "slide": deepcopy(slide),
                    "coordinate_set": deepcopy(entry), "coordinate_header": header, "patch": deepcopy(original),
                    "normalization_report": rounding}})
        name = entry.get("name") or f"{entry['slide_id']} · {target:g}× · {size[0]}×{size[1]}"
        return self._canonical(wid, root, entry, "coordinates", name, items,
            {"workspace_manifest": MANIFEST_FILE, "coordinate_set": entry, "slide": slide,
             "coordinate_file_sha256": checksum}), target

    def images(self, wid, root, entry, records):
        items = []
        for image in entry["images"]:
            record = records.get(("asset", image["path"]))
            items.append({"external_patch_id": image["id"], "asset_ref": resource_ref(record) if record else None,
                "input_provenance": {"workspace_manifest": MANIFEST_FILE, "image_set_id": entry["id"],
                                     "image": deepcopy(image)}})
        return self._canonical(wid, root, entry, "images", entry.get("name") or entry["id"], items,
                               {"workspace_manifest": MANIFEST_FILE, "image_set": entry})
