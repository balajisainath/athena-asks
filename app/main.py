"""FastAPI entry point: `uvicorn app.main:app`."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.container import Container
from app.core.config import ROOT_DIR, Settings, load_settings
from app.core.logging import configure_logging

SECURITY_HEADERS = {
    # The UI loads nothing from third parties (no CDNs, fonts, analytics): good for minors' privacy.
    "Content-Security-Policy": ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), interest-cohort=()",
    "X-Frame-Options": "DENY",
}


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or (container.settings if container else load_settings())
    configure_logging(settings.logging.level, settings.logging.json_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        c = container or Container(settings)
        app.state.container = c
        await c.startup()
        yield
        await c.shutdown()

    app = FastAPI(title=f"{settings.app.name} API", version="0.1.0", lifespan=lifespan,
                  docs_url="/docs" if settings.app.expose_debug else None, redoc_url=None)

    if settings.app.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.app.cors_origins,
                           allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type"])

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/docs") or request.url.path.startswith("/openapi"):
            return response
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.include_router(router)
    web_dir = ROOT_DIR / "web"
    if settings.app.serve_ui and web_dir.is_dir():
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="ui")
    return app


app = create_app()
