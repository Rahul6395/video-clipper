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
from typing import Callable, Optional

from .config import JOB_TTL_SECONDS, MAX_PARALLEL_JOBS, ROOT
from .render import ClipError, ClipOptions, make_clip

KEEP_RESULTS_SECONDS = JOB_TTL_SECONDS  # delete finished clips after this (default 1 hour)


@dataclass
class Job:
    id: str
    folder: Path
    status: str = "queued"      # queued | running | done | error
    progress: float = 0.0       # 0..1
    error: Optional[str] = None
    output: Optional[Path] = None
    result: Optional[dict] = None   # tasks (e.g. facecam detection) return data instead of a file
    message: Optional[str] = None   # what a task is doing right now, for the user
    created: float = field(default_factory=time.time)

    def public(self) -> dict:
        out = {"id": self.id, "status": self.status,
               "progress": round(self.progress * 100, 1), "error": self.error}
        if self.result is not None:
            out["result"] = self.result
        if self.message:
            out["message"] = self.message
        return out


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

    def submit(self, job_id: str, folder: Path, src: Path, opts: ClipOptions,
               after: Optional[Callable[[], None]] = None) -> Job:
        """
        Start a job. after() runs when it ends (ok or not).
        Default: delete src (the old one-off upload). /api/render passes a no-op to keep the source.
        """
        self.cleanup()
        job = Job(id=job_id, folder=folder)
        with self._lock:
            self._jobs[job_id] = job
        self._pool.submit(self._run, job, src, opts, after)
        return job

    def submit_task(self, fn: Callable[..., dict], error_types: tuple = (), with_job: bool = False) -> Job:
        """
        Run fn() in the background (e.g. facecam detection). Its dict becomes job.result.
        with_job=True: fn(job) is called, so it can set job.progress and job.message while it runs.
        Exceptions of error_types are shown to the user as they are; others as "Unexpected error".
        """
        self.cleanup()
        job_id, folder = self.new_folder()
        job = Job(id=job_id, folder=folder)
        with self._lock:
            self._jobs[job_id] = job

        def run():
            job.status = "running"
            try:
                job.result = fn(job) if with_job else fn()
                job.status, job.progress, job.message = "done", 1.0, None
            except error_types as e:
                job.status, job.error = "error", str(e)
            except Exception as e:
                job.status, job.error = "error", f"Unexpected error: {e}"

        self._pool.submit(run)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def _run(self, job: Job, src: Path, opts: ClipOptions, after: Optional[Callable[[], None]]) -> None:
        job.status = "running"
        out = job.folder / "clip.mp4"

        def progress(f: float) -> None:
            job.progress = f

        try:
            # cwd = project root, so relative paths inside filters work (also on Windows)
            make_clip(str(src), str(out), opts, on_progress=progress, cwd=str(ROOT))
            job.output, job.status, job.progress = out, "done", 1.0
        except ClipError as e:
            job.status, job.error = "error", str(e)
        except Exception as e:  # never let a worker thread die silently
            job.status, job.error = "error", f"Unexpected error: {e}"
        finally:
            try:
                after() if after else src.unlink(missing_ok=True)
            except OSError:
                pass

    def cleanup(self) -> None:
        cutoff = time.time() - KEEP_RESULTS_SECONDS
        with self._lock:
            old = [j for j in self._jobs.values()
                   if j.created < cutoff and j.status in ("done", "error")]
            for j in old:
                self._jobs.pop(j.id, None)
        for j in old:
            shutil.rmtree(j.folder, ignore_errors=True)
