"""Claude via the official Anthropic Python SDK (optional extra: ``anthropic``).

Model params understood here (set per model in config/settings.yaml):
  effort            -> output_config.effort  (low | medium | high | xhigh | max)
  refusal_fallback  -> server-side refusal fallbacks ("default" or a list of {model: ...})
Sampling params (temperature/top_p) are deliberately not sent: current Claude
models reject them.
"""

from __future__ import annotations

import time
from typing import Any

from app.llm.base import LLMError, LLMProvider, LLMRefusal, LLMRequest, LLMResult, ModelSpec, Usage

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider(LLMProvider):
    def __init__(self, name: str, api_key: str, timeout_seconds: float = 40):
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            raise LLMError("Install the 'anthropic' extra to use Claude models") from exc
        self.name = name
        self._sdk = anthropic
        self._client = anthropic.AsyncAnthropic(api_key=api_key, timeout=timeout_seconds, max_retries=1)

    async def complete(self, request: LLMRequest, model: ModelSpec) -> LLMResult:
        kwargs: dict[str, Any] = {
            "model": model.model,
            "max_tokens": request.max_tokens,
            # The system prompt (rules + the whole context pack) is identical for every
            # turn of a session, so it is marked for prompt caching.
            "system": [{"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        }
        if model.params.get("effort"):
            kwargs["output_config"] = {"effort": model.params["effort"]}
        fallback = model.params.get("refusal_fallback")

        sdk = self._sdk
        started = time.perf_counter()
        try:
            if fallback:
                resp = await self._client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks=fallback, **kwargs)
            else:
                resp = await self._client.messages.create(**kwargs)
        except sdk.RateLimitError as exc:
            raise LLMError(f"{self.name}: rate limited") from exc
        except sdk.APIStatusError as exc:
            raise LLMError(f"{self.name}: HTTP {exc.status_code} {str(exc.message)[:200]}") from exc
        except sdk.APIConnectionError as exc:
            raise LLMError(f"{self.name}: connection error {type(exc).__name__}") from exc

        if resp.stop_reason == "refusal":
            raise LLMRefusal(f"{self.name}: model declined")
        text = "".join(block.text for block in resp.content if getattr(block, "type", "") == "text").strip()
        if not text:
            raise LLMError(f"{self.name}: empty completion (stop_reason={resp.stop_reason})")

        usage = resp.usage
        cached = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        uncached = int(getattr(usage, "input_tokens", 0) or 0) + int(
            getattr(usage, "cache_creation_input_tokens", 0) or 0)
        return LLMResult(
            text=text,
            provider=self.name,
            usage=Usage(input_tokens=uncached + cached, output_tokens=int(usage.output_tokens or 0),
                        cached_input_tokens=cached),
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    async def aclose(self) -> None:
        await self._client.close()
