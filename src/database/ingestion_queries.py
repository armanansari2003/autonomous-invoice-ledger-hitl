from __future__ import annotations

import logging
from typing import Any

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from src.core.exceptions import DatabaseConnectionError
from src.db_providers.neon_postgres import neon_session

logger = logging.getLogger(__name__)

_ACTIVE_JOB_STATUSES = ("PROCESSING", "PENDING_HITL", "VERIFIED")


def _is_valid_bit64(bits: str | None) -> bool:
    """Validates that the string is an exact 64-character binary ('0'/'1') string."""
    return isinstance(bits, str) and len(bits) == 64 and set(bits) <= {"0", "1"}


def _normalize_max_distance(max_distance: int, default: int = 16) -> int:
    try:
        return max(0, int(max_distance))
    except (TypeError, ValueError):
        return default


def check_file_hash_exists(
    file_sha256: str,
    visual_phash_bits: str | None = None,
    max_distance: int = 16,
) -> dict[str, Any] | None:
    """
    GATE 1 (Pre-Upload):
    1. Checks exact SHA-256 match in verified_invoices or active document_jobs.
    2. Checks visual pHash Hamming distance (<= max_distance) in active document_jobs
       to catch cropped/compressed/re-saved duplicate files before Supabase & LLM calls.
    """
    clean_sha = (file_sha256 or "").strip().lower()
    if not clean_sha:
        return None

    exact_query = """
        SELECT
            id::text AS record_id,
            'VERIFIED_LEDGER' AS source,
            invoice_number AS document_ref,
            vendor_name,
            'EXACT_SHA256' AS match_type,
            0 AS distance
        FROM verified_invoices
        WHERE file_sha256 = %s

        UNION ALL

        SELECT
            job_id::text AS record_id,
            status AS source,
            original_filename AS document_ref,
            NULL::text AS vendor_name,
            'EXACT_SHA256' AS match_type,
            0 AS distance
        FROM document_jobs
        WHERE file_sha256 = %s
          AND status = ANY(%s)
        LIMIT 1;
    """

    visual_query = """
        SELECT
            job_id::text AS record_id,
            status AS source,
            original_filename AS document_ref,
            NULL::text AS vendor_name,
            'VISUAL_PHASH' AS match_type,
            bit_count(visual_phash # %s::bit(64)) AS distance
        FROM document_jobs
        WHERE visual_phash IS NOT NULL
          AND status = ANY(%s)
          AND bit_count(visual_phash # %s::bit(64)) <= %s
        ORDER BY distance ASC
        LIMIT 1;
    """

    with neon_session() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            # Step 1: Exact SHA-256 lookup
            cur.execute(exact_query, (clean_sha, clean_sha, list(_ACTIVE_JOB_STATUSES)))
            exact_match = cur.fetchone()
            if exact_match:
                return dict(exact_match)

            # Step 2: Visual pHash similarity lookup (Cropped / Compressed / Resized)
            if _is_valid_bit64(visual_phash_bits):
                safe_distance = _normalize_max_distance(max_distance, default=16)
                cur.execute(
                    visual_query,
                    (
                        visual_phash_bits,
                        list(_ACTIVE_JOB_STATUSES),
                        visual_phash_bits,
                        safe_distance,
                    ),
                )
                visual_match = cur.fetchone()
                if visual_match:
                    return dict(visual_match)

    return None


def create_document_job(
    thread_id: str,
    storage_bucket: str,
    storage_path: str,
    original_filename: str,
    mime_type: str,
    file_sha256: str,
    visual_phash_bits: str | None = None,
    ingest_source: str = "API_UPLOAD",
    source_metadata: dict[str, Any] | None = None,
) -> str:
    """
    Creates a new job in 'PROCESSING' state right after Supabase upload succeeds.
    Stores both file_sha256 and 64-bit visual_phash for future duplicate checks.
    Raises ValueError if a concurrent duplicate upload violates the active hash index.
    """
    clean_sha = (file_sha256 or "").strip().lower()
    if not clean_sha:
        raise ValueError("Cannot create document job without a valid file_sha256.")

    valid_phash = visual_phash_bits if _is_valid_bit64(visual_phash_bits) else None
    clean_source = (ingest_source or "API_UPLOAD").strip().upper()[:30] or "API_UPLOAD"
    clean_meta = source_metadata if isinstance(source_metadata, dict) else {}


    query = """
        INSERT INTO document_jobs (
            thread_id, status, storage_bucket, storage_path,
            original_filename, mime_type, file_sha256, visual_phash,
            ingest_source, source_metadata
        )
        VALUES (%s, 'PROCESSING', %s, %s, %s, %s, %s, %s::bit(64), %s, %s)
        RETURNING job_id::text;
    """
    try:
        with neon_session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    query,
                    (
                        thread_id,
                        storage_bucket,
                        storage_path,
                        original_filename,
                        mime_type,
                        clean_sha,
                        valid_phash,
                        clean_source,
                        Jsonb(clean_meta),
                    ),
                )
                row = cur.fetchone()
                if not row:
                    raise RuntimeError("Failed to create document job: no job_id returned.")

                job_id = row[0]
                logger.info(
                    "Created document_job [%s] for thread [%s] (source=%s).",
                    job_id,
                    thread_id,
                    clean_source,
                )
                return job_id

    except DatabaseConnectionError as exc:
        orig = getattr(exc, "original_error", None)
        if isinstance(orig, UniqueViolation) or getattr(orig, "sqlstate", None) == "23505":
            logger.warning(
                "Concurrent duplicate upload detected for sha256 [%s] on thread [%s].",
                clean_sha,
                thread_id,
            )
            raise ValueError("This file is already being processed or has been verified.") from exc
        raise


