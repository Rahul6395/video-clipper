"""
The AI provider interface. A provider gets a system text + a user text and returns the model's text.

    provider.complete(system, user, timeout=60) -> str        (raises LLMError on any problem)

Providers: none (default), anthropic, openai, ollama. Chosen in .env:

    LLM_PROVIDER=anthropic          none | anthropic | openai | ollama
    LLM_MODEL=claude-opus-5-5       optional (each provider has a default)
    LLM_API_KEY=...                 or ANTHROPIC_API_KEY / OPENAI_API_KEY
    OLLAMA_URL=http://localhost:11434
    OPENAI_BASE_URL=https://api.openai.com/v1

The key is only read here, on the server. It is never sent to the browser.
"""

from __future__ import annotations

from typing import Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LLMError(Exception):
    """The AI call failed (network, timeout, refusal, bad answer). We then use the signal score."""


class Provider(Protocol):
    name: str
    model: str
    paid: bool

    def complete(self, system: str, user: str, timeout: float) -> str:
        ...


class AIMoment(BaseModel):
    """What the AI must return for one candidate (checked with Pydantic)."""
    model_config = ConfigDict(extra="ignore")
    id: Annotated[str, Field(min_length=1, max_length=40)]
    score: Annotated[float, Field(ge=0, le=100)]
    title: Annotated[str, Field(min_length=1, max_length=120)]
    hook: Annotated[str, Field(max_length=160)] = ""
    reason: Annotated[str, Field(max_length=300)] = ""
    start: float
    end: float
    hashtags: Annotated[list[str], Field(max_length=8)] = []

    @field_validator("hashtags")
    @classmethod
    def _tags(cls, v):
        out = []
        for t in v:
            t = "#" + "".join(ch for ch in str(t).lstrip("#") if ch.isalnum() or ch == "_")
            if len(t) > 1 and t.lower() not in (x.lower() for x in out):
                out.append(t[:40])
        return out[:5]


class AIAnswer(BaseModel):
    model_config = ConfigDict(extra="ignore")
    moments: list[AIMoment]
