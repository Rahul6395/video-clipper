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

# uploaded videos, assets and finished clips (keep them across container restarts)
VOLUME /app/storage

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
