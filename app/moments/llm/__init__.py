"""Pick the AI provider from .env (LLM_PROVIDER / LLM_MODEL), and estimate tokens + cost."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Optional

from .base import AIAnswer, AIMoment, LLMError, Provider
from .providers import AnthropicProvider, NoProvider, OllamaProvider, OpenAIProvider

PROVIDERS = {"none": NoProvider, "anthropic": AnthropicProvider, "openai": OpenAIProvider, "ollama": OllamaProvider}
PRICES_FILE = Path(__file__).with_name("prices.json")

# tests put a fake provider here (no real API calls in tests)
override: Optional[Provider] = None


def get_provider() -> Provider:
    if override is not None:
        return override
    name = os.environ.get("LLM_PROVIDER", "none").strip().lower() or "none"
    cls = PROVIDERS.get(name)
    if cls is None:
        raise LLMError(f"Unknown LLM_PROVIDER '{name}' (use: {', '.join(PROVIDERS)})")
    return cls() if cls is NoProvider else cls(os.environ.get("LLM_MODEL", "").strip())


def prices(model: str) -> Optional[tuple[float, float]]:
    try:
        p = json.loads(PRICES_FILE.read_text(encoding="utf-8")).get(model)
    except (OSError, ValueError):
        return None
    return (float(p[0]), float(p[1])) if isinstance(p, list) and len(p) == 2 else None


def estimate(count: int, max_len: float, candidates_per_clip: int = 3, batch_size: int = 10) -> dict:
    """Rough tokens for one AI ranking: ~2.5 words / s of talk, ~1.4 tokens per word."""
    n = count * candidates_per_clip
    batches = math.ceil(n / batch_size)
    input_tokens = int(batches * 700 + n * (max_len * 2.5 * 1.4 + 40))
    output_tokens = int(n * 160)
    return {"candidates": n, "requests": batches, "input_tokens": input_tokens, "output_tokens": output_tokens}


def info(count: int = 10, max_len: float = 60) -> dict:
    """For the browser: which provider, whether it costs money, and the estimate. Never the key."""
    try:
        p = get_provider()
        name, model, paid, error = p.name, p.model, p.paid, None
    except LLMError as e:
        name, model, paid, error = "none", "", False, str(e)
    est = estimate(count, max_len)
    pr = prices(model) if paid else (0.0, 0.0)
    cost = None if pr is None else round(est["input_tokens"] / 1e6 * pr[0] + est["output_tokens"] / 1e6 * pr[1], 4)
    return {"provider": name, "model": model, "enabled": name != "none", "paid": paid, "error": error,
            "estimate": {**est, "cost_usd": cost, "price_known": pr is not None}}


__all__ = ["AIAnswer", "AIMoment", "LLMError", "Provider", "get_provider", "info", "estimate"]
