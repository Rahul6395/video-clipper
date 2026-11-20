"""Pick the transcription provider: CLIPPER_CAPTIONS_PROVIDER = local (default)."""

from __future__ import annotations

import os

from .base import Provider, TranscribeError

_cache: dict[str, Provider] = {}


def get_provider(name: str | None = None) -> Provider:
    name = (name or os.environ.get("CLIPPER_CAPTIONS_PROVIDER", "local")).lower()
    if name not in _cache:
        if name == "local":
            from .local import FasterWhisperProvider
            _cache[name] = FasterWhisperProvider()
        else:
            raise TranscribeError(f"Unknown captions provider '{name}'")
    return _cache[name]


__all__ = ["Provider", "TranscribeError", "get_provider"]
