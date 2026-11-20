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

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

from ..config import CONSTANTS
from ..library import EMOJI, FONTS, emoji_path, strip_emoji
from .core import MAX_BORDER_PX, MAX_LAYERS, QUALITY, ClipOptions, Layer, TextItem

T = CONSTANTS["text"]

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


class EmojiLayer(Box):
    """An emoji sticker. emoji = an id from static/emoji/emoji.json (e.g. "1f525"), never a path."""
    type: Literal["emoji"]
    emoji: Annotated[str, StringConstraints(pattern=r"^[0-9a-f_]{2,60}$")]
    opacity: Frac = 1.0

    @field_validator("emoji")
    @classmethod
    def _known(cls, v):
        if v not in EMOJI:
            raise ValueError(f"unknown emoji '{v}'")
        return v


AnyLayer = Annotated[Union[HideLayer, ShapeLayer, ImageLayer, EmojiLayer], Field(discriminator="type")]


# ------------------------------------------------------------------ text

Anim = Literal["none", "fade", "pop", "slide"]
Line = Annotated[str, StringConstraints(max_length=T["max_line_chars"])]


class TextBoxStyle(Strict):
    color: Color = "#000000"
    opacity: Frac = 0.6
    padding: Annotated[float, Field(ge=0, le=T["padding_max"])] = 24     # px
    radius: Frac = 0.3                                                    # of half the shorter side


class TextShadow(Strict):
    color: Color = "#000000"
    opacity: Frac = 0.6
    distance: Annotated[float, Field(ge=0, le=T["shadow_max"])] = 6       # px, down-right


class TextLayer(Strict):
    """
    A text block. The browser has already wrapped it into `lines` (with the same font) and
    measured the block: x, y, w, h = the whole block incl. box padding, fractions of the output.
    Text may stick out of the frame a bit, so the box is not forced inside.
    """
    type: Literal["text"]
    lines: Annotated[list[Line], Field(min_length=1, max_length=T["max_lines"])]
    font: str
    size: Annotated[float, Field(ge=T["size_min"], le=T["size_max"])]     # px at full output size
    color: Color = "#ffffff"
    outline_color: Color = "#000000"
    outline_width: Annotated[float, Field(ge=0, le=T["outline_max"])] = 0
    shadow: Optional[TextShadow] = None
    align: Literal["left", "center", "right"] = "center"
    letter_spacing: Annotated[float, Field(ge=T["letter_spacing_min"], le=T["letter_spacing_max"])] = 0
    line_height: Annotated[float, Field(ge=T["line_height_min"], le=T["line_height_max"])] = 1.1
    box: Optional[TextBoxStyle] = None
    x: Annotated[float, Field(ge=-1, le=2)]
    y: Annotated[float, Field(ge=-1, le=2)]
    w: Annotated[float, Field(gt=0, le=3)]
    h: Annotated[float, Field(gt=0, le=3)]
    from_: Optional[Seconds] = Field(None, alias="from")
    to: Optional[Seconds] = None
    anim_in: Anim = "none"
    anim_out: Anim = "none"

    @field_validator("font")
    @classmethod
    def _font(cls, v):
        if v not in FONTS:
            raise ValueError(f"unknown font '{v}' (use one of: {', '.join(FONTS)})")
        return v

    @field_validator("lines")
    @classmethod
    def _lines(cls, lines):
        # emoji can't be burned in by libass -> removed (the browser warns the user)
        lines = [strip_emoji(l) for l in lines]
        for l in lines:
            if any(ord(c) < 32 or 0x7F <= ord(c) < 0xA0 for c in l):
                raise ValueError("lines must not contain control characters (send one string per line)")
        if not any(l.strip() for l in lines):
            raise ValueError("the text is empty")
        return lines

    @model_validator(mode="after")
    def _times(self):
        if self.from_ is not None and self.to is not None and self.to <= self.from_:
            raise ValueError("'to' must be greater than 'from'")
        return self

    def to_item(self) -> TextItem:
        f = FONTS[self.font]
        b, sh = self.box, self.shadow
        return TextItem(
            lines=self.lines, font_id=self.font, family=f["family"], ratio=f["ratio"], asc=f["asc"], desc=f["desc"],
            size=self.size, x=self.x, y=self.y, w=self.w, h=self.h,
            color=self.color.lower(), outline_color=self.outline_color.lower(), outline_width=self.outline_width,
            shadow_color=sh.color.lower() if sh else None, shadow_opacity=sh.opacity if sh else 0.6,
            shadow_distance=sh.distance if sh else 6,
            align=self.align, letter_spacing=self.letter_spacing, line_height=self.line_height,
            box_color=b.color.lower() if b else None, box_opacity=b.opacity if b else 0.6,
            box_padding=b.padding if b else 0, box_radius=b.radius if b else 0.3,
            start=self.from_, end=self.to, anim_in=self.anim_in, anim_out=self.anim_out,
        )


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
    texts: Annotated[list[TextLayer], Field(max_length=T["max_texts"])] = []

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
            elif isinstance(l, EmojiLayer):   # an emoji sticker is drawn like an image layer
                layer.type, layer.image_path, layer.opacity = "image", emoji_path(l.emoji), l.opacity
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
            layers=layers, texts=[t.to_item() for t in self.texts],
        )


def explain(e: ValidationError) -> str:
    """Turn Pydantic errors into one short, readable message (for a 400 response)."""
    parts = []
    for err in e.errors()[:5]:
        # Pydantic puts the union tag after the list index: ('layers', 0, 'shape', 'fill').
        # Drop that tag, but keep a real field that happens to be called "shape".
        raw, path = list(err["loc"]), []
        for i, p in enumerate(raw):
            if p in ("hide", "shape", "image", "emoji") and i > 0 and isinstance(raw[i - 1], int):
                continue
            path.append(str(p))
        loc = ".".join(path)
        msg = err["msg"].removeprefix("Value error, ")
        parts.append(f"{loc}: {msg}" if loc else msg)
    more = len(e.errors()) - 5
    return "; ".join(parts) + (f" (+{more} more)" if more > 0 else "")
