"""Portable metadata snapshots. Images, cache, jobs and connection secrets stay outside."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

from patchvis.application.catalog import digest, validate
from patchvis.domain.contracts import AssetRef, Geometry, SlideRef
from patchvis.domain.errors import AppError
from patchvis.domain.geometry import build_recipe, validate_transform
from patchvis.domain.magnification import validate_magnification
from patchvis.domain.physical_scale import validate_physical_scale
from patchvis.infrastructure.database import dumps, loads
from patchvis.infrastructure.resources import new_id


SOURCE_KEYS = {"source_id", "name", "kind", "root_alias", "provider_service_id", "input_format"}


class Snapshots:
    def __init__(self, db, catalog, data_dir):
        self.db, self.catalog, self.data_dir = db, catalog, data_dir

    def export(self, wid):
        self.catalog.workspace(wid)
        def read(db):
            workspace = dict(db.execute("SELECT * FROM workspaces WHERE workspace_id=?", (wid,)).fetchone())
            patches = []
            for row in db.execute("SELECT * FROM patches WHERE workspace_id=? ORDER BY patch_id", (wid,)):
                patch = dict(row)
                patch.pop("workspace_id")
                patch.pop("row_digest")
                for field in ("current_binding", "input_provenance", "metadata", "location_issues"):
                    patch[field] = loads(patch[field])
                patches.append(patch)
            return {"schema_version": "1.0", "format": "patchvis-workspace-snapshot", "export_id": new_id("export"),
                "workspace": {"workspace_id": wid, "name": workspace["name"]},
                "sources": [{k: v for k, v in loads(r[0]).items() if k in SOURCE_KEYS}
                            for r in db.execute("SELECT description FROM sources WHERE workspace_id=? ORDER BY source_id", (wid,))],
                "resources": [loads(r[0]) for r in db.execute("SELECT record FROM resources WHERE workspace_id=? ORDER BY source_id,resource_id,content_version", (wid,))],
                "collections": [dict(r) for r in db.execute("SELECT collection_id,name FROM collections WHERE workspace_id=? ORDER BY collection_id", (wid,))],
                "patches": patches,
                "pixel_versions": [loads(r[0]) for r in db.execute("SELECT record FROM pixels WHERE workspace_id=? ORDER BY patch_id,pixel_version", (wid,))],
                "binding_revisions": [loads(r[0]) for r in db.execute("SELECT record FROM bindings WHERE workspace_id=? ORDER BY binding_id,revision", (wid,))],
                "original_inputs": [loads(r[0]) for r in db.execute("SELECT manifest FROM original_inputs WHERE workspace_id=? ORDER BY import_id", (wid,))],
                "view_state": loads((db.execute("SELECT record FROM view_states WHERE workspace_id=?", (wid,)).fetchone() or ["{}"]) [0])}
        snapshot = self.db.read(read)
        directory = self.data_dir / "exports"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{snapshot['export_id']}.json"
        temp = target.with_suffix(".tmp")
        try:
            temp.write_text(dumps(snapshot), encoding="utf-8")
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
        return snapshot

    def _validate(self, snapshot):
        def fail(message):
            raise AppError("invalid_snapshot", message, 422)
        if snapshot.get("schema_version") != "1.0" or snapshot.get("format") != "patchvis-workspace-snapshot":
            fail("Expected a v1 PatchVis workspace snapshot")
        if not isinstance(snapshot.get("workspace"), dict) or not snapshot["workspace"].get("name"):
            fail("Snapshot workspace name is required")
        for key in ("sources", "resources", "collections", "patches", "pixel_versions", "binding_revisions", "original_inputs"):
            if not isinstance(snapshot.get(key), list):
                fail(f"Snapshot {key} must be a list")
        def keyed(items, fn):
            result = {}
            for item in items:
                key = fn(item)
                if key in result:
                    fail("Duplicate identifiers in snapshot")
                result[key] = item
            return result
        sources = keyed(snapshot["sources"], lambda s: s["source_id"])
        for source in sources.values():
            if source.get("kind") not in {"filesystem", "patchvis"}:
                fail("Unsupported source kind")
            if source["kind"] == "patchvis" and not source.get("provider_service_id"):
                fail("Remote source provider identity is required")
        collections = keyed(snapshot["collections"], lambda c: c["collection_id"])
        resources = keyed(snapshot["resources"], lambda r: (r["source_id"], r["kind"],
            r["slide_id"] if r["kind"] == "slide" else r["asset_id"], r["content_version"]))
        for r in resources.values():
            if r["source_id"] not in sources or r["kind"] not in {"slide", "asset"}:
                fail("Resource has a missing or invalid source")
            if not isinstance(r.get("metadata"), dict) or not isinstance(r.get("relative_locator"), str):
                fail("Resource requires metadata and a relative locator")
        def resource_ref(kind, ref):
            ref = validate(SlideRef if kind == "slide" else AssetRef, ref)
            key = (ref["source_id"], kind, ref["slide_id"] if kind == "slide" else ref["asset_id"], ref["content_version"])
            if key not in resources:
                fail("Pixel or binding references a resource missing from the snapshot")
            return resources[key]
        patches = keyed(snapshot["patches"], lambda p: p["patch_id"])
        keyed(snapshot["patches"], lambda p: (p["collection_id"], p["external_patch_id"]))
        pixels = keyed(snapshot["pixel_versions"], lambda p: (p["patch_id"], p["pixel_version"]))
        for key, pixel in pixels.items():
            if key[0] not in patches or type(key[1]) is not int or key[1] < 1:
                fail("Pixel has invalid patch/version")
            recipe, source = pixel["recipe"], pixel["source"]
            if pixel["pixel_size_px"] != recipe["output_size_px"]:
                fail("Pixel dimensions and immutable recipe disagree")
            if source["type"] == "slide_region":
                r = resource_ref("slide", source["slide_ref"])
                geometry = validate(Geometry, source["geometry_l0"])
                expected = build_recipe(geometry, {"output_size_px": recipe["output_size_px"]}, r["metadata"])
                if expected != recipe:
                    fail("Saved region recipe does not match geometry and source metadata")
            elif source["type"] == "asset":
                resource_ref("asset", source["asset_ref"])
                if recipe.get("pipeline_version") != "asset-v1" or recipe.get("color_policy") != "srgb-v1":
                    fail("Unsupported asset pipeline")
            else:
                fail("Unsupported pixel source")
            if "physical_scale" in pixel:
                if source["type"] != "slide_region" or "magnification" in pixel:
                    fail("Physical scale requires a slide-region pixel without a magnification claim")
                try:
                    validate_physical_scale(pixel["physical_scale"], geometry, pixel["pixel_size_px"], r["metadata"])
                except AppError as exc:
                    fail(f"Invalid pixel physical scale: {exc}")
            if "magnification" in pixel:
                if source["type"] != "slide_region":
                    fail("Only slide-region pixels can declare magnification")
                try:
                    validate_magnification(pixel["magnification"], geometry, pixel["pixel_size_px"], r["metadata"])
                except AppError as exc:
                    fail(f"Invalid pixel magnification: {exc}")
        bindings = keyed(snapshot["binding_revisions"], lambda b: (b["binding_id"], b["revision"]))
        binding_owners = {}
        for key, binding in bindings.items():
            if type(key[1]) is not int or key[1] < 1:
                fail("Invalid binding revision")
            pid, version = binding["patch_id"], binding["pixel_version"]
            if (pid, version) not in pixels:
                fail("Binding points to a missing pixel version")
            if binding_owners.setdefault(key[0], pid) != pid:
                fail("Binding identity cannot be reused by another patch")
            r = resource_ref("slide", binding["slide_ref"])
            geometry = validate(Geometry, binding["geometry_l0"])
            size = pixels[(pid, version)]["pixel_size_px"]
            build_recipe(geometry, {"output_size_px": size}, r["metadata"])
            validate_transform(binding["patch_to_slide_l0"], geometry, size)
        for pid, patch in patches.items():
            if patch["collection_id"] not in collections or (pid, patch["current_pixel_version"]) not in pixels:
                fail("Patch references a missing collection or current pixel version")
            pointer = patch.get("current_binding")
            if pointer:
                binding = bindings.get((pointer["binding_id"], pointer["revision"]))
                if not binding or binding["patch_id"] != pid:
                    fail("Patch references a missing or foreign current binding")
        keyed(snapshot["original_inputs"], lambda m: m["import_id"])
        return patches, pixels, bindings

    def restore(self, snapshot):
        snapshot = deepcopy(snapshot)
        try:
            patches, pixels, bindings = self._validate(snapshot)
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError("invalid_snapshot", f"Malformed snapshot: {exc}", 422) from exc
        wid = new_id("workspace")
        by_pixel, by_binding = defaultdict(list), defaultdict(list)
        for pixel in pixels.values():
            by_pixel[pixel["patch_id"]].append(pixel)
        for binding in bindings.values():
            by_binding[binding["patch_id"]].append(binding)
        original_rows = {(m["import_id"], r["external_patch_id"]): r
                         for m in snapshot["original_inputs"] for r in m.get("items", [])}
        def init(db):
            db.execute("INSERT INTO workspaces VALUES (?,?,?,'importing',?)", (wid, snapshot["workspace"]["name"],
                self.catalog.service_id, snapshot["workspace"].get("workspace_id")))
            for source in snapshot["sources"]:
                desc = {k: v for k, v in source.items() if k in SOURCE_KEYS}
                desc.setdefault("name", desc["source_id"])
                db.execute("INSERT INTO sources VALUES (?,?,?,'{}')", (wid, source["source_id"], dumps(desc)))
            for r in snapshot["resources"]:
                rid = r.get("slide_id") if r["kind"] == "slide" else r.get("asset_id")
                db.execute("INSERT INTO resources VALUES (?,?,?,?,?,?,?)", (wid, r["source_id"], r["kind"], rid,
                           r["content_version"], r["relative_locator"], dumps(r)))
            for collection in snapshot["collections"]:
                db.execute("INSERT INTO collections VALUES (?,?,?)", (wid, collection["collection_id"], collection["name"]))
            for manifest in snapshot["original_inputs"]:
                db.execute("INSERT INTO original_inputs VALUES (?,?,?)", (wid, manifest["import_id"], dumps(manifest)))
        self.db.write(init)
        try:
            values = list(patches.values())
            for start in range(0, len(values), 100):
                def batch(db):
                    for patch in values[start:start + 100]:
                        pid, provenance = patch["patch_id"], patch.get("input_provenance", {})
                        original = original_rows.get((provenance.get("import_id"), provenance.get("external_patch_id")), patch)
                        pointer = patch.get("current_binding")
                        db.execute("INSERT INTO patches VALUES (?,?,?,?,?,?,?,?,?,?,?)", (wid, pid, patch["collection_id"],
                            patch["external_patch_id"], digest(original), patch["current_pixel_version"], dumps(pointer) if pointer else None,
                            dumps(provenance), dumps(patch.get("metadata", {})), patch.get("location_status", "bound" if pointer else "unbound"),
                            dumps(patch.get("location_issues", []))))
                        for pixel in by_pixel[pid]:
                            db.execute("INSERT INTO pixels VALUES (?,?,?,?)", (wid, pid, pixel["pixel_version"], dumps(pixel)))
                        for binding in by_binding[pid]:
                            db.execute("INSERT INTO bindings VALUES (?,?,?,?,?)", (wid, binding["binding_id"], binding["revision"], pid, dumps(binding)))
                self.db.write(batch)
            def finish(db):
                db.execute("INSERT INTO view_states VALUES (?,?)", (wid, dumps(snapshot.get("view_state", {}))))
                db.execute("UPDATE workspaces SET state='ready' WHERE workspace_id=?", (wid,))
            self.db.write(finish)
        except BaseException:
            self.db.write(lambda db: db.execute("UPDATE workspaces SET state='failed' WHERE workspace_id=?", (wid,)))
            raise
        return self.catalog.workspace(wid)
