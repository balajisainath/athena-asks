"""Layered, environment-agnostic settings.

Precedence (lowest -> highest):
  1. defaults in these pydantic models
  2. config/settings.yaml
  3. config/settings.<APP_ENV>.yaml      (dev | test | prod | ...)
  4. environment variables  NM__SECTION__KEY=value   (JSON values allowed)
  5. explicit overrides passed by code / tests

Secrets are *referenced by name* (``api_key_secret: openai-api-key``) and
resolved at runtime by :mod:`app.core.secrets`, so no file in this repo or in
the image ever contains a key.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

ROOT_DIR = Path(__file__).resolve().parents[2]
ENV_PREFIX = "NM__"


class AppSection(BaseModel):
    name: str = "Athena Asks"
    env: str = "dev"
    cors_origins: list[str] = Field(default_factory=list)
    serve_ui: bool = True
    max_message_chars: int = 800
    rate_limit_per_minute: int = 20
    admin_token_secret: str | None = "admin-api-token"
    expose_debug: bool = True  # per-turn model/latency/guard details in API responses (off in prod)


class SecretsSection(BaseModel):
    backends: list[str] = Field(default_factory=lambda: ["env"])
    cache_ttl_seconds: float = 300
    file_dir: str = "/run/secrets"
    azure_keyvault_url: str | None = None
    aws_region: str | None = None
    aws_prefix: str = "news-mentor/"
    vault_addr: str | None = None
    vault_mount: str = "secret"
    vault_path: str = "news-mentor"
    vault_token_env: str = "VAULT_TOKEN"


class ProviderConfig(BaseModel):
    type: Literal["openai_compatible", "anthropic", "mock"]
    base_url: str | None = None
    api_key_secret: str | None = None
    requires_key: bool = True
    auth_header: str = "Authorization"
    auth_scheme: str | None = "Bearer"
    extra_headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float | None = None


class ModelConfig(BaseModel):
    provider: str
    model: str
    label: str | None = None
    # USD per million tokens. Verify against the provider's price page before relying on estimates.
    price_in_per_mtok: float = 0.0
    price_out_per_mtok: float = 0.0
    price_cached_in_per_mtok: float | None = None
    max_tokens_param: str = "max_tokens"
    json_mode: bool = True  # send the provider's native JSON mode when the caller asks for JSON
    params: dict[str, Any] = Field(default_factory=dict)  # extra request fields, provider specific


class LLMSection(BaseModel):
    request_timeout_seconds: float = 40
    cooldown_seconds: float = 60
    allow_client_model_choice: bool = True
    allow_mock_fallback: bool = True
    max_tokens: dict[str, int] = Field(default_factory=lambda: {"mentor": 2048, "guard": 1024, "judge": 4096})
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    models: dict[str, ModelConfig] = Field(default_factory=dict)
    roles: dict[str, list[str]] = Field(default_factory=dict)


class Helpline(BaseModel):
    name: str
    contact: str
    note: str | None = None


class GuardrailsSection(BaseModel):
    classifier_enabled: bool = True
    safety_model_enabled: bool = False      # open-source safety model (e.g. Llama Guard 3 on Ollama), role "safety"
    safety_model_check_output: bool = True  # also screen the mentor's draft reply
    offtopic_min_overlap: float = 0.12
    min_reply_topic_overlap: float = 0.15   # output-side topic lock
    strikes_before_firm: int = 2            # consecutive redirects before the firmer message
    default_region: str = "IN"
    helplines: dict[str, list[Helpline]] = Field(default_factory=dict)
    output_max_words: int = 140
    output_repair_attempts: int = 1


class KnowledgeSection(BaseModel):
    packs_dir: str = "context_packs"
    full_pack_token_budget: int = 6000
    top_k: int = 4
    chunk_max_words: int = 90
    weak_match_score: float = 1.5


class SessionsSection(BaseModel):
    backend: Literal["memory", "redis"] = "memory"
    ttl_minutes: int = 60
    redis_url_secret: str = "redis-url"
    max_turns_in_prompt: int = 10


class ScoringSection(BaseModel):
    min_student_turns: int = 2
    quote_max_words: int = 30


class NewsSection(BaseModel):
    user_agent: str = "SecondLook-NewsMentor/0.1 (educational prototype)"
    rss_feeds: dict[str, str] = Field(default_factory=dict)
    gnews_api_key_secret: str = "gnews-api-key"
    guardian_api_key_secret: str = "guardian-api-key"


class LoggingSection(BaseModel):
    level: str = "INFO"
    json_format: bool = True
    # Minors' messages are never written to logs unless this is explicitly enabled.
    include_content: bool = False


class Settings(BaseModel):
    app: AppSection = Field(default_factory=AppSection)
    secrets: SecretsSection = Field(default_factory=SecretsSection)
    llm: LLMSection = Field(default_factory=LLMSection)
    guardrails: GuardrailsSection = Field(default_factory=GuardrailsSection)
    knowledge: KnowledgeSection = Field(default_factory=KnowledgeSection)
    sessions: SessionsSection = Field(default_factory=SessionsSection)
    scoring: ScoringSection = Field(default_factory=ScoringSection)
    news: NewsSection = Field(default_factory=NewsSection)
    logging: LoggingSection = Field(default_factory=LoggingSection)

    def resolve_path(self, relative: str) -> Path:
        p = Path(relative)
        return p if p.is_absolute() else ROOT_DIR / p


def deep_merge(base: dict[str, Any], incoming: dict[str, Any] | None) -> dict[str, Any]:
    """Recursively merge ``incoming`` into ``base`` (lists and scalars are replaced)."""
    for key, value in (incoming or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a mapping at the top level")
    return data


def env_overrides(environ: dict[str, str], prefix: str = ENV_PREFIX) -> dict[str, Any]:
    """``NM__LLM__ROLES__MENTOR='["gpt-5-mini"]'`` -> {"llm": {"roles": {"mentor": [...]}}}."""
    result: dict[str, Any] = {}
    for key, raw in environ.items():
        if not key.startswith(prefix):
            continue
        parts = [p.lower() for p in key[len(prefix):].split("__") if p]
        if not parts:
            continue
        try:
            value: Any = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            value = raw
        node = result
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return result


def load_settings(
    env: str | None = None,
    config_dir: Path | str | None = None,
    overrides: dict[str, Any] | None = None,
    environ: dict[str, str] | None = None,
) -> Settings:
    environ = dict(os.environ if environ is None else environ)
    env = env or environ.get("APP_ENV", "dev")
    config_dir = Path(config_dir or environ.get("NM_CONFIG_DIR") or ROOT_DIR / "config")

    data = _read_yaml(config_dir / "settings.yaml")
    deep_merge(data, _read_yaml(config_dir / f"settings.{env}.yaml"))
    deep_merge(data, env_overrides(environ))
    deep_merge(data, overrides)
    data.setdefault("app", {})["env"] = env
    return Settings.model_validate(data)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
