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

Auto Clips (find the best moments, see app/moments/)
  GET   /api/moments/llm?count=&max_len=  AI provider info + token / cost estimate (never the key)
  POST  /api/sources/{id}/moments         settings -> job (progress + stage in "message")
  GET   /api/sources/{id}/moments         settings, moments, hype graph, running job id
  PATCH /api/sources/{id}/moments/{mid}   {status: accepted|rejected|pending, start, end}
  POST  /api/sources/{id}/moments/more    {count?} -> job: the next best, skipping existing + rejected
  POST  /api/sources/{id}/moments/add     {start, end} -> a manual moment
  GET   /api/sources/{id}/transcript?start=&end=  the cached whole-video transcript (or a part of it)

Batch export (Export all accepted clips, see app/batch.py)
  POST /api/exports/batch               {source_id, clips: [{clip_id, title, spec}]} -> {id, items}
  GET  /api/exports/batch/{id}          progress of every clip
  GET  /api/exports/batch/{id}/files/{n}  one MP4 (01_title.mp4)
  GET  /api/exports/batch/{id}/zip      all finished MP4s in one ZIP

API (old, still works)
  POST /api/clip                        multipart form -> {"id": "..."}
                                        optional: layers=<JSON array> + files layer_image_0, layer_image_1, ...
                                        optional split layout: layout=facecam_top|facecam_bottom, split,
                                        facecam_box, game_box, divider, divider_color, divider_px, blur_overlap,
                                        fit_band
Publish Kit (see app/publish/: titles, hooks, description, hashtags, tags, thumbnail texts)
  GET/PUT /api/profile                  the channel profile (name, niche, language, tone, CTA, credit, …)
  PATCH /api/sources/{id}               {streamer, source_link} for the credit line
  GET  /api/publish-kit/estimate?clips=&seconds=   tokens / cost before "Generate for all"
  POST /api/clips/{id}/publish-kit      {regenerate?, start?, end?, words?} -> job; result = the kit
  GET  /api/clips/{id}/publish-kit      the kit + the final text per platform + the limits
  PATCH /api/clips/{id}/publish-kit     {fields: {title: {value?, chosen?, locked?}, …}}
  POST /api/clips/{id}/publish-kit/regenerate  {field} -> job
  POST /api/sources/{id}/publish-kit/batch     {clip_ids, regenerate?, clips?} -> job (progress)
  POST /api/clips/{id}/thumbnails       {start?, end?} -> job; result = {candidates: best 6 frames}
  POST /api/clips/{id}/thumbnail/render ThumbSpec -> job; result = {files: PNG + JPG per size}
  GET  /api/clips/{id}/thumbnail        the rendered files of the clip (if any)
  GET  /api/clips/{id}/thumbnail/{name} thumbnail_1080x1920.jpg / .png, thumbnail_1280x720.jpg / .png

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
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.datastructures import UploadFile as StarletteUpload

from . import config
from .assets import AssetError, AssetStore
from .assets import public as asset_public
from .batch import BatchStore, file_names
from .clipper import FORMATS, LOGO_POSITIONS, MAX_LAYERS, MODES, ClipError, Layer, parse_layers
from .jobs import JobManager
from .moments import service as moments_svc
from .moments import transcript as transcript_mod
from .publish import kit as kit_mod
from .publish import profile as profile_mod
from .publish import service as publish_svc
from .publish import thumbs as thumbs_mod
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

app = FastAPI(title="dev.Sanity")
jobs = JobManager(config.STORAGE / "jobs")
sources = SourceStore(config.STORAGE / "sources", config.MAX_SOURCE_BYTES, config.CHUNK_SIZE,
                      config.SOURCE_TTL_SECONDS, VIDEO_EXT)
kits = kit_mod.KitStore()
clips = publish_svc.Clips(config.STORAGE / "sources")
PROFILE_FILE = config.STORAGE / "profile.json"
batches = BatchStore(config.STORAGE / "batches", config.JOB_TTL_SECONDS)
assets = AssetStore(config.STORAGE / "assets", MAX_IMAGE_MB * 1024 * 1024, IMAGE_EXT, config.ASSET_TTL_SECONDS)


moment_store = moments_svc.MomentStore(config.STORAGE / "feedback.jsonl")


# Store errors become normal JSON errors: {"detail": "..."}
@app.exception_handler(SourceError)
@app.exception_handler(AssetError)
@app.exception_handler(moments_svc.MomentsError)
@app.exception_handler(kit_mod.KitError)
@app.exception_handler(thumbs_mod.ThumbError)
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

    # Auto Clips (Smart) already transcribed the whole video: cut that, no new transcription.
    # Only when it is in the asked language ("auto" takes any).
    whole = transcript_mod.load(sources.folder(sid))
    if whole and whole.get("complete") and body.language in ("auto", whole.get("language")):
        part = {"language": whole.get("language"), "model": whole.get("model"), "start": start, "end": end,
                "words": transcript_mod.words_in(whole, start, end), "from_transcript": True}
        job = jobs.submit_task(lambda: part)
        return {"id": job.id}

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


# ------------------------------------------------------------------ auto clips (best moments)

MOMENT_ID = re.compile(r"[0-9a-f]{12}")


@app.get("/api/moments/llm")
def moments_llm(count: int = Query(10, ge=1, le=20), max_len: float = Query(60, ge=15, le=90)):
    """Which AI provider is set (from .env), whether it costs money, and a token / cost estimate."""
    from .moments import llm
    return {**llm.info(count, max_len), "transcribe": moments_svc.transcription_available()}


def _running_job(sid: str) -> Optional[str]:
    jid = moment_store.running.get(sid)
    job = jobs.get(jid) if jid else None
    return jid if job and job.status in ("queued", "running") else None


def _start_moments_job(sid: str, fn) -> dict:
    """One analysis per source at a time: a second request gets the running job."""
    with moment_store.lock(sid):
        jid = _running_job(sid)
        if jid:
            return {"id": jid, "running": True}
        job = jobs.submit_task(fn, (moments_svc.MomentsError,), with_job=True)
        moment_store.running[sid] = job.id
    return {"id": job.id, "running": False}


@app.post("/api/sources/{sid}/moments")
async def moments_start(sid: str, request: Request):
    settings = await parse_json(request, moments_svc.Settings)
    path, meta = sources.ready(sid)
    folder = sources.folder(sid)
    moments_svc.Run(folder, str(path), meta["info"], settings).range()   # a too short range -> 400 now
    return _start_moments_job(sid, lambda job: moments_svc.analyze(moment_store, folder, str(path), meta["info"],
                                                                    settings, job))


@app.get("/api/sources/{sid}/moments")
def moments_list(sid: str):
    sources.ready(sid)
    return moments_svc.public(moment_store.load(sources.folder(sid)), _running_job(sid))


@app.post("/api/sources/{sid}/moments/more")
async def moments_more(sid: str, request: Request):
    body = await parse_json(request, moments_svc.More)
    path, meta = sources.ready(sid)
    folder = sources.folder(sid)
    if not moment_store.load(folder):
        raise HTTPException(400, "Run 'Find best moments' first")
    return _start_moments_job(sid, lambda job: moments_svc.find_more(moment_store, folder, str(path), meta["info"],
                                                                      body.count, job))


@app.post("/api/sources/{sid}/moments/add")
async def moments_add(sid: str, request: Request):
    body = await parse_json(request, moments_svc.AddMoment)
    path, meta = sources.ready(sid)
    return await run_in_threadpool(moments_svc.add_manual, moment_store, sources.folder(sid), str(path),
                                   meta["info"], body)


@app.patch("/api/sources/{sid}/moments/{mid}")
async def moments_patch(sid: str, mid: str, request: Request):
    if not MOMENT_ID.fullmatch(mid):
        raise HTTPException(404, "Moment not found")
    body = await parse_json(request, moments_svc.Patch)
    _path, meta = sources.ready(sid)
    return moments_svc.patch(moment_store, sources.folder(sid), meta["info"], mid, body)


@app.get("/api/sources/{sid}/transcript")
def source_transcript(sid: str, start: Optional[float] = Query(None, ge=0), end: Optional[float] = Query(None, ge=0)):
    """The cached whole-video transcript (made by Auto Clips Smart mode), or the words in [start, end]."""
    sources.ready(sid)
    whole = transcript_mod.load(sources.folder(sid))
    if not whole or not whole.get("complete"):
        raise HTTPException(404, "This video has no transcript yet (Find best moments in Smart mode makes one)")
    if start is not None and end is not None and end <= start:
        raise HTTPException(400, "end must be after start")
    if start is None and end is None:
        words = whole["words"]
    else:
        words = transcript_mod.words_in(whole, start or 0.0, float("inf") if end is None else end)
    return {"language": whole.get("language"), "model": whole.get("model"), "words": words}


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


def render_options(spec: RenderSpec, duration: float):
    """The checks every render needs (also batch exports) -> ClipOptions. Problems -> 400."""
    if spec.start >= duration - 0.05:
        raise HTTPException(400, f"start ({spec.start}s) is after the end of the video ({duration:.2f}s)")
    paths = resolve_assets(spec)
    opts = spec.to_options(paths.__getitem__)
    if spec.cover:   # the clip's thumbnail as the first 0.1 s (only when asked for)
        from dataclasses import replace
        opts = replace(opts, cover_path=str(cover_file(spec.cover.clip_id, spec.source_id, spec.output.format)))
    return opts


def cover_file(cid: str, sid: str, fmt: str) -> Path:
    """The thumbnail PNG that fits the output format best (portrait -> 1080x1920, landscape -> 1280x720)."""
    try:
        csid, _m = clips.find(cid)
    except kit_mod.KitError:
        raise HTTPException(400, f"cover: clip {cid} not found")
    if csid != sid:
        raise HTTPException(400, "cover: that clip belongs to another video")
    d = thumbs_dir(sid, cid)
    order = ["1280x720", "1080x1920"] if fmt == "landscape" else ["1080x1920", "1280x720"]
    for size in order:
        f = d / f"thumbnail_{size}.png"
        if f.exists():
            return f
    raise HTTPException(400, "cover: this clip has no thumbnail yet – make one in the Publish step first")


@app.post("/api/render")
async def render(request: Request):
    spec = await parse_json(request, RenderSpec)
    try:
        src, meta = sources.ready(spec.source_id)
    except SourceError as e:
        raise HTTPException(400, f"source_id: {e}")
    opts = render_options(spec, meta["info"]["duration"])
    job_id, folder = jobs.new_folder()
    job = jobs.submit(job_id, folder, src, opts, after=lambda: None)   # keep the source for the next export
    return {"id": job.id}


# ------------------------------------------------------------------ publish kit

@app.get("/api/profile")
def profile_get():
    return profile_mod.load(PROFILE_FILE).model_dump()


@app.put("/api/profile")
async def profile_put(request: Request):
    p = await parse_json(request, profile_mod.Profile)
    return profile_mod.save(PROFILE_FILE, p).model_dump()


@app.patch("/api/sources/{sid}")
async def source_patch(sid: str, request: Request):
    body = await parse_json(request, profile_mod.SourceCredit)
    sources.get(sid)
    return sources.set_fields(sid, body.model_dump())


@app.get("/api/publish-kit/estimate")
def publish_estimate(clips_n: int = Query(1, ge=1, le=50, alias="clips"),
                     seconds: float = Query(60, ge=1, le=3600)):
    """Tokens / cost for generating kits for N clips of about `seconds` each (never the key)."""
    return kit_mod.estimate(clips_n, seconds)


def _clip_ctx(cid: str, given: Optional[publish_svc.ClipInput]):
    sid, moment = clips.find(cid)
    _path, meta = sources.ready(sid)
    folder = sources.folder(sid)
    ctx = publish_svc.context(sid, folder, moment, meta["info"], given)
    return folder, ctx, publish_svc.credit_of(meta)


@app.post("/api/clips/{cid}/publish-kit")
async def kit_generate(cid: str, request: Request):
    body = await parse_json(request, publish_svc.GenerateRequest)
    folder, ctx, credit = _clip_ctx(cid, body)
    p = profile_mod.load(PROFILE_FILE)
    job = jobs.submit_task(lambda: kit_mod.public(publish_svc.make_kit(kits, folder, ctx, p, credit, body.regenerate), p),
                           (kit_mod.KitError,))
    return {"id": job.id}


@app.get("/api/clips/{cid}/publish-kit")
def kit_get(cid: str):
    sid, _m = clips.find(cid)
    kit = kits.load(sources.folder(sid), cid)
    if not kit:
        raise HTTPException(404, "No publish kit for this clip yet")
    return kit_mod.public(kit, profile_mod.load(PROFILE_FILE))


@app.patch("/api/clips/{cid}/publish-kit")
async def kit_patch(cid: str, request: Request):
    body = await parse_json(request, kit_mod.KitPatch)
    sid, _m = clips.find(cid)
    folder = sources.folder(sid)
    with kits.lock(cid):
        kit = kits.load(folder, cid)
        if not kit:
            raise HTTPException(404, "No publish kit for this clip yet")
        kit = kits.save(folder, kit_mod.apply_patch(kit, body))
    return kit_mod.public(kit, profile_mod.load(PROFILE_FILE))


@app.post("/api/clips/{cid}/publish-kit/regenerate")
async def kit_regenerate(cid: str, request: Request):
    body = await parse_json(request, publish_svc.RegenerateRequest)
    folder, ctx, credit = _clip_ctx(cid, body)
    if not kits.load(folder, cid):
        raise HTTPException(404, "No publish kit for this clip yet")
    p = profile_mod.load(PROFILE_FILE)
    job = jobs.submit_task(lambda: kit_mod.public(publish_svc.redo_field(kits, folder, ctx, p, credit, body.field), p),
                           (kit_mod.KitError,))
    return {"id": job.id}


@app.post("/api/sources/{sid}/publish-kit/batch")
async def kit_batch(sid: str, request: Request):
    """"Generate for all accepted clips": one job, one clip after the other, with progress."""
    body = await parse_json(request, publish_svc.BatchRequest)
    _path, meta = sources.ready(sid)
    folder = sources.folder(sid)
    work = []
    for cid in dict.fromkeys(body.clip_ids):
        csid, moment = clips.find(cid)
        if csid != sid:
            raise HTTPException(400, f"Clip {cid} belongs to another video")
        work.append(publish_svc.context(sid, folder, moment, meta["info"], body.clips.get(cid)))
    p, credit = profile_mod.load(PROFILE_FILE), publish_svc.credit_of(meta)

    def run(job):
        done, failed = [], []
        for i, ctx in enumerate(work):
            job.message = f"Clip {i + 1} of {len(work)}"
            try:
                k = publish_svc.make_kit(kits, folder, ctx, p, credit, body.regenerate)
                done.append({"clip_id": ctx["clip_id"], "basic": k["basic"], "note": k.get("note")})
            except Exception as e:   # one bad clip must not stop the others
                failed.append({"clip_id": ctx["clip_id"], "error": str(e)})
            job.progress = (i + 1) / len(work)
        return {"done": done, "failed": failed}

    job = jobs.submit_task(run, (kit_mod.KitError,), with_job=True)
    return {"id": job.id}


# ------------------------------------------------------------------ thumbnails

THUMB_NAME = re.compile(r"^thumbnail_(1080x1920|1280x720)\.(jpg|png)$")


def thumbs_dir(sid: str, cid: str) -> Path:
    return sources.folder(sid) / "kits" / f"{cid}_thumbs"


def thumb_files(sid: str, cid: str) -> list[dict]:
    d, out = thumbs_dir(sid, cid), []
    for size, (_f, _q, (w, h)) in thumbs_mod.SIZES.items():
        jpg, png = d / f"thumbnail_{size}.jpg", d / f"thumbnail_{size}.png"
        if jpg.exists() and png.exists():
            v = int(jpg.stat().st_mtime)
            out.append({"size": size, "width": w, "height": h, "jpg_bytes": jpg.stat().st_size,
                        "png_bytes": png.stat().st_size,
                        "jpg_url": f"/api/clips/{cid}/thumbnail/{jpg.name}?v={v}",
                        "png_url": f"/api/clips/{cid}/thumbnail/{png.name}?v={v}"})
    return out


@app.post("/api/clips/{cid}/thumbnails")
async def thumb_candidates(cid: str, request: Request):
    """The best 6 frames of the clip (sharp, bright, a big clear face, away from cuts)."""
    body = await parse_json(request, publish_svc.ClipInput)
    sid, moment = clips.find(cid)
    path, meta = sources.ready(sid)
    info = meta["info"]
    a, b = (body.start, body.end) if body.start is not None else (moment["start"], moment["end"])
    b = min(b, info["duration"])
    if a >= b - 0.5:
        raise HTTPException(400, "The clip is too short for thumbnails")

    def run():
        cands = thumbs_mod.candidates(str(path), a, b, info["width"], info["height"])
        for c in cands:
            c["url"] = f"/api/sources/{sid}/frame?t={c['t']:.1f}&w=640"
        return {"candidates": cands}

    job = jobs.submit_task(run, (thumbs_mod.ThumbError,))
    return {"id": job.id}


@app.post("/api/clips/{cid}/thumbnail/render")
async def thumb_render(cid: str, request: Request):
    spec = await parse_json(request, thumbs_mod.ThumbSpec)
    sid, _m = clips.find(cid)
    path, meta = sources.ready(sid)
    if spec.t >= meta["info"]["duration"]:
        raise HTTPException(400, f"t ({spec.t}s) is after the end of the video")
    for size in spec.sizes.values():          # unknown logo / image ids -> 400 now, not in the job
        for aid in ([size.logo.asset_id] if size.logo else []) + [l.asset_id for l in size.layers if l.type == "image"]:
            try:
                assets.get(aid)
            except AssetError:
                raise HTTPException(400, f"Asset '{aid}' not found (upload it again)")
    max_bytes = int(kit_mod.limits()["thumbnail"]["jpg_max_mb"] * 1024 * 1024)

    def run():
        thumbs_mod.render(str(path), meta["info"], spec, thumbs_dir(sid, cid), lambda aid: str(assets.get(aid)[0]),
                          max_bytes)
        (thumbs_dir(sid, cid) / "design.json").write_text(spec.model_dump_json(by_alias=True), encoding="utf-8")
        return {"files": thumb_files(sid, cid)}

    job = jobs.submit_task(run, (thumbs_mod.ThumbError, ClipError))
    return {"id": job.id}


@app.get("/api/clips/{cid}/thumbnail")
def thumb_list(cid: str):
    sid, _m = clips.find(cid)
    return {"files": thumb_files(sid, cid)}


@app.get("/api/clips/{cid}/thumbnail/{name}")
def thumb_get(cid: str, name: str):
    if not THUMB_NAME.fullmatch(name):
        raise HTTPException(404, "No such thumbnail")
    sid, _m = clips.find(cid)
    f = thumbs_dir(sid, cid) / name
    if not f.exists():
        raise HTTPException(404, "This thumbnail has not been made yet")
    return FileResponse(f, media_type="image/jpeg" if name.endswith(".jpg") else "image/png", filename=name,
                        headers={"Cache-Control": "no-cache"})


def zip_extras(sid: str):
    """What goes next to video.mp4 in a clip's ZIP folder: thumbnails, metadata.json, one .txt per platform."""
    import time as _time
    p = profile_mod.load(PROFILE_FILE)
    try:
        meta = sources.get(sid)
    except SourceError:
        meta = {}

    def extras(item: dict) -> dict:
        cid, out = item["clip_id"], {}
        folder = sources.folder(sid)
        kit = kits.load(folder, cid) if publish_svc.CLIP_ID.fullmatch(cid) else None
        files = thumb_files(sid, cid) if publish_svc.CLIP_ID.fullmatch(cid) else []
        for f in files:
            out[f"thumbnail_{f['size']}.jpg"] = thumbs_dir(sid, cid) / f"thumbnail_{f['size']}.jpg"
        platforms = kit_mod.platform_texts(kit, p, kit_mod.limits()) if kit else None
        if platforms:
            for plat, P in platforms.items():
                out[f"{plat}.txt"] = P["text"].encode("utf-8")
        md = {"clip": {"n": item["n"], "id": cid, "title": item["title"], "file": "video.mp4",
                       "start": item["start"], "end": item["end"], "duration": round(item["end"] - item["start"], 3)},
              "source": {"filename": meta.get("filename"), "streamer": meta.get("streamer", ""),
                         "source_link": meta.get("source_link", "")},
              "publish_kit": None if not kit else {
                  "basic": kit["basic"], "provider": kit.get("provider"), "model": kit.get("model"), "note": kit.get("note"),
                  "hook": kit["fields"]["hook"]["value"], "title": kit["fields"]["title"]["value"],
                  "thumbnail_text": kit["fields"]["thumbnail_text"]["value"],
                  "description": kit["fields"]["description"]["value"], "hashtags": kit["fields"]["hashtags"]["value"],
                  "tags": kit["fields"]["tags"]["value"], "options": {f: kit["fields"][f].get("options") for f in
                                                                     ("hook", "title", "thumbnail_text")}},
              "platforms": platforms,
              "thumbnails": [{"file": f"thumbnail_{f['size']}.jpg", "width": f["width"], "height": f["height"],
                              "bytes": f["jpg_bytes"]} for f in files],
              "made": _time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        out["metadata.json"] = json.dumps(md, ensure_ascii=False, indent=2).encode("utf-8")
        return out
    return extras


# ------------------------------------------------------------------ batch export

MAX_BATCH = 50


class BatchClip(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clip_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")]
    title: Annotated[str, Field(max_length=300)] = ""
    spec: dict


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: Annotated[str, Field(min_length=1, max_length=64)]
    clips: Annotated[list[BatchClip], Field(min_length=1, max_length=MAX_BATCH)]


@app.post("/api/exports/batch")
async def export_batch(request: Request):
    """One render job per clip. Every spec is checked first: one mistake -> 400 naming the clip, nothing starts."""
    body = await parse_json(request, BatchRequest)
    try:
        src, meta = sources.ready(body.source_id)
    except SourceError as e:
        raise HTTPException(400, f"source_id: {e}")
    if len({c.clip_id for c in body.clips}) != len(body.clips):
        raise HTTPException(400, "clips: the same clip_id is in the list twice")
    duration = meta["info"]["duration"]
    ready = []
    for n, c in enumerate(body.clips, 1):
        who = f"Clip {n}" + (f" ({c.title[:40]})" if c.title else "")
        try:
            spec = RenderSpec.model_validate_json(json.dumps(c.spec))
        except ValidationError as e:
            raise HTTPException(400, f"{who}: {explain(e)}")
        if spec.source_id != body.source_id:
            raise HTTPException(400, f"{who}: its spec is for another video (source_id)")
        try:
            opts = render_options(spec, duration)
        except HTTPException as e:
            raise HTTPException(400, f"{who}: {e.detail}")
        ready.append((c, spec, opts))

    names = file_names([(c.title, spec.start) for c, spec, _o in ready])
    items = []
    for n, ((c, spec, opts), name) in enumerate(zip(ready, names), 1):
        job_id, folder = jobs.new_folder()
        jobs.submit(job_id, folder, src, opts, after=lambda: None)   # keep the source
        items.append({"n": n, "clip_id": c.clip_id, "title": c.title, "name": name, "job_id": job_id,
                      "start": spec.start, "end": spec.end})
    b = batches.add(body.source_id, items)
    return batch_public(b)


def batch_public(b) -> dict:
    """The batch for the browser: each clip's status / progress / download, and the ZIP when finished."""
    items, states = [], []
    for it in b.items:
        job = jobs.get(it["job_id"])
        st = job.status if job else "error"
        states.append(st)
        items.append({"n": it["n"], "clip_id": it["clip_id"], "title": it["title"], "name": it["name"],
                      "start": it["start"], "end": it["end"], "status": st,
                      "progress": job.public()["progress"] if job else 0,
                      "error": job.error if job else "This clip expired",
                      "url": f"/api/exports/batch/{b.id}/files/{it['n']}" if st == "done" else None})
    if any(s in ("queued", "running") for s in states):
        status = "running"
    elif all(s == "done" for s in states):
        status = "done"
    else:
        status = "error" if all(s == "error" for s in states) else "partial"
    progress = sum(i["progress"] for i in items) / len(items)
    return {"id": b.id, "source_id": b.source_id, "status": status, "progress": round(progress, 1),
            "done": states.count("done"), "failed": states.count("error"), "total": len(items), "items": items,
            "zip_url": f"/api/exports/batch/{b.id}/zip" if status in ("done", "partial") else None}


def _batch(bid: str):
    b = batches.get(bid) if re.fullmatch(r"[0-9a-f]{32}", bid) else None
    if not b:
        raise HTTPException(404, "Batch not found (it may have expired)")
    return b


@app.get("/api/exports/batch/{bid}")
def export_batch_status(bid: str):
    return batch_public(_batch(bid))


@app.get("/api/exports/batch/{bid}/files/{n}")
def export_batch_file(bid: str, n: int):
    b = _batch(bid)
    it = next((i for i in b.items if i["n"] == n), None)
    if not it:
        raise HTTPException(404, "No such clip in this batch")
    job = jobs.get(it["job_id"])
    if not job or job.status != "done" or not job.output or not job.output.exists():
        raise HTTPException(404, "This clip is not ready")
    return FileResponse(job.output, media_type="video/mp4", filename=it["name"])


@app.get("/api/exports/batch/{bid}/zip")
async def export_batch_zip(bid: str):
    b = _batch(bid)
    st = batch_public(b)
    if st["status"] == "running":
        raise HTTPException(409, f"Not finished yet ({st['done']} of {st['total']} clips done)")
    if st["status"] == "error":
        raise HTTPException(409, "No clip could be made, so there is nothing to download")
    path = await run_in_threadpool(batches.make_zip, b, jobs, zip_extras(b.source_id))
    return FileResponse(path, media_type="application/zip", filename="clips.zip")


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
    fit_band: bool = Form(False),                  # split from facecam_box's shape (nothing cut)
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
                                    blur_overlap, fit_band)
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


@app.middleware("http")
async def _no_stale_files(request: Request, call_next):
    """
    The web UI is plain JS modules. Without this header Chrome may keep OLD copies of some modules
    after an update; one old module next to new ones breaks the whole page (e.g. choosing a video
    does nothing). "no-cache" = the browser asks every time and gets a cheap "304 not modified"
    while nothing changed.
    """
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


# ------------------------------------------------------------------ the web UI, never stale

STATIC = ROOT / "static"
VERSIONED = ("js", "css")       # these folders are served under /v/<version>/...
MEDIA = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}


def static_version() -> str:
    """A short hash of every JS / CSS file (name, size, time). Any change -> a new version."""
    import hashlib
    h = hashlib.sha1()
    for folder in VERSIONED:
        for f in sorted((STATIC / folder).rglob("*")):
            if f.is_file():
                st = f.stat()
                h.update(f"{f.relative_to(STATIC).as_posix()}:{st.st_size}:{st.st_mtime_ns};".encode())
    return h.hexdigest()[:12]


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def index_page():
    """
    The page loads its JS and CSS from /v/<version>/…, so after an update the browser sees NEW
    addresses and can never mix old cached modules with new ones (that broke the page:
    "does not provide an export named …"). The page itself is always checked again.
    """
    v = static_version()
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = html.replace('href="css/app.css"', f'href="/v/{v}/css/app.css"')
    html = html.replace('src="js/main.js"', f'src="/v/{v}/js/main.js"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/v/{ver}/{path:path}", include_in_schema=False)
def versioned_file(ver: str, path: str):
    """A JS / CSS file under its version: the address changes with the content, so it can be cached for long."""
    f = (STATIC / path).resolve()
    ok = (re.fullmatch(r"[0-9a-f]{12}", ver) and f.is_file() and f.suffix in MEDIA
          and any(f.is_relative_to((STATIC / d).resolve()) for d in VERSIONED))
    if not ok:
        raise HTTPException(404, "Not found")
    return FileResponse(f, media_type=MEDIA[f.suffix], headers={"Cache-Control": "public, max-age=31536000, immutable"})


# The web UI (static/). Mounted last so /api routes win.
app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
