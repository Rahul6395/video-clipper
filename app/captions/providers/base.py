"""
The provider interface. A provider turns a 16 kHz mono WAV into words with timestamps.

    words = provider.transcribe(wav_path, language="auto", model="small", on_progress=f, on_message=m)
    -> {"language": "en", "words": [{"text": "Hello", "start": 0.0, "end": 0.46, "prob": 0.8}, ...]}

Times are seconds from the start of the WAV. To add a cloud API later, write another class with
this method and register it in providers/__init__.py (chosen with CLIPPER_CAPTIONS_PROVIDER).
"""

from __future__ import annotations

from typing import Callable, Optional, Protocol


class TranscribeError(Exception):
    """Shown to the user as it is."""


class Provider(Protocol):
    name: str

    def transcribe(self, wav_path: str, language: str, model: str,
                   on_progress: Optional[Callable[[float], None]] = None,
                   on_message: Optional[Callable[[str], None]] = None) -> dict:
        ...
