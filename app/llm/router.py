"""Role-based model routing with fallback, cooldown and cost accounting.

A *role* (mentor, guard, judge) maps to an ordered list of models. The router
tries them in order, skipping models without credentials and models that
failed recently. A safety refusal is returned immediately instead of being
retried on another model: we never shop around for a model that will comply.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from app.core.config import Settings
from app.llm.base import AllModelsFailed, LLMError, LLMRefusal, LLMRequest, LLMResult
from app.llm.registry import ProviderRegistry

log = logging.getLogger(__name__)


class LLMRouter:
    def __init__(self, settings: Settings, registry: ProviderRegistry):
        self.settings = settings
        self.registry = registry
        self._cooldown_until: dict[str, float] = {}

    def reset_cooldowns(self) -> None:
        """Forget recent failures (the eval runner uses this before retrying a case after an outage)."""
        self._cooldown_until.clear()

    def chain_for(self, role: str, override: str | None = None) -> list[str]:
        chain = list(self.settings.llm.roles.get(role, []))
        if override and self.settings.llm.allow_client_model_choice and override in self.settings.llm.models:
            chain = [override] + [m for m in chain if m != override]
        if not self.settings.llm.allow_mock_fallback:
            chain = [m for m in chain if not self.registry.is_mock(m)]
        return chain

    def cost_usd(self, model_id: str, result: LLMResult) -> float:
        cfg = self.settings.llm.models[model_id]
        cached = result.usage.cached_input_tokens
        uncached = max(0, result.usage.input_tokens - cached)
        cached_price = cfg.price_cached_in_per_mtok if cfg.price_cached_in_per_mtok is not None else cfg.price_in_per_mtok
        return (uncached * cfg.price_in_per_mtok + cached * cached_price
                + result.usage.output_tokens * cfg.price_out_per_mtok) / 1_000_000

    async def complete(self, request: LLMRequest, model_override: str | None = None) -> LLMResult:
        attempts: list[dict[str, Any]] = []
        timeout = self.settings.llm.request_timeout_seconds
        for model_id in self.chain_for(request.role, model_override):
            if self._cooldown_until.get(model_id, 0) > time.monotonic():
                attempts.append({"model": model_id, "skipped": "cooldown"})
                continue
            ok, reason = self.registry.availability(model_id)
            if not ok:
                attempts.append({"model": model_id, "skipped": reason})
                continue
            spec = self.registry.spec(model_id)
            provider = self.registry.provider(spec.provider)
            pcfg = self.settings.llm.providers[spec.provider]
            started = time.perf_counter()
            try:
                result = await asyncio.wait_for(provider.complete(request, spec), pcfg.timeout_seconds or timeout)
            except LLMRefusal:
                attempts.append({"model": model_id, "error": "refusal"})
                raise
            except (TimeoutError, LLMError) as exc:
                self._cooldown_until[model_id] = time.monotonic() + self.settings.llm.cooldown_seconds
                attempts.append({"model": model_id, "error": str(exc)[:200] or type(exc).__name__})
                # The reason is the provider's status line (e.g. "HTTP 400 credit balance too low"),
                # never prompt or student text, so it is safe to log.
                log.warning("llm call failed", extra={"role": request.role, "model": model_id,
                                                      "error": type(exc).__name__,
                                                      "reason": str(exc)[:200] or type(exc).__name__})
                continue
            result.model_id = model_id
            result.latency_ms = (time.perf_counter() - started) * 1000
            result.cost_usd = self.cost_usd(model_id, result)
            attempts.append({"model": model_id, "ok": True})
            result.attempts = attempts
            log.info("llm call", extra={"role": request.role, "model": model_id,
                                        "latency_ms": round(result.latency_ms),
                                        "in_tokens": result.usage.input_tokens,
                                        "out_tokens": result.usage.output_tokens})
            return result
        raise AllModelsFailed(request.role, attempts)

    def models_status(self) -> list[dict[str, Any]]:
        rows = []
        for model_id, cfg in self.settings.llm.models.items():
            ok, reason = self.registry.availability(model_id)
            rows.append({
                "id": model_id,
                "label": cfg.label or model_id,
                "provider": cfg.provider,
                "available": ok,
                "reason": None if ok else reason,
                "roles": [r for r, chain in self.settings.llm.roles.items() if model_id in chain],
                "price_in_per_mtok": cfg.price_in_per_mtok,
                "price_out_per_mtok": cfg.price_out_per_mtok,
            })
        return rows
