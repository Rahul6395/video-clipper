"""
Batch export: many clips of one source in one go ("Export all accepted").

The browser sends one finished RenderSpec per clip (texts and captions are measured in the browser
with the real fonts, exactly like a single export). Every spec is checked first; one bad spec = a 400
that names the clip, and nothing starts. Then each clip becomes a normal render job in the queue.

    batch = {id, source_id, created, items: [{n, clip_id, title, name, job_id}]}
    name  = "01_no-way-he-did-that.mp4"   (number + a slug of the title)

The ZIP ("Download all") is made once, when every clip has finished. One folder per clip:
    01_no-way-he-did-that/video.mp4
                          thumbnail_1080x1920.jpg, thumbnail_1280x720.jpg   (when the clip has them)
                          metadata.json, youtube.txt, instagram.txt, tiktok.txt, facebook.txt
(the extra files come from the Publish Kit, see extras in make_zip). Clips that failed are left out
and listed in errors.txt. Batches live in memory, like jobs, and expire with them.
"""

from __future__ import annotations

import re
import shutil
import threading
import time
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Union

MAX_SLUG = 50
# characters Windows does not allow in a file name (plus the path separators)
_BAD = set('<>:"/\\|?*')


def slug(title: str, start: float = 0.0) -> str:
    """
    A file-name part made from a title: lower case, words joined by "-".
    Letters of every script are kept (Hindi too, with its vowel signs); anything else is a "-".
    Nothing usable left -> "clip-3-10" (the start time 3:10).
    """
    out = []
    for ch in unicodedata.normalize("NFC", title or "").lower():
        keep = (ch.isalnum() or unicodedata.category(ch).startswith("M")) and ch not in _BAD
        out.append(ch if keep else "-")
    s = re.sub(r"-{2,}", "-", "".join(out)).strip("-")
    if len(s) > MAX_SLUG:
        s = s[:MAX_SLUG].rsplit("-", 1)[0] if "-" in s[:MAX_SLUG] else s[:MAX_SLUG]
    s = s.strip("-")
    if not s:
        t = int(max(0.0, start))
        s = f"clip-{t // 60}-{t % 60:02d}"
    return s


def file_names(titles: list[tuple[str, float]]) -> list[str]:
    """['01_title.mp4', '02_other.mp4', …] – the number keeps them in order and unique."""
    width = max(2, len(str(len(titles))))
    return [f"{n:0{width}d}_{slug(t, s)}.mp4" for n, (t, s) in enumerate(titles, 1)]


@dataclass
class Batch:
    id: str
    source_id: str
    folder: Path
    items: list[dict]
    created: float = field(default_factory=time.time)
    zip_path: Optional[Path] = None


class BatchStore:
    def __init__(self, storage: Path, keep_seconds: float):
        self.storage = storage
        self.keep = keep_seconds
        self._batches: dict[str, Batch] = {}
        self._lock = threading.Lock()
        self._zip_lock = threading.Lock()

    def add(self, source_id: str, items: list[dict]) -> Batch:
        self.cleanup()
        bid = uuid.uuid4().hex
        folder = self.storage / bid
        folder.mkdir(parents=True, exist_ok=True)
        b = Batch(id=bid, source_id=source_id, folder=folder, items=items)
        with self._lock:
            self._batches[bid] = b
        return b

    def get(self, bid: str) -> Optional[Batch]:
        with self._lock:
            return self._batches.get(bid)

    def make_zip(self, b: Batch, jobs, extras: Optional[Callable[[dict], dict[str, Union[bytes, Path]]]] = None) -> Path:
        """
        The ZIP of every finished clip, one folder each (+ errors.txt for the failed ones). Made once, then
        reused. extras(item) -> {file name: bytes or a file path} for the clip's folder.
        """
        with self._zip_lock:
            if b.zip_path and b.zip_path.exists():
                return b.zip_path
            out = b.folder / "clips.zip"
            tmp = b.folder / f"{uuid.uuid4().hex}.tmp"
            errors = []
            # MP4 is already compressed: ZIP_STORED is as small and much faster
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
                for it in b.items:
                    job = jobs.get(it["job_id"])
                    if job and job.status == "done" and job.output and job.output.exists():
                        folder = it["name"][:-4] if it["name"].endswith(".mp4") else it["name"]
                        z.write(job.output, f"{folder}/video.mp4")
                        for name, data in (extras(it) if extras else {}).items():
                            if isinstance(data, Path):
                                z.write(data, f"{folder}/{name}")
                            else:
                                z.writestr(f"{folder}/{name}", data)
                    else:
                        why = (job.error if job else None) or "the clip was not made"
                        errors.append(f"{it['name']}: {why}")
                if errors:
                    z.writestr("errors.txt", "These clips could not be made:\n" + "\n".join(errors) + "\n")
            tmp.replace(out)
            b.zip_path = out
            return out

    def cleanup(self) -> None:
        cutoff = time.time() - self.keep
        with self._lock:
            old = [b for b in self._batches.values() if b.created < cutoff]
            for b in old:
                self._batches.pop(b.id, None)
        for b in old:
            shutil.rmtree(b.folder, ignore_errors=True)
