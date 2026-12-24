from __future__ import annotations

import asyncio
import inspect
import logging
import sys
from contextlib import asynccontextmanager
from typing import Any

# Critical for psycopg async pool on Windows
if sys.platform.startswith("win"):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.api.channels_router import router as channels_router
from src.api.hitl_router import router as hitl_router
from src.api.ingest_router import router as ingest_router
from src.api.analytics_router import router as analytics_router
from src.api.schemas import HealthResponse
from src.channels.lifecycle import start_all_channels, stop_all_channels
from src.config import get_db_settings
from src.core.exceptions import DuplicateDocumentError, InfrastructureError
from src.db_providers.neon_postgres import close_neon_pool
from src.mcp_server.mcp_manager import get_mcp_manager
from src.multi_agents.checkpointer import (
    checkpointer_health_check,
    close_graph_checkpointer,
    get_checkpointer,
)

from src.config.langsmith_config import configure_langsmith_tracing
from src.multi_agents.graph import reset_compiled_graph_cache

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)
settings = get_db_settings()
configure_langsmith_tracing()


async def _shutdown_resources() -> None:
    logger.info("Shutting down application resources...")
    try:
        await stop_all_channels()
    except Exception as exc:
        logger.warning("Error stopping ingestion channels: %s", exc)
    reset_compiled_graph_cache()
    try:
        await get_mcp_manager().shutdown()
    except Exception as exc:
        logger.warning("Error shutting down MCP manager: %s", exc)
    try:
        await close_graph_checkpointer()
    except Exception as exc:
        logger.warning("Error closing graph checkpointer: %s", exc)
    try:
        pool_result = close_neon_pool()
        if inspect.isawaitable(pool_result):
            await pool_result
    except Exception as exc:
        logger.warning("Error closing Neon pool: %s", exc)
    logger.info("All database pools, channels, and MCP resources closed cleanly.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    current_settings = get_db_settings()
    logger.info("Starting Autonomous Document & Invoice Engine (env=%s)...", current_settings.app_env)
    try:
        # Warm up Neon LangGraph checkpointer, MCP manager, and enabled ingestion channels
        await get_checkpointer()
        get_mcp_manager()
        await start_all_channels()
        yield
    except Exception:
        logger.exception("Application startup or runtime failed; cleaning up resources.")
        raise
    finally:
        await _shutdown_resources()


app = FastAPI(
    title="Autonomous Data Entry & Document Engine",
    description="Enterprise-grade invoice & receipt ingestion, validation, and HITL ledger system.",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS middleware for frontend / accountant review dashboard
allowed_origins = getattr(settings, "cors_origins", None) or ["*"]
allow_creds = allowed_origins != ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=allow_creds,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "Content-Disposition",
        "X-Export-Batch-Id",
        "X-Export-Record-Count",
        "X-Export-Stamped-Count",
    ],
)


@app.exception_handler(InfrastructureError)
async def infrastructure_exception_handler(request: Request, exc: InfrastructureError) -> JSONResponse:
    """Maps domain and infrastructure errors cleanly to HTTP status codes (400, 409, 502, 503)."""
    default_code = (
        status.HTTP_409_CONFLICT
        if isinstance(exc, DuplicateDocumentError)
        else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    raw_status = getattr(exc, "status_code", default_code)
    http_status = raw_status if isinstance(raw_status, int) and 400 <= raw_status <= 599 else default_code

    message = getattr(exc, "message", None) or str(exc) or "Request failed."
    payload: dict[str, Any] = {"detail": message}
    if isinstance(exc, DuplicateDocumentError) and getattr(exc, "existing_record", None):
        payload["existing_record"] = exc.existing_record
    return JSONResponse(status_code=http_status, content=payload)


@app.get("/health", response_model=HealthResponse, tags=["System"])
async def health_check() -> HealthResponse:
    """System liveness and Neon checkpointer health endpoint."""
    current_settings = get_db_settings()
    try:
        cp_ok = bool(await asyncio.wait_for(checkpointer_health_check(), timeout=2.0))
    except Exception as exc:
        logger.warning("Checkpointer health check failed: %s", exc)
        cp_ok = False
    return HealthResponse(
        status="healthy" if cp_ok else "degraded",
        environment=current_settings.app_env,
        checkpointer_healthy=cp_ok,
    )


app.include_router(ingest_router)
app.include_router(hitl_router)
app.include_router(channels_router)
app.include_router(analytics_router)