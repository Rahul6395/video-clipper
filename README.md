# Video Clipper

Upload a video → pick **start / end** → choose **portrait 9:16, square 1:1 or 16:9** →
add **layers** (hide areas, shapes, images), a **logo** and a **frame** → export an MP4.
One FFmpeg pass does everything.

```
video-clipper/
├── app/
│   ├── clipper.py   ← FFmpeg engine (trim, hide areas, reframe, layers, logo, frame). Also a CLI.
│   ├── jobs.py      ← background jobs + progress %
│   └── main.py      ← FastAPI routes
├── static/
│   └── index.html   ← UI: trim slider, live preview, settings, layers, export
├── tests/           ← pytest: command building, validation, real ffmpeg renders
├── requirements.txt
├── requirements-dev.txt  ← pytest + httpx (only for running the tests)
└── Dockerfile
```

## Run it (Windows)

```powershell
winget install Gyan.FFmpeg          # 1. install FFmpeg, then open a NEW terminal
ffmpeg -version                     #    check it works

cd video-clipper                    # 2. Python packages
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt

uvicorn app.main:app --reload --port 8000   # 3. start
```

Open **http://localhost:8000**

On Mac/Linux: install ffmpeg (`brew install ffmpeg` / `sudo apt install ffmpeg`), then use `source venv/bin/activate`.

## Run it (Docker – FFmpeg already inside)

```bash
docker build -t video-clipper .
docker run -p 8000:8000 video-clipper
```

## Features

| Feature | How |
|---|---|
| Trim | Drag the two handles, type seconds, or press **I** / **O** at the playhead. "Play clip" plays only the selected part |
| Landscape → portrait | **Cover** = zoom + crop (crop-position slider picks left/centre/right) · **Blur background** = whole video on a blurred copy · **Black bars** |
| Logo | PNG/JPG/WEBP · 5 positions · size % · opacity |
| Frame | PNG with transparent middle, stretched over the whole video. Logo is drawn above the frame |
| Layers | Up to 15 hide areas, shapes and images. Drag, resize, reorder, show/hide, optional time range — see below |
| Live preview | Canvas uses the same maths as FFmpeg, so the preview matches the export |
| Progress | Upload % → processing % (from FFmpeg `-progress`) |
| Phone videos | Rotation flag is detected, so vertical phone videos are handled correctly |

## Layers

Click **+ Hide area**, **+ Shape** or **+ Image** in the Layers card. Each layer is a box you can drag
(corner handle = resize). Click a layer in the list to edit it.

| Type | Drawn on | What it does |
|---|---|---|
| **Hide area** | the source video (left) | Hides something in the ORIGINAL video — facecam, watermark, subtitles. Effects: **blur**, **pixelate**, **solid** colour, **remove** (FFmpeg `delogo`: fills the box from the pixels around it, best for small fixed watermarks). Applied *before* reframing, so it stays on the content when you change size / crop / fit mode, and it is hidden in the blurred background too. |
| **Shape** | the output preview | Rectangle, rounded rectangle, circle/ellipse. Fill colour + opacity, optional border (width in pixels at export size, drawn inside the box). Rendered with Pillow as a transparent PNG. |
| **Image** | the output preview | Any PNG/JPG/WEBP (logo, sticker, badge), up to 10 MB each. Keeps its shape when resizing (hold **Shift** to stretch). Opacity. |

- **Time range:** "Whole clip" or "From – To" in seconds of the *source* video (use "Set from here / Set to here").
- **Order:** source → hide areas → reframe → shapes/images (bottom to top, as in the list) → frame → logo (always on top).
- **Keys:** `Delete` removes the selected layer, arrows nudge 1 % (`Shift` = 5 %), `Esc` deselects.
- Layers with the 👁 turned off are not exported.
- Pixelate hides detail (text, faces); a big area of one flat colour stays that colour. Use blur, solid or remove for flat logos.

Positions are fractions 0–1: `x, y` = top-left corner, `w, h` = size. Hide areas use fractions of the
source frame; shapes and images use fractions of the output canvas (so they scale between 9:16, 1:1 and 16:9).

## How it works — the FFmpeg command

The core idea (cover mode + logo top-right):

```bash
ffmpeg -ss 5 -t 15 -i input.mp4 -i logo.png -filter_complex \
 "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920[base]; \
  [1:v]scale=194:-1[lg];[base][lg]overlay=W-w-42:42[vout]" \
 -map "[vout]" -map "0:a?" -c:v libx264 -crf 23 -c:a aac out.mp4
```

- `-ss 5 -t 15` → start at 5s, keep 15s
- `scale=…increase,crop=1080:1920` → fill the portrait canvas, cut the sides
- `overlay=W-w-42:42` → logo 42px from the top-right corner

See the exact command the app builds for any settings:

```bash
python -m app.clipper input.mp4 out.mp4 --start 5 --end 20 --format portrait --mode blur \
       --logo samples/logo.png --logo-pos bottom-right --frame samples/frame.png --print-cmd
```

With layers, from a JSON file (same format as the API; for images, `"image"` is a file path,
relative to the JSON file):

```json
[
  {"type": "hide",  "effect": "blur", "x": 0.68, "y": 0.04, "w": 0.30, "h": 0.28},
  {"type": "hide",  "effect": "remove", "x": 0.85, "y": 0.90, "w": 0.12, "h": 0.06, "from": 5, "to": 12},
  {"type": "shape", "shape": "rounded", "x": 0.05, "y": 0.80, "w": 0.90, "h": 0.12,
   "fill": "#000000", "opacity": 0.6, "radius": 0.3, "border": "#ffffff", "border_width": 4},
  {"type": "image", "image": "samples/logo.png", "x": 0.70, "y": 0.05, "w": 0.25, "h": 0.10, "opacity": 1}
]
```

```bash
python -m app.clipper input.mp4 out.mp4 --start 5 --end 20 --format portrait --layers layers.json
```

`samples/` has a test logo and a 1080×1920 frame so you can try the logo and frame options straight away.

Remove `--print-cmd` to actually render it from the terminal.

## API

| Method | URL | |
|---|---|---|
| POST | `/api/clip` | multipart: `video`, `start`, `end`, `format` (portrait/square/landscape/original), `mode` (cover/blur/fit), `crop_pos` 0-1, `logo`, `logo_pos`, `logo_size` 0-1, `logo_opacity` 0-1, `frame`, `mute` → `{id}` |
| | | optional: `layers` (JSON array, below) + image files `layer_image_0`, `layer_image_1`, … |
| GET | `/api/jobs/{id}` | `{status, progress, error}` |
| GET | `/api/jobs/{id}/download` | finished MP4 |

Limits (in `main.py`): video 500 MB, images 10 MB, 2 jobs at a time, files deleted after 1 hour.

### Layers in the API

```bash
curl -F video=@input.mp4 -F start=5 -F end=20 -F format=portrait -F mode=blur   -F layer_image_0=@sticker.png   -F 'layers=[
    {"type":"hide","effect":"blur","x":0.68,"y":0.04,"w":0.30,"h":0.28,"from":null,"to":null},
    {"type":"shape","shape":"rounded","x":0.05,"y":0.80,"w":0.90,"h":0.12,"fill":"#000000","opacity":0.6,"radius":0.3,"border":"#ffffff","border_width":0},
    {"type":"image","image":"layer_image_0","x":0.70,"y":0.05,"w":0.25,"h":0.10,"opacity":1}]'   http://localhost:8000/api/clip
```

| Field | Values |
|---|---|
| `type` | `hide` · `shape` · `image` |
| `x`, `y`, `w`, `h` | 0–1 (w, h at least 0.01; the box must stay inside: x + w ≤ 1, y + h ≤ 1) |
| `from`, `to` | source seconds, or `null` = whole clip. Layers completely outside the clip are skipped |
| `effect` (hide) | `blur` · `pixelate` · `solid` · `remove`. `solid` also uses `fill` + `opacity` |
| `shape` (shape) | `rect` · `rounded` · `ellipse` |
| `fill`, `border` | `#rrggbb` (`border: null` = no border) |
| `opacity`, `radius` | 0–1 (`radius` = fraction of half the shorter side) |
| `border_width` | 0–50 pixels at export size |
| `image` (image) | name of the uploaded file field, e.g. `layer_image_0` |

Anything wrong (bad JSON, more than 15 layers, unknown type/effect/shape, numbers out of range,
bad colours, missing image, wrong image type, image over 10 MB) → **400** with a clear message.
Requests without `layers` work exactly as before.

## Tests

```bash
pip install -r requirements-dev.txt
pytest tests            # ~1 minute: makes test videos with ffmpeg, then renders ~80 real clips
```

## Going to production

1. **Queue** – replace `jobs.py` with Celery or RQ + Redis so jobs survive restarts and run on worker machines. `make_clip()` stays the same.
2. **Storage** – put uploads/results in S3 / R2 and return a signed URL instead of serving from disk.
3. **Upload once, export many** – save the source video with an id so users can make several clips without uploading again.
4. **Speed** – on an NVIDIA server use `-c:v h264_nvenc` instead of `libx264` (much faster).
5. **Nginx** – set `client_max_body_size 500M;` in front of uvicorn.
6. **Next.js** – the UI is plain JS with no framework, so it moves into a Next.js page easily; point the fetch URLs at the FastAPI server and enable CORS.

> Browser-only option: **ffmpeg.wasm** can run the same filter in the browser (no server cost),
> but it is slow on long or HD videos and needs special headers (COOP/COEP). A server is better for real users.
