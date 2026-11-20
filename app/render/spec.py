"""
RenderSpec: the JSON "project" the browser sends to POST /api/render.

Everything is checked here with Pydantic. Files are referenced by id (source_id, asset_id),
never by path. to_options() turns a checked spec + real file paths into ClipOptions.

Example:
    {"source_id": "…", "start": 53.3, "end": 95.0,
     "output": {"format": "portrait", "quality": "medium"},
     "reframe": {"mode": "cover", "crop_pos": 0.5},
     "frame": {"asset_id": "…"},
     "logo": {"asset_id": "…", "pos": "top-right", "size": 0.18, "opacity": 1},
     "mute": false,
     "layers": [...]}
"""

from __future__ import annotations

from typing import Annotated, Callable, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .core import MAX_BORDER_PX, MAX_LAYERS, QUALITY, ClipOptions, Layer

ID = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Color = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]
Frac = Annotated[float, Field(ge=0, le=1)]
Size = Annotated[float, Field(ge=0.01, le=1)]
Seconds = Annotated[float, Field(ge=0, le=1e6)]

# Literal lists are written out (not built from constants.json) so the error messages
# list the allowed values; tests check they match constants.json.
Format = Literal["portrait", "square", "landscape", "original"]
Mode = Literal["cover", "blur", "fit"]
Quality = Literal["draft", "medium", "high"]
LogoPos = Literal["top-left", "top-right", "bottom-left", "bottom-right", "center"]


class Strict(BaseModel):
    # strict=True: "0.5" (a string) is not accepted as a number, true is not 1, etc.
    # extra="forbid": unknown keys are an error, so typos are caught.
    model_config = ConfigDict(strict=True, extra="forbid", populate_by_name=True)


class Output(Strict):
    format: Format = "portrait"
    quality: Quality = "medium"


class Reframe(Strict):
    mode: Mode = "cover"
    crop_pos: Frac = 0.5


class AssetRef(Strict):
    asset_id: ID


class Logo(AssetRef):
    pos: LogoPos = "top-right"
    size: Annotated[float, Field(ge=0.02, le=1)] = 0.18
    opacity: Frac = 1.0


class Box(Strict):
    x: Frac
    y: Frac
    w: Size
    h: Size
    from_: Optional[Seconds] = Field(None, alias="from")
    to: Optional[Seconds] = None

    @model_validator(mode="after")
    def _check_box(self):
        if self.x + self.w > 1.001 or self.y + self.h > 1.001:
            raise ValueError("the box goes outside the frame (x + w and y + h must be <= 1)")
        if self.from_ is not None and self.to is not None and self.to <= self.from_:
            raise ValueError("'to' must be greater than 'from'")
        return self


class HideLayer(Box):
    type: Literal["hide"]
    effect: Literal["blur", "pixelate", "solid", "remove"] = "blur"
    fill: Color = "#000000"           # only used by "solid"
    opacity: Frac = 1.0               # only used by "solid"


class ShapeLayer(Box):
    type: Literal["shape"]
    shape: Literal["rect", "rounded", "ellipse"] = "rect"
    fill: Color = "#000000"
    opacity: Frac = 1.0
    radius: Frac = 0.2
    border: Optional[Color] = None
    border_width: Annotated[int, Field(ge=0, le=MAX_BORDER_PX)] = 0


class ImageLayer(Box):
    type: Literal["image"]
    asset_id: ID
    opacity: Frac = 1.0


AnyLayer = Annotated[Union[HideLayer, ShapeLayer, ImageLayer], Field(discriminator="type")]


class RenderSpec(Strict):
    source_id: ID
    start: Seconds
    end: Seconds
    output: Output = Output()
    reframe: Reframe = Reframe()
    frame: Optional[AssetRef] = None
    logo: Optional[Logo] = None
    mute: bool = False
    layers: Annotated[list[AnyLayer], Field(max_length=MAX_LAYERS)] = []

    @model_validator(mode="after")
    def _check_times(self):
        if self.end - self.start < 0.1:
            raise ValueError("end must be at least 0.1 s after start")
        return self

    def asset_ids(self) -> list[str]:
        """Every asset this spec uses (frame, logo, image layers)."""
        ids = [a.asset_id for a in (self.frame, self.logo) if a]
        ids += [l.asset_id for l in self.layers if isinstance(l, ImageLayer)]
        return ids

    def to_options(self, asset_path: Callable[[str], str]) -> ClipOptions:
        """Turn the spec into ClipOptions. asset_path(asset_id) -> file path on disk."""
        q = QUALITY[self.output.quality]
        layers = []
        for l in self.layers:
            layer = Layer(type=l.type, x=l.x, y=l.y, w=l.w, h=l.h, start=l.from_, end=l.to)
            if isinstance(l, HideLayer):
                layer.effect, layer.fill, layer.opacity = l.effect, l.fill.lower(), l.opacity
            elif isinstance(l, ShapeLayer):
                layer.shape, layer.fill, layer.opacity, layer.radius = l.shape, l.fill.lower(), l.opacity, l.radius
                layer.border = l.border.lower() if l.border else None
                layer.border_width = l.border_width
            else:
                layer.image_path, layer.opacity = asset_path(l.asset_id), l.opacity
            layers.append(layer)
        return ClipOptions(
            start=self.start, end=self.end,
            format=self.output.format, mode=self.reframe.mode, crop_pos=self.reframe.crop_pos,
            frame_path=asset_path(self.frame.asset_id) if self.frame else None,
            logo_path=asset_path(self.logo.asset_id) if self.logo else None,
            logo_pos=self.logo.pos if self.logo else "top-right",
            logo_size=self.logo.size if self.logo else 0.18,
            logo_opacity=self.logo.opacity if self.logo else 1.0,
            mute=self.mute, crf=q["crf"], preset=q["preset"], max_short_side=q["max_short_side"],
            layers=layers,
        )


def explain(e: ValidationError) -> str:
    """Turn Pydantic errors into one short, readable message (for a 400 response)."""
    parts = []
    for err in e.errors()[:5]:
        # Pydantic puts the union tag after the list index: ('layers', 0, 'shape', 'fill').
        # Drop that tag, but keep a real field that happens to be called "shape".
        raw, path = list(err["loc"]), []
        for i, p in enumerate(raw):
            if p in ("hide", "shape", "image") and i > 0 and isinstance(raw[i - 1], int):
                continue
            path.append(str(p))
        loc = ".".join(path)
        msg = err["msg"].removeprefix("Value error, ")
        parts.append(f"{loc}: {msg}" if loc else msg)
    more = len(e.errors()) - 5
    return "; ".join(parts) + (f" (+{more} more)" if more > 0 else "")
