"""
Assets: logos, frames and layer images, uploaded ONCE and then referenced by asset_id.

    storage/assets/<id>/asset.<ext>
    storage/assets/<id>/meta.json     {id, filename, ext, width, height, created}

Assets not used for ASSET_TTL_SECONDS are deleted.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import BinaryIO

ID_RE = re.compile(r"[0-9a-f]{32}")


class AssetError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


class AssetStore:
    def __init__(self, root: Path, max_bytes: int, allowed_ext: set[str], ttl_seconds: int):
        self.root = root
        self.max_bytes = max_bytes
        self.allowed = allowed_ext
        self.ttl = ttl_seconds
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, stream: BinaryIO, filename: str, too_big_status: int = 400) -> dict:
        """Save an uploaded image: extension whitelist, size limit, and it must really be an image."""
        self.cleanup()
        ext = Path(filename or "").suffix.lower()
        if ext not in self.allowed:
            raise AssetError(f"File type '{ext or '?'}' not allowed. Use: {', '.join(sorted(self.allowed))}")
        aid = uuid.uuid4().hex
        d = self.root / aid
        d.mkdir(parents=True)
        path = d / f"asset{ext}"
        size = 0
        try:
            with open(path, "wb") as f:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise AssetError(f"{Path(filename).name} is larger than "
                                         f"{self.max_bytes // (1024 * 1024)} MB", too_big_status)
                    f.write(chunk)
            width, height = self._check_image(path, Path(filename).name)
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise
        meta = {"id": aid, "filename": Path(filename).name[:200], "ext": ext,
                "width": width, "height": height, "created": time.time(), "last_used": time.time()}
        (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return meta

    @staticmethod
    def _check_image(path: Path, name: str) -> tuple[int, int]:
        """Open it with Pillow, so a renamed non-image file is rejected."""
        from PIL import Image
        try:
            with Image.open(path) as im:
                im.verify()
            with Image.open(path) as im:
                return im.size
        except Exception:
            raise AssetError(f"{name} is not a valid PNG/JPG/WEBP image")

    def get(self, aid: str) -> tuple[Path, dict]:
        """(file path, meta) for an asset id. Raises AssetError(404) if it does not exist."""
        if not ID_RE.fullmatch(aid or ""):
            raise AssetError(f"Asset '{aid}' not found", 404)
        d = self.root / aid
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise AssetError(f"Asset '{aid}' not found (it may have expired)", 404)
        if time.time() - meta.get("last_used", 0) > 60:   # not on every request
            meta["last_used"] = time.time()
            try:
                # write a new file and swap it in, so a parallel reader never sees half a file
                tmp = d / f"meta.{uuid.uuid4().hex}.tmp"
                tmp.write_text(json.dumps(meta), encoding="utf-8")
                os.replace(tmp, d / "meta.json")
            except OSError:
                tmp.unlink(missing_ok=True)   # only the "last used" time; not important
        return d / f"asset{meta['ext']}", meta

    def cleanup(self) -> None:
        cutoff = time.time() - self.ttl
        for d in self.root.iterdir():
            try:
                last = json.loads((d / "meta.json").read_text(encoding="utf-8")).get("last_used", 0)
            except (OSError, ValueError):
                last = d.stat().st_mtime
            if last < cutoff:
                shutil.rmtree(d, ignore_errors=True)


def public(meta: dict) -> dict:
    return {"asset_id": meta["id"], "filename": meta["filename"],
            "width": meta["width"], "height": meta["height"]}
