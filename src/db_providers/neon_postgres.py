from __future__ import annotations

import atexit
import logging
from contextlib import contextmanager
from typing import Any, Generator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from src.config import get_db_settings
from src.core.exceptions import DatabaseConnectionError

logger = logging.getLogger(__name__)
settings = get_db_settings()

_db_pool: ConnectionPool | None = None

_ACTIVE_DUPLICATE_STATUSES = ("PROCESSING", "PENDING_HITL", "VERIFIED")


def _get_timeout_ms() -> int:
    raw_seconds = getattr(settings, "db_command_timeout", 30)
    try:
        seconds = float(raw_seconds)
    except (TypeError, ValueError):
        seconds = 30.0
    if seconds <= 0:
        seconds = 30.0
    return max(100, int(seconds * 1000))


def _is_valid_bit64(bits: str | None) -> bool:
    return isinstance(bits, str) and len(bits) == 64 and set(bits) <= {"0", "1"}


def get_neon_pool() -> ConnectionPool:
    """Fail-safe singleton PostgreSQL Connection Pool for Neon.tech (-pooler)."""
    global _db_pool
    if _db_pool is not None and not getattr(_db_pool, "closed", False):
        return _db_pool

    pool: ConnectionPool | None = None
    try:
        pool_kwargs: dict[str, Any] = {
            "conninfo": settings.neon_database_url.get_secret_value(),
            "min_size": settings.db_pool_min_size,
            "max_size": settings.db_pool_max_size,
            "timeout": 10.0,
            "max_idle": 300,
            "kwargs": {
                "autocommit": False,
                "prepare_threshold": None,  # Mandatory for PgBouncer / Neon pooler
            },
        }
        check_fn = getattr(ConnectionPool, "check_connection", None)
        if callable(check_fn):
            pool_kwargs["check"] = check_fn

        pool = ConnectionPool(**pool_kwargs)
        pool.open(wait=True, timeout=30.0)
        _db_pool = pool
        logger.info("Neon PostgreSQL connection pool initialized successfully.")
        return _db_pool

    except (psycopg.OperationalError, PoolTimeout) as exc:
        if pool is not None:
            try:
                pool.close()
            except Exception:
                pass
        _db_pool = None
        logger.critical("Failed to initialize Neon PostgreSQL pool: %s", type(exc).__name__)
        raise DatabaseConnectionError(
            message="Database service is temporarily unreachable.",
            original_error=exc,
        ) from exc
    except Exception as exc:
        if pool is not None:
            try:
                pool.close()
            except Exception:
                pass
        _db_pool = None
        logger.critical(
            "Unexpected error during Neon pool initialization: %s",
            type(exc).__name__,
            exc_info=True,
        )
        raise DatabaseConnectionError(
            message="PostgreSQL connection pool initialization failed unexpectedly.",
            original_error=exc,
        ) from exc


@contextmanager
def neon_session() -> Generator[psycopg.Connection, None, None]:
    """
    Fail-safe transactional session context manager with automatic commit/rollback.
    Maps low-level psycopg and pool errors to custom DatabaseConnectionError.
    """
    pool = get_neon_pool()
    timeout_ms = _get_timeout_ms()

    try:
        with pool.connection() as conn:
            try:
                conn.execute(f"SET LOCAL statement_timeout = {timeout_ms}")
                yield conn
                conn.commit()
            except Exception as tx_err:
                try:
                    conn.rollback()
                except Exception:
                    pass
                logger.error("Transaction failed and rolled back: %s", type(tx_err).__name__)
                raise
    except PoolTimeout as exc:
        logger.error("Connection pool timeout encountered.")
        raise DatabaseConnectionError(
            message="Database busy: connection pool timeout.",
            original_error=exc,
        ) from exc
    except psycopg.Error as exc:
        logger.error(
            "Database execution error [SQLSTATE %s]: %s",
            getattr(exc, "sqlstate", None),
            str(exc),
        )
        raise DatabaseConnectionError(
            message="A database execution error occurred.",
            original_error=exc,
        ) from exc


def find_duplicate_by_fingerprint(
    file_sha256: str,
    visual_phash_bits: str | None,
    max_distance: int = 16,
) -> dict[str, Any] | None:
    """
    Pre-ingestion duplicate check using:
    1. Exact SHA-256 byte match
    2. PostgreSQL native BIT(64) Hamming distance (<= max_distance) for cropped/compressed images

    Only checks active/verified jobs so FAILED or REJECTED jobs can be retried.
    """
    clean_sha = (file_sha256 or "").strip().lower()
    if not clean_sha:
        return None

    safe_max_distance = max(0, int(max_distance))
    has_valid_phash = _is_valid_bit64(visual_phash_bits)

    with neon_session() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            # 1. Exact SHA-256 match
            cur.execute(
                """
                SELECT
                    job_id::text AS job_id,
                    thread_id,
                    status,
                    original_filename,
                    file_sha256,
                    'EXACT_SHA256' AS match_type,
                    0 AS distance
                FROM document_jobs
                WHERE file_sha256 = %s
                  AND status = ANY(%s)
                LIMIT 1;
                """,
                (clean_sha, list(_ACTIVE_DUPLICATE_STATUSES)),
            )
            exact_match = cur.fetchone()
            if exact_match:
                return dict(exact_match)

            # 2. Visual pHash similarity match (Cropped / Compressed / Resized)
            if has_valid_phash:
                cur.execute(
                    """
                    SELECT
                        job_id::text AS job_id,
                        thread_id,
                        status,
                        original_filename,
                        file_sha256,
                        'VISUAL_PHASH' AS match_type,
                        bit_count(visual_phash # %s::bit(64)) AS distance
                    FROM document_jobs
                    WHERE visual_phash IS NOT NULL
                      AND status = ANY(%s)
                      AND bit_count(visual_phash # %s::bit(64)) <= %s
                    ORDER BY distance ASC
                    LIMIT 1;
                    """,
                    (
                        visual_phash_bits,
                        list(_ACTIVE_DUPLICATE_STATUSES),
                        visual_phash_bits,
                        safe_max_distance,
                    ),
                )
                visual_match = cur.fetchone()
                if visual_match:
                    return dict(visual_match)

    return None


def close_neon_pool() -> None:
    """Gracefully closes all active connections during app shutdown."""
    global _db_pool
    pool = _db_pool
    _db_pool = None
    if pool is not None:
        logger.warning("Closing Neon PostgreSQL connection pool...")
        try:
            pool.close()
            logger.info("Neon PostgreSQL connection pool closed successfully.")
        except Exception as exc:
            logger.error("Error while closing Neon PostgreSQL pool: %s", type(exc).__name__)


atexit.register(close_neon_pool)
