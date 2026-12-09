from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.container import Container
from app.news.drafter import draft_pack
from app.news.providers import NewsProviderError, get_provider
from app.sessions.store import Session

router = APIRouter()


def container(request: Request) -> Container:
    return request.app.state.container


class CreateSession(BaseModel):
    pack_id: str
    model_id: str | None = None
    region: str | None = None


class SendMessage(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


async def load_session(session_id: str, c: Container = Depends(container)) -> Session:
    session = await c.store.get(session_id)
    if session is None:
        raise HTTPException(404, "Session not found or expired. Start a new one.")
    return session


def _public(c: Container, payload: dict) -> dict:
    if not c.settings.app.expose_debug:
        payload.pop("debug", None)
    return payload


@router.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    return {"status": "ok"}


@router.get("/readyz", include_in_schema=False)
async def readyz(response: Response, c: Container = Depends(container)) -> dict:
    mentor_models = [m for m in c.router.chain_for("mentor") if c.registry.availability(m)[0]]
    ready = bool(c.packs) and bool(mentor_models)
    response.status_code = 200 if ready else 503
    return {"ready": ready, "packs": len(c.packs), "mentor_models": mentor_models}


@router.get("/api/meta")
async def meta(c: Container = Depends(container)) -> dict:
    s = c.settings
    return {"app_name": s.app.name, "env": s.app.env, "max_message_chars": s.app.max_message_chars,
            "allow_model_choice": s.llm.allow_client_model_choice, "regions": list(s.guardrails.helplines),
            "default_region": s.guardrails.default_region, "session_ttl_minutes": s.sessions.ttl_minutes,
            "show_details": s.app.expose_debug}


@router.get("/api/models")
async def models(c: Container = Depends(container)) -> list[dict]:
    await c.registry.probe_keyless()
    mentor_chain = c.router.chain_for("mentor")
    return [m for m in c.router.models_status() if m["id"] in mentor_chain]


@router.get("/api/packs")
async def list_packs(c: Container = Depends(container)) -> list[dict]:
    return [{"id": p.id, "title": p.title, "summary": p.summary, "story_date": p.story_date,
             "source_count": len(p.sources)} for p in c.packs.values()]


@router.get("/api/packs/{pack_id}")
async def get_pack(pack_id: str, c: Container = Depends(container)) -> dict:
    pack = c.packs.get(pack_id)
    if pack is None:
        raise HTTPException(404, "Unknown story")
    return pack.student_view()


@router.post("/api/sessions", status_code=201)
async def create_session(body: CreateSession, c: Container = Depends(container)) -> dict:
    if body.pack_id not in c.packs:
        raise HTTPException(404, "Unknown story")
    if body.model_id and body.model_id not in c.settings.llm.models:
        raise HTTPException(400, "Unknown model")
    session, opening = await c.engine.start_session(body.pack_id, body.model_id, body.region)
    return {"session_id": session.id, "region": session.region, "pack": c.packs[body.pack_id].student_view(),
            "opening": _public(c, opening.model_dump())}


@router.post("/api/sessions/{session_id}/messages")
async def send_message(body: SendMessage, session: Session = Depends(load_session),
                       c: Container = Depends(container)) -> dict:
    text = body.text.strip()
    if not text:
        raise HTTPException(422, "Message is empty.")
    if len(text) > c.settings.app.max_message_chars:
        raise HTTPException(422, f"Please keep messages under {c.settings.app.max_message_chars} characters. "
                                 "Short, focused answers work best here.")
    if not session.allow_message(c.settings.app.rate_limit_per_minute):
        raise HTTPException(429, "You're sending messages very quickly. Take a breath and try again in a minute.")
    result = await c.engine.handle_message(session, text)
    payload = _public(c, result.model_dump())
    payload["session_totals"] = session.totals if c.settings.app.expose_debug else None
    return payload


@router.post("/api/sessions/{session_id}/score")
async def score(session: Session = Depends(load_session), c: Container = Depends(container)) -> dict:
    report = await c.engine.score(session)
    payload = report.model_dump()
    if not c.settings.app.expose_debug:
        payload.pop("usage", None)
    return payload


@router.get("/api/sessions/{session_id}")
async def get_session(session: Session = Depends(load_session)) -> dict:
    return {"id": session.id, "pack_id": session.pack_id, "safety_level": session.safety_level,
            "turns": [{"role": t.role, "text": t.text, "category": t.category} for t in session.turns]}


@router.delete("/api/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str, c: Container = Depends(container)) -> Response:
    await c.store.delete(session_id)
    return Response(status_code=204)


# ---- curator tools (admin token required; disabled when no token secret is set) -------------
def require_admin(x_admin_token: str | None = Header(default=None), c: Container = Depends(container)) -> None:
    expected = c.secrets.get(c.settings.app.admin_token_secret)
    if not expected:
        raise HTTPException(404, "Not found")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(401, "Admin token required")


@router.get("/api/admin/news/headlines", dependencies=[Depends(require_admin)])
async def headlines(provider: str = "rss", feed: str = "indianexpress-technology", q: str | None = None,
                    limit: int = 15, c: Container = Depends(container)) -> list[dict]:
    try:
        prov = get_provider(provider, c.settings, c.secrets)
        return [a.to_dict() for a in await prov.headlines(feed=feed, query=q, limit=limit)]
    except NewsProviderError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/admin/news/draft-pack", dependencies=[Depends(require_admin)])
async def draft(topic: str, provider: str = "rss", feed: str = "indianexpress-technology", q: str | None = None,
                c: Container = Depends(container)) -> dict:
    try:
        prov = get_provider(provider, c.settings, c.secrets)
        articles = await prov.headlines(feed=feed, query=q, limit=10)
    except NewsProviderError as exc:
        raise HTTPException(400, str(exc)) from exc
    pack, warnings = draft_pack(articles, topic)
    return {"draft": pack, "warnings": warnings}
