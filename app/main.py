"""
FastAPI server for the video clipper.

Run:   uvicorn app.main:app --reload --port 8000
Open:  http://localhost:8000

API
  POST /api/clip                 multipart form -> {"id": "..."}
                                 optional: layers=<JSON array> + files layer_image_0, layer_image_1, ...
  GET  /api/jobs/{id}            -> {"status": "queued|running|done|error", "progress": 0-100, "error": null}
  GET  /api/jobs/{id}/download   -> the finished MP4
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import UploadFile as StarletteUpload

from .clipper import FORMATS, LOGO_POSITIONS, MAX_LAYERS, MODES, ClipError, ClipOptions, parse_layers
from .jobs import JobManager

ROOT = Path(__file__).resolve().parent.parent
MAX_VIDEO_MB = 500
MAX_IMAGE_MB = 10
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".3gp"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
LAYER_IMAGE_FIELD = re.compile(r"layer_image_\d{1,2}")   # layer_image_0 ... layer_image_99

app = FastAPI(title="Video Clipper")
jobs = JobManager(ROOT / "storage")


def save_upload(up: UploadFile, folder: Path, name: str, allowed: set[str], max_mb: int,
                too_big_status: int = 413) -> Path:
    """Stream an upload to disk with an extension whitelist and a size limit."""
    ext = Path(up.filename or "").suffix.lower()
    if ext not in allowed:
        raise HTTPException(400, f"File type '{ext or '?'}' not allowed. Use: {', '.join(sorted(allowed))}")
    path = folder / f"{name}{ext}"
    size, limit = 0, max_mb * 1024 * 1024
    with open(path, "wb") as f:
        while chunk := up.file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                break
            f.write(chunk)
    if size > limit:
        path.unlink(missing_ok=True)
        raise HTTPException(too_big_status, f"{name} is larger than {max_mb} MB")
    return path


def has_file(up: Optional[UploadFile]) -> bool:
    return up is not None and bool(up.filename)


def check_image(path: Path, name: str) -> None:
    """Make sure an uploaded layer image really is an image (not just a renamed file)."""
    from PIL import Image
    try:
        with Image.open(path) as im:
            im.verify()
    except Exception:
        raise HTTPException(400, f"{name} is not a valid PNG/JPG/WEBP image")


@app.post("/api/clip")
async def create_clip(
    request: Request,
    video: UploadFile = File(...),
    start: float = Form(...),
    end: float = Form(...),
    format: str = Form("portrait"),
    mode: str = Form("cover"),
    crop_pos: float = Form(0.5),
    logo: Optional[UploadFile] = File(None),
    logo_pos: str = Form("top-right"),
    logo_size: float = Form(0.18),
    logo_opacity: float = Form(1.0),
    frame: Optional[UploadFile] = File(None),
    mute: bool = Form(False),
    layers: Optional[str] = Form(None),
):
    if format not in FORMATS:
        raise HTTPException(400, f"format must be one of {list(FORMATS)}")
    if mode not in MODES:
        raise HTTPException(400, f"mode must be one of {list(MODES)}")
    if logo_pos not in LOGO_POSITIONS:
        raise HTTPException(400, f"logo_pos must be one of {list(LOGO_POSITIONS)}")
    if end <= start:
        raise HTTPException(400, "end must be greater than start")

    # Layer images arrive as extra file fields: layer_image_0, layer_image_1, ...
    # (the form is already parsed by FastAPI, so this just reads it again from memory)
    form = await request.form()
    layer_uploads = {k: v for k, v in form.multi_items()
                     if LAYER_IMAGE_FIELD.fullmatch(k) and isinstance(v, StarletteUpload) and v.filename}
    if len(layer_uploads) > MAX_LAYERS:
        raise HTTPException(400, f"Too many layer images (max {MAX_LAYERS})")

    # Check the layers JSON BEFORE saving anything, so bad requests fail fast.
    # Image references are checked against the uploaded field names here.
    try:
        parse_layers(layers, {k: k for k in layer_uploads})
    except ClipError as e:
        raise HTTPException(400, str(e))

    job_id, folder = jobs.new_folder()
    try:
        src = await run_in_threadpool(save_upload, video, folder, "source", VIDEO_EXT, MAX_VIDEO_MB)
        logo_path = (await run_in_threadpool(save_upload, logo, folder, "logo", IMAGE_EXT, MAX_IMAGE_MB)
                     if has_file(logo) else None)
        frame_path = (await run_in_threadpool(save_upload, frame, folder, "frame", IMAGE_EXT, MAX_IMAGE_MB)
                      if has_file(frame) else None)

        # save only the layer images that a layer actually uses
        used = {d.get("image") for d in parse_json_list(layers) if isinstance(d, dict)}
        image_paths: dict[str, str] = {}
        for name, up in layer_uploads.items():
            if name not in used:
                continue
            path = await run_in_threadpool(save_upload, up, folder, name, IMAGE_EXT, MAX_IMAGE_MB, 400)
            await run_in_threadpool(check_image, path, name)
            image_paths[name] = str(path)
        layer_list = parse_layers(layers, image_paths)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)  # don't leave half-saved uploads behind
        raise

    opts = ClipOptions(
        start=start, end=end, format=format, mode=mode, crop_pos=crop_pos,
        logo_path=str(logo_path) if logo_path else None, logo_pos=logo_pos,
        logo_size=logo_size, logo_opacity=logo_opacity,
        frame_path=str(frame_path) if frame_path else None, mute=mute,
        layers=layer_list,
    )
    job = jobs.submit(job_id, folder, src, opts)
    return {"id": job.id}


def parse_json_list(text: Optional[str]) -> list:
    """The layers JSON as a plain list (already validated by parse_layers)."""
    return json.loads(text) if text else []


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found (it may have expired)")
    return job.public()


@app.get("/api/jobs/{job_id}/download")
def job_download(job_id: str):
    job = jobs.get(job_id)
    if not job or job.status != "done" or not job.output or not job.output.exists():
        raise HTTPException(404, "Clip not ready")
    return FileResponse(job.output, media_type="video/mp4", filename=f"clip-{job_id[:8]}.mp4")


# The web UI (static/index.html). Mounted last so /api routes win.
app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
