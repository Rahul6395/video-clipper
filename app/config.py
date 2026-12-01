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


def load_dotenv(path: Path) -> None:
    """Read KEY=VALUE lines from a .env file into os.environ.
    A variable that is already set (in the real environment) wins. Lines starting with # are comments."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


# the tests set CLIPPER_NO_DOTENV=1 so a developer's .env (API keys!) is never used by them
if not os.environ.get("CLIPPER_NO_DOTENV"):
    load_dotenv(ROOT / ".env")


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
# Threads per ffmpeg process. 0 = ffmpeg decides (one per CPU core it sees). In a container ffmpeg
# sees the HOST's cores, and every decoder thread keeps its own frames in memory, so on small hosts
# (Render free = 512 MB) set 1 or 2, or the server runs out of memory and restarts.
FFMPEG_THREADS = max(0, int(_env("CLIPPER_FFMPEG_THREADS", 0)))


def ffmpeg_threads() -> list[str]:
    """["-threads", "N"] when CLIPPER_FFMPEG_THREADS is set, else []. Put it before an -i (decoding)
    or before the output file (encoding)."""
    return ["-threads", str(FFMPEG_THREADS)] if FFMPEG_THREADS else []
# Overlay tiers (free / pro / ultra) are only labels for now. Set to false to lock pro + ultra.
ALL_TIERS_UNLOCKED = os.environ.get("CLIPPER_ALL_TIERS_UNLOCKED", "true").lower() not in ("0", "false", "no")

# Shared constants (formats, sizes, quality presets, maths). The browser gets the same file.
CONSTANTS_FILE = ROOT / "app" / "render" / "constants.json"
CONSTANTS: dict = json.loads(CONSTANTS_FILE.read_text(encoding="utf-8"))
