"""Validate explicit inputs before binding a directory. No discovery or image decoding."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import stat

from patchvis.domain.errors import AppError
from patchvis.infrastructure import native_picker
from patchvis.infrastructure.imaging import SLIDE_EXTENSIONS

H5_EXTENSIONS = {".h5", ".hdf5"}


def input_kind(path):
    ext = path.suffix.lower()
    return "slide" if ext in SLIDE_EXTENSIONS else "h5" if ext in H5_EXTENSIONS else None


def _require_grant(path, roots):
    if not any(path.is_relative_to(root) for root in roots):
        raise AppError("root_not_allowed", "Choose files under one allowed directory", 403)


def _check_native_path(path):
    # Windows can redirect whole directory trees through junctions and other
    # reparse points. Do not obtain a new grant by following such a redirect.
    if path.drive.startswith("\\\\"):
        raise AppError("root_not_allowed", "Select a local directory", 403)
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise AppError("root_not_allowed", "Select the real directory instead of a link", 403)


def input_path(raw, roots, *, kind=None):
    """Only OS dialog results can be validated without an existing grant."""
    path = Path(raw)
    if (not path.is_absolute() or ".." in path.parts or "\x00" in raw
            or (os.name == "nt" and any(":" in part or part.endswith((" ", ".")) or Path(part).is_reserved()
                                        for part in path.parts[1:]))
            or (os.name != "nt" and "\\" in raw)):
        raise AppError("invalid_input", "Use an absolute path without traversal", 422)
    if roots is not None:
        _require_grant(path, roots)
    if kind and input_kind(path) != kind:
        raise AppError("invalid_input", "Choose one supported WSI and optionally H5 files", 422)
    try:
        if roots is None:
            _check_native_path(path)
        resolved = path.resolve(strict=True)
        if resolved != path:
            raise AppError("root_not_allowed", "Select the real path instead of a link", 403)
        if kind:
            if not resolved.is_file():
                raise AppError("invalid_input", "Select a regular file", 422)
            with resolved.open("rb"):
                pass
        else:
            with os.scandir(resolved):
                pass
        return resolved
    except PermissionError as exc:
        raise AppError("resource_unavailable", "Input cannot be read", 403) from exc
    except FileNotFoundError as exc:
        raise AppError("resource_unavailable", "Input does not exist", 404) from exc
    except (OSError, ValueError, RuntimeError) as exc:
        raise AppError("invalid_input", "Invalid or unavailable input", 422) from exc


@dataclass(frozen=True)
class Selection:
    root: Path
    wsi: str | None = None
    h5: tuple[str, ...] = ()


def select_inputs(roots, limit, *, directory=None, wsi=None, h5=()):
    if directory is not None:
        return Selection(input_path(directory, roots))
    if len(h5) > limit:
        raise AppError("coordinate_limit", "Too many H5 inputs; split the open request", 422)
    slide = input_path(wsi, roots, kind="slide")
    coords = [input_path(item, roots, kind="h5") for item in h5]
    if len(set(coords)) != len(coords):
        raise AppError("invalid_input", "Select each H5 file only once", 422)
    try:
        root = Path(os.path.commonpath([slide.parent, *(path.parent for path in coords)]))
    except ValueError as exc:
        raise AppError("root_not_allowed", "Inputs must share one allowed directory", 403) from exc
    if roots is None:
        if slide.parent != root or any(path.parent != root for path in coords):
            raise AppError("invalid_input", "Select WSI and H5 files in the same folder", 422)
    else:
        _require_grant(root, roots)
    return Selection(root, slide.relative_to(root).as_posix(), tuple(path.relative_to(root).as_posix() for path in coords))


def pick_inputs(kind, access, limit):
    expected = access.snapshot
    selected = native_picker.dialog(kind, [*SLIDE_EXTENSIONS, *sorted(H5_EXTENSIONS)])
    if not selected:
        return None
    if kind == "directory":
        if len(selected) != 1:
            raise AppError("invalid_input", "Select one directory", 422)
        body = {"directory": selected[0]}
    else:
        slides = [name for name in selected if input_kind(Path(name)) == "slide"]
        if len(slides) != 1:
            raise AppError("invalid_input", "Select exactly one WSI", 422)
        body = {"wsi": slides[0], "h5": [name for name in selected if name != slides[0]]}
    selection = select_inputs(None, limit, **body)
    root = selection.root
    if not any(root.is_relative_to(parent) for parent in expected.roots):
        if root == root.parent:
            raise AppError("root_not_allowed", "Select a folder below the drive root", 403)
        try:
            before = root.stat()
            if native_picker.dialog("confirm", str(root)) is not True:
                return None
            # Recheck paths and the directory identity after the user interaction.
            if select_inputs(None, limit, **body) != selection or not os.path.samestat(before, root.stat()):
                raise AppError("resource_changed", "Selection changed. Select the files again.", 409)
        except OSError as exc:
            raise AppError("resource_unavailable", "Selection is no longer available", 404) from exc
        access.grant_session(root, expected)
    return selection
