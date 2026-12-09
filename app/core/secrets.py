"""Secret resolution, independent of where the app is deployed.

Settings files never hold secret *values*, only secret *names* such as
``openai-api-key``. At runtime a :class:`SecretStore` resolves each name by
asking a chain of backends in order. The same build therefore runs:

* on a laptop        -> ``env``                     (OPENAI_API_KEY in .env / shell)
* in docker compose  -> ``file,env``                (/run/secrets/openai-api-key)
* on Azure           -> ``azure_keyvault``          (managed identity, no keys in config)
* on AWS             -> ``aws_secrets_manager``     (task role)
* anywhere with Vault-> ``vault``                   (KV v2)

Only the backend list changes between environments. Values are cached
for ``cache_ttl_seconds`` so a rotated secret is picked up without a restart.
Secret values are never logged.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:  # pragma: no cover
    from app.core.config import SecretsSection

log = logging.getLogger(__name__)


class SecretBackendError(RuntimeError):
    """A configured backend could not be initialised (fail fast at startup)."""


class SecretBackend(ABC):
    name: str = "base"

    @abstractmethod
    def get(self, secret_name: str) -> str | None:
        """Return the secret value, or None when this backend does not hold it."""


class EnvSecretBackend(SecretBackend):
    """``openai-api-key`` -> environment variable ``OPENAI_API_KEY``."""

    name = "env"

    @staticmethod
    def env_var_for(secret_name: str) -> str:
        return secret_name.upper().replace("-", "_").replace(".", "_").replace("/", "_")

    def get(self, secret_name: str) -> str | None:
        value = os.environ.get(self.env_var_for(secret_name))
        return value or None


class FileSecretBackend(SecretBackend):
    """Docker / Kubernetes mounted secrets: ``<dir>/<name>`` or ``<dir>/<name>.txt``."""

    name = "file"

    def __init__(self, directory: str):
        self.directory = Path(directory)

    def get(self, secret_name: str) -> str | None:
        for candidate in (self.directory / secret_name, self.directory / f"{secret_name}.txt"):
            if candidate.is_file():
                value = candidate.read_text(encoding="utf-8").strip()
                return value or None
        return None


class AzureKeyVaultBackend(SecretBackend):
    """Azure Key Vault via DefaultAzureCredential (managed identity in Container Apps)."""

    name = "azure_keyvault"

    def __init__(self, vault_url: str | None):
        if not vault_url:
            raise SecretBackendError("secrets.azure_keyvault_url is required for the azure_keyvault backend")
        try:
            from azure.core.exceptions import ResourceNotFoundError
            from azure.identity import DefaultAzureCredential
            from azure.keyvault.secrets import SecretClient
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            raise SecretBackendError("Install the 'azure' extra to use the azure_keyvault backend") from exc
        self._not_found = ResourceNotFoundError
        self._client = SecretClient(vault_url=vault_url, credential=DefaultAzureCredential())

    def get(self, secret_name: str) -> str | None:
        try:
            return self._client.get_secret(secret_name).value or None
        except self._not_found:
            return None


class AwsSecretsManagerBackend(SecretBackend):
    """AWS Secrets Manager; secret id = ``<prefix><name>`` (plain string secrets)."""

    name = "aws_secrets_manager"

    def __init__(self, region: str | None, prefix: str):
        try:
            import boto3
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            raise SecretBackendError("Install the 'aws' extra to use the aws_secrets_manager backend") from exc
        self._client = boto3.client("secretsmanager", region_name=region)
        self._prefix = prefix

    def get(self, secret_name: str) -> str | None:
        try:
            resp = self._client.get_secret_value(SecretId=f"{self._prefix}{secret_name}")
        except self._client.exceptions.ResourceNotFoundException:
            return None
        return resp.get("SecretString") or None


class HashiCorpVaultBackend(SecretBackend):
    """HashiCorp Vault KV v2: every secret name is a key under one path."""

    name = "vault"

    def __init__(self, addr: str | None, mount: str, path: str, token_env: str):
        token = os.environ.get(token_env)
        if not addr or not token:
            raise SecretBackendError(f"vault backend needs secrets.vault_addr and the {token_env} env var")
        self._url = f"{addr.rstrip('/')}/v1/{mount}/data/{path}"
        self._headers = {"X-Vault-Token": token}

    def get(self, secret_name: str) -> str | None:
        resp = httpx.get(self._url, headers=self._headers, timeout=5.0)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        value = resp.json().get("data", {}).get("data", {}).get(secret_name)
        return str(value) if value else None


def build_backend(kind: str, cfg: SecretsSection) -> SecretBackend:
    kind = kind.strip().lower()
    if kind == "env":
        return EnvSecretBackend()
    if kind == "file":
        return FileSecretBackend(cfg.file_dir)
    if kind == "azure_keyvault":
        return AzureKeyVaultBackend(cfg.azure_keyvault_url)
    if kind == "aws_secrets_manager":
        return AwsSecretsManagerBackend(cfg.aws_region, cfg.aws_prefix)
    if kind == "vault":
        return HashiCorpVaultBackend(cfg.vault_addr, cfg.vault_mount, cfg.vault_path, cfg.vault_token_env)
    raise SecretBackendError(f"Unknown secrets backend '{kind}'")


class SecretStore:
    """Ordered chain of backends with a small TTL cache."""

    def __init__(self, backends: list[SecretBackend], cache_ttl_seconds: float = 300):
        self.backends = backends
        self.cache_ttl = cache_ttl_seconds
        self._cache: dict[str, tuple[float, str | None, str | None]] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_config(cls, cfg: SecretsSection) -> SecretStore:
        return cls([build_backend(k, cfg) for k in cfg.backends], cfg.cache_ttl_seconds)

    def _resolve(self, secret_name: str) -> tuple[str | None, str | None]:
        for backend in self.backends:
            try:
                value = backend.get(secret_name)
            except Exception as exc:
                log.warning("secret backend failed", extra={"backend": backend.name, "secret": secret_name,
                                                             "error": type(exc).__name__})
                continue
            if value:
                return value, backend.name
        return None, None

    def get(self, secret_name: str | None) -> str | None:
        if not secret_name:
            return None
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(secret_name)
            if hit and now - hit[0] < self.cache_ttl:
                return hit[1]
        value, source = self._resolve(secret_name)
        with self._lock:
            self._cache[secret_name] = (now, value, source)
        return value

    def source_of(self, secret_name: str) -> str | None:
        """Which backend served a secret (for diagnostics; never the value)."""
        self.get(secret_name)
        hit = self._cache.get(secret_name)
        return hit[2] if hit else None

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
