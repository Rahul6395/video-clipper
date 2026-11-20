"""
Local transcription with faster-whisper (runs on this computer, no cloud).

- Models: tiny / base / small / medium, downloaded from Hugging Face the first time into models/whisper/.
- Device: CUDA (NVIDIA GPU, float16) when it works, else the CPU with int8. A GPU needs NVIDIA's
  cuBLAS + cuDNN libraries; if they are missing we quietly use the CPU.
- The WAV is read with Python's own `wave` module and given to faster-whisper as numpy samples,
  so faster-whisper never has to open files itself (its PyAV call breaks with PyAV 19+).
"""

from __future__ import annotations

import os
import threading
import wave
from typing import Callable, Optional

import numpy as np

from ...config import ROOT
from .base import TranscribeError

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")   # Windows without developer mode
MODELS_DIR = ROOT / "models" / "whisper"
MODEL_SIZES_MB = {"tiny": 75, "base": 145, "small": 480, "medium": 1500}


def load_wav(path: str) -> np.ndarray:
    """16 kHz mono 16-bit WAV -> float32 samples in -1..1."""
    with wave.open(path, "rb") as w:
        if w.getnchannels() != 1 or w.getframerate() != 16000 or w.getsampwidth() != 2:
            raise TranscribeError("Audio must be 16 kHz mono 16-bit (extract it with ffmpeg first)")
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0


class FasterWhisperProvider:
    name = "local"

    def __init__(self):
        self._models: dict[str, object] = {}
        self._lock = threading.Lock()
        self.device: Optional[str] = None

    def _model(self, size: str, on_message: Optional[Callable[[str], None]]):
        if size not in MODEL_SIZES_MB:
            raise TranscribeError(f"Unknown model '{size}' (use: {', '.join(MODEL_SIZES_MB)})")
        with self._lock:            # load each model once; two jobs must not download it twice
            if size in self._models:
                return self._models[size]
            from faster_whisper import WhisperModel
            first_time = not any((MODELS_DIR).glob(f"models--*whisper-{size}*"))
            if first_time and on_message:
                on_message(f"Downloading the {size} model (~{MODEL_SIZES_MB[size]} MB, only the first time)…")
            last_error = None
            for device, compute in (("cuda", "float16"), ("cpu", "int8")):
                try:
                    m = WhisperModel(size, device=device, compute_type=compute, download_root=str(MODELS_DIR))
                    # a CUDA model can load and still fail on the first use (missing cuBLAS): try it now
                    list(m.transcribe(np.zeros(1600, np.float32), language="en")[0])
                    self._models[size], self.device = m, device
                    return m
                except Exception as e:      # no GPU / no CUDA libraries -> next option
                    last_error = e
            raise TranscribeError(f"Could not load the {size} model: {last_error}")

    def transcribe(self, wav_path: str, language: str, model: str,
                   on_progress: Optional[Callable[[float], None]] = None,
                   on_message: Optional[Callable[[str], None]] = None) -> dict:
        audio = load_wav(wav_path)
        duration = max(0.01, len(audio) / 16000)
        m = self._model(model, on_message)
        if on_message:
            on_message(f"Listening… ({'GPU' if self.device == 'cuda' else 'CPU'}, {model} model)")
        segments, info = m.transcribe(audio, language=None if language == "auto" else language,
                                      word_timestamps=True, vad_filter=False, beam_size=5)
        words = []
        for seg in segments:                       # a generator: the work happens while we loop
            for w in seg.words or []:
                text = w.word.strip()
                if text:
                    words.append({"text": text, "start": round(float(w.start), 3), "end": round(float(w.end), 3),
                                  "prob": round(float(w.probability), 3)})
            if on_progress:
                on_progress(min(0.99, float(seg.end) / duration))
        return {"language": info.language, "words": words}
