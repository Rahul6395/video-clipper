"""
The real providers. Only the transcript text of a few candidates is sent, never the video.

anthropic: the official `anthropic` Python SDK (pip install anthropic). Default model claude-opus-5-5,
           with Anthropic's server-side fallback switched on (if the model declines, a fallback
           model answers in the same call).
openai:    the Chat Completions HTTP API (httpx), JSON mode. Needs LLM_MODEL.
ollama:    a local Ollama server (httpx), free. Needs LLM_MODEL (e.g. llama3.1).
"""

from __future__ import annotations

import os

from .base import LLMError

ANTHROPIC_DEFAULT = "claude-opus-5-5"


def _key(*names: str) -> str:
    for n in names:
        v = os.environ.get(n, "").strip()
        if v:
            return v
    return ""


class NoProvider:
    name, model, paid = "none", "", False

    def complete(self, system: str, user: str, timeout: float) -> str:
        raise LLMError("No AI provider is set (LLM_PROVIDER=none)")


class AnthropicProvider:
    name, paid = "anthropic", True

    def __init__(self, model: str = ""):
        self.model = model or ANTHROPIC_DEFAULT
        self.key = _key("LLM_API_KEY", "ANTHROPIC_API_KEY")

    def complete(self, system: str, user: str, timeout: float) -> str:
        try:
            import anthropic
        except ImportError:
            raise LLMError("The 'anthropic' package is not installed (pip install anthropic)")
        client = anthropic.Anthropic(api_key=self.key or None, timeout=timeout, max_retries=1)
        args = dict(model=self.model, max_tokens=16000, system=system,
                    messages=[{"role": "user", "content": user}])
        try:
            try:   # server-side fallback (beta): another model answers if this one declines
                msg = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                                  fallbacks="default", **args)
            except TypeError:   # an older SDK without the fallbacks parameter
                msg = client.messages.create(**args)
        except anthropic.APITimeoutError:
            raise LLMError("The AI did not answer in time")
        except anthropic.AuthenticationError:
            raise LLMError("The Anthropic API key is missing or wrong")
        except anthropic.RateLimitError:
            raise LLMError("The AI is busy (rate limit), try again later")
        except anthropic.APIStatusError as e:
            raise LLMError(f"Anthropic API error {e.status_code}: {getattr(e, 'message', e)}")
        except anthropic.APIConnectionError:
            raise LLMError("Could not reach the Anthropic API (network)")
        if msg.stop_reason == "refusal":
            raise LLMError("The AI declined to rank these moments")
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        if not text.strip():
            raise LLMError("The AI gave an empty answer")
        return text


class OpenAIProvider:
    name, paid = "openai", True

    def __init__(self, model: str = ""):
        self.model = model or os.environ.get("OPENAI_MODEL", "")
        self.key = _key("LLM_API_KEY", "OPENAI_API_KEY")
        self.base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")

    def complete(self, system: str, user: str, timeout: float) -> str:
        import httpx
        if not self.model:
            raise LLMError("Set LLM_MODEL for the openai provider")
        if not self.key:
            raise LLMError("Set LLM_API_KEY (or OPENAI_API_KEY) for the openai provider")
        body = {"model": self.model, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        try:
            r = httpx.post(f"{self.base}/chat/completions", json=body, timeout=timeout,
                           headers={"Authorization": f"Bearer {self.key}"})
        except httpx.TimeoutException:
            raise LLMError("The AI did not answer in time")
        except httpx.HTTPError as e:
            raise LLMError(f"Could not reach the OpenAI API: {e.__class__.__name__}")
        if r.status_code != 200:
            raise LLMError(f"OpenAI API error {r.status_code}: {r.text[:200]}")
        try:
            return r.json()["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError):
            raise LLMError("The OpenAI answer had an unexpected shape")


class OllamaProvider:
    name, paid = "ollama", False

    def __init__(self, model: str = ""):
        self.model = model or "llama3.1"
        self.base = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")

    def complete(self, system: str, user: str, timeout: float) -> str:
        import httpx
        body = {"model": self.model, "stream": False, "format": "json",
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        try:
            r = httpx.post(f"{self.base}/api/chat", json=body, timeout=timeout)
        except httpx.TimeoutException:
            raise LLMError("Ollama did not answer in time")
        except httpx.HTTPError:
            raise LLMError(f"Could not reach Ollama at {self.base} (is it running?)")
        if r.status_code != 200:
            raise LLMError(f"Ollama error {r.status_code}: {r.text[:200]}")
        try:
            return r.json()["message"]["content"]
        except (ValueError, KeyError):
            raise LLMError("The Ollama answer had an unexpected shape")
