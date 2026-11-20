# Video Clipper

Upload a video **once** → pick the **moments** (start / end) → **adjust** it (portrait 9:16, square 1:1
or 16:9, layers, logo, frame) → **export** an MP4. Export as many versions as you like without
uploading again. One FFmpeg pass does everything.

The full plan (7 phases) is in [docs/FEATURES.md](docs/FEATURES.md). **Done:** Phase 1 (foundation),
Phase 2 (layers), Phase 3 (layouts + facecam detection), Phase 4 (overlay packs), Phase 5
(text + emoji stickers) and Phase 6 (auto captions). Next: Phase 3b (a different video per slot +
templates) and Phase 7 (thumbnails).

```
video-clipper/
├── app/
│   ├── main.py          ← FastAPI routes
│   ├── config.py        ← settings (env vars) + loads render/constants.json
│   ├── sources.py       ← chunked, resumable video upload; frames; 24 h clean-up
│   ├── assets.py        ← logos / frames / images, uploaded once, used by id
│   ├── library.py       ← fonts + emoji the app ships with (only ids from the manifests)
│   ├── detect/facecam.py ← finds the webcam box (OpenCV YuNet + border lines)
│   ├── captions/        ← transcription (providers/local.py = faster-whisper), cache, SRT / VTT
│   ├── jobs.py          ← background jobs + progress %
│   ├── clipper.py       ← CLI + the old import path (uses app/render)
│   └── render/
│       ├── constants.json  ← ONE source of shared numbers (server + browser preview)
│       ├── spec.py      ← RenderSpec (Pydantic): what the browser sends
│       ├── graph.py     ← helper to build -filter_complex with named labels
│       ├── layers.py    ← hide areas, shapes, images
│       ├── layouts.json ← the layouts (slots, split, background) – shared with the preview
│       ├── layout.py    ← layouts: crop source regions into slots on a background
│       ├── reframe.py   ← old cover / blur / fit (specs without a layout)
│       ├── overlays.py  ← frame + logo
│       ├── text.py      ← text blocks -> .ass files for libass (+ background boxes)
│       ├── captions.py  ← captions -> one .ass file (per-word highlight, karaoke, boxed)
│       ├── builder.py   ← puts the steps together, runs ffmpeg
│       └── core.py      ← shared types, probe(), run_ffmpeg()
├── static/
│   ├── index.html       ← the 4-step wizard
│   ├── css/app.css
│   ├── fonts/           ← 8 OFL fonts (ttf/) + licences + fonts.json (shared font numbers)
│   ├── emoji/           ← 181 Noto Emoji PNGs (+ thumbs/) + emoji.json + licence
│   ├── overlays/        ← 49 original overlays in 8 packs (+ thumbs/) + packs.json
│   └── js/              ← ES modules, no framework
│       ├── main.js  api.js  store.js (undo)  project.js  upload.js  media.js
│       ├── timeline.js  preview.js  boxes.js  ui.js  text.js  emoji.js  layouts.js
│       ├── captions-core.js (grouping, edits, tools – no DOM, tested with Node)  captions-view.js
│       └── steps/  source.js  moments.js  adjust.js  framing.js  layers.js  texts.js  captions.js  overlays.js  export.js
├── tools/               ← make_fonts.py, make_emoji.py, make_overlays.py (run once; output is committed)
├── models/              ← face + speech models, downloaded on first use (not in git)
├── tests/               ← pytest (test videos are made with ffmpeg)
├── docs/FEATURES.md
├── requirements.txt / requirements-dev.txt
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
docker run -p 8000:8000 -v clipper-storage:/app/storage video-clipper
```

## How to use it – the 4 steps

| Step | What you do |
|---|---|
| **1 Source** | Drop a video (up to 10 GB). It is uploaded in 8 MB pieces with progress, speed and time left. You can go on while it uploads – the browser plays your local file. If the upload breaks, pick the same file again: it continues where it stopped. Recent projects are listed so you can open them again (the server keeps the video 24 h). |
| **2 Moments** | Drag the start / end handles on the timeline, type seconds, or press **I** / **O** at the playhead. Mouse wheel zooms (down to 0.1 s even in a 2-hour video), Shift+wheel or dragging scrolls, the bar below shows the whole video. Thumbnails come from the server. |
| **3 Adjust** | Left: the source player (hide areas are drawn here). Centre: the output preview with its own play button and a clip timer (0:03 / 0:15). Right: tabs **Framing** (size, fill mode, crop position, logo, frame, audio), **Layers** (hide areas, shapes, images, emoji) and **Text**. Captions come in a later phase. |
| **4 Export** | Choose quality (Draft = fast, max 720p · Medium · High), export, watch the result and download. "Make another version" goes back to Adjust – no new upload. |

- **Undo / Redo:** Ctrl+Z / Ctrl+Shift+Z (or the ↶ ↷ buttons), 50 steps. A whole drag or slider move is one step. Each tab has a reset button.
- **Autosave:** every change is saved in the browser (localStorage) for that video.
- **Formats the browser can't play** (e.g. MPEG-2, some HEVC/ProRes): you see frames from the server instead of the video. Export works normally.
- **Keys:** Space play/pause · I / O set start/end · ← → move the playhead (step 2) · Delete / arrows / Esc for the selected layer (step 3).

## Layouts and facecam (Framing tab)

Pick a layout card (red = facecam, green = game). Each slot is filled by a **region of your video**:
drag the coloured boxes on the source player (label = move, corner = size). A box keeps the shape of
its slot, so nothing is ever stretched. Click a box to select it: arrow keys move it by 0.5 %
(`Shift` = 2 %), `+` / `-` make it bigger / smaller. "Reset crop" puts a box back to its default.

| Layout | 9:16 | 1:1 / 16:9 |
|---|---|---|
| Full-screen game | ✓ | ✓ |
| Facecam + game (facecam band 25–60 %, default 45 %; drag the line on the preview; ⇅ Swap) | ✓ | |
| Big facecam (facecam band 40–75 %; ⇅ Swap) | ✓ | |
| Whole game, blurred back | ✓ | ✓ |
| Original format (black bars) | ✓ | ✓ |
| Three bands | ✓ | |
| Square game (blurred or black around it) | ✓ | |
| Facecam bubble (corner, size, circle / rounded / rectangle) | ✓ | ✓ |

Line between the bands: on by default, white, 6 px (colour, 0–12 px). Changing the size keeps your
layout if it exists there. All layout defaults live in `app/render/layouts.json` (the server and the
preview both read it).

**⇅ Swap** flips the bands: facecam on top + game below ↔ game on top + facecam below. The split is
always the **facecam band height**, so swapping never changes the sizes, only the order.

**Webcam twice?** Stream recordings have the small webcam inside the game picture. If the GAME box
also covers the FACECAM box, a warning appears. Tick **"Blur the small webcam inside the game band"**:
the overlap (worked out in source pixels) is blurred in the game band only – the facecam band stays
sharp. The preview shows the same blur.

**Facecam detection** runs by itself when the upload is finished: "A camera was found … Is it your
facecam?" – **Confirm** (switches to Facecam + game with the webcam in the top band), **Adjust**
(same, then drag the box) or **No camera** (facecam layouts are switched off). "🔍 Detect facecam"
runs it again. How: 12 frames → faces with OpenCV YuNet → a face that stays in one place is the
facecam (a moving face is part of the game) → the box is grown and snapped to the webcam's border lines.

The old Cover / Blur background / Black bars choices are now the Full / Blurred back / Original layouts;
old projects are converted automatically and old API requests without `layout` render exactly as before.

## Overlay packs (Adjust, left column)

Ready-made stickers, banners and frames: filter by category chip (Action, Media, Fun & Retro, Mission,
Mood, Genres & Arenas, Social, Gaming) or tier chip (All · Ultra · Pro · Free, with counts), or search
names and tags. Click a pack → "Selected: <pack>" shows its items; click an item to add it as a layer
at its default place. It then behaves like any layer: drag, resize (keeps its shape; border frames
fill the canvas), opacity, time range, undo.

| Pack | Category | Tier | Items |
|---|---|---|---|
| Wanted | Action | free | star bar, 0–5 stars filled |
| On Air | Media | free | LIVE, LIVE (pulsing, animated), REC, REC (blinking, animated), VHS date stamp, retro PLAY ▶ corner |
| Social | Social | free | SUBSCRIBE, SUBSCRIBED, like, bell, + FOLLOW, share |
| Pointers | Gaming | free | arrows ↑ ↓ ← →, circle highlight, speech / thought / shout bubbles |
| Titles | Genres & Arenas | pro | 3 title bars, 3 lower thirds (empty – put a Text on top) |
| Hype | Mood | free | NEW! burst, 3-2-1 countdown (animated), GG, OMG, EPIC, ON FIRE |
| Missions | Mission | ultra | MISSION COMPLETE / FAILED, LEVEL UP!, CHECKPOINT, NEW RECORD |
| Comic | Fun & Retro | ultra | BOOM! WOW! POW!, neon / film strip / comic panel border frames |

All 49 are original designs drawn by `tools/make_overlays.py` (Pillow + the bundled OFL fonts), at 2×
resolution. The 3 animated ones are animated PNGs (APNG – soft transparency, unlike GIF): the export
loops them for the layer's whole time range, starting when the layer appears (so the countdown starts
at "3"); the preview shows the same frame (Chrome/Edge, via ImageDecoder; other browsers show the
first frame). Tiers are labels for now: `CLIPPER_ALL_TIERS_UNLOCKED=false` locks Pro/Ultra (🔒 in the
library, 400 from the API).

## Auto captions (Captions tab)

1. Choose the language (or auto-detect) and the model, then **🎙 Generate captions**. Only the clip
   (+0.5 s on each side) is transcribed, on this server with **faster-whisper** – nothing goes to the
   cloud. Models download the first time: tiny 75 MB · base 145 MB · **small 480 MB (default)** ·
   medium 1.5 GB. It uses an NVIDIA GPU if CUDA (cuBLAS + cuDNN) is installed, otherwise the CPU.
   Results are cached per clip + model + language.
2. **Style:** presets **Bold Pop** (current word yellow, pops), **Karaoke** (words fill with colour),
   **Boxed** (a box behind each line), **Minimal** (small, at the bottom), **Hindi Bold** (Noto Sans
   Devanagari – picked automatically for Hindi). Or set font, size, max width, colours (text, active
   word, outline, shadow, box), outline width, word animation (pop / bounce) and position
   (top / middle / bottom, or drag the captions on the preview).
3. **Grouping:** max words per line (1–5, default 3) or max characters; a new caption also starts after
   a pause (> 0.4 s) and after punctuation.
4. **Edit:** click a caption's words to edit them (same number of words = every word keeps its time,
   otherwise the time is shared out). Drag or type the start / end time. ✂ split, ⤓ join with the next,
   ✕ delete. Click a caption to jump there. Underlined words had low confidence – check them.
5. **Tools:** find & replace, UPPERCASE, remove filler words (um, uh, matlab…), censor list (→ ****).
6. **⬇ .srt / .vtt** for YouTube (not burned in). The export burns the captions in with libass, on top
   of everything, with the same lines and timing as the preview.

## Text and emoji

**Adjust → Text:** click **+ Add text** or a preset – **Hook title** (big, on a coloured box, pops in),
**Label** (small, on a white pill) or **Lower third** (name + subtitle, slides in). Type in the box
(Enter = new line). Drag the text on the preview to move it; drag its corner to make it bigger or smaller.

| Setting | Options |
|---|---|
| Font | Anton, Bebas Neue, Montserrat ExtraBold / Black, Poppins Bold / ExtraBold, Bangers, Noto Sans Devanagari Bold (Hindi) |
| Style | size (px), colour, UPPERCASE, align left / centre / right, outline colour + width, shadow (colour, distance, opacity) |
| Background box | colour, opacity, padding, rounded corners |
| Spacing | letter spacing, line height, max width (the text wraps after it) |
| Time | whole clip or From – To, animation in / out: fade, pop, slide up |
| Manage | list with 👁 show / hide, ↑ ↓ order, ✕ remove; `Delete`, arrows, `Esc`; undo / redo |

**Emoji:** click **😀 Emoji** (Text or Layers tab), search or pick a category. The emoji is added as a
sticker you can move, resize (it keeps its shape), fade and time like any layer. When a text is selected,
the emoji is placed right next to it. Emoji can't be *inside* the text in the video (FFmpeg's text engine
libass has no colour emoji) – if you type one, it is taken out and you get a hint.

How it matches: the browser wraps and measures the text with the same font files and sends the exact
lines; the server writes one `.ass` file per text and burns it in with libass, which also shapes Hindi
correctly. libass sizes fonts by ascent + descent, CSS by 1 em, so `fonts.json` stores
`ratio = (usWinAscent + usWinDescent) / unitsPerEm` per font and the server uses `ASS size = px × ratio`.
A test renders text with libass and checks the letters land where the layout maths says (within 2 %).
In the preview, animations play while the video plays; when paused you see the finished text.

Fonts: SIL Open Font License (licence files in `static/fonts/`). Emoji: Noto Emoji by Google, Apache 2.0
(`static/emoji/LICENSE-noto-emoji.txt`). To rebuild them: `pip install fonttools`, then
`python tools/make_fonts.py` and `python tools/make_emoji.py`.

## Layers

Click **+ Hide area**, **+ Shape** or **+ Image** in the Layers tab. Each layer is a box you can drag
(corner handle = resize). Click a layer (or its box) to edit it.

| Type | Drawn on | What it does |
|---|---|---|
| **Hide area** | the source video (left) | Hides something in the ORIGINAL video — facecam, watermark, subtitles. Effects: **blur**, **pixelate**, **solid** colour, **remove** (FFmpeg `delogo`: fills the box from the pixels around it, best for small fixed watermarks). Applied *before* reframing, so it stays on the content when you change size / crop / fit mode, and it is hidden in the blurred background too. |
| **Shape** | the output preview | Rectangle, rounded rectangle, circle/ellipse. Fill colour + opacity, optional border (width in pixels at export size, drawn inside the box). Rendered with Pillow as a transparent PNG. |
| **Image** | the output preview | Any PNG/JPG/WEBP (logo, sticker, badge), up to 10 MB each. Keeps its shape when resizing (hold **Shift** to stretch). Opacity. |

- **Time range:** "Whole clip" or "From – To" in seconds of the *source* video ("Set from here / Set to here").
- **Order:** source → hide areas → reframe → shapes/images (bottom to top, as in the list) → frame → logo (always on top).
- Layers with the 👁 turned off are not exported. Max 15 layers.
- Pixelate hides detail (text, faces); a big area of one flat colour stays that colour. Use blur, solid or remove for flat logos.

Positions are fractions 0–1: `x, y` = top-left corner, `w, h` = size. Hide areas use fractions of the
source frame; shapes and images use fractions of the output canvas (so they scale between 9:16, 1:1 and 16:9).

## API

### Upload once, export many times

```bash
# 1. start an upload -> {"id": "…", "chunk_size": 8388608, "total_chunks": 3, …}
curl -X POST localhost:8000/api/sources -H "Content-Type: application/json" \
     -d '{"filename": "stream.mp4", "size": 20000000}'

# 2. send each 8 MB piece (any order; sending one again is fine)
curl -X PUT "localhost:8000/api/sources/<id>/chunk?index=0" --data-binary @part0

# 3. finish -> {"width":1920,"height":1080,"duration":7200.5,"fps":30,"has_audio":true}
curl -X POST localhost:8000/api/sources/<id>/complete

# 4. export (as often as you like) -> {"id": "<job>"}
curl -X POST localhost:8000/api/render -H "Content-Type: application/json" -d '{
  "source_id": "<id>", "start": 53.3, "end": 95.0,
  "output": {"format": "portrait", "quality": "medium"},
  "reframe": {"mode": "cover", "crop_pos": 0.5},
  "logo": {"asset_id": "<asset>", "pos": "top-right", "size": 0.18, "opacity": 1},
  "mute": false,
  "layers": [
    {"type":"hide","effect":"blur","x":0.68,"y":0.04,"w":0.30,"h":0.28,"from":null,"to":null},
    {"type":"shape","shape":"rounded","x":0.05,"y":0.80,"w":0.90,"h":0.12,"fill":"#000000","opacity":0.6,"radius":0.3,"border":"#ffffff","border_width":0},
    {"type":"image","asset_id":"<asset>","x":0.70,"y":0.05,"w":0.25,"h":0.10,"opacity":1}]}'

# 5. progress, then download
curl localhost:8000/api/jobs/<job>
curl -o clip.mp4 localhost:8000/api/jobs/<job>/download
```

| Method | URL | |
|---|---|---|
| GET | `/api/config` | shared constants (formats, sizes, quality presets, limits) – the preview uses them |
| POST | `/api/sources` | `{filename, size}` → `{id, chunk_size, total_chunks, received, status}` |
| PUT | `/api/sources/{id}/chunk?index=n` | raw bytes of one chunk |
| GET | `/api/sources/{id}` | upload status: which chunks arrived (to resume) |
| POST | `/api/sources/{id}/complete` | → `{width, height, duration, fps, has_audio}` |
| GET | `/api/sources/{id}/frame?t=12.5&w=1280` | JPG of that frame (cached) |
| GET | `/api/sources/{id}/file` | the video itself (Range requests, for the player after a reload) |
| POST | `/api/assets` | multipart `file` (PNG/JPG/WEBP ≤ 10 MB) → `{asset_id, width, height}` |
| GET | `/api/assets/{id}` | the image |
| POST | `/api/render` | RenderSpec JSON (above) → `{id}` |
| GET | `/api/layouts` | the layouts (slots, splits, colours) – same file the renderer uses |
| POST | `/api/sources/{id}/transcribe` | `{start, end, language: auto\|en\|hi…, model: tiny\|base\|small\|medium}` → `{id}` (a job; `message` shows what it does) → `result = {language, words: [{text, start, end, prob}]}` (source seconds) |
| POST | `/api/captions/export` | `{format: srt\|vtt, start, end, chunks}` → the subtitle file (clip times) |
| POST | `/api/sources/{id}/detect-facecam` | `{start?, end?}` → `{id}` (a job); the job's `result` = `{found, box: {x, y, w, h}, confidence}` |
| GET | `/api/jobs/{id}` | `{status, progress, error, result?}` |
| GET | `/api/jobs/{id}/download` | finished MP4 |

**RenderSpec rules** (`app/render/spec.py`): everything is checked; anything wrong → **400** with a
clear message (e.g. `layers.0.fill: String should match pattern '^#[0-9a-fA-F]{6}$'`). Unknown keys are
errors. Files are only referenced by `source_id` / `asset_id`, never by path.

| Field | Values |
|---|---|
| `output.format` | `portrait` · `square` · `landscape` · `original` |
| `output.quality` | `draft` (crf 30, ultrafast, max 720p) · `medium` (crf 23, veryfast) · `high` (crf 19, medium) |
| `reframe.mode` / `crop_pos` | `cover` · `blur` · `fit` / 0–1 |
| layer `x`, `y`, `w`, `h` | 0–1 (w, h ≥ 0.01; x + w ≤ 1, y + h ≤ 1) |
| layer `from`, `to` | source seconds, or `null` = whole clip. Layers completely outside the clip are skipped |
| hide `effect` | `blur` · `pixelate` · `solid` (+ `fill`, `opacity`) · `remove` |
| shape `shape` | `rect` · `rounded` · `ellipse`, + `fill`, `opacity`, `radius` (fraction of half the shorter side), `border` (`#rrggbb` or null), `border_width` 0–50 px |
| image | `asset_id`, `opacity` |
| emoji | `emoji` (an id from `static/emoji/emoji.json`, e.g. `"1f525"` = 🔥), `opacity` |
| overlay | `overlay_id` (from `static/overlays/packs.json`, e.g. `"wanted/stars_3"`), `opacity` |

**Captions** (optional):

```json
"captions": {"style": {"font": "montserrat-900", "size": 76, "color": "#ffffff", "active_color": "#ffd400",
                       "outline_color": "#000000", "outline_width": 7, "shadow": {"distance": 5}, "box": null,
                       "mode": "highlight", "anim": "pop", "y": 0.72, "line_height": 1.12},
             "chunks": [{"start": 12.3, "end": 13.1,
                         "lines": [[{"text": "THIS", "start": 12.3, "end": 12.5}, {"text": "IS", "start": 12.5, "end": 12.7}]]}]}
```

`mode` highlight | karaoke | plain · `anim` none | pop | bounce · `box` `{color, opacity, padding}` ·
the client sends the lines already wrapped; times are source seconds; emoji are removed.

**Layout** (optional – without it the old `reframe` is used):

```json
"layout": {"id": "facecam_game", "split": 0.4,
           "slots": {"facecam": {"segments": [{"region": {"x": 0.77, "y": 0.59, "w": 0.2, "h": 0.25}}]},
                     "game":    {"segments": [{"region": {"x": 0.2, "y": 0, "w": 0.53, "h": 1}}]}},
           "divider": {"color": "#ffffff", "width": 6}, "background": null, "pip": null,
           "swap": false, "blur_overlap": false}
```

`id` from `/api/layouts` (it must exist for the output format) · `split` within the layout's range ·
a slot without a region gets a centred crop · `background` `blur`/`black` (Square game) ·
`pip` `{corner, size 0.15–0.5, shape circle|rounded|rect}` (Facecam bubble) · `swap` true = bands
upside down (Facecam + game, Big facecam; `split` is still the facecam band) · `blur_overlap` true =
blur the webcam where it shows inside the game slot. `divider` null = no line. Each slot has one
`segment` for now; Phase 3b adds other videos, in/out points and several segments per slot.

**Texts** (`"texts": [...]`, max 15, drawn above everything, in list order):

```json
{"type": "text", "lines": ["THIS CLUTCH", "WAS INSANE"], "font": "montserrat-900", "size": 84,
 "color": "#ffffff", "outline_color": "#000000", "outline_width": 0,
 "shadow": {"color": "#000000", "opacity": 0.6, "distance": 6},
 "align": "center", "letter_spacing": 0, "line_height": 1.1,
 "box": {"color": "#ff3d6e", "opacity": 0.95, "padding": 28, "radius": 0.35},
 "x": 0.07, "y": 0.1, "w": 0.86, "h": 0.12, "from": null, "to": null, "anim_in": "pop", "anim_out": "none"}
```

| Field | Values |
|---|---|
| `lines` | 1–12 lines, max 200 characters each, already wrapped by the client. Emoji are removed |
| `font` | an id from `static/fonts/fonts.json` |
| `size`, `outline_width`, `letter_spacing`, `box.padding`, `shadow.distance` | pixels at full output size (draft quality scales them) |
| `x`, `y`, `w`, `h` | the whole block incl. box padding, fractions of the output |
| `anim_in`, `anim_out` | `none` · `fade` · `pop` · `slide` (0.3 s) |

### Old one-shot API (still works)

`POST /api/clip` – multipart: `video`, `start`, `end`, `format`, `mode`, `crop_pos`, `logo`, `logo_pos`,
`logo_size`, `logo_opacity`, `frame`, `mute`, optional `layers` (JSON, images as `layer_image_0`, … with
`"image": "layer_image_0"`). It now saves the upload as a source + assets and builds a RenderSpec, so it
uses the same renderer. Limit: 500 MB per request (use the chunked upload for bigger files).

```bash
curl -F video=@input.mp4 -F start=5 -F end=20 -F format=portrait -F mode=blur \
  -F layer_image_0=@sticker.png \
  -F 'layers=[{"type":"hide","effect":"blur","x":0.68,"y":0.04,"w":0.30,"h":0.28},
              {"type":"image","image":"layer_image_0","x":0.70,"y":0.05,"w":0.25,"h":0.10,"opacity":1}]' \
  http://localhost:8000/api/clip
```

Split layout from the same video (portrait only). Leave these fields out and nothing changes:

| Field | Values |
|---|---|
| `layout` | `full` (default, uses `mode`) · `facecam_top` · `facecam_bottom` |
| `split` | facecam band height 0.25–0.60 (default 0.45) |
| `facecam_box`, `game_box` | JSON `{"x":…,"y":…,"w":…,"h":…}`, fractions 0–1 of the source (missing = centred crop) |
| `divider` / `divider_color` / `divider_px` | `on`\|`off` (default on) · `#RRGGBB` (white) · 0–12 (6) |
| `blur_overlap` | `true` = blur the small webcam inside the game band |

```bash
curl -F video=@stream.mp4 -F start=5 -F end=20 -F format=portrait   -F layout=facecam_top -F split=0.45   -F 'facecam_box={"x":0,"y":0.46,"w":0.23,"h":0.24}'   -F 'game_box={"x":0.25,"y":0,"w":0.575,"h":1}'   -F divider_px=6 -F blur_overlap=true   http://localhost:8000/api/clip
```

Bad values get a 400 with a clear message (e.g. `split must be between 0.25 and 0.6`).

## Settings (environment variables)

| Variable | Default | |
|---|---|---|
| `CLIPPER_MAX_SOURCE_GB` | 10 | biggest upload |
| `CLIPPER_SOURCE_TTL_HOURS` | 24 | uploaded videos not used for this long are deleted |
| `CLIPPER_ASSET_TTL_DAYS` | 7 | logos / images |
| `CLIPPER_JOB_TTL_HOURS` | 1 | finished clips |
| `CLIPPER_CHUNK_MB` | 8 | upload piece size |
| `CLIPPER_PARALLEL_JOBS` | 2 | exports at the same time |
| `CLIPPER_STORAGE` | `./storage` | where everything is kept |
| `CLIPPER_ALL_TIERS_UNLOCKED` | true | false = Pro / Ultra overlay packs are locked |
| `CLIPPER_CAPTIONS_PROVIDER` | local | transcription provider (local = faster-whisper) |

## Command line

```bash
python -m app.clipper input.mp4 out.mp4 --start 5 --end 20 --format portrait --mode blur \
       --logo samples/logo.png --logo-pos bottom-right --frame samples/frame.png --quality draft --print-cmd
```

Remove `--print-cmd` to render. With layers from a JSON file (same format as above; for images,
`"image"` is a file path relative to the JSON file):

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

Split layout (facecam + game from the same video). `--layout facecam_bottom` puts the game on top:

```bash
python -m app.clipper stream.mp4 out.mp4 --start 5 --end 20 --layout facecam_top --split 0.45        --facecam-box 0,0.46,0.23,0.24 --game-box 0.25,0,0.575,1 --divider-px 6 --blur-overlap
```

Also `--divider-color "#ff3d6e"`. Boxes are `x,y,w,h` fractions of the source.

`samples/` has a test logo and a 1080×1920 frame.

## How it works — the FFmpeg command

The core idea (cover mode + logo top-right):

```bash
ffmpeg -ss 5 -t 15 -i input.mp4 -i logo.png -filter_complex \
 "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920[base]; \
  [1:v]scale=194:-1[lg];[base][lg]overlay=W-w-42:42[vout]" \
 -map "[vout]" -map "0:a?" -c:v libx264 -crf 23 -c:a aac out.mp4
```

The arguments are always a Python list (never a shell string). ffmpeg runs with the project folder
as its working directory and temporary files go to `storage/tmp/`, so paths inside filters are short
relative paths (`ass=filename=storage/tmp/<id>/clip_text_0.ass:fontsdir=static/fonts/ttf`) – no
Windows `C:` escaping problems.

## Tests

```bash
pip install -r requirements-dev.txt
pytest tests            # ~3 minutes: test videos made with ffmpeg, ~170 real renders, a Windows-voice
                        # speech file transcribed with the tiny model, and the JS caption logic run in Node
```

## Going to production

1. **Queue** – replace `jobs.py` with Celery or RQ + Redis so jobs survive restarts and run on worker machines. `make_clip()` stays the same.
2. **Storage** – put sources / results in S3 / R2 (multipart upload fits the chunk API) and return signed URLs.
3. **Speed** – on an NVIDIA server use `-c:v h264_nvenc` instead of `libx264` (much faster).
4. **Nginx** – chunks are 8 MB, so `client_max_body_size 16M;` is enough for the new API (500M for the old `/api/clip`).
5. **Next.js** – the UI is plain ES modules, so it moves into a Next.js app easily; point the fetch URLs at the FastAPI server and enable CORS.

## Licences of bundled files

- Fonts: SIL Open Font License (`static/fonts/*-OFL.txt`)
- Emoji: Noto Emoji by Google, Apache 2.0 (`static/emoji/LICENSE-noto-emoji.txt`)
- Overlays: original designs made by `tools/make_overlays.py` for this project
- Face model (downloaded): YuNet from OpenCV Zoo, MIT
- Speech models (downloaded): OpenAI Whisper via faster-whisper / CTranslate2, MIT
- Test photo `tests/fixtures/astronaut.png`: NASA, public domain (via scikit-image)
