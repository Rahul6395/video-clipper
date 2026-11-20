"""
Tiny in-memory job queue: each export runs ffmpeg in a background thread and
reports progress, so the browser can poll instead of waiting on one long request.

For production with many users, swap this for Celery / RQ + Redis — the
clipper.make_clip() call stays exactly the same.
"""

from __future__ import annotations

import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .clipper import ClipError, ClipOptions, make_clip

MAX_PARALLEL_JOBS = 2          # ffmpeg is CPU-heavy; 1-2 per CPU core pair is sensible
KEEP_RESULTS_SECONDS = 60 * 60  # delete uploads + results after 1 hour


@dataclass
class Job:
    id: str
    folder: Path
    status: str = "queued"      # queued | running | done | error
    progress: float = 0.0       # 0..1
    error: Optional[str] = None
    output: Optional[Path] = None
    created: float = field(default_factory=time.time)

    def public(self) -> dict:
        return {"id": self.id, "status": self.status,
                "progress": round(self.progress * 100, 1), "error": self.error}


class JobManager:
    def __init__(self, storage: Path):
        self.storage = storage
        self.storage.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=MAX_PARALLEL_JOBS)

    def new_folder(self) -> tuple[str, Path]:
        job_id = uuid.uuid4().hex
        folder = self.storage / job_id
        folder.mkdir(parents=True)
        return job_id, folder

    def submit(self, job_id: str, folder: Path, src: Path, opts: ClipOptions) -> Job:
        self.cleanup()
        job = Job(id=job_id, folder=folder)
        with self._lock:
            self._jobs[job_id] = job
        self._pool.submit(self._run, job, src, opts)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def _run(self, job: Job, src: Path, opts: ClipOptions) -> None:
        job.status = "running"
        out = job.folder / "clip.mp4"

        def progress(f: float) -> None:
            job.progress = f

        try:
            make_clip(str(src), str(out), opts, on_progress=progress)
            job.output, job.status, job.progress = out, "done", 1.0
        except ClipError as e:
            job.status, job.error = "error", str(e)
        except Exception as e:  # never let a worker thread die silently
            job.status, job.error = "error", f"Unexpected error: {e}"
        finally:
            src.unlink(missing_ok=True)  # the upload is no longer needed

    def cleanup(self) -> None:
        cutoff = time.time() - KEEP_RESULTS_SECONDS
        with self._lock:
            old = [j for j in self._jobs.values()
                   if j.created < cutoff and j.status in ("done", "error")]
            for j in old:
                self._jobs.pop(j.id, None)
        for j in old:
            shutil.rmtree(j.folder, ignore_errors=True)
