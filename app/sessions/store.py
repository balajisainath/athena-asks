"""Short-lived session state. No accounts, no names, deleted on TTL or on request.

Only PII-redacted student text is stored. The in-memory store suits a
single replica; set ``sessions.backend: redis`` (and the ``redis-url``
secret) when running more than one replica.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from typing import Any, Protocol

from pydantic import BaseModel, Field


class Turn(BaseModel):
    role: str                # "student" | "mentor"
    text: str                # student text is already PII-redacted
    category: str | None = None
    ts: float = Field(default_factory=time.time)
    meta: dict[str, Any] = Field(default_factory=dict)


class Session(BaseModel):
    id: str = Field(default_factory=lambda: secrets.token_urlsafe(16))
    pack_id: str
    model_override: str | None = None
    region: str = "IN"
    created_at: float = Field(default_factory=time.time)
    last_active: float = Field(default_factory=time.time)
    turns: list[Turn] = Field(default_factory=list)
    strikes: int = 0                          # total off-topic / manipulation / unsafe messages
    consecutive_redirects: int = 0            # resets when the student returns to the story
    moves_covered: list[str] = Field(default_factory=list)  # reasoning moves explored so far
    safety_level: str | None = None          # None | concern | crisis (sticky for the session)
    asked_questions: list[str] = Field(default_factory=list)
    message_times: list[float] = Field(default_factory=list)
    totals: dict[str, float] = Field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0,
                                                              "cost_usd": 0.0, "llm_calls": 0})

    def student_turns(self, scorable_only: bool = False) -> list[Turn]:
        turns = [t for t in self.turns if t.role == "student"]
        if scorable_only:
            turns = [t for t in turns if t.category in ("on_topic", "answer_seeking")]
        return turns

    def last_mentor_text(self) -> str | None:
        return next((t.text for t in reversed(self.turns) if t.role == "mentor"), None)

    def allow_message(self, per_minute: int) -> bool:
        now = time.time()
        self.message_times = [t for t in self.message_times if now - t < 60]
        if len(self.message_times) >= per_minute:
            return False
        self.message_times.append(now)
        return True


class SessionStore(Protocol):
    async def get(self, session_id: str) -> Session | None: ...
    async def save(self, session: Session) -> None: ...
    async def delete(self, session_id: str) -> bool: ...


class InMemorySessionStore:
    def __init__(self, ttl_minutes: int):
        self.ttl = ttl_minutes * 60
        self._data: dict[str, Session] = {}
        self._lock = asyncio.Lock()

    def _expired(self, s: Session) -> bool:
        return time.time() - s.last_active > self.ttl

    async def get(self, session_id: str) -> Session | None:
        async with self._lock:
            s = self._data.get(session_id)
            if s and self._expired(s):
                del self._data[session_id]
                return None
            return s.model_copy(deep=True) if s else None

    async def save(self, session: Session) -> None:
        session.last_active = time.time()
        async with self._lock:
            self._data[session.id] = session.model_copy(deep=True)
            for sid in [k for k, v in self._data.items() if self._expired(v)]:
                del self._data[sid]

    async def delete(self, session_id: str) -> bool:
        async with self._lock:
            return self._data.pop(session_id, None) is not None


class RedisSessionStore:
    def __init__(self, url: str, ttl_minutes: int):
        try:
            import redis.asyncio as redis
        except ImportError as exc:  # pragma: no cover - optional extra
            raise RuntimeError("Install the 'redis' extra to use sessions.backend=redis") from exc
        self._r = redis.from_url(url, decode_responses=True)
        self.ttl = ttl_minutes * 60

    async def get(self, session_id: str) -> Session | None:
        raw = await self._r.get(f"nm:session:{session_id}")
        return Session.model_validate_json(raw) if raw else None

    async def save(self, session: Session) -> None:
        session.last_active = time.time()
        await self._r.set(f"nm:session:{session.id}", session.model_dump_json(), ex=self.ttl)

    async def delete(self, session_id: str) -> bool:
        return bool(await self._r.delete(f"nm:session:{session_id}"))
