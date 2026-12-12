from __future__ import annotations

import hashlib
from copy import deepcopy

from pydantic import ValidationError

from patchvis.domain.contracts import AssetRef, Geometry, Sampling, SlideRef
from patchvis.domain.errors import AppError
from patchvis.domain.geometry import build_recipe, patch_transform, validate_transform
from patchvis.domain.magnification import validate_magnification
from patchvis.domain.physical_scale import validate_physical_scale
from patchvis.infrastructure.database import dumps, loads
from patchvis.infrastructure.resources import new_id, required_string


def digest(data):
    return hashlib.sha256(dumps(data).encode()).hexdigest()


def validate(model, data):
    try:
        return model.model_validate(data).model_dump(mode="json")
    except ValidationError as exc:
        raise AppError("invalid_input", str(exc), 422) from exc


class Catalog:
    def __init__(self, db, resources, service_id):
        self.db, self.resources, self.service_id = db, resources, service_id

    def workspace(self, wid):
        row = self.db.read(lambda db: db.execute(self._workspace_select() + " WHERE w.workspace_id=?", (wid,)).fetchone())
        if row is None or row["state"] != "ready":
            raise AppError("workspace_unavailable", "Workspace is not available", 404)
        return dict(row)

    def create_workspace(self, name):
        wid = new_id("workspace")
        if not isinstance(name, str) or not name.strip():
            raise AppError("invalid_input", "Workspace name is required", 422)
        self.db.write(lambda db: db.execute("INSERT INTO workspaces VALUES (?,?,?,'ready',NULL)",
                                           (wid, name, self.service_id)))
        return self.workspace(wid)

    @staticmethod
    def _workspace_select():
        return ("SELECT w.*,json_extract(s.config,'$.root_path') AS directory,s.source_id AS directory_source_id,"
                "json_extract(s.description,'$.input_format') AS input_format "
                "FROM workspaces w LEFT JOIN sources s ON s.workspace_id=w.workspace_id "
                "AND s.source_id='workspace-directory' AND json_extract(s.description,'$.kind')='filesystem'")

    def workspaces(self):
        return self.db.read(lambda db: [dict(r) for r in db.execute(
            self._workspace_select() + " WHERE w.state='ready' ORDER BY w.name,w.workspace_id")])

    def collections(self, wid):
        self.workspace(wid)
        return self.db.read(lambda db: [dict(r) for r in db.execute(
            "SELECT c.collection_id,c.name,COUNT(p.patch_id) AS patch_count FROM collections c LEFT JOIN patches p "
            "ON c.workspace_id=p.workspace_id AND c.collection_id=p.collection_id "
            "WHERE c.workspace_id=? GROUP BY c.collection_id,c.name ORDER BY c.name,c.collection_id", (wid,))])

    def create_collection(self, wid, body):
        self.workspace(wid)
        cid, name = body.get("collection_id") or new_id("collection"), required_string(body, "name")
        def save(db):
            if db.execute("SELECT 1 FROM collections WHERE workspace_id=? AND collection_id=?", (wid, cid)).fetchone():
                raise AppError("collection_conflict", "Collection ID already exists", 409)
            db.execute("INSERT INTO collections VALUES (?,?,?)", (wid, cid, name))
        self.db.write(save)
        return {"collection_id": cid, "name": name, "patch_count": 0}

    def _patch(self, db, wid, pid):
        row = db.execute("SELECT * FROM patches WHERE workspace_id=? AND patch_id=?", (wid, pid)).fetchone()
        if row is None:
            raise AppError("patch_unavailable", "Patch does not exist in this workspace", 404)
        patch = dict(row)
        patch.pop("row_digest", None)
        for key in ("current_binding", "input_provenance", "metadata", "location_issues"):
            patch[key] = loads(patch[key])
        pixel = db.execute("SELECT record FROM pixels WHERE workspace_id=? AND patch_id=? AND pixel_version=?",
                           (wid, pid, patch["current_pixel_version"])).fetchone()
        patch["pixel"] = loads(pixel[0]) if pixel else None
        binding = patch["current_binding"]
        location = None
        if binding:
            row = db.execute("SELECT record FROM bindings WHERE workspace_id=? AND binding_id=? AND revision=? AND patch_id=?",
                             (wid, binding["binding_id"], binding["revision"], pid)).fetchone()
            location = loads(row[0]) if row else None
        patch["location"] = location
        patch["context_eligible"] = bool(location and location.get("state") == "bound" and
                                          location.get("pixel_version") == patch["current_pixel_version"] and
                                          location.get("patch_to_slide_l0") and location.get("slide_ref"))
        return patch

    def patch(self, wid, pid):
        self.workspace(wid)
        return self.db.read(lambda db: self._patch(db, wid, pid))

    def query(self, wid, body):
        self.workspace(wid)
        offset, limit = body.get("offset", 0), body.get("limit", 100)
        if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 100:
            raise AppError("invalid_input", "Use offset >= 0 and limit between 1 and 100", 422)
        where, params = ["workspace_id=?"], [wid]
        if body.get("collection_id"):
            where.append("collection_id=?")
            params.append(body["collection_id"])
        if body.get("search"):
            where.append("(instr(lower(external_patch_id),lower(?))>0 OR instr(lower(metadata),lower(?))>0)")
            params.extend([body["search"], body["search"]])
        for key, value in body.get("metadata", {}).items():
            if not isinstance(key, str) or not key.replace("_", "").isalnum():
                raise AppError("invalid_input", "Metadata filter keys use letters, numbers and underscores", 422)
            where.append("json_extract(metadata,?) IS ?")
            params.extend([f"$.{key}", value])
        clause = " AND ".join(where)
        def read(db):
            total = db.execute("SELECT count(*) FROM patches WHERE " + clause, params).fetchone()[0]
            ids = db.execute("SELECT patch_id FROM patches WHERE " + clause +
                " ORDER BY external_patch_id,patch_id LIMIT ? OFFSET ?", [*params, limit, offset]).fetchall()
            return {"items": [self._patch(db, wid, r[0]) for r in ids], "total": total, "offset": offset, "limit": limit}
        return self.db.read(read)

    def location(self, wid, pid, version, location, size, previous=None, origin="explicit_coordinate_update"):
        ref = validate(SlideRef, location.get("slide_ref"))
        geometry = validate(Geometry, location.get("geometry_l0"))
        record, _ = self.resources.guard(wid, "slide", ref)
        # Reuse the complete bounds/geometry validation without making a read.
        build_recipe(geometry, {"output_size_px": list(size)}, record["metadata"])
        transform = patch_transform(geometry, size)
        if "patch_to_slide_l0" in location:
            validate_transform(location["patch_to_slide_l0"], geometry, size)
        return {"patch_id": pid, "binding_id": previous["binding_id"] if previous else new_id("binding"),
                "revision": previous["revision"] + 1 if previous else 1, "pixel_version": version,
                "state": "bound", "origin": origin, "slide_ref": ref, "geometry_l0": geometry,
                "patch_to_slide_l0": transform}

    def pixel(self, wid, pid, version, source, sampling=None, *, magnification=None, physical_scale=None):
        if physical_scale is not None and (source.get("type") != "slide_region" or magnification is not None):
            raise AppError("invalid_physical_scale", "Physical scale requires a slide-region pixel without a magnification claim", 422)
        if source.get("type") == "asset":
            ref = validate(AssetRef, source.get("asset_ref"))
            record, _ = self.resources.guard(wid, "asset", ref)
            # Actually decode during import so corrupt or missing files are row failures.
            self.resources.image(wid, "asset", ref, "asset")
            size = record["metadata"]["pixel_size_px"]
            recipe = {"pipeline_version": "asset-v1", "orientation": "exif_transpose", "color_policy": "srgb-v1",
                      "alpha_background_rgb": [255, 255, 255], "output_size_px": size}
            normalized_source = {"type": "asset", "asset_ref": ref}
        elif source.get("type") == "slide_region":
            ref = validate(SlideRef, source.get("slide_ref"))
            geometry = validate(Geometry, source.get("geometry_l0"))
            record, _ = self.resources.guard(wid, "slide", ref)
            sampling = validate(Sampling, sampling)
            recipe = build_recipe(geometry, sampling, record["metadata"])
            size = sampling["output_size_px"]
            if magnification is not None:
                magnification = validate_magnification(magnification, geometry, size, record["metadata"])
            if physical_scale is not None:
                physical_scale = validate_physical_scale(physical_scale, geometry, size, record["metadata"])
            self.resources.image(wid, "slide", ref, "region", geometry=geometry, sampling=sampling, recipe=recipe)
            normalized_source = {"type": "slide_region", "slide_ref": ref, "geometry_l0": geometry}
        else:
            raise AppError("invalid_input", "Pixel source must be asset or slide_region", 422)
        pixel = {"patch_id": pid, "pixel_version": version, "source": normalized_source,
                 "pixel_size_px": list(size), "recipe": recipe}
        if magnification is not None:
            if source["type"] != "slide_region":
                raise AppError("invalid_magnification", "Only slide-region pixels can declare magnification", 422)
            pixel["magnification"] = magnification
        if physical_scale is not None:
            pixel["physical_scale"] = physical_scale
        return pixel

    def prepare_row(self, wid, manifest, row):
        pid = new_id("patch")
        issues, binding, status = [], None, "unbound"
        if "magnification" in row and (manifest["kind"] != "coordinates" or row["magnification"] is None):
            raise AppError("invalid_magnification", "Magnification must be an object on a coordinate row", 422)
        if "physical_scale" in row and (manifest["kind"] != "coordinates" or row["physical_scale"] is None):
            raise AppError("invalid_physical_scale", "Physical scale must be an object on a coordinate row", 422)
        if manifest["kind"] == "coordinates":
            source = {"type": "slide_region", "slide_ref": row.get("slide_ref"), "geometry_l0": row.get("geometry_l0")}
            pixel = self.pixel(wid, pid, 1, source, row.get("sampling"), magnification=row.get("magnification"),
                               physical_scale=row.get("physical_scale"))
            binding = self.location(wid, pid, 1, row, pixel["pixel_size_px"], origin="coordinate_import")
            status = "bound"
        else:
            pixel = self.pixel(wid, pid, 1, {"type": "asset", "asset_ref": row.get("asset_ref")})
            if row.get("location") is not None:
                try:
                    binding = self.location(wid, pid, 1, row["location"], pixel["pixel_size_px"], origin="coordinate_import")
                    status = "bound"
                except (AppError, TypeError, AttributeError) as exc:
                    status = "incomplete" if not isinstance(row["location"], dict) or not all(
                        k in row["location"] for k in ("slide_ref", "geometry_l0")) else "invalid"
                    issues = [{"code": getattr(exc, "code", "invalid_geometry"), "message": str(exc)}]
        return {"patch_id": pid, "pixel": pixel, "binding": binding, "location_status": status,
                "location_issues": issues, "row_digest": digest(row), "metadata": row.get("metadata", {}),
                "input_provenance": {"import_id": manifest["import_id"], "external_patch_id": row["external_patch_id"],
                                     "original": deepcopy(row)}}

    def insert_prepared(self, db, wid, cid, external_id, prepared):
        pid, pixel, binding = prepared["patch_id"], prepared["pixel"], prepared["binding"]
        pointer = {"binding_id": binding["binding_id"], "revision": binding["revision"]} if binding else None
        db.execute("INSERT INTO patches VALUES (?,?,?,?,?,?,?,?,?,?,?)", (wid, pid, cid, external_id,
            prepared["row_digest"], pixel["pixel_version"], dumps(pointer) if pointer else None,
            dumps(prepared["input_provenance"]), dumps(prepared["metadata"]), prepared["location_status"],
            dumps(prepared["location_issues"])))
        db.execute("INSERT INTO pixels VALUES (?,?,?,?)", (wid, pid, pixel["pixel_version"], dumps(pixel)))
        if binding:
            db.execute("INSERT INTO bindings VALUES (?,?,?,?,?)", (wid, binding["binding_id"], binding["revision"], pid, dumps(binding)))

    def update_location(self, wid, pid, body, delete=False):
        patch = self.patch(wid, pid)
        if "expected_binding" not in body or body["expected_binding"] != patch["current_binding"]:
            raise AppError("binding_conflict", "Location changed; reload before editing", 409)
        binding = None if delete else self.location(wid, pid, patch["current_pixel_version"], body,
                                                    patch["pixel"]["pixel_size_px"], patch["current_binding"])
        def save(db):
            current = self._patch(db, wid, pid)
            if current["current_binding"] != body["expected_binding"] or current["current_pixel_version"] != patch["current_pixel_version"]:
                raise AppError("binding_conflict", "Location or pixel version changed while validating", 409)
            pointer = None
            if binding:
                db.execute("INSERT INTO bindings VALUES (?,?,?,?,?)", (wid, binding["binding_id"], binding["revision"], pid, dumps(binding)))
                pointer = dumps({"binding_id": binding["binding_id"], "revision": binding["revision"]})
            db.execute("UPDATE patches SET current_binding=?,location_status=?,location_issues='[]' WHERE workspace_id=? AND patch_id=?",
                       (pointer, "bound" if binding else "unbound", wid, pid))
        self.db.write(save)
        return self.patch(wid, pid)

    def new_pixels(self, wid, pid, body):
        patch = self.patch(wid, pid)
        expected = body.get("expected_pixel_version")
        if type(expected) is not int or expected != patch["current_pixel_version"]:
            raise AppError("pixel_conflict", "Pixel version changed; reload before reading new pixels", 409)
        pixel = self.pixel(wid, pid, expected + 1, body.get("source", {}), body.get("sampling"))
        binding = self.location(wid, pid, expected + 1, body["location"], pixel["pixel_size_px"],
                                patch["current_binding"], "explicit_pixel_update") if body.get("location") else None
        def save(db):
            current = self._patch(db, wid, pid)
            if current["current_pixel_version"] != expected or current["current_binding"] != patch["current_binding"]:
                raise AppError("pixel_conflict", "Pixel or location changed while reading new pixels", 409)
            db.execute("INSERT INTO pixels VALUES (?,?,?,?)", (wid, pid, expected + 1, dumps(pixel)))
            if binding:
                db.execute("INSERT INTO bindings VALUES (?,?,?,?,?)", (wid, binding["binding_id"], binding["revision"], pid, dumps(binding)))
            pointer = dumps({"binding_id": binding["binding_id"], "revision": binding["revision"]}) if binding else None
            db.execute("UPDATE patches SET current_pixel_version=?,current_binding=?,location_status=?,location_issues='[]' WHERE workspace_id=? AND patch_id=?",
                       (expected + 1, pointer, "bound" if binding else "unbound", wid, pid))
        self.db.write(save)
        return self.patch(wid, pid)

    def image(self, wid, pid, version, max_size=None):
        self.workspace(wid)
        row = self.db.read(lambda db: db.execute("SELECT record FROM pixels WHERE workspace_id=? AND patch_id=? AND pixel_version=?",
                                                 (wid, pid, version)).fetchone())
        if row is None:
            raise AppError("pixel_unavailable", "Pixel version does not exist", 404)
        pixel = loads(row[0])
        source = pixel["source"]
        if source["type"] == "asset":
            return self.resources.image(wid, "asset", source["asset_ref"], "asset", max_size=max_size,
                                        identity=[pid, version])
        data = self.resources.image(wid, "slide", source["slide_ref"], "region", geometry=source["geometry_l0"],
            sampling={"output_size_px": pixel["recipe"]["output_size_px"]}, recipe=pixel["recipe"], identity=[pid, version])
        if max_size:
            from io import BytesIO
            from PIL import Image
            image = Image.open(BytesIO(data))
            image.thumbnail((max_size, max_size), Image.Resampling.BILINEAR)
            output = BytesIO()
            image.save(output, "PNG", icc_profile=image.info.get("icc_profile"))
            return output.getvalue()
        return data

    def context(self, wid, pid, binding_id, revision, pixel_version):
        patch = self.patch(wid, pid)
        if not patch["context_eligible"]:
            raise AppError("missing_coordinates", "Patch has no valid current location", 409)
        location = patch["location"]
        if (binding_id, revision, pixel_version) != (location["binding_id"], location["revision"], patch["current_pixel_version"]):
            raise AppError("binding_conflict", "Context belongs to an old selection or location", 409)
        record, _ = self.resources.guard(wid, "slide", location["slide_ref"])
        return {**location, "dimensions_l0": record["metadata"]["dimensions_l0"]}

    def view_state(self, wid, state=None):
        self.workspace(wid)
        if state is not None:
            if not isinstance(state, dict):
                raise AppError("invalid_input", "View state must be an object", 422)
            self.db.write(lambda db: db.execute("INSERT OR REPLACE INTO view_states VALUES (?,?)", (wid, dumps(state))))
        row = self.db.read(lambda db: db.execute("SELECT record FROM view_states WHERE workspace_id=?", (wid,)).fetchone())
        return loads(row[0], {}) if row else {}
