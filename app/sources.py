"""
Source videos, uploaded ONCE in pieces ("chunks") and then reused for many exports.

    storage/sources/<id>/meta.json       name, size, which chunks arrived, video info
    storage/sources/<id>/source.part     while uploading (chunks are written at their offset)
    storage/sources/<id>/source.<ext>    when complete
    storage/sources/<id>/frames/*.jpg    cached frames for thumbnails / the timeline

Chunks can arrive in any order and can be sent again, so a broken upload just continues.
Sources that were not used for SOURCE_TTL_SECONDS are deleted.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from .config import ffmpeg_threads
from .render import ClipError, probe

ID_RE = re.compile(r"[0-9a-f]{32}")


class SourceError(Exception):
    """Bad request about a source (shown to the user as a 400 / 404)."""

    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


class SourceStore:
    def __init__(self, root: Path, max_bytes: int, chunk_size: int, ttl_seconds: int,
                 video_ext: set[str]):
        self.root = root
        self.max_bytes = max_bytes
        self.chunk_size = chunk_size
        self.ttl = ttl_seconds
        self.video_ext = video_ext
        # one re-entrant lock around every meta.json read/write: on Windows a file that is
        # being read cannot be replaced at the same moment
        self._lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ helpers

    def _dir(self, sid: str) -> Path:
        if not ID_RE.fullmatch(sid or ""):   # ids are only hex -> no "../" tricks
            raise SourceError("Source not found", 404)
        d = self.root / sid
        if not (d / "meta.json").exists():
            raise SourceError("Source not found (it may have expired)", 404)
        return d

    def _read(self, sid: str) -> dict:
        with self._lock:
            return json.loads((self._dir(sid) / "meta.json").read_text(encoding="utf-8"))

    def _write(self, sid: str, meta: dict) -> None:
        path = self.root / sid / "meta.json"
        tmp = path.with_suffix(".tmp")
        with self._lock:
            tmp.write_text(json.dumps(meta), encoding="utf-8")
            # atomic: a reader never sees half a file. On Windows, antivirus or the search
            # indexer can hold the file for a moment ("Access is denied"), so try a few times.
            for attempt in range(20):
                try:
                    os.replace(tmp, path)
                    return
                except PermissionError:
                    if attempt == 19:
                        raise
                    time.sleep(0.025)

    @staticmethod
    def public(meta: dict) -> dict:
        """What the API returns about a source."""
        keys = ("id", "filename", "size", "chunk_size", "total_chunks", "status", "info")
        out = {k: meta.get(k) for k in keys}
        # credit fields for the Publish Kit ("🎥 Credit: {streamer} – {source_link}")
        out["streamer"], out["source_link"] = meta.get("streamer", ""), meta.get("source_link", "")
        out["received"] = sorted(meta.get("received", []))
        out["received_bytes"] = meta.get("received_bytes", 0)
        return out

    # ------------------------------------------------------------------ upload

    def create(self, filename: str, size: int) -> dict:
        """Start a new upload."""
        self.cleanup()
        ext = Path(filename or "").suffix.lower()
        if ext not in self.video_ext:
            raise SourceError(f"File type '{ext or '?'}' not allowed. Use: {', '.join(sorted(self.video_ext))}")
        if size <= 0:
            raise SourceError("size must be more than 0")
        if size > self.max_bytes:
            raise SourceError(f"File is too big: {size / 1024 ** 3:.1f} GB "
                              f"(max {self.max_bytes / 1024 ** 3:.0f} GB)")
        sid = uuid.uuid4().hex
        (self.root / sid).mkdir(parents=True)
        total = (size + self.chunk_size - 1) // self.chunk_size
        meta = {"id": sid, "filename": Path(filename).name[:200], "ext": ext, "size": size,
                "chunk_size": self.chunk_size, "total_chunks": total, "received": [],
                "received_bytes": 0, "status": "uploading", "info": None,
                "created": time.time(), "last_used": time.time()}
        self._write(sid, meta)
        return meta

    def chunk_length(self, meta: dict, index: int) -> int:
        """How many bytes chunk number `index` must have (the last one is shorter)."""
        if not 0 <= index < meta["total_chunks"]:
            raise SourceError(f"Chunk index must be 0..{meta['total_chunks'] - 1}")
        return min(meta["chunk_size"], meta["size"] - index * meta["chunk_size"])

    def put_chunk(self, sid: str, index: int, data: bytes) -> dict:
        """Write one chunk at its place in the file. Sending a chunk again is fine."""
        meta = self._read(sid)
        if meta["status"] != "uploading":
            raise SourceError("This upload is already complete")
        expected = self.chunk_length(meta, index)
        if len(data) != expected:
            raise SourceError(f"Chunk {index} must be {expected} bytes (got {len(data)})")
        part = self._dir(sid) / "source.part"
        with self._lock:
            if not part.exists():
                part.touch()
        with open(part, "r+b") as f:     # several chunks can be written at the same time
            f.seek(index * meta["chunk_size"])
            f.write(data)
        with self._lock:                 # update the list of received chunks safely
            meta = self._read(sid)
            if index not in meta["received"]:
                meta["received"].append(index)
                meta["received_bytes"] += expected
            meta["last_used"] = time.time()
            self._write(sid, meta)
        return meta

    def complete(self, sid: str) -> dict:
        """All chunks are there: check the size, rename, read the video info with ffprobe."""
        meta = self._read(sid)
        d = self._dir(sid)
        if meta["status"] == "ready":
            return meta
        missing = sorted(set(range(meta["total_chunks"])) - set(meta["received"]))
        if missing:
            more = f" (+{len(missing) - 10} more)" if len(missing) > 10 else ""
            raise SourceError(f"Upload not finished: missing chunks {missing[:10]}{more}")
        part = d / "source.part"
        if not part.exists() or part.stat().st_size != meta["size"]:
            raise SourceError("Uploaded size does not match the file size")
        final = d / f"source{meta['ext']}"
        os.replace(part, final)
        try:
            info = probe(str(final))
        except ClipError as e:
            meta["status"] = "error"
            self._write(sid, meta)
            raise SourceError(f"{e}. Is this really a video?") from e
        meta.update(status="ready", info=asdict(info), last_used=time.time())
        self._write(sid, meta)
        return meta

    def adopt(self, file: Path, filename: str) -> dict:
        """Make an already-saved file (from the old /api/clip form) into a ready source."""
        sid = uuid.uuid4().hex
        d = self.root / sid
        d.mkdir(parents=True)
        ext = Path(filename or file.name).suffix.lower() or file.suffix
        final = d / f"source{ext}"
        shutil.move(str(file), final)
        size = final.stat().st_size
        meta = {"id": sid, "filename": Path(filename or file.name).name[:200], "ext": ext, "size": size,
                "chunk_size": self.chunk_size, "total_chunks": 1, "received": [0], "received_bytes": size,
                "status": "ready", "info": None, "created": time.time(), "last_used": time.time()}
        self._write(sid, meta)
        return meta

    # ------------------------------------------------------------------ use

    def get(self, sid: str) -> dict:
        return self._read(sid)

    def folder(self, sid: str) -> Path:
        """storage/sources/<id>/ (checked id). Caches like signals.json live here."""
        return self._dir(sid)

    def ready(self, sid: str) -> tuple[Path, dict]:
        """(video path, meta) of a completely uploaded source. Marks it as recently used."""
        meta = self._read(sid)
        if meta["status"] != "ready":
            raise SourceError("This source is not uploaded completely yet")
        if time.time() - meta.get("last_used", 0) > 60:   # not on every frame request
            with self._lock:
                meta = self._read(sid)
                meta["last_used"] = time.time()
                self._write(sid, meta)
        return self._dir(sid) / f"source{meta['ext']}", meta

    def frame(self, sid: str, t: float, width: int) -> Path:
        """A JPG of the frame at time t (seconds), width px wide. Cached on disk."""
        path, meta = self.ready(sid)
        dur = (meta.get("info") or {}).get("duration") or 0
        t = round(max(0.0, min(float(t), max(0.0, dur - 0.05))), 1)   # 0.1 s steps -> good caching
        width = max(32, min(int(width), 1920))
        out = self._dir(sid) / "frames" / f"{t:.1f}_{width}.jpg"
        if out.exists():
            return out
        out.parent.mkdir(exist_ok=True)
        tmp = out.with_name(f"{uuid.uuid4().hex}.jpg")   # unique: two requests may run at once
        # -ss before -i jumps straight there (fast even in a 2-hour file)
        for seek in (t, max(0.0, t - 1.0)):     # the very end of a file sometimes has no frame
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                            "-ss", f"{seek:.3f}", *ffmpeg_threads(), "-i", str(path), "-frames:v", "1",
                            "-vf", f"scale={width}:-2", "-q:v", "4", str(tmp)],
                           capture_output=True, timeout=60)
            if tmp.exists() and tmp.stat().st_size > 0:
                os.replace(tmp, out)
                return out
        tmp.unlink(missing_ok=True)
        raise SourceError("Could not read a frame at this time", 500)

    def set_fields(self, sid: str, fields: dict) -> dict:
        """Save extra fields of a source (e.g. streamer / source_link for the credit line)."""
        meta = self._read(sid)
        meta.update(fields)
        self._write(sid, meta)
        return self.public(meta)

    def delete(self, sid: str) -> None:
        if ID_RE.fullmatch(sid or ""):
            shutil.rmtree(self.root / sid, ignore_errors=True)

    def cleanup(self) -> None:
        """Delete sources that were not used for a while (finished or not)."""
        cutoff = time.time() - self.ttl
        for d in self.root.iterdir():
            try:
                meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
                old = meta.get("last_used", 0) < cutoff
            except (OSError, ValueError):
                old = d.is_dir() and d.stat().st_mtime < cutoff
            if old:
                shutil.rmtree(d, ignore_errors=True)
