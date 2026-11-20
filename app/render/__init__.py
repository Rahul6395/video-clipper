"""
The renderer: turns clip options into ONE ffmpeg command.

    spec.py      Pydantic RenderSpec (what the browser sends)
    graph.py     helper to build -filter_complex with named labels
    layers.py    hide areas, shapes, images
    reframe.py   portrait / square / landscape / original
    overlays.py  frame + logo
    builder.py   puts the steps together, runs ffmpeg
    core.py      shared types, constants, probe(), run_ffmpeg()
"""

from .builder import build_command, make_clip
from .core import (FORMATS, HIDE_EFFECTS, LAYER_TYPES, LOGO_POSITIONS, MAX_BORDER_PX, MAX_LAYERS, MODES,
                   QUALITY, SHAPES, ClipError, ClipOptions, Layer, VideoInfo, output_size, probe, run_ffmpeg)
from .layers import (blur_radius, hide_box, layer_pixel_box, layer_window, parse_layers, render_image,
                     render_layer_assets, render_shape)
