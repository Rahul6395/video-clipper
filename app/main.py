"""
FastAPI server for the video clipper.

Run:   uvicorn app.main:app --reload --port 8000
Open:  http://localhost:8000

API (new: upload once, export many times)
  GET  /api/config                      shared constants for the frontend (formats, quality, limits…)
  POST /api/sources                     {filename, size} -> {id, chunk_size, total_chunks, …}
  PUT  /api/sources/{id}/chunk?index=n  raw bytes of one chunk (8 MB)
  GET  /api/sources/{id}                upload status: which chunks arrived (to resume)
  POST /api/sources/{id}/complete       -> {width, height, duration, fps, has_audio}
  GET  /api/sources/{id}/frame?t=&w=    JPG of one frame
  GET  /api/sources/{id}/file           the video itself (supports Range, for the player)
  POST /api/assets                      multipart "file" (logo / frame / image) -> {asset_id, …}
  GET  /api/assets/{id}                 the image
  POST /api/render                      RenderSpec JSON -> {id}   (see app/render/spec.py)
  GET  /api/layouts                     layout definitions (slots, splits) – shared with the preview
  POST /api/sources/{id}/transcribe     {start, end, language, model} -> job; result = {language, words}
  POST /api/captions/export             {format: srt|vtt, start, end, chunks} -> the subtitle file
  POST /api/sources/{id}/detect-facecam {start?, end?} -> job; the job's "result" is
                                        {found, box: {x, y, w, h}, confidence}

API (old, still works)
  POST /api/clip                        multipart form -> {"id": "..."}
                                        optional: layers=<JSON array> + files layer_image_0, layer_image_1, ...
                                        optional split layout: layout=facecam_top|facecam_bottom, split,
                                        facecam_box, game_box, divider, divider_color, divider_px, blur_overlap
Jobs (both)
  GET  /api/jobs/{id}                   -> {"status": "queued|running|done|error", "progress": 0-100, "error": null}
  GET  /api/jobs/{id}/download          -> the finished MP4
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Annotated, Literal, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.datastructures import UploadFile as StarletteUpload

from . import config
from .assets import AssetError, AssetStore
from .assets import public as asset_public
from .clipper import FORMATS, LOGO_POSITIONS, MAX_LAYERS, MODES, ClipError, Layer, parse_layers
from .jobs import JobManager
from .render.layout import DATA as LAYOUT_DATA
from .render.spec import RenderSpec, explain, simple_layout
from .sources import SourceError, SourceStore

ROOT = config.ROOT
MAX_VIDEO_MB = 500          # old /api/clip form upload only (the new chunked upload allows 10 GB)
CAPTION_MAX_SECONDS = 600   # longest clip we transcribe in one go
MAX_IMAGE_MB = config.CONSTANTS["limits"]["max_image_mb"]
VIDEO_EXT = set(config.CONSTANTS["limits"]["video_ext"])
IMAGE_EXT = set(config.CONSTANTS["limits"]["image_ext"])
LAYER_IMAGE_FIELD = re.compile(r"layer_image_\d{1,2}")   # layer_image_0 ... layer_image_99

app = FastAPI(title="Video Clipper")
jobs = JobManager(config.STORAGE / "jobs")
sources = SourceStore(config.STORAGE / "sources", config.MAX_SOURCE_BYTES, config.CHUNK_SIZE,
                      config.SOURCE_TTL_SECONDS, VIDEO_EXT)
assets = AssetStore(config.STORAGE / "assets", MAX_IMAGE_MB * 1024 * 1024, IMAGE_EXT, config.ASSET_TTL_SECONDS)


# Store errors become normal JSON errors: {"detail": "..."}
@app.exception_handler(SourceError)
@app.exception_handler(AssetError)
async def _store_error(_request: Request, e: Exception):
    return JSONResponse({"detail": str(e)}, status_code=getattr(e, "status", 400))


async def parse_json(request: Request, model: type[BaseModel]):
    """Read the JSON body into a Pydantic model. Any problem -> 400 with a clear message."""
    body = await request.body()
    try:
        return model.model_validate_json(body or b"{}")
    except ValidationError as e:
        raise HTTPException(400, explain(e))


# ------------------------------------------------------------------ config

@app.get("/api/config")
def get_config():
    """Shared constants. The browser preview uses these, so it matches the export."""
    return {**config.CONSTANTS, "upload": {"max_bytes": config.MAX_SOURCE_BYTES,
                                           "chunk_size": config.CHUNK_SIZE},
            "overlays": {"all_tiers_unlocked": config.ALL_TIERS_UNLOCKED}}


# ------------------------------------------------------------------ sources (chunked upload)

class SourceCreate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    filename: Annotated[str, Field(min_length=1, max_length=255)]
    size: Annotated[int, Field(ge=1)]


@app.post("/api/sources")
async def source_create(request: Request):
    body = await parse_json(request, SourceCreate)
    meta = await run_in_threadpool(sources.create, body.filename, body.size)
    return sources.public(meta)


@app.put("/api/sources/{sid}/chunk")
async def source_chunk(sid: str, request: Request, index: int = Query(..., ge=0)):
    meta = await run_in_threadpool(sources.get, sid)
    expected = sources.chunk_length(meta, index)
    # read the raw body, but never more than one chunk (protects the server's memory)
    data = bytearray()
    async for part in request.stream():
        data += part
        if len(data) > expected:
            raise HTTPException(400, f"Chunk {index} must be {expected} bytes (got more)")
    meta = await run_in_threadpool(sources.put_chunk, sid, index, bytes(data))
    return {"index": index, "received_bytes": meta["received_bytes"], "received_count": len(meta["received"]),
            "total_chunks": meta["total_chunks"]}


@app.get("/api/sources/{sid}")
def source_status(sid: str):
    return sources.public(sources.get(sid))


@app.post("/api/sources/{sid}/complete")
def source_complete(sid: str):
    meta = sources.complete(sid)
    return {**meta["info"], "id": sid}


@app.get("/api/sources/{sid}/frame")
def source_frame(sid: str, t: float = Query(0, ge=0), w: int = Query(640, ge=32, le=1920)):
    path = sources.frame(sid, t, w)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/sources/{sid}/file")
def source_file(sid: str):
    """The uploaded video, for the player after a page reload. FileResponse supports Range requests."""
    path, _meta = sources.ready(sid)
    return FileResponse(path)


class DetectRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    start: Optional[Annotated[float, Field(ge=0)]] = None
    end: Optional[Annotated[float, Field(ge=0)]] = None


@app.post("/api/sources/{sid}/detect-facecam")
async def source_detect_facecam(sid: str, request: Request):
    """Find the webcam box (runs as a job, ~2-5 s). Poll /api/jobs/{id}; the answer is in "result"."""
    from .detect.facecam import DetectError, detect_facecam   # OpenCV is only loaded when needed
    body = await parse_json(request, DetectRequest)
    path, meta = sources.ready(sid)
    dur = meta["info"]["duration"]
    start = min(body.start or 0.0, dur)
    end = min(body.end if body.end is not None else dur, dur)
    if end - start < 0.5:
        start, end = 0.0, dur
    job = jobs.submit_task(lambda: detect_facecam(str(path), start, end), (DetectError,))
    return {"id": job.id}


class TranscribeRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    start: Annotated[float, Field(ge=0)]
    end: Annotated[float, Field(ge=0)]
    language: Annotated[str, Field(pattern=r"^(auto|[a-z]{2,3})$")] = "auto"
    model: Literal["tiny", "base", "small", "medium"] = "small"


@app.post("/api/sources/{sid}/transcribe")
async def source_transcribe(sid: str, request: Request):
    """Words + timestamps for one clip (a job; cached). Poll /api/jobs/{id}: "message" says what it does."""
    from .captions.providers import TranscribeError
    from .captions.transcribe import transcribe_clip
    body = await parse_json(request, TranscribeRequest)
    path, meta = sources.ready(sid)
    info = meta["info"]
    start, end = min(body.start, info["duration"]), min(body.end, info["duration"])
    if end - start < 0.5:
        raise HTTPException(400, "The clip is too short to transcribe")
    if end - start > CAPTION_MAX_SECONDS:
        raise HTTPException(400, f"Captions work on clips up to {CAPTION_MAX_SECONDS // 60} minutes")
    cache = config.STORAGE / "captions" / sid

    def run(job):
        def progress(f):
            job.progress = f
        def message(m):
            job.message = m
        return transcribe_clip(str(path), info["duration"], info["has_audio"], start, end, body.language,
                               body.model, cache, progress, message)

    job = jobs.submit_task(run, (TranscribeError,), with_job=True)
    return {"id": job.id}


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["srt", "vtt"]
    start: Annotated[float, Field(ge=0)]
    end: Annotated[float, Field(ge=0)]
    chunks: list[dict] = Field(max_length=3000)


@app.post("/api/captions/export")
async def captions_export(request: Request):
    """The captions as an .srt or .vtt file (not burned in), with clip times."""
    from .captions.subtitles import to_srt, to_vtt
    from .render.spec import CaptionChunk
    body = await parse_json(request, ExportRequest)
    try:
        chunks = [CaptionChunk.model_validate_json(json.dumps(c)).model_dump() for c in body.chunks]
    except ValidationError as e:
        raise HTTPException(400, explain(e))
    text = (to_srt if body.format == "srt" else to_vtt)(chunks, body.start, body.end)
    media = "application/x-subrip" if body.format == "srt" else "text/vtt"
    return Response(text, media_type=f"{media}; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="captions.{body.format}"'})


# ------------------------------------------------------------------ layouts

@app.get("/api/layouts")
def get_layouts():
    """All layouts (slots, splits, colours). The preview uses the same file as the renderer."""
    return LAYOUT_DATA


# ------------------------------------------------------------------ assets

@app.post("/api/assets")
async def asset_upload(file: UploadFile = File(...)):
    meta = await run_in_threadpool(assets.save, file.file, file.filename or "")
    return asset_public(meta)


@app.get("/api/assets/{aid}")
def asset_get(aid: str):
    path, _meta = assets.get(aid)
    return FileResponse(path, headers={"Cache-Control": "public, max-age=86400"})


# ------------------------------------------------------------------ render (new)

def resolve_assets(spec: RenderSpec) -> dict[str, str]:
    """asset_id -> file path, for every asset the spec uses. Unknown id -> 400."""
    paths = {}
    for aid in spec.asset_ids():
        try:
            paths[aid] = str(assets.get(aid)[0])
        except AssetError:
            raise HTTPException(400, f"Asset '{aid}' not found (upload it again)")
    return paths


@app.post("/api/render")
async def render(request: Request):
    spec = await parse_json(request, RenderSpec)
    try:
        src, meta = sources.ready(spec.source_id)
    except SourceError as e:
        raise HTTPException(400, f"source_id: {e}")
    duration = meta["info"]["duration"]
    if spec.start >= duration - 0.05:
        raise HTTPException(400, f"start ({spec.start}s) is after the end of the video ({duration:.2f}s)")
    paths = resolve_assets(spec)
    opts = spec.to_options(paths.__getitem__)
    job_id, folder = jobs.new_folder()
    job = jobs.submit(job_id, folder, src, opts, after=lambda: None)   # keep the source for the next export
    return {"id": job.id}


# ------------------------------------------------------------------ old form API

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


def layer_to_spec(layer: Layer) -> dict:
    """A parsed Layer (from the old form) as RenderSpec JSON. image_path holds the asset id here."""
    d = {"type": layer.type, "x": layer.x, "y": layer.y, "w": layer.w, "h": layer.h,
         "from": layer.start, "to": layer.end}
    if layer.type == "hide":
        d.update(effect=layer.effect, fill=layer.fill, opacity=layer.opacity)
    elif layer.type == "shape":
        d.update(shape=layer.shape, fill=layer.fill, opacity=layer.opacity, radius=layer.radius,
                 border=layer.border, border_width=layer.border_width)
    else:
        d.update(asset_id=layer.image_path, opacity=layer.opacity)
    return d


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def form_spec_json(source_id: str, start: float, end: float, format: str, mode: str, crop_pos: float,
                   logo_id: Optional[str], logo_pos: str, logo_size: float, logo_opacity: float,
                   frame_id: Optional[str], mute: bool, layer_list: list[Layer],
                   layout_json: Optional[dict] = None) -> dict:
    """The old form's fields as RenderSpec JSON. No layout = the old format + mode reframe."""
    spec = {
        "source_id": source_id, "start": max(0.0, start), "end": end,
        "output": {"format": format, "quality": "medium"},
        "reframe": {"mode": mode, "crop_pos": clamp(crop_pos, 0, 1)},
        "frame": {"asset_id": frame_id} if frame_id else None,
        "logo": {"asset_id": logo_id, "pos": logo_pos, "size": clamp(logo_size, 0.02, 1),
                 "opacity": clamp(logo_opacity, 0, 1)} if logo_id else None,
        "mute": mute, "layers": [layer_to_spec(l) for l in layer_list],
    }
    if layout_json:
        spec["layout"] = layout_json
    return spec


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
    # split layout (facecam + game from the same video). Leave them out for the old behaviour.
    layout: str = Form("full"),                    # full | facecam_top | facecam_bottom
    split: Optional[float] = Form(None),           # facecam band height, 0.25-0.60
    facecam_box: Optional[str] = Form(None),       # JSON {x,y,w,h}, fractions of the source
    game_box: Optional[str] = Form(None),
    divider: Optional[str] = Form(None),           # on | off
    divider_color: Optional[str] = Form(None),     # #RRGGBB
    divider_px: Optional[float] = Form(None),      # 0-12
    blur_overlap: bool = Form(False),              # blur the small webcam inside the game band
):
    """
    The old one-shot API. It now saves the upload as a source + assets and builds a
    RenderSpec from the form, so it uses exactly the same renderer as /api/render.
    """
    if divider is not None and divider not in ("on", "off"):
        raise HTTPException(400, "divider must be 'on' or 'off'")
    try:   # check the layout fields before saving anything
        layout_json = simple_layout(layout, split, facecam_box, game_box,
                                    None if divider is None else divider == "on", divider_color, divider_px,
                                    blur_overlap)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if layout_json and format != "portrait":
        raise HTTPException(400, f"layout={layout} needs format=portrait (square and landscape use layout=full)")
    if format not in FORMATS:
        raise HTTPException(400, f"format must be one of {list(FORMATS)}")
    if mode not in MODES:
        raise HTTPException(400, f"mode must be one of {list(MODES)}")
    if logo_pos not in LOGO_POSITIONS:
        raise HTTPException(400, f"logo_pos must be one of {list(LOGO_POSITIONS)}")
    if end <= start:
        raise HTTPException(400, "end must be greater than start")

    # Layer images arrive as extra file fields: layer_image_0, layer_image_1, ...
    form = await request.form()
    layer_uploads = {k: v for k, v in form.multi_items()
                     if LAYER_IMAGE_FIELD.fullmatch(k) and isinstance(v, StarletteUpload) and v.filename}
    if len(layer_uploads) > MAX_LAYERS:
        raise HTTPException(400, f"Too many layer images (max {MAX_LAYERS})")

    # Check the layers JSON BEFORE saving anything, so bad requests fail fast.
    try:
        parse_layers(layers, {k: k for k in layer_uploads})
    except ClipError as e:
        raise HTTPException(400, str(e))

    job_id, folder = jobs.new_folder()
    made_assets: list[str] = []
    source_id = None
    try:
        src = await run_in_threadpool(save_upload, video, folder, "source", VIDEO_EXT, MAX_VIDEO_MB)
        source_id = sources.adopt(src, video.filename or src.name)["id"]

        async def to_asset(up: UploadFile, too_big: int) -> str:
            meta = await run_in_threadpool(assets.save, up.file, up.filename or "", too_big)
            made_assets.append(meta["id"])
            return meta["id"]

        logo_id = await to_asset(logo, 413) if has_file(logo) else None
        frame_id = await to_asset(frame, 413) if has_file(frame) else None

        # save only the layer images that a layer actually uses
        used = {d.get("image") for d in (json.loads(layers) if layers else []) if isinstance(d, dict)}
        image_ids = {name: await to_asset(up, 400) for name, up in layer_uploads.items() if name in used}
        layer_list = parse_layers(layers, image_ids)   # image_path = asset id here

        spec_json = form_spec_json(source_id, start, end, format, mode, crop_pos, logo_id, logo_pos, logo_size,
                                   logo_opacity, frame_id, mute, layer_list, layout_json)
        try:
            spec = RenderSpec.model_validate_json(json.dumps(spec_json))
        except ValidationError as e:
            raise HTTPException(400, explain(e))
        paths = resolve_assets(spec)
        src_path, _meta = sources.ready(source_id)
        opts = spec.to_options(paths.__getitem__)
    except AssetError as e:
        _cleanup_clip(folder, source_id, made_assets)
        raise HTTPException(e.status, str(e))
    except Exception:
        _cleanup_clip(folder, source_id, made_assets)  # don't leave half-saved uploads behind
        raise

    sid = source_id
    job = jobs.submit(job_id, folder, src_path, opts, after=lambda: sources.delete(sid))  # one-off upload
    return {"id": job.id}


def _cleanup_clip(folder: Path, source_id: Optional[str], asset_ids: list[str]) -> None:
    shutil.rmtree(folder, ignore_errors=True)
    if source_id:
        sources.delete(source_id)
    for aid in asset_ids:
        shutil.rmtree(assets.root / aid, ignore_errors=True)


# ------------------------------------------------------------------ jobs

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


# The web UI (static/). Mounted last so /api routes win.
app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
