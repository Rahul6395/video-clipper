"""
Settings. Every value can be changed with an environment variable, e.g.

    set CLIPPER_MAX_SOURCE_GB=20        (Windows)
    export CLIPPER_SOURCE_TTL_HOURS=48  (Mac / Linux)
"""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


# where uploads, assets and finished clips are kept
STORAGE = Path(os.environ.get("CLIPPER_STORAGE", ROOT / "storage")).resolve()

MAX_SOURCE_BYTES = int(_env("CLIPPER_MAX_SOURCE_GB", 10) * 1024 ** 3)   # biggest video you can upload
CHUNK_SIZE = int(_env("CLIPPER_CHUNK_MB", 8) * 1024 * 1024)            # upload piece size
SOURCE_TTL_SECONDS = int(_env("CLIPPER_SOURCE_TTL_HOURS", 24) * 3600)  # unused sources are deleted after this
ASSET_TTL_SECONDS = int(_env("CLIPPER_ASSET_TTL_DAYS", 7) * 86400)     # logos / images
JOB_TTL_SECONDS = int(_env("CLIPPER_JOB_TTL_HOURS", 1) * 3600)         # finished clips
MAX_PARALLEL_JOBS = int(_env("CLIPPER_PARALLEL_JOBS", 2))
# Overlay tiers (free / pro / ultra) are only labels for now. Set to false to lock pro + ultra.
ALL_TIERS_UNLOCKED = os.environ.get("CLIPPER_ALL_TIERS_UNLOCKED", "true").lower() not in ("0", "false", "no")

# Shared constants (formats, sizes, quality presets, maths). The browser gets the same file.
CONSTANTS_FILE = ROOT / "app" / "render" / "constants.json"
CONSTANTS: dict = json.loads(CONSTANTS_FILE.read_text(encoding="utf-8"))
