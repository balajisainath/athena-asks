"""Builds the object graph once; shared by the API, the CLI and the eval runner."""

from __future__ import annotations

from app.core.config import Settings, load_settings
from app.core.secrets import SecretStore
from app.knowledge.pack import load_packs
from app.llm.registry import ProviderRegistry
from app.llm.router import LLMRouter
from app.mentor.engine import MentorEngine
from app.sessions.store import InMemorySessionStore, RedisSessionStore, SessionStore


def build_store(settings: Settings, secrets: SecretStore) -> SessionStore:
    if settings.sessions.backend == "redis":
        url = secrets.get(settings.sessions.redis_url_secret)
        if not url:
            raise RuntimeError(f"sessions.backend=redis needs the '{settings.sessions.redis_url_secret}' secret")
        return RedisSessionStore(url, settings.sessions.ttl_minutes)
    return InMemorySessionStore(settings.sessions.ttl_minutes)


class Container:
    def __init__(self, settings: Settings | None = None, secrets: SecretStore | None = None):
        self.settings = settings or load_settings()
        self.secrets = secrets or SecretStore.from_config(self.settings.secrets)
        self.registry = ProviderRegistry(self.settings, self.secrets)
        self.router = LLMRouter(self.settings, self.registry)
        self.packs = load_packs(self.settings.resolve_path(self.settings.knowledge.packs_dir))
        self.store = build_store(self.settings, self.secrets)
        self.engine = MentorEngine(self.settings, self.packs, self.router, self.store)

    async def startup(self) -> None:
        await self.registry.probe_keyless()

    async def shutdown(self) -> None:
        await self.registry.aclose()
