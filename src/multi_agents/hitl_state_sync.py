from __future__ import annotations

import asyncio
import logging
from typing import Any

from src.core.exceptions import DatabaseConnectionError
from src.database.hitl_queries import (
    get_pending_hitl_jobs,
    mark_job_failed,
    mark_job_pending_hitl,
)

logger = logging.getLogger(__name__)


def _require_non_empty(value: str | None, field_name: str) -> str:
    if not value or not value.strip():
        raise ValueError(f"`{field_name}` is required and cannot be empty.")
    return value.strip()


async def move_job_to_pending_hitl(
    thread_id: str,
    extracted_payload: dict[str, Any],
    validation_report: dict[str, Any],
    current_job_status: str | None = None,
) -> dict[str, Any]:
    """
    Idempotently transitions a job to 'PENDING_HITL' using `mark_job_pending_hitl`.

    Safe across LangGraph `interrupt()` pause/resume cycles: if the job is already
    in 'PENDING_HITL' (or `mark_job_pending_hitl` raises `ValueError` because no
    active 'PROCESSING' row remains), it logs and returns idempotently instead of
    crashing graph resumption.
    """
    clean_thread_id = _require_non_empty(thread_id, "thread_id")

    if current_job_status == "PENDING_HITL":
        logger.info(
            "Thread [%s] already in PENDING_HITL; skipping duplicate transition.",
            clean_thread_id,
        )
        return {
            "thread_id": clean_thread_id,
            "status": "PENDING_HITL",
            "idempotent_skip": True,
        }

    try:
        await asyncio.to_thread(
            mark_job_pending_hitl,
            clean_thread_id,
            extracted_payload,
            validation_report,
        )
        return {
            "thread_id": clean_thread_id,
            "status": "PENDING_HITL",
            "idempotent_skip": False,
        }
    except ValueError as exc:
        logger.warning(
            "Idempotent guard triggered for thread [%s] during PENDING_HITL transition: %s",
            clean_thread_id,
            str(exc),
        )
        return {
            "thread_id": clean_thread_id,
            "status": "PENDING_HITL",
            "idempotent_skip": True,
            "detail": str(exc),
        }
    except DatabaseConnectionError:
        logger.error(
            "Database error while moving thread [%s] to PENDING_HITL.",
            clean_thread_id,
        )
        raise


async def fetch_pending_hitl_queue(limit: int = 50) -> list[dict[str, Any]]:
    """Async wrapper around `get_pending_hitl_jobs` for HITL queue/UI callers."""
    if limit <= 0:
        raise ValueError("`limit` must be greater than 0.")
    try:
        return await asyncio.to_thread(get_pending_hitl_jobs, limit)
    except DatabaseConnectionError:
        logger.error("Database error while fetching pending HITL queue (limit=%s).", limit)
        raise


async def fail_processing_job(thread_id: str, error_message: str) -> dict[str, Any]:
    """Async wrapper around `mark_job_failed` for unrecoverable agent/parsing errors."""
    clean_thread_id = _require_non_empty(thread_id, "thread_id")
    clean_error = (
        error_message.strip()
        if error_message and error_message.strip()
        else "Unrecoverable processing error."
    )
    try:
        await asyncio.to_thread(mark_job_failed, clean_thread_id, clean_error)
        return {
            "thread_id": clean_thread_id,
            "status": "FAILED",
            "error": clean_error,
        }
    except DatabaseConnectionError:
        logger.error(
            "Database error while marking thread [%s] as FAILED.",
            clean_thread_id,
        )
        raise