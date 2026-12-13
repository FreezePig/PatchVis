"""Workspace-relative file browsing and deterministic, nonrecursive pairing."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

from patchvis.application.directories import hidden_directory
from patchvis.application.inputs import H5_EXTENSIONS
from patchvis.domain.errors import AppError
from patchvis.infrastructure.imaging import SLIDE_EXTENSIONS
from patchvis.infrastructure.resources import fingerprint

MPP_SUFFIX = re.compile(r"_mpp_\d+(?:(?:p|\.)\d+)?\Z")


class CoordinateFiles:
    def __init__(self, catalog, resources, settings):
        self.catalog, self.resources, self.settings = catalog, resources, settings

    def root(self, wid):
        workspace = self.catalog.workspace(wid)
        raw = workspace.get("directory")
        if not raw:
            raise AppError("directory_workspace_required", "Bind a workspace directory before browsing coordinate input", 422)
        return self.resources.allowed_root(raw)

    def path(self, root, locator):
        if not isinstance(locator, str) or "\x00" in locator:
            raise AppError("invalid_locator", "Use a workspace-relative path", 422)
        return self.resources.safe_path(str(root), locator.replace("\\", "/"))

    def listing(self, wid, locator=""):
        root = self.root(wid)
        directory = self.path(root, locator)
        if not directory.is_dir():
            raise AppError("resource_unavailable", "Directory not found", 404)
        relative = directory.relative_to(root).as_posix()
        result = {"path": "" if relative == "." else relative,
            "parent": None if directory == root else ("" if directory.parent == root else directory.parent.relative_to(root).as_posix()),
            "directories": [], "files": []}
        try:
            with os.scandir(directory) as entries:
                for index, entry in enumerate(entries):
                    if index >= self.settings.discovery_entries:
                        raise AppError("directory_limit", "Directory contains too many entries to browse", 422)
                    if hidden_directory(entry.name):
                        continue
                    rel = (directory / entry.name).relative_to(root).as_posix()
                    try:
                        safe = self.path(root, rel)
                        if safe.is_dir():
                            result["directories"].append({"name": entry.name, "path": rel})
                        elif safe.is_file():
                            ext = safe.suffix.lower()
                            kind = "slide" if ext in SLIDE_EXTENSIONS else "h5" if ext in H5_EXTENSIONS else (
                                "manifest" if directory == root and entry.name == "patchvis.json" else None)
                            if kind:
                                result["files"].append({"name": entry.name, "path": rel, "kind": kind})
                    except (AppError, OSError):
                        continue
        except OSError as exc:
            raise AppError("resource_unavailable", "Directory cannot be listed", 403) from exc
        for name in ("directories", "files"):
            result[name].sort(key=lambda row: (row["name"].casefold(), row["path"]))
        return result

    def discover(self, wid, check=lambda: None):
        root = self.root(wid)
        manifest_path = self.path(root, "patchvis.json")
        before = fingerprint(manifest_path)
        if manifest_path.stat().st_size > self.settings.upload_bytes:
            raise AppError("invalid_coordinate_manifest", "patchvis.json exceeds the input size limit", 422)
        try:
            with manifest_path.open("rb") as source:
                payload = source.read(self.settings.upload_bytes + 1)
            if len(payload) > self.settings.upload_bytes:
                raise AppError("invalid_coordinate_manifest", "patchvis.json exceeds the input size limit", 422)
            manifest = json.loads(payload.decode("utf-8-sig"))
        except (ValueError, OSError) as exc:
            raise AppError("invalid_coordinate_manifest", f"Cannot read patchvis.json: {exc}", 422) from exc
        if fingerprint(self.path(root, "patchvis.json")) != before:
            raise AppError("resource_changed", "patchvis.json changed while reading", 409)
        if not isinstance(manifest, dict) or any(not isinstance(manifest.get(key), str) or not manifest[key].strip()
            for key in ("wsi_dir", "h5_dir")):
            raise AppError("invalid_coordinate_manifest", "patchvis.json requires wsi_dir and h5_dir relative to the workspace", 422)
        pairs = manifest.get("pairs", [])
        if not isinstance(pairs, list) or len(pairs) > self.settings.discovery_files:
            raise AppError("invalid_coordinate_manifest", "pairs must be a bounded array of {wsi,h5}", 422)
        errors, selected, used_h5, used_wsi = [], [], set(), set()
        def error(path, exc):
            errors.append({"path": str(path), "message": str(exc)})
        def candidates(key, extensions):
            locator = manifest[key]
            directory = self.path(root, locator)
            if not directory.is_dir():
                raise AppError("invalid_coordinate_manifest", f"{key} must be a directory", 422)
            items = []
            with os.scandir(directory) as entries:
                for index, entry in enumerate(entries):
                    check()
                    if index >= self.settings.discovery_entries:
                        raise AppError("directory_limit", "Coordinate discovery entry limit exceeded; no silent truncation", 422)
                    if Path(entry.name).suffix.lower() not in extensions:
                        continue
                    rel = (directory / entry.name).relative_to(root).as_posix()
                    try:
                        path = self.path(root, rel)
                        if path.is_file():
                            items.append((rel, path))
                    except (AppError, OSError) as exc:
                        error(rel, exc)
                    if len(items) > self.settings.discovery_files:
                        raise AppError("directory_limit", "Coordinate discovery file limit exceeded; use explicit pairs", 422)
            return sorted(items)
        # A duplicated H5 declaration has no preferred winner, even in pairs.
        declared = {}
        for pair in pairs:
            if isinstance(pair, dict) and isinstance(pair.get("h5"), str):
                try:
                    key = self.path(root, pair["h5"])
                    declared[key] = declared.get(key, 0) + 1
                except AppError:
                    pass
        # Explicit pairs are resolved first and may include deeper paths.
        for pair in pairs:
            check()
            locator = pair.get("h5", "patchvis.json") if isinstance(pair, dict) else "patchvis.json"
            try:
                if not isinstance(pair, dict) or set(pair) != {"wsi", "h5"}:
                    raise AppError("invalid_coordinate_manifest", "Each pair must contain exactly wsi and h5", 422)
                h5 = self.path(root, pair["h5"])
                if declared.get(h5, 0) > 1 or h5 in used_h5:
                    used_h5.add(h5)
                    raise AppError("duplicate_pair", "H5 appears in duplicate pair declarations; none of those declarations was opened", 422)
                used_h5.add(h5)
                wsi = self.path(root, pair["wsi"])
                if h5.suffix.lower() not in H5_EXTENSIONS or wsi.suffix.lower() not in SLIDE_EXTENSIONS:
                    raise AppError("invalid_coordinate_manifest", "Pair must name one WSI and one coordinate H5", 422)
                if not h5.is_file() or not wsi.is_file():
                    raise AppError("resource_unavailable", "Explicit pair file does not exist", 404)
                selected.append((pair["wsi"], pair["h5"]))
                used_wsi.add(wsi)
            except (AppError, OSError) as exc:
                error(locator, exc)
        slides = candidates("wsi_dir", set(SLIDE_EXTENSIONS))
        h5s = candidates("h5_dir", H5_EXTENSIONS)
        stems = {}
        for rel, path in slides:
            stems.setdefault(Path(rel).stem, []).append((rel, path))
        for rel, path in h5s:
            check()
            if path in used_h5:
                continue
            used_h5.add(path)
            stem = Path(rel).stem
            matches = stems.get(stem, [])
            if not matches:
                match = MPP_SUFFIX.search(stem)
                matches = stems.get(stem[:match.start()], []) if match else []
            if len(matches) != 1:
                error(rel, "Ambiguous WSI stem; use pairs or single open" if matches else "No matching WSI stem; use pairs or single open")
                continue
            slide_rel, slide_path = matches[0]
            selected.append((slide_rel, rel))
            used_wsi.add(slide_path)
        for rel, path in slides:
            if path not in used_wsi:
                error(rel, "Unpaired WSI; no unambiguous coordinate H5")
        if len(selected) > self.settings.discovery_files:
            raise AppError("directory_limit", "Coordinate discovery file limit exceeded; split the input manifest", 422)
        return selected, errors
