"""Builds provider clients from config and tracks which models are usable."""

from __future__ import annotations

import logging
import time

from app.core.config import ModelConfig, Settings
from app.core.secrets import SecretStore
from app.llm.base import LLMError, LLMProvider, ModelSpec
from app.llm.mock import MockProvider
from app.llm.openai_compat import OpenAICompatibleProvider

log = logging.getLogger(__name__)


class ProviderRegistry:
    PROBE_TTL_SECONDS = 60

    def __init__(self, settings: Settings, secrets: SecretStore):
        self.settings = settings
        self.secrets = secrets
        self._providers: dict[str, LLMProvider] = {}
        self._unavailable: dict[str, tuple[float, str]] = {}  # retried after PROBE_TTL (secret rotation)
        self._probe_cache: dict[str, tuple[float, bool, set[str]]] = {}

    # ---- construction -------------------------------------------------------------------------
    def provider(self, name: str) -> LLMProvider:
        if name in self._providers:
            return self._providers[name]
        blocked = self._unavailable.get(name)
        if blocked and time.monotonic() - blocked[0] < self.PROBE_TTL_SECONDS:
            raise LLMError(blocked[1])
        cfg = self.settings.llm.providers.get(name)
        if cfg is None:
            raise LLMError(f"provider '{name}' is not configured")
        timeout = cfg.timeout_seconds or self.settings.llm.request_timeout_seconds
        api_key = self.secrets.get(cfg.api_key_secret) if cfg.api_key_secret else None
        if cfg.requires_key and not api_key:
            reason = f"no secret '{cfg.api_key_secret}' for provider '{name}'"
            self._unavailable[name] = (time.monotonic(), reason)
            raise LLMError(reason)
        try:
            if cfg.type == "mock":
                prov: LLMProvider = MockProvider()
            elif cfg.type == "anthropic":
                from app.llm.anthropic_provider import AnthropicProvider

                prov = AnthropicProvider(name, api_key or "", timeout)
            else:
                if not cfg.base_url:
                    raise LLMError(f"provider '{name}' has no base_url")
                prov = OpenAICompatibleProvider(name, cfg.base_url, api_key, cfg.auth_header, cfg.auth_scheme,
                                                cfg.extra_headers, timeout)
        except LLMError as exc:
            self._unavailable[name] = (time.monotonic(), str(exc))
            raise
        self._providers[name] = prov
        return prov

    def spec(self, model_id: str) -> ModelSpec:
        cfg: ModelConfig | None = self.settings.llm.models.get(model_id)
        if cfg is None:
            raise LLMError(f"model '{model_id}' is not configured")
        return ModelSpec(id=model_id, provider=cfg.provider, model=cfg.model,
                         max_tokens_param=cfg.max_tokens_param, json_mode=cfg.json_mode, params=dict(cfg.params))

    # ---- availability -------------------------------------------------------------------------
    def is_mock(self, model_id: str) -> bool:
        cfg = self.settings.llm.models.get(model_id)
        if cfg is None:
            return False
        pcfg = self.settings.llm.providers.get(cfg.provider)
        return bool(pcfg and pcfg.type == "mock")

    def availability(self, model_id: str) -> tuple[bool, str]:
        """Static availability: configured, has its secret, provider constructible."""
        cfg = self.settings.llm.models.get(model_id)
        if cfg is None:
            return False, "not configured"
        if self.is_mock(model_id) and not self.settings.llm.allow_mock_fallback:
            return False, "offline rules model disabled in this environment"
        try:
            self.provider(cfg.provider)
        except LLMError as exc:
            return False, str(exc)
        cached = self._probe_cache.get(cfg.provider)
        if cached and not cached[1]:
            return False, f"provider '{cfg.provider}' not reachable"
        if cached and cached[2] and cfg.model not in cached[2]:
            return False, f"model '{cfg.model}' is not installed on '{cfg.provider}'"
        return True, "ok"

    async def probe_keyless(self) -> None:
        """Probe local keyless servers (Ollama etc.) so the UI only offers reachable models."""
        now = time.monotonic()
        for name, cfg in self.settings.llm.providers.items():
            if cfg.type != "openai_compatible" or cfg.requires_key:
                continue
            cached = self._probe_cache.get(name)
            if cached and now - cached[0] < self.PROBE_TTL_SECONDS:
                continue
            try:
                prov = self.provider(name)
            except LLMError:
                continue
            ok, names = await prov.probe() if isinstance(prov, OpenAICompatibleProvider) else (True, set())
            self._probe_cache[name] = (now, ok, names)

    async def aclose(self) -> None:
        for prov in self._providers.values():
            try:
                await prov.aclose()
            except Exception:
                log.debug("provider close failed", exc_info=True)
