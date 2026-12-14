"""OpenSlide-backed image IO with fixed color and Deep Zoom policies.

Native slides, including supported generic tiled pyramidal TIFF, use OpenSlide.
Ordinary PNG/JPEG slides have an explicit Pillow fallback, limited to 16,777,216
pixels: it loads the complete small image, applies EXIF orientation and sRGB,
then exposes a single native level through ImageSlide. It is not a WSI decoder.
Asset images use Pillow independently of the native slide handle cache.
"""

from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
from io import BytesIO
import math
from pathlib import Path
import threading
from typing import Iterator

import openslide
from openslide.deepzoom import DeepZoomGenerator
from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError

from patchvis.domain.contracts import MAX_OUTPUT_DIMENSION, MAX_OUTPUT_PIXELS
from patchvis.domain.errors import AppError
from patchvis.domain.geometry import build_recipe

_SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
_SRGB_BYTES = _SRGB.tobytes()
MAX_PILLOW_SLIDE_PIXELS = MAX_OUTPUT_PIXELS
MAX_RASTER_PIXELS = 64_000_000
# Native candidates only. Small PNG/JPEG fallback remains an explicit legacy
# registration feature, never automatic directory-workspace intake.
SLIDE_EXTENSIONS = (".svs", ".tif", ".tiff", ".ndpi", ".mrxs", ".scn")
_TILE_SIZE = 254
_OVERLAP = 1
DZI_PIPELINE = "deepzoom-v2"


def _size_limit(value: int | None, *, allow_none: bool = False) -> int | None:
    if value is None and allow_none:
        return value
    if type(value) is not int or not 1 <= value <= MAX_OUTPUT_DIMENSION:
        raise AppError("unsupported_sampling", f"max_size must be an integer between 1 and {MAX_OUTPUT_DIMENSION}")
    return value


def _path(path: Path) -> Path:
    try:
        return Path(path).resolve()
    except (TypeError, ValueError, OSError, RuntimeError) as exc:
        raise AppError("resource_unavailable", "Invalid image path", status=404) from exc


def _signature(path: Path) -> tuple[int, int, int]:
    try:
        stat = path.stat()
        if not path.is_file():
            raise OSError("Image path is not a regular file")
        return stat.st_size, stat.st_mtime_ns, stat.st_ino
    except (OSError, ValueError) as exc:
        raise AppError("resource_unavailable", "Image file is unavailable", status=404) from exc


def _ensure_unchanged(path: Path, signature: tuple[int, int, int]) -> None:
    try:
        unchanged = _signature(_path(path)) == signature
    except AppError:
        unchanged = False
    if not unchanged:
        raise AppError("resource_changed", "Image changed while it was being rendered", status=409)


def _white_alpha(image: Image.Image) -> Image.Image:
    if "A" in image.getbands() or "transparency" in image.info:
        with image.convert("RGBA") as rgba:
            with rgba.getchannel("A") as alpha, Image.new("RGB", image.size, "white") as white:
                with image.convert("RGB") as rgb:
                    return Image.composite(rgb, white, alpha)
    return image.convert("RGB")


class _TransformPool:
    """Lease distinct compiled objects so expensive conversions can run in parallel."""

    def __init__(self, source_mode, limit, build_lock):
        self.source_mode, self.limit, self.build_lock = source_mode, limit, build_lock
        self._condition = threading.Condition()
        self._idle = []
        self._count = 0
        self._building = False

    @contextmanager
    def lease(self, source_profile):
        create = False
        with self._condition:
            while True:
                if self._idle:
                    transform = self._idle.pop()
                    break
                if not self._building and self._count < self.limit:
                    # Tiny metadata/coarse conversions usually finish before a
                    # new transform could be built. Only expand under sustained
                    # contention; at most one builder per profile is admitted.
                    if self._count and self._condition.wait_for(
                            lambda: self._idle or self._building, timeout=.002):
                        continue
                    if self._building or self._count >= self.limit:
                        continue
                    self._count += 1
                    self._building = True
                    create = True
                    break
                self._condition.wait()
        if create:
            try:
                with self.build_lock:
                    transform = ImageCms.buildTransform(
                        source_profile, _SRGB, self.source_mode, "RGB", renderingIntent=0)
            except BaseException:
                with self._condition:
                    self._count -= 1
                    self._building = False
                    self._condition.notify_all()
                raise
            with self._condition:
                self._building = False
                self._condition.notify_all()
        try:
            yield transform
        finally:
            with self._condition:
                self._idle.append(transform)
                self._condition.notify_all()


class _TransformCache:
    """Four profile pools, each retaining at most four exclusively leased transforms."""

    def __init__(self, capacity=4, per_profile=4):
        if capacity < 1 or per_profile < 1:
            raise ValueError('Transform cache capacities must be positive')
        self.capacity, self.per_profile = capacity, per_profile
        self._entries = OrderedDict()
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()

    @contextmanager
    def lease(self, profile, source_mode, source_profile):
        key = (profile, source_mode)
        with self._lock:
            pool = self._entries.get(key)
            if pool is None:
                pool = _TransformPool(source_mode, self.per_profile, self._build_lock)
                self._entries[key] = pool
                while len(self._entries) > self.capacity:
                    self._entries.popitem(last=False)
            else:
                self._entries.move_to_end(key)
        # Eviction drops only the cache reference; active leases remain valid.
        with pool.lease(source_profile) as transform:
            yield transform

    def clear(self):
        with self._lock:
            self._entries.clear()


def _to_srgb(image: Image.Image, transforms: dict | _TransformCache | None = None) -> tuple[Image.Image, dict]:
    """Return RGB sRGB pixels, preserving evidence of any profile failure."""
    profile = image.info.get("icc_profile")
    evidence = {
        "policy": "srgb-v1",
        "status": "assumed_srgb",
        "input_profile": "missing" if profile is None else "embedded",
        "output_profile": "sRGB",
        "assumed_srgb": True,
        "alpha_background_rgb": [255, 255, 255],
        "warnings": [],
    }
    if isinstance(profile, bytes):
        evidence["source_icc_sha256"] = hashlib.sha256(profile).hexdigest()
    alpha = None
    if image.mode == "RGBA":
        # OpenSlide returns RGBA even for fully opaque interior tiles. Avoid
        # copying the whole raster and compositing a white image in that case.
        alpha = image.getchannel("A")
        if alpha.getextrema() == (255, 255):
            alpha.close()
            alpha = None
    elif "A" in image.getbands() or "transparency" in image.info:
        with image.convert("RGBA") as rgba:
            alpha = rgba.getchannel("A")
    source_mode = image.mode if image.mode in {"RGB", "CMYK", "L", "LAB"} else "RGB"
    rgb = None
    if profile is not None:
        try:
            if not isinstance(profile, bytes):
                raise ValueError("ICC profile is not a byte string")
            source_profile = ImageCms.ImageCmsProfile(BytesIO(profile))
            evidence["source_profile_description"] = ImageCms.getProfileDescription(source_profile).strip()
        except (ImageCms.PyCMSError, OSError, ValueError, TypeError) as exc:
            evidence["input_profile"] = "invalid"
            evidence["warnings"].append({"code": "invalid_icc_profile", "message": str(exc)})
        else:
            try:
                # Reuse identical profiles across files and native handle
                # eviction; CPTAC scans otherwise rebuild the same transform
                # hundreds of times. Standalone callers retain their local cache.
                if isinstance(transforms, _TransformCache):
                    transform_context = transforms.lease(profile, source_mode, source_profile)
                else:
                    transform_key = (profile, source_mode)
                    transform = transforms.get(transform_key) if transforms is not None else None
                    if transform is None:
                        transform = ImageCms.buildTransform(source_profile, _SRGB, source_mode, "RGB", renderingIntent=0)
                        if transforms is not None:
                            if len(transforms) >= 4:
                                transforms.clear()
                            transforms[transform_key] = transform
                    transform_context = nullcontext(transform)
                with transform_context as transform, image.convert(source_mode) as source:
                    rgb = ImageCms.applyTransform(source, transform)
                evidence.update(status="converted_to_srgb", assumed_srgb=False, rendering_intent="perceptual")
            except (ImageCms.PyCMSError, OSError, ValueError, TypeError) as exc:
                evidence["warnings"].append({"code": "icc_conversion_failed", "message": str(exc)})
    if rgb is None:
        rgb = image.convert("RGB")
    if alpha is not None:
        try:
            with Image.new("RGB", image.size, "white") as white:
                composite = Image.composite(rgb, white, alpha)
            rgb.close()
            rgb = composite
        finally:
            alpha.close()
    rgb.info["icc_profile"] = _SRGB_BYTES
    return rgb, evidence


def _encode(image: Image.Image, format: str) -> bytes:
    out = BytesIO()
    options = {"icc_profile": _SRGB_BYTES}
    if format == "JPEG":
        options["quality"] = 90
    image.save(out, format=format, **options)
    return out.getvalue()


def _same_recipe(actual: object, expected: object) -> bool:
    """Structural equality without bool/int coercion or non-finite numbers."""
    if isinstance(expected, dict):
        return (
            isinstance(actual, dict) and actual.keys() == expected.keys()
            and all(_same_recipe(actual[key], value) for key, value in expected.items())
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list) and len(actual) == len(expected)
            and all(_same_recipe(a, b) for a, b in zip(actual, expected))
        )
    if type(expected) is float:
        return type(actual) in {int, float} and actual == expected
    return type(actual) is type(expected) and actual == expected


def _rounded_dzi_levels(
    slide: openslide.AbstractSlide, zoom: DeepZoomGenerator,
) -> dict[int, tuple[int, int, int, int]]:
    """Find levels skipped only because scanner dimensions were rounded.

    DZI asks for powers of two. OpenSlide picks the next finer native image
    even for 4.000043 vs 4, multiplying read and ICC work 16-fold on a 4x pyramid.
    Only accept subpixel rounding in *both* dimensions, and bound the drift
    of OpenSlide's scalar downsample over the longest axis as well.
    """
    levels = {}
    full_width, full_height = slide.dimensions
    for index, (scale, (width, height)) in enumerate(zip(slide.level_downsamples, slide.level_dimensions)):
        if not math.isfinite(scale) or scale <= 1 or min(width, height) <= 0:
            continue
        power = math.floor(math.log2(scale))
        step = 1 << power
        if (0 < power < zoom.level_count and step < scale <= step * 1.001
                and abs(width * step - full_width) < step and abs(height * step - full_height) < step
                and (scale - step) * max(width, height) < step):
            levels.setdefault(zoom.level_count - 1 - power, (index, step, width, height))
    return levels


def _extend_dzi_edge(rgb: Image.Image, size: tuple[int, int]) -> Image.Image:
    """DZI rounds up. Extend the last sample instead of stretching the whole tile."""
    output = rgb.crop((0, 0, *size))
    w, h = rgb.size
    if w < size[0]:
        with rgb.crop((w - 1, 0, w, h)) as column:
            output.paste(column, (w, 0))
    if h < size[1]:
        with output.crop((0, h - 1, size[0], h)) as row:
            output.paste(row, (0, h))
    return output


@dataclass
class _Handle:
    slide: openslide.AbstractSlide
    signature: tuple[int, int, int]
    backend: str
    format: str
    image: Image.Image | None = None
    color_evidence: dict | None = None
    busy: bool = False
    zoom: DeepZoomGenerator | None = None
    rounded_levels: dict[int, tuple[int, int, int, int]] = field(default_factory=dict)
    transforms: dict | _TransformCache = field(default_factory=dict)

    def close(self) -> None:
        try:
            self.slide.close()
        finally:
            if self.image is not None:
                self.image.close()


class ImageReader:
    """A bounded LRU and small native per-slide pool, with exclusive leases.

    Waiting for an occupied handle or cache slot releases the condition lock.
    Clearing and closing prevent new leases and drain active reads before closing
    their handles. An OpenSlide latching error always evicts its handle.
    """

    def __init__(self, capacity: int = 8, tile_cache_bytes: int = 128 * 1024 * 1024,
                 handles_per_slide: int = 4):
        if type(capacity) is not int or capacity <= 0:
            raise AppError("invalid_capacity", "Image handle capacity must be a positive integer")
        if type(handles_per_slide) is not int or handles_per_slide <= 0:
            raise AppError("invalid_capacity", "Handles per slide must be a positive integer")
        self.capacity = capacity
        self.handles_per_slide = min(handles_per_slide, capacity)
        self._condition = threading.Condition(threading.RLock())
        self._handles: OrderedDict[tuple[str, int], _Handle] = OrderedDict()
        self._transforms = _TransformCache()
        self._closed = False
        self._clearing = False
        self._active_assets = 0
        if type(tile_cache_bytes) is not int or tile_cache_bytes < 0:
            raise AppError("invalid_capacity", "Native tile cache capacity must be nonnegative")
        self._tile_cache_bytes = tile_cache_bytes
        self._native_cache = self._make_native_cache()

    def _make_native_cache(self):
        if self._tile_cache_bytes:
            try:
                return openslide.OpenSlideCache(self._tile_cache_bytes)
            except openslide.OpenSlideVersionError:
                # Closing all handles also resets older libraries' built-in caches.
                pass
        return None

    def _open(self, path: Path, signature: tuple[int, int, int]) -> _Handle:
        try:
            slide = openslide.OpenSlide(str(path))
        except openslide.OpenSlideUnsupportedFormatError:
            pass
        else:
            try:
                format_name = str(slide.properties.get("openslide.vendor", "native"))
                if self._native_cache is not None and hasattr(slide, "set_cache"):
                    slide.set_cache(self._native_cache)
                return _Handle(slide, signature, "openslide", format_name, transforms=self._transforms)
            except BaseException:
                # A newly opened handle can already have a latching metadata
                # error, before it is admitted to the cache.
                slide.close()
                raise
        with Image.open(path) as source:
            if source.format not in {"PNG", "JPEG"}:
                raise AppError("unsupported_format", "Slide is not an OpenSlide format or a small PNG/JPEG", status=422)
            if source.width * source.height > MAX_PILLOW_SLIDE_PIXELS:
                raise AppError(
                    "image_too_large", "Pillow slide fallback is limited to 16,777,216 pixels; use a native pyramid",
                    status=413,
                )
            with ImageOps.exif_transpose(source) as oriented:
                image, evidence = _to_srgb(oriented)
            try:
                slide = openslide.ImageSlide(image)
            except BaseException:
                image.close()
                raise
            return _Handle(slide, signature, "pillow", source.format, image=image, color_evidence=evidence)

    @contextmanager
    def _lease(self, source: Path) -> Iterator[_Handle]:
        path = _path(source)
        path_key = str(path)
        entry = None
        key = None
        try:
            with self._condition:
                while True:
                    if self._closed:
                        raise AppError("reader_closed", "Image reader is closed", status=503)
                    if self._clearing:
                        self._condition.wait()
                        continue
                    signature = _signature(path)
                    matching = [(k, h) for k, h in self._handles.items() if k[0] == path_key]
                    for old_key, old in matching:
                        if not old.busy and old.signature != signature:
                            self._handles.pop(old_key)
                            old.close()
                    matching = [(k, h) for k, h in self._handles.items() if k[0] == path_key]
                    available = next(((k, h) for k, h in reversed(matching) if not h.busy), None)
                    if available is not None:
                        key, entry = available
                    else:
                        # Separate native instances allow concurrent read_region;
                        # each instance is still exclusively leased. Do not copy
                        # full Pillow fallback rasters into a per-slide pool.
                        limit = 1 if matching and matching[0][1].backend == "pillow" else self.handles_per_slide
                        if len(matching) >= limit:
                            self._condition.wait()
                            continue
                        if len(self._handles) >= self.capacity:
                            idle = next((item for item in self._handles.items() if not item[1].busy), None)
                            if idle is None:
                                self._condition.wait()
                                continue
                            self._handles.pop(idle[0])
                            idle[1].close()
                        used = {k[1] for k, _ in matching}
                        slot = next(index for index in range(self.handles_per_slide) if index not in used)
                        key = (path_key, slot)
                        entry = self._open(path, signature)
                        self._handles[key] = entry
                    entry.busy = True
                    self._handles.move_to_end(key)
                    break
        except AppError:
            raise
        except (openslide.OpenSlideError, OSError, ValueError, Image.DecompressionBombError) as exc:
            raise AppError("resource_unavailable", f"Could not open image: {exc}", status=422) from exc
        failed = False
        try:
            yield entry
            try:
                unchanged = _signature(path) == entry.signature
            except AppError:
                unchanged = False
            if not unchanged:
                raise AppError("resource_changed", "Image changed while it was being read", status=409)
        except AppError as exc:
            failed = exc.code in {"resource_changed", "resource_unavailable"}
            raise
        except (openslide.OpenSlideError, OSError, ValueError, RuntimeError, Image.DecompressionBombError) as exc:
            failed = True
            raise AppError("resource_unavailable", f"Could not read image: {exc}", status=422) from exc
        except BaseException:
            failed = True
            raise
        finally:
            with self._condition:
                entry.busy = False
                if failed and self._handles.get(key) is entry:
                    self._handles.pop(key)
                    entry.close()
                self._condition.notify_all()

    @contextmanager
    def _asset_image(self, source: Path) -> Iterator[Image.Image]:
        with self._condition:
            while self._clearing and not self._closed:
                self._condition.wait()
            if self._closed:
                raise AppError("reader_closed", "Image reader is closed", status=503)
            self._active_assets += 1
        try:
            path = _path(source)
            signature = _signature(path)
            with Image.open(path) as image:
                if image.width * image.height > MAX_RASTER_PIXELS:
                    raise AppError("image_too_large", "Asset exceeds the 64,000,000 decoded pixel limit", status=413)
                with ImageOps.exif_transpose(image) as oriented:
                    oriented.load()
                    yield oriented
            try:
                unchanged = _signature(path) == signature
            except AppError:
                unchanged = False
            if not unchanged:
                raise AppError("resource_changed", "Image changed while it was being read", status=409)
        except AppError:
            raise
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise AppError("resource_unavailable", f"Could not decode asset image: {exc}", status=422) from exc
        finally:
            with self._condition:
                self._active_assets -= 1
                self._condition.notify_all()

    @staticmethod
    def _render(entry: _Handle, image: Image.Image) -> tuple[Image.Image, dict]:
        if entry.color_evidence is not None:
            result = _white_alpha(image)
            result.info["icc_profile"] = _SRGB_BYTES
            return result, deepcopy(entry.color_evidence)
        return _to_srgb(image, entry.transforms)

    @staticmethod
    def _metadata(entry: _Handle) -> dict:
        dimensions = entry.slide.dimensions
        downsample = entry.slide.level_downsamples
        levels = [{
            "level": level,
            # OpenSlide's read_region maps both axes using its reported native
            # downsample; dimension ratios may differ due to edge rounding.
            "scale_x": downsample[level],
            "scale_y": downsample[level],
            "dimensions_px": list(size),
        } for level, size in enumerate(entry.slide.level_dimensions)]
        def positive_property(key):
            try:
                value = float(entry.slide.properties.get(key, ""))
                return value if math.isfinite(value) and value > 0 else None
            except (TypeError, ValueError):
                return None
        return {
            "calibration_version": 1,
            "objective_power": positive_property(openslide.PROPERTY_NAME_OBJECTIVE_POWER),
            "mpp_x": positive_property(openslide.PROPERTY_NAME_MPP_X),
            "mpp_y": positive_property(openslide.PROPERTY_NAME_MPP_Y),
            "dimensions_l0": list(dimensions),
            "pixel_size_px": list(dimensions),
            "native_levels": levels,
            "reader": entry.backend,
            "format": entry.format,
            "scale_source": "openslide.level_downsamples" if entry.backend == "openslide" else "single_level",
            "format_support": "native" if entry.backend == "openslide" else "small PNG/JPEG Pillow fallback",
        }

    def inspect(self, path: Path, kind: str) -> dict:
        if kind == "asset":
            with self._asset_image(path) as image:
                rgb, evidence = _to_srgb(image)
                try:
                    return {
                        "dimensions_l0": list(image.size), "pixel_size_px": list(image.size),
                        "reader": "pillow", "orientation": "exif_transposed", "color_evidence": evidence,
                    }
                finally:
                    rgb.close()
        if kind != "slide":
            raise AppError("invalid_resource_kind", "Image kind must be slide or asset")
        with self._lease(path) as entry:
            metadata = self._metadata(entry)
            with entry.slide.read_region((0, 0), 0, (1, 1)) as pixel:
                rgb, evidence = self._render(entry, pixel)
            rgb.close()
            metadata["color_evidence"] = evidence
            return metadata

    def region(
        self, path: Path, geometry: dict, sampling: dict, recipe: dict | None = None
    ) -> tuple[bytes, dict]:
        with self._lease(path) as entry:
            expected = build_recipe(geometry, sampling, self._metadata(entry))
            if recipe is not None and not _same_recipe(recipe, expected):
                raise AppError("recipe_mismatch", "Saved region recipe does not match this geometry and native pyramid", status=409)
            resolved = deepcopy(expected if recipe is None else recipe)
            read_size = resolved["read_size_level"]
            if math.prod(read_size) > MAX_RASTER_PIXELS:
                raise AppError("image_too_large", "Native region exceeds the 64,000,000 decoded pixel limit", status=413)
            with entry.slide.read_region(
                tuple(resolved["read_location_l0"]), resolved["native_level"], tuple(read_size)
            ) as pixels:
                rgb, evidence = self._render(entry, pixels)
            signature = entry.signature
        # RGB owns its pixels: encoding no longer needs the OpenSlide handle.
        # Keep exclusive native reads, but let independent requests encode in parallel.
        try:
            with rgb.resize(
                tuple(resolved["output_size_px"]), resample=Image.Resampling.BILINEAR,
                box=tuple(resolved["crop_box_level"]),
            ) as output:
                data = _encode(output, "PNG")
        finally:
            rgb.close()
        _ensure_unchanged(path, signature)
        return data, {
            "recipe": resolved, "color_evidence": evidence,
            "output_size_px": list(resolved["output_size_px"]), "mime_type": "image/png",
        }

    def detail_level(self, path: Path, target_downsample: float, overview_downsample: float):
        """Pick a native level near the analysis target, finer than the overview."""
        with self._lease(path) as entry:
            slide = entry.slide
            # Start at the best native level below both the target and the
            # overview, then compare its coarser neighbor if still eligible.
            limit = min(target_downsample, math.nextafter(overview_downsample, 0))
            index = slide.get_best_level_for_downsample(limit)
            scales = slide.level_downsamples
            candidates = [(level, scales[level]) for level in (index, index + 1)
                          if level < len(scales) and scales[level] < overview_downsample
                          and .5 <= scales[level] / target_downsample <= 2]
            return min(candidates, key=lambda level: abs(math.log(level[1] / target_downsample)), default=None)

    @contextmanager
    def native_rgb(self, path: Path, geometry: dict, level: int, size: tuple[int, int] | None = None):
        """Read native pixels at a level-0 origin. A detail ROI rounds its far edges out."""
        rgb = None
        try:
            with self._lease(path) as entry:
                slide = entry.slide
                if type(level) is not int or not 0 <= level < slide.level_count:
                    raise AppError("invalid_native_level", "Choose a level from this WSI's native pyramid", 422)
                x, y, width, height = (geometry[key] for key in ("x", "y", "width", "height"))
                slide_width, slide_height = slide.dimensions
                if min(x, y) < 0 or min(width, height) <= 0 or x + width > slide_width or y + height > slide_height:
                    raise AppError("invalid_geometry", "The rectangle must lie entirely within the level-0 slide bounds", 422)
                downsample = slide.level_downsamples[level]
                if size is None:
                    size = (math.ceil(width / downsample), math.ceil(height / downsample))
                elif any(abs(n * downsample - span) > .5 + 1e-9 for n, span in zip(size, (width, height))):
                    raise AppError("invalid_native_sampling", "Patch size and geometry do not match the chosen native level", 422)
                if min(size) <= 0 or math.prod(size) > MAX_RASTER_PIXELS:
                    raise AppError("image_too_large", "Native read exceeds the decoded pixel limit", 413)
                with slide.read_region((x, y), level, size) as pixels:
                    rgb, evidence = self._render(entry, pixels)
            yield rgb, evidence
        finally:
            if rgb is not None:
                rgb.close()

    def native_patch(self, path: Path, geometry: dict, level: int, size: list[int], max_size: int | None = None):
        _size_limit(max_size, allow_none=True)
        with self.native_rgb(path, geometry, level, tuple(size)) as (rgb, _):
            if max_size is not None and max(rgb.size) > max_size:
                rgb.thumbnail((max_size, max_size), resample=Image.Resampling.BILINEAR)
            return _encode(rgb, "PNG")

    def asset(self, path: Path, max_size: int | None = None) -> tuple[bytes, dict]:
        _size_limit(max_size, allow_none=True)
        with self._asset_image(path) as image:
            original_size = list(image.size)
            rgb, evidence = _to_srgb(image)
            try:
                if max_size is not None:
                    rgb.thumbnail((max_size, max_size), resample=Image.Resampling.BILINEAR)
                size = list(rgb.size)
                data = _encode(rgb, "PNG")
            finally:
                rgb.close()
            return data, {
                "pixel_size_px": original_size, "output_size_px": size, "color_evidence": evidence,
                "orientation": "exif_transposed", "mime_type": "image/png",
                "recipe": {
                    "pipeline_version": "asset-v1", "color_policy": "srgb-v1",
                    "alpha_background_rgb": [255, 255, 255], "exif_transpose": True,
                    "resampling": "bilinear", "output_size_px": size,
                },
            }

    def thumbnail(self, path: Path, max_size: int = 512) -> tuple[bytes, dict]:
        _size_limit(max_size)
        try:
            # Release this metadata lease before region takes its own lease.
            with self._lease(path) as entry:
                width, height = entry.slide.dimensions
            factor = min(1, max_size / width, max_size / height)
            size = [max(1, int(width * factor)), max(1, int(height * factor))]
            return self.region(
                path, {"x": 0, "y": 0, "width": width, "height": height}, {"output_size_px": size}
            )
        except AppError as exc:
            if exc.code != "unsupported_format":
                raise
            return self.asset(path, max_size=max_size)

    @staticmethod
    def _zoom(entry: _Handle) -> DeepZoomGenerator:
        if entry.zoom is None:
            entry.zoom = DeepZoomGenerator(entry.slide, tile_size=_TILE_SIZE, overlap=_OVERLAP, limit_bounds=False)
            if entry.backend == "openslide":
                entry.rounded_levels = _rounded_dzi_levels(entry.slide, entry.zoom)
        return entry.zoom

    def dzi(self, path: Path) -> bytes:
        with self._lease(path) as entry:
            return self._zoom(entry).get_dzi("jpeg").encode("utf-8")

    def tile(self, path: Path, level: int, column: int, row: int) -> tuple[bytes, dict]:
        if any(type(value) is not int or value < 0 for value in (level, column, row)):
            raise AppError("invalid_tile", "Deep Zoom level, column, and row must be nonnegative integers", status=404)
        with self._lease(path) as entry:
            zoom = self._zoom(entry)
            try:
                size = zoom.get_tile_dimensions(level, (column, row))
                rounded = entry.rounded_levels.get(level)
                if rounded is None:
                    location, native_level, read_size = zoom.get_tile_coordinates(level, (column, row))
                else:
                    # Anchor every tile, including overlap, to the exact DZI
                    # grid in level-0 coordinates. Never accumulate rounded steps.
                    native_level, step, width, height = rounded
                    x, y = max(0, column * _TILE_SIZE - _OVERLAP), max(0, row * _TILE_SIZE - _OVERLAP)
                    location = (x * step, y * step)
                    read_size = (min(width - x, size[0]), min(height - y, size[1]))
            except ValueError as exc:
                raise AppError("invalid_tile", "Deep Zoom tile address is outside this image", status=404) from exc
            if math.prod(read_size) > MAX_RASTER_PIXELS:
                raise AppError("image_too_large", "Native tile exceeds the 64,000,000 decoded pixel limit", status=413)
            # DeepZoomGenerator.get_tile composites in the source color space
            # and honors scanner backgrounds. Read the pixels directly so
            # srgb-v1 always converts first and composites onto white.
            with entry.slide.read_region(location, native_level, read_size) as pixels:
                rgb, evidence = self._render(entry, pixels)
            signature = entry.signature
        try:
            if rgb.size != size:
                resized = (_extend_dzi_edge(rgb, size) if rounded is not None
                           else rgb.resize(size, resample=Image.Resampling.LANCZOS))
                rgb.close()
                rgb = resized
            data = _encode(rgb, "JPEG")
        finally:
            rgb.close()
        _ensure_unchanged(path, signature)
        return data, {
            "output_size_px": list(size), "color_evidence": evidence, "mime_type": "image/jpeg",
            "recipe": {
                "pipeline_version": DZI_PIPELINE, "dzi_level": level, "column": column, "row": row,
                "tile_size": _TILE_SIZE, "overlap": _OVERLAP, "limit_bounds": False,
                "format": "jpeg", "quality": 90, "color_policy": "srgb-v1",
                "alpha_background_rgb": [255, 255, 255],
            },
        }

    def clear_cache(self, *, timeout: float = 5.0) -> None:
        """Drain leases and replace native caches without permanently closing IO."""
        with self._condition:
            if self._closed:
                raise AppError("reader_closed", "Image reader is closed", status=503)
            if self._clearing:
                raise AppError("busy_retryable", "Image cache is being cleared; retry later", 503, True)
            self._clearing = True
            try:
                idle = self._condition.wait_for(
                    lambda: self._closed or (
                        not self._active_assets and not any(entry.busy for entry in self._handles.values())
                    ), timeout=timeout,
                )
                if self._closed:
                    raise AppError("reader_closed", "Image reader is closed", status=503)
                if not idle:
                    raise AppError("busy_retryable", "Image reads are still active; retry cache clearing later", 503, True)
                try:
                    replacement = self._make_native_cache()
                except Exception as exc:
                    raise AppError("cache_clear_failed", "Could not rebuild the native image cache", 503, True) from exc
                entries = list(self._handles.values())
                self._handles.clear()
                self._native_cache = replacement
                self._transforms.clear()
                failure = None
                for entry in entries:
                    try:
                        entry.close()
                    except Exception as exc:
                        if failure is None:
                            failure = exc
                if failure is not None:
                    raise AppError("cache_clear_failed", "Could not close every image handle", 503, True) from failure
            finally:
                self._clearing = False
                self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()
            while self._active_assets or any(entry.busy for entry in self._handles.values()):
                self._condition.wait()
            entries = list(self._handles.values())
            self._handles.clear()
            self._transforms.clear()
            for entry in entries:
                entry.close()
