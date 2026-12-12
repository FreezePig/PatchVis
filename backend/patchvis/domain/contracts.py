"""Strict, version-one resource and sampling input contracts."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

MAX_OUTPUT_DIMENSION = 16_384
MAX_OUTPUT_PIXELS = 16_777_216

StrictPositiveInt = Annotated[int, Field(strict=True, gt=0)]
OutputDimension = Annotated[int, Field(strict=True, gt=0, le=MAX_OUTPUT_DIMENSION)]
NonemptyString = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Geometry(_Contract):
    """A half-open, axis-aligned rectangle in integer level-zero pixels."""

    x: Annotated[int, Field(strict=True)]
    y: Annotated[int, Field(strict=True)]
    width: StrictPositiveInt
    height: StrictPositiveInt


class Sampling(_Contract):
    output_size_px: Annotated[list[OutputDimension], Field(min_length=2, max_length=2)]

    @model_validator(mode="after")
    def bounded_pixel_count(self) -> "Sampling":
        width, height = self.output_size_px
        if width * height > MAX_OUTPUT_PIXELS:
            raise ValueError(f"Output must contain at most {MAX_OUTPUT_PIXELS:,} pixels")
        return self


class SlideRef(_Contract):
    source_id: NonemptyString
    slide_id: NonemptyString
    content_version: NonemptyString


class AssetRef(_Contract):
    source_id: NonemptyString
    asset_id: NonemptyString
    content_version: NonemptyString
