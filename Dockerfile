FROM python:3.12-slim

# FFmpeg does the actual video work
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static

# download the face detection model (facecam detection) now, so the container needs no internet for it
RUN python -c "from app.detect.facecam import _yunet_model; assert _yunet_model(), 'model download failed'"

# Captions: the speech model downloads on first use. To put one in the image instead:
#   docker build --build-arg WHISPER_MODEL=small -t video-clipper .
ARG WHISPER_MODEL=""
RUN if [ -n "$WHISPER_MODEL" ]; then python -c "from faster_whisper import WhisperModel; WhisperModel('$WHISPER_MODEL', device='cpu', compute_type='int8', download_root='/app/models/whisper')"; fi

# uploaded videos, assets and finished clips (keep them across container restarts)
VOLUME /app/storage

EXPOSE 8000
# hosts like Render pass the port in $PORT; 8000 otherwise
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
