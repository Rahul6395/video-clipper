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

import json
import re
from typing import Annotated, Callable, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

from ..config import CONSTANTS
from ..library import EMOJI, FONTS, OVERLAYS, emoji_path, overlay_path, strip_emoji, tier_unlocked
from .core import MAX_BORDER_PX, MAX_LAYERS, QUALITY, ClipOptions, Layer, TextItem
from .layout import DATA as LAYOUT_DATA
from .layout import LAYOUTS, LayoutOptions
from .captions import CapChunk, CaptionsItem, CapWord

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


class OverlayLayer(Box):
    """A ready-made overlay from static/overlays/packs.json, by id (e.g. "wanted/stars_3"), never a path."""
    type: Literal["overlay"]
    overlay_id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,40}/[a-z0-9_]{1,40}$")]
    opacity: Frac = 1.0

    @field_validator("overlay_id")
    @classmethod
    def _known(cls, v):
        item = OVERLAYS.get(v)
        if not item:
            raise ValueError(f"unknown overlay '{v}'")
        if not tier_unlocked(item["tier"]):
            raise ValueError(f"overlay '{v}' needs the {item['tier']} plan")
        return v


AnyLayer = Annotated[Union[HideLayer, ShapeLayer, ImageLayer, EmojiLayer, OverlayLayer], Field(discriminator="type")]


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


# ------------------------------------------------------------------ captions (Phase 6)

class CaptionWord(Strict):
    text: Annotated[str, StringConstraints(min_length=1, max_length=60)]
    start: Seconds
    end: Seconds


class CaptionChunk(Strict):
    """One caption on screen: already broken into lines by the browser; times are SOURCE seconds."""
    start: Seconds
    end: Seconds
    lines: Annotated[list[Annotated[list[CaptionWord], Field(min_length=1, max_length=15)]],
                     Field(min_length=1, max_length=4)]

    @model_validator(mode="after")
    def _times(self):
        if self.end <= self.start:
            raise ValueError("a caption must end after it starts")
        return self


class CaptionBox(Strict):
    color: Color = "#000000"
    opacity: Frac = 0.75
    padding: Annotated[float, Field(ge=0, le=60)] = 12


class CaptionStyle(Strict):
    font: str
    size: Annotated[float, Field(ge=T["size_min"], le=T["size_max"])] = 72
    color: Color = "#ffffff"
    active_color: Color = "#ffd400"
    outline_color: Color = "#000000"
    outline_width: Annotated[float, Field(ge=0, le=T["outline_max"])] = 6
    shadow: Optional[TextShadow] = None
    box: Optional[CaptionBox] = None
    mode: Literal["highlight", "karaoke", "plain"] = "highlight"
    anim: Literal["none", "pop", "bounce"] = "none"
    y: Frac = 0.75
    line_height: Annotated[float, Field(ge=T["line_height_min"], le=T["line_height_max"])] = 1.15

    @field_validator("font")
    @classmethod
    def _font(cls, v):
        if v not in FONTS:
            raise ValueError(f"unknown font '{v}'")
        return v


class CaptionsSpec(Strict):
    style: CaptionStyle
    chunks: Annotated[list[CaptionChunk], Field(max_length=3000)]

    def to_item(self) -> CaptionsItem:
        f, st = FONTS[self.style.font], self.style
        chunks = []
        for c in self.chunks:
            lines = []
            for line in c.lines:
                words = [CapWord(strip_emoji(w.text), w.start, w.end) for w in line]
                words = [w for w in words if w.text.strip()]
                if words:
                    lines.append(words)
            if lines:
                chunks.append(CapChunk(c.start, c.end, lines))
        return CaptionsItem(
            family=f["family"], ratio=f["ratio"], asc=f["asc"], desc=f["desc"], size=st.size, chunks=chunks,
            color=st.color.lower(), active_color=st.active_color.lower(), outline_color=st.outline_color.lower(),
            outline_width=st.outline_width,
            shadow_color=st.shadow.color.lower() if st.shadow else None,
            shadow_opacity=st.shadow.opacity if st.shadow else 0.6,
            shadow_distance=st.shadow.distance if st.shadow else 4,
            box_color=st.box.color.lower() if st.box else None, box_opacity=st.box.opacity if st.box else 0.75,
            box_padding=st.box.padding if st.box else 12,
            mode=st.mode, anim=st.anim, y=st.y, line_height=st.line_height,
        )


# ------------------------------------------------------------------ layout (Phase 3)

class Region(Strict):
    """A box on the source video (fractions 0-1) that fills a slot."""
    x: Frac
    y: Frac
    w: Size
    h: Size

    @model_validator(mode="after")
    def _inside(self):
        if self.x + self.w > 1.001 or self.y + self.h > 1.001:
            raise ValueError("the region goes outside the video (x + w and y + h must be <= 1)")
        return self


class Segment(Strict):
    """
    What plays in a slot. Phase 3: one segment per slot, from the spec's own source and start/end.
    (Phase 3b will allow other sources, in/out points and several segments per slot.)
    """
    region: Optional[Region] = None      # None = a centred crop with the slot's shape
    source_id: Optional[ID] = None       # must be the spec's source_id for now


class Slot(Strict):
    segments: Annotated[list[Segment], Field(min_length=1, max_length=1)]


# defaults come from layouts.json (the one place for layout defaults; the browser reads it too)
_DIV = LAYOUT_DATA["divider"]
_PIP = LAYOUTS["facecam_pip"]["pip"]


class Divider(Strict):
    color: Color = _DIV["default_color"]
    width: Annotated[float, Field(ge=0, le=_DIV["width_max"])] = _DIV["default_width"]


class Pip(Strict):
    corner: Literal["top-left", "top-right", "bottom-left", "bottom-right"] = _PIP["corner"]
    size: Annotated[float, Field(ge=_PIP["size_min"], le=_PIP["size_max"])] = _PIP["size"]
    shape: Literal["circle", "rounded", "rect"] = _PIP["shape"]


class LayoutSpec(Strict):
    id: str
    split: Optional[Annotated[float, Field(ge=0, le=1)]] = None
    slots: dict[str, Slot] = {}
    divider: Optional[Divider] = None
    background: Optional[Literal["blur", "black"]] = None
    pip: Optional[Pip] = None
    swap: bool = False            # bands upside down (facecam <-> game); the split keeps its meaning
    blur_overlap: bool = False    # blur the small webcam where it shows inside the game slot
    fit_facecam: bool = False     # "Fit band to webcam": the split comes from the facecam region's shape

    @model_validator(mode="after")
    def _check(self):
        lay = LAYOUTS.get(self.id)
        if not lay:
            raise ValueError(f"unknown layout '{self.id}' (use one of: {', '.join(LAYOUTS)})")
        names = {s["name"] for s in lay["slots"]}
        extra = set(self.slots) - names
        if extra:
            raise ValueError(f"layout '{self.id}' has no slot {sorted(extra)} (slots: {sorted(names)})")
        sp = lay.get("split")
        if self.split is not None:
            if not sp:
                raise ValueError(f"layout '{self.id}' has no split")
            if not sp["min"] <= self.split <= sp["max"]:
                raise ValueError(f"split must be between {sp['min']} and {sp['max']} for '{self.id}'")
        if self.background and self.background not in lay.get("backgrounds", []):
            raise ValueError(f"layout '{self.id}' has no background choice")
        if self.pip and "pip" not in lay:
            raise ValueError(f"layout '{self.id}' has no facecam bubble")
        if self.swap and not lay.get("swap"):
            raise ValueError(f"layout '{self.id}' can't be swapped (only: "
                             f"{', '.join(l['id'] for l in LAYOUT_DATA['layouts'] if l.get('swap'))})")
        kinds = {s["kind"] for s in lay["slots"]}
        if self.fit_facecam and not any(s["kind"] == "facecam" and s.get("h") == "S" for s in lay["slots"]):
            raise ValueError(f"fit_facecam needs a layout with a facecam band ('{self.id}' has none)")
        if self.blur_overlap and not {"facecam", "game"} <= kinds:
            raise ValueError(f"blur_overlap needs a layout with a facecam and a game slot ('{self.id}' has none)")
        return self

    def to_options(self) -> LayoutOptions:
        regions = {}
        for name, slot in self.slots.items():
            r = slot.segments[0].region
            if r:
                regions[name] = (r.x, r.y, r.w, r.h)
        return LayoutOptions(
            id=self.id, split=self.split, regions=regions,
            divider_color=self.divider.color.lower() if self.divider and self.divider.width > 0 else None,
            divider_width=self.divider.width if self.divider else 0, background=self.background,
            pip_corner=self.pip.corner if self.pip else None, pip_size=self.pip.size if self.pip else None,
            pip_shape=self.pip.shape if self.pip else None,
            swap=self.swap, blur_overlap=self.blur_overlap, fit_facecam=self.fit_facecam,
        )


# ------------------------------------------------------------------ the simple split-layout options
# The old form API (POST /api/clip) and the CLI describe a split layout with a few flat fields.
# They become a normal LayoutSpec here, so all three ways render with the same code.

SIMPLE_LAYOUTS = {"full": None, "facecam_top": ("facecam_game", False), "facecam_bottom": ("facecam_game", True)}


def parse_box(name: str, value) -> Optional[dict]:
    """A box as JSON '{"x":..,"y":..,"w":..,"h":..}', 'x,y,w,h' or a dict -> checked dict (fractions 0-1)."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        text = value.strip()
        try:
            value = json.loads(text) if text.startswith("{") else dict(zip("xywh", (float(v) for v in text.split(","))))
        except ValueError:
            raise ValueError(f"{name} must be JSON like {{\"x\":0,\"y\":0.46,\"w\":0.23,\"h\":0.24}} or 'x,y,w,h'")
    if not isinstance(value, dict) or set(value) != {"x", "y", "w", "h"}:
        raise ValueError(f"{name} needs exactly x, y, w and h (fractions 0-1 of the video)")
    try:
        r = Region.model_validate({k: float(v) if isinstance(v, int) and not isinstance(v, bool) else v
                                   for k, v in value.items()})
    except ValidationError as e:
        raise ValueError(f"{name}: {explain(e)}")
    return {"x": r.x, "y": r.y, "w": r.w, "h": r.h}


def simple_layout(layout: str = "full", split: Optional[float] = None, facecam_box=None, game_box=None,
                  divider: Optional[bool] = None, divider_color: Optional[str] = None,
                  divider_px: Optional[float] = None, blur_overlap: bool = False,
                  fit_band: bool = False) -> Optional[dict]:
    """
    The flat options -> the "layout" part of a RenderSpec (a dict), or None for "full" (the old
    format + mode reframe, exactly as before). Raises ValueError with a message for the user.
      layout        full | facecam_top | facecam_bottom (= facecam_game with swap)
      split         the FACECAM band height, 0.25-0.60 of the output (default from layouts.json)
      divider       line between the bands on/off (default: layouts.json), colour #RRGGBB, 0-12 px
      fit_band      the split is worked out from facecam_box's shape (split is then ignored)
    """
    if layout not in SIMPLE_LAYOUTS:
        raise ValueError(f"layout must be one of: {', '.join(SIMPLE_LAYOUTS)}")
    fc, gm = parse_box("facecam_box", facecam_box), parse_box("game_box", game_box)
    if SIMPLE_LAYOUTS[layout] is None:
        used = [n for n, v in (("split", split), ("facecam_box", fc), ("game_box", gm), ("divider", divider),
                               ("divider_color", divider_color), ("divider_px", divider_px)) if v is not None]
        if blur_overlap:
            used.append("blur_overlap")
        if fit_band:
            used.append("fit_band")
        if used:
            raise ValueError(f"{', '.join(used)} only work with layout=facecam_top or facecam_bottom")
        return None
    lid, swap = SIMPLE_LAYOUTS[layout]
    if fit_band and not fc:
        raise ValueError("fit_band needs facecam_box (the band takes the box's shape)")
    sp = LAYOUTS[lid]["split"]
    if split is not None and not sp["min"] <= split <= sp["max"]:
        raise ValueError(f"split must be between {sp['min']} and {sp['max']} (the facecam band height)")
    if divider_px is not None and not 0 <= divider_px <= _DIV["width_max"]:
        raise ValueError(f"divider_px must be between 0 and {_DIV['width_max']}")
    if divider_color is not None:
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", divider_color):
            raise ValueError("divider_color must look like #RRGGBB")
    on = _DIV["default_on"] if divider is None else divider
    width = _DIV["default_width"] if divider_px is None else divider_px
    slots = {name: {"segments": [{"region": box}]} for name, box in (("facecam", fc), ("game", gm)) if box}
    return {"id": lid, "split": split, "swap": swap, "blur_overlap": bool(blur_overlap),
            "fit_facecam": bool(fit_band), "slots": slots,
            "divider": {"color": divider_color or _DIV["default_color"], "width": width} if on and width > 0 else None}


class CoverRef(Strict):
    """Show this clip's thumbnail as the first 0.1 s (so it can be picked as the cover). Off when missing."""
    clip_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{12}$")]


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
    layout: Optional[LayoutSpec] = None    # None = the old reframe (mode + crop_pos)
    captions: Optional[CaptionsSpec] = None
    cover: Optional[CoverRef] = None

    @model_validator(mode="after")
    def _check_times(self):
        if self.end - self.start < 0.1:
            raise ValueError("end must be at least 0.1 s after start")
        if self.layout:
            lay = LAYOUTS[self.layout.id]
            if self.output.format not in lay["formats"]:
                raise ValueError(f"layout '{self.layout.id}' is not available for {self.output.format} "
                                 f"(use: {', '.join(lay['formats'])})")
            for name, slot in self.layout.slots.items():
                sid = slot.segments[0].source_id
                if sid and sid != self.source_id:
                    raise ValueError(f"slot '{name}': a different video per slot comes in Phase 3b")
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
            elif isinstance(l, OverlayLayer):  # so is an overlay (animated ones are looped by ffmpeg)
                layer.type, layer.image_path, layer.opacity = "image", overlay_path(l.overlay_id), l.opacity
                layer.animated = OVERLAYS[l.overlay_id]["animated"]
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
            layout=self.layout.to_options() if self.layout else None,
            captions=self.captions.to_item() if self.captions and self.captions.chunks else None,
        )


def explain(e: ValidationError) -> str:
    """Turn Pydantic errors into one short, readable message (for a 400 response)."""
    parts = []
    for err in e.errors()[:5]:
        # Pydantic puts the union tag after the list index: ('layers', 0, 'shape', 'fill').
        # Drop that tag, but keep a real field that happens to be called "shape".
        raw, path = list(err["loc"]), []
        for i, p in enumerate(raw):
            if p in ("hide", "shape", "image", "emoji", "overlay") and i > 0 and isinstance(raw[i - 1], int):
                continue
            path.append(str(p))
        loc = ".".join(path)
        msg = err["msg"].removeprefix("Value error, ")
        parts.append(f"{loc}: {msg}" if loc else msg)
    more = len(e.errors()) - 5
    return "; ".join(parts) + (f" (+{more} more)" if more > 0 else "")
