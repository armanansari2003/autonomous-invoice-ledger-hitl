import json
import logging
from typing import Any
from psycopg.rows import dict_row
from src.db_providers.neon_postgres import neon_session

logger = logging.getLogger(__name__)


def mark_job_pending_hitl(
    thread_id: str,
    extracted_payload: dict[str, Any],
    validation_report: dict[str, Any],
) -> None:
    """Saves Parser & Validator outputs and moves job status to 'PENDING_HITL'."""
    query = """
        UPDATE document_jobs
        SET status = 'PENDING_HITL',
            extracted_payload = %s::jsonb,
            validation_report = %s::jsonb
        WHERE thread_id = %s
          AND status = 'PROCESSING';
    """
    with neon_session() as conn:
        with conn.cursor() as cur:
            cur.execute(
                query,
                (json.dumps(extracted_payload), json.dumps(validation_report), thread_id),
            )
            if cur.rowcount == 0:
                logger.warning(
                    "No PROCESSING job found for thread [%s] when moving to PENDING_HITL.",
                    thread_id,
                )
                raise ValueError(f"Active PROCESSING job not found for thread_id: {thread_id}")

            logger.info("Thread [%s] moved to PENDING_HITL.", thread_id)


def get_pending_hitl_jobs(limit: int = 50) -> list[dict[str, Any]]:
    """Fetches all documents waiting for accountant approval (oldest first)."""
    query = """
        SELECT 
            job_id::text, 
            thread_id, 
            storage_bucket,
            storage_path,
            original_filename, 
            mime_type,
            extracted_payload, 
            validation_report, 
            created_at
        FROM document_jobs
        WHERE status = 'PENDING_HITL'
        ORDER BY created_at ASC
        LIMIT %s;
    """
    with neon_session() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, (limit,))
            return cur.fetchall()


def mark_job_failed(thread_id: str, error_message: str) -> None:
    """Marks a PROCESSING job as FAILED if an unrecoverable agent/parsing error occurs."""
    query = """
        UPDATE document_jobs
        SET status = 'FAILED',
            validation_report = jsonb_build_object('error', %s::text)
        WHERE thread_id = %s
          AND status = 'PROCESSING';
    """
    with neon_session() as conn:
        with conn.cursor() as cur:
            cur.execute(query, (error_message, thread_id))
            logger.error("Thread [%s] marked as FAILED: %s", thread_id, error_message)


def get_job_channel_metadata(thread_id: str) -> dict[str, Any] | None:
    """
    Fetches channel origin metadata (`ingest_source`, `source_metadata`, `original_filename`)
    for a given `thread_id` so post-HITL approval/rejection decisions can notify the sender.
    Returns `None` if no matching job row exists.
    """
    clean_thread_id = (thread_id or "").strip()
    if not clean_thread_id:
        return None

    query = """
        SELECT
            job_id::text,
            thread_id,
            status,
            original_filename,
            ingest_source,
            source_metadata
        FROM document_jobs
        WHERE thread_id = %s
        LIMIT 1;
    """
    with neon_session() as conn:
        with conn.cursor() as cur:
            cur.execute(query, (clean_thread_id,))
            row = cur.fetchone()
            if not row:
                return None

            raw_meta = row[5]
            source_meta = raw_meta if isinstance(raw_meta, dict) else {}

            return {
                "job_id": row[0],
                "thread_id": row[1],
                "status": row[2],
                "original_filename": row[3],
                "ingest_source": row[4] or "API_UPLOAD",
                "source_metadata": source_meta,
            }

def get_job_storage_metadata(thread_id: str) -> dict[str, Any] | None:
    """
    Fetches private storage coordinates (`storage_bucket`, `storage_path`, `mime_type`,
    `original_filename`) for a given `thread_id` to generate temporary signed preview URLs.
    """
    clean_thread_id = (thread_id or "").strip()
    if not clean_thread_id:
        return None

    query = """
        SELECT
            job_id::text,
            thread_id,
            status,
            original_filename,
            mime_type,
            storage_bucket,
            storage_path
        FROM document_jobs
        WHERE thread_id = %s
        LIMIT 1;
    """
    with neon_session() as conn:
        with conn.cursor() as cur:
            cur.execute(query, (clean_thread_id,))
            row = cur.fetchone()
            if not row:
                return None

            return {
                "job_id": row[0],
                "thread_id": row[1],
                "status": row[2],
                "original_filename": row[3],
                "mime_type": row[4] or "application/octet-stream",
                "storage_bucket": row[5],
                "storage_path": row[6],
            }
