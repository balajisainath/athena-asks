from __future__ import annotations

import pytest

from app.core.config import env_overrides, load_settings
from app.core.secrets import (
    EnvSecretBackend,
    FileSecretBackend,
    SecretBackend,
    SecretBackendError,
    SecretStore,
    build_backend,
)


def test_layering_env_file_then_env_vars(tmp_path):
    (tmp_path / "settings.yaml").write_text("app: {name: Base, max_message_chars: 100}\nllm: {roles: {mentor: [a]}}\n")
    (tmp_path / "settings.qa.yaml").write_text("app: {name: QA}\n")
    environ = {"NM__APP__MAX_MESSAGE_CHARS": "250", "NM__LLM__ROLES__MENTOR": '["x", "y"]'}
    s = load_settings(env="qa", config_dir=tmp_path, environ=environ)
    assert s.app.name == "QA"                 # env file beats base
    assert s.app.max_message_chars == 250     # env var beats files (JSON-decoded)
    assert s.llm.roles["mentor"] == ["x", "y"]
    assert s.app.env == "qa"


def test_env_overrides_nesting():
    assert env_overrides({"NM__A__B__C": "true", "OTHER": "x"}) == {"a": {"b": {"c": True}}}


def test_env_backend_maps_names(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert EnvSecretBackend().get("openai-api-key") == "sk-test"
    assert EnvSecretBackend().get("missing-secret") is None


def test_file_backend_reads_mounted_secrets(tmp_path):
    (tmp_path / "groq-api-key").write_text("gsk-123\n")
    (tmp_path / "gemini-api-key.txt").write_text("g-456")
    backend = FileSecretBackend(str(tmp_path))
    assert backend.get("groq-api-key") == "gsk-123"
    assert backend.get("gemini-api-key") == "g-456"
    assert backend.get("nope") is None


class Broken(SecretBackend):
    name = "broken"

    def get(self, secret_name):
        raise RuntimeError("vault down")


class Counting(SecretBackend):
    name = "counting"

    def __init__(self):
        self.calls = 0

    def get(self, secret_name):
        self.calls += 1
        return "value"


def test_chain_skips_broken_backend_and_caches():
    counting = Counting()
    store = SecretStore([Broken(), counting], cache_ttl_seconds=300)
    assert store.get("x") == "value"
    assert store.get("x") == "value"
    assert counting.calls == 1                 # cached
    assert store.source_of("x") == "counting"  # diagnostics never expose the value


def test_unknown_backend_fails_fast(settings):
    with pytest.raises(SecretBackendError):
        build_backend("carrier-pigeon", settings.secrets)


def test_azure_backend_requires_url(settings):
    with pytest.raises(SecretBackendError):
        build_backend("azure_keyvault", settings.secrets)


def test_no_secret_values_in_config_files():
    from app.core.config import ROOT_DIR

    for file in (ROOT_DIR / "config").glob("*.yaml"):
        text = file.read_text(encoding="utf-8")
        assert "sk-" not in text and "api_key:" not in text, file.name
