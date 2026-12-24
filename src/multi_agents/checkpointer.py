from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg_pool import AsyncConnectionPool

from src.config import get_db_settings

logger = logging.getLogger(__name__)
settings = get_db_settings()

_pool: AsyncConnectionPool | None = None
_checkpointer: AsyncPostgresSaver | None = None
_lock: asyncio.Lock | None = None


def _get_lock() -> asyncio.Lock:
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


def _build_direct_conninfo() -> str:
    """Reads `neon_direct_url` from `get_db_settings()` and ensures SSL mode is set."""
    raw_uri = settings.neon_direct_url.get_secret_value().strip()
    if not raw_uri:
        raise RuntimeError("NEON_DIRECT_URL is missing in database settings.")

    if raw_uri.startswith("postgresql+asyncpg://"):
        raw_uri = raw_uri.replace("postgresql+asyncpg://", "postgresql://", 1)
    elif raw_uri.startswith("postgres://"):
        raw_uri = raw_uri.replace("postgres://", "postgresql://", 1)

    parsed = urlparse(raw_uri)
    if not parsed.hostname:
        raise ValueError("Invalid NEON_DIRECT_URL format: hostname is missing.")

    query_params = parse_qs(parsed.query)
    if "sslmode" not in query_params:
        query_params["sslmode"] = ["require"]

    clean_query = urlencode(query_params, doseq=True)
    return urlunparse(parsed._replace(query=clean_query))


async def get_checkpointer(
    custom_checkpointer: Optional[BaseCheckpointSaver] = None,
) -> BaseCheckpointSaver:
    """Returns a concurrency-safe singleton Neon PostgreSQL AsyncPostgresSaver."""
    global _pool, _checkpointer

    if custom_checkpointer is not None:
        return custom_checkpointer

    if _checkpointer is not None and _pool is not None and not _pool.closed:
        return _checkpointer

    async with _get_lock():
        if _checkpointer is not None and _pool is not None and not _pool.closed:
            return _checkpointer

        conninfo = _build_direct_conninfo()
        min_size = int(getattr(settings, "db_pool_min_size", 2))
        max_size = int(getattr(settings, "db_pool_max_size", 15))
        cmd_timeout = float(getattr(settings, "db_command_timeout", 30))

        logger.info(
            "Initializing Neon Direct AsyncConnectionPool for LangGraph (min=%s, max=%s)...",
            min_size,
            max_size,
        )

        pool = AsyncConnectionPool(
            conninfo=conninfo,
            min_size=1,
            max_size=max_size,
            max_idle=60.0,
            max_lifetime=600.0,
            reconnect_timeout=15.0,
            check=AsyncConnectionPool.check_connection,
            kwargs={"autocommit": True, "prepare_threshold": None},
            open=False,
        )

        try:
            await pool.open(timeout=cmd_timeout)
            _pool = pool
            _checkpointer = AsyncPostgresSaver(pool)
            logger.info("Neon LangGraph AsyncPostgresSaver initialized successfully.")
            return _checkpointer

        except Exception as exc:
            logger.exception("Failed to initialize Neon LangGraph checkpointer.")
            try:
                if not pool.closed:
                    await pool.close(timeout=5.0)
            except Exception:
                pass
            _pool = None
            _checkpointer = None
            raise RuntimeError(f"Failed to initialize Neon checkpointer: {exc}") from exc


async def checkpointer_health_check() -> bool:
    """Lightweight DB connectivity ping for FastAPI /health endpoint."""
    if _pool is None or _pool.closed:
        return False

    try:
        async with _pool.connection(timeout=5.0) as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT 1;")
                row = await cur.fetchone()
                return bool(row)
    except Exception as exc:
        logger.warning("Checkpointer health check failed: %s", exc)
        return False


async def close_graph_checkpointer() -> None:
    """Gracefully closes the Neon connection pool on FastAPI shutdown."""
    global _pool, _checkpointer

    async with _get_lock():
        if _pool is not None:
            logger.info("Closing Neon LangGraph AsyncConnectionPool...")
            try:
                if not _pool.closed:
                    await _pool.close(timeout=10.0)
            except Exception as exc:
                logger.error("Error closing checkpointer pool: %s", exc)
            finally:
                _pool = None
                _checkpointer = None
                logger.info("Neon LangGraph checkpointer pool closed cleanly.")


@asynccontextmanager
async def lifespan_checkpointer() -> AsyncIterator[BaseCheckpointSaver]:
    """FastAPI lifespan context manager for warm startup and clean shutdown."""
    saver = await get_checkpointer()
    try:
        yield saver
    finally:
        await close_graph_checkpointer()