"""Provider-neutral LLM types.

Every provider adapter turns an :class:`LLMRequest` into an :class:`LLMResult`.
The rest of the app never sees provider-specific payloads, so swapping the
model behind a role is a config change.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["user", "assistant"]


@dataclass
class ChatMessage:
    role: Role
    content: str


@dataclass
class LLMRequest:
    role: str                      # app role: mentor | guard | judge
    system: str
    messages: list[ChatMessage]
    max_tokens: int = 1024
    json_mode: bool = False
    # Structured hints for the offline rules model only. Real providers ignore this.
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0


@dataclass
class LLMResult:
    text: str
    model_id: str = ""
    provider: str = ""
    usage: Usage = field(default_factory=Usage)
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    attempts: list[dict[str, Any]] = field(default_factory=list)


class LLMError(RuntimeError):
    """Retryable provider failure (network, 5xx, rate limit, bad output)."""


class LLMRefusal(LLMError):
    """The provider declined to answer (safety refusal)."""


class AllModelsFailed(RuntimeError):
    def __init__(self, role: str, attempts: list[dict[str, Any]]):
        super().__init__(f"No model could serve role '{role}'")
        self.role = role
        self.attempts = attempts


class LLMProvider(ABC):
    name: str = "base"

    @abstractmethod
    async def complete(self, request: LLMRequest, model: ModelSpec) -> LLMResult:
        ...

    async def aclose(self) -> None:  # pragma: no cover - default no-op
        return None


@dataclass
class ModelSpec:
    """Resolved model entry handed to a provider (from ModelConfig)."""

    id: str
    provider: str
    model: str
    max_tokens_param: str = "max_tokens"
    json_mode: bool = True
    params: dict[str, Any] = field(default_factory=dict)


_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def extract_json(text: str) -> dict[str, Any]:
    """Parse the first JSON object in a model reply (tolerates code fences / preambles)."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", cleaned)
    try:
        value = json.loads(cleaned)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    match = _JSON_BLOCK.search(cleaned)
    if not match:
        raise LLMError("model reply contained no JSON object")
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise LLMError(f"model reply JSON did not parse: {exc}") from exc
    if not isinstance(value, dict):
        raise LLMError("model reply JSON was not an object")
    return value
