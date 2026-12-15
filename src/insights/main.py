import logging
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import anthropic
import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import router
from .config import Settings, get_settings
from .errors import InsightsError
from .github import GitHubClient
from .narrative import AnthropicNarrator, NarrativeService
from .store import Store
from .sync import SyncService

STATIC = Path(__file__).parent / "static"
log = logging.getLogger("insights")


def create_app(settings: Settings | None = None, *, sync: SyncService | None = None,
               narratives: NarrativeService | None = None) -> FastAPI:
    """Builds the app. Tests pass `sync`/`narratives` to replace the network-backed services."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings or get_settings()
        cfg = app.state.settings
        async with httpx.AsyncClient(timeout=cfg.github_timeout_seconds) as http:
            store = Store(cfg.db_path)
            app.state.sync = sync or SyncService(
                store, GitHubClient(cfg.github_token.get_secret_value(), http),
                ttl=timedelta(seconds=cfg.cache_ttl_seconds), max_prs=cfg.max_prs_per_sync,
            )
            narrator = None
            if cfg.anthropic_api_key is not None:
                client = anthropic.AsyncAnthropic(
                    api_key=cfg.anthropic_api_key.get_secret_value(), timeout=cfg.llm_timeout_seconds, max_retries=2
                )
                narrator = AnthropicNarrator(client, cfg.llm_model, cfg.llm_effort, cfg.llm_max_tokens,
                                             cfg.llm_refusal_fallback)
            app.state.narratives = narratives or NarrativeService(store, narrator, cfg.llm_daily_call_limit)
            yield

    app = FastAPI(title="Loop review insights", version="0.1.0", lifespan=lifespan)
    app.include_router(router)

    @app.exception_handler(InsightsError)
    async def insights_error(_: Request, exc: InsightsError) -> JSONResponse:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        return _problem(exc.status, exc.title, exc.detail, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Echo where and what, never the submitted value.
        problems = [{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()]
        return _problem(422, "Invalid parameters", "One or more parameters are invalid.", errors=problems)

    @app.exception_handler(Exception)
    async def unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        log.exception("Unhandled error")
        return _problem(500, "Internal error", "Something went wrong on our side.")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        return response

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _problem(status: int, title: str, detail: str, headers: dict | None = None, **extra) -> JSONResponse:
    body = {"type": "about:blank", "title": title, "status": status, "detail": detail, **extra}
    return JSONResponse(body, status_code=status, headers=headers, media_type="application/problem+json")


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
app = create_app()
