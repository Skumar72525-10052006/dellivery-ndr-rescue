"""FastAPI composition root for Dellivery NDR Rescue (modular monolith)."""
from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncEngine

from ndr_rescue.adapters.crypto import FieldCipher
from ndr_rescue.adapters.db import check_db_ready, create_db_engine, create_session_factory
from ndr_rescue.adapters.logging import RedactedJsonLogger
from ndr_rescue.adapters.postgres_repos import PostgresPollerRepo, PostgresWorkflowRepo
from ndr_rescue.adapters.rate_limiter import InMemoryKeyRateLimiter
from ndr_rescue.adapters.tms_client import HttpTmsClient
from ndr_rescue.api import chat_router, eval_router, internal_router, ops_router
from ndr_rescue.application.orchestrator import ConversationOrchestrator
from ndr_rescue.application.ports import ClockPort, TmsGatewayPort
from ndr_rescue.config.brand_loader import load_brand_configs
from ndr_rescue.config.settings import Settings
from ndr_rescue.domain.clock import SystemIstClock
from ndr_rescue.domain.errors import AppError

logger = RedactedJsonLogger("ndr_rescue.api")


def _request_id_of(request: Request) -> str:
    rid = getattr(request.state, "request_id", None)
    return str(rid) if rid else uuid4().hex


def _error_response(
    *,
    code: str,
    message: str,
    status_code: int,
    request_id: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id,
        },
        headers={"X-Request-Id": request_id},
    )


def _build_cipher(settings: Settings) -> FieldCipher:
    if settings.field_encryption_keys.strip() and settings.phone_hash_pepper.strip():
        return FieldCipher.from_csv_env(
            settings.field_encryption_keys,
            settings.phone_hash_pepper,
        )
    # Dev/test ephemeral fallback (production fails fast in Settings validator!).
    ephemeral_key = Fernet.generate_key().decode("ascii")
    return FieldCipher([ephemeral_key], "dev_only_ephemeral_pepper_16b")


def create_app(
    *,
    settings: Settings | None = None,
    engine: AsyncEngine | None = None,
    tms: TmsGatewayPort | None = None,
    clock: ClockPort | None = None,
    cipher: FieldCipher | None = None,
    static_dir: Path | None = None,
) -> FastAPI:
    """Create and wire the FastAPI application (supports full DI for tests)."""
    cfg = settings or Settings()
    owns_engine = engine is None
    owns_tms = tms is None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db_engine = engine or create_db_engine(
            cfg.database_url,
            pool_mode=cfg.database_pool_mode,
        )
        session_factory = create_session_factory(db_engine)
        field_cipher = cipher or _build_cipher(cfg)
        limiter = InMemoryKeyRateLimiter(
            total_rpm=cfg.tms_key_rpm_limit,
            poll_rpm=cfg.tms_poll_rpm_limit,
        )
        tms_client: TmsGatewayPort = tms or HttpTmsClient(
            cfg.tms_base_url,
            rate_limiter=limiter,
            timeout_seconds=cfg.tms_timeout_seconds,
        )
        clk: ClockPort = clock or SystemIstClock()
        brands = load_brand_configs()
        repo = PostgresWorkflowRepo(session_factory, field_cipher)
        poller_repo = PostgresPollerRepo(session_factory, field_cipher)

        app.state.settings = cfg
        app.state.engine = db_engine
        app.state.repo = repo
        app.state.poller_repo = poller_repo
        app.state.tms = tms_client
        app.state.clock = clk
        app.state.orchestrator = ConversationOrchestrator(
            repo=repo,
            tms=tms_client,
            clock=clk,
            brands=brands,
            turn_budget_seconds=cfg.tms_turn_budget_seconds,
        )
        try:
            yield
        finally:
            if owns_tms and isinstance(tms_client, HttpTmsClient):
                await tms_client.aclose()
            if owns_engine:
                await db_engine.dispose()

    app = FastAPI(
        title="Dellivery NDR Rescue API",
        version="0.1.0",
        lifespan=lifespan,
    )

    # Explicit CORS allowlist (never '*' with credentials).
    if cfg.cors_origins_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origins_list,
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-Id"],
        )

    @app.middleware("http")
    async def security_headers_and_request_id(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = request.headers.get("X-Request-Id") or f"req_{uuid4().hex[:16]}"
        request.state.request_id = req_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'"
        )
        if cfg.app_env == "production" or request.headers.get("x-forwarded-proto") == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.url.path.startswith(("/api/ops", "/api/chat")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        rid = _request_id_of(request)
        logger.warning(
            "app_error",
            request_id=rid,
            error_code=exc.code,
            status_code=exc.http_status,
        )
        return _error_response(
            code=exc.code,
            message=exc.message,
            status_code=exc.http_status,
            request_id=rid,
            details=exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        """Strip raw 'input' values from FastAPI 422 errors so PII never echoes back!"""
        rid = _request_id_of(request)
        safe_errors = [
            {
                "loc": list(err.get("loc", ())),
                "msg": str(err.get("msg", "Invalid value")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        return _error_response(
            code="invalid_request",
            message="Request validation failed.",
            status_code=422,
            request_id=rid,
            details={"errors": safe_errors},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        rid = _request_id_of(request)
        logger.error(
            "unhandled_exception",
            request_id=rid,
            error_code=type(exc).__name__,
            status_code=500,
        )
        return _error_response(
            code="internal_error",
            message="An internal error occurred.",
            status_code=500,
            request_id=rid,
        )

    @app.api_route("/health/live", methods=["GET", "HEAD"], tags=["health"])
    async def health_live() -> dict[str, str]:
        return {"status": "ok"}

    @app.api_route("/health/ready", methods=["GET", "HEAD"], tags=["health"])
    @app.api_route("/health", methods=["GET", "HEAD"], tags=["health"])
    async def health_ready(request: Request) -> JSONResponse:
        ok = await check_db_ready(request.app.state.engine)
        if ok:
            return JSONResponse(status_code=200, content={"status": "ok"})
        return JSONResponse(status_code=503, content={"status": "degraded"})

    app.include_router(eval_router.router)
    app.include_router(ops_router.router)
    app.include_router(chat_router.router)
    app.include_router(internal_router.router)
    # Note: POST /webhooks/tms is intentionally UNMOUNTED in V1 (unverified upstream signature).

    # Optional single-container SPA static mount (zero CORS hassle on Koyeb/Render!).
    _pkg_dist = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    _cwd_dist = Path.cwd() / "frontend" / "dist"
    dist_path = static_dir or (_pkg_dist if _pkg_dist.is_dir() else _cwd_dist)
    if dist_path.is_dir() and (dist_path / "index.html").is_file():
        dist_resolved = dist_path.resolve()
        assets = dist_resolved / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str) -> Response:
            if full_path.startswith(("api/", "internal/", "health")):
                return JSONResponse(status_code=404, content={"code": "not_found"})
            candidate = (dist_resolved / full_path).resolve()
            if full_path and candidate.is_file() and dist_resolved in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(
                dist_resolved / "index.html",
                headers={"Cache-Control": "no-cache"},
            )

    return app


app = create_app()
