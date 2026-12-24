import json
import logging
from decimal import Decimal
from typing import Any
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from src.core.exceptions import DatabaseConnectionError
from src.db_providers.neon_postgres import neon_session

logger = logging.getLogger(__name__)


def _to_decimal(value: Any, default: str = "0.00") -> Decimal:
    """Safely converts numeric/string values to Decimal, handling None cleanly."""
    if value is None or value == "":
        return Decimal(default)
    return Decimal(str(value))


def check_business_duplicate(vendor_name: str, invoice_number: str) -> dict[str, Any] | None:
    """
    MCP TOOL BACKEND (Gate 2): Case-insensitive check to detect if the same
    vendor + invoice_number already exists in the verified_invoices ledger.
    """
    query = """
        SELECT 
            id::text AS invoice_id, 
            vendor_name, 
            invoice_number,
            total_amount::float AS total_amount, 
            invoice_date::text AS invoice_date, 
            approved_by
        FROM verified_invoices
        WHERE LOWER(TRIM(vendor_name)) = LOWER(TRIM(%s))
          AND LOWER(TRIM(invoice_number)) = LOWER(TRIM(%s))
        LIMIT 1;
    """
    with neon_session() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, (vendor_name, invoice_number))
            return cur.fetchone()


def commit_verified_invoice(
    thread_id: str,
    approved_by: str,
    final_data: dict[str, Any],
) -> str:
    """
    MCP TOOL BACKEND (Final Atomic Commit):
    1. Locks the PENDING_HITL job row (FOR UPDATE) to prevent double-approval races.
    2. Inserts verified data into 'verified_invoices'.
    3. Marks 'document_jobs' status as 'VERIFIED'.
    Returns the newly created verified_invoices UUID.
    """
    lock_job_sql = """
        SELECT job_id, storage_bucket, storage_path, original_filename,
               mime_type, file_sha256, extracted_payload
        FROM document_jobs
        WHERE thread_id = %s AND status = 'PENDING_HITL'
        FOR UPDATE;
    """

    insert_ledger_sql = """
        INSERT INTO verified_invoices (
            job_id, document_type, invoice_number, vendor_name, vendor_tax_id,
            invoice_date, due_date, currency, subtotal, discount_amount,
            tax_amount, total_amount, storage_bucket, storage_path,
            original_filename, mime_type, file_sha256, approved_by,
            thread_id, line_items, raw_extracted_payload
        )
        VALUES (
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s::jsonb, %s::jsonb
        )
        RETURNING id::text;
    """

    update_job_sql = """
        UPDATE document_jobs
        SET status = 'VERIFIED',
            reviewed_by = %s
        WHERE job_id = %s;
    """

    try:
        with neon_session() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(lock_job_sql, (thread_id,))
                job = cur.fetchone()
                if not job:
                    raise ValueError(f"No PENDING_HITL job found for thread_id '{thread_id}'.")

                raw_payload_json = (
                    json.dumps(job["extracted_payload"])
                    if job["extracted_payload"] is not None
                    else "{}"
                )

                cur.execute(
                    insert_ledger_sql,
                    (
                        job["job_id"],
                        final_data.get("document_type") or "INVOICE",
                        final_data["invoice_number"],
                        final_data["vendor_name"],
                        final_data.get("vendor_tax_id"),
                        final_data["invoice_date"],
                        final_data.get("due_date"),
                        final_data.get("currency") or "USD",
                        _to_decimal(final_data.get("subtotal")),
                        _to_decimal(final_data.get("discount_amount")),
                        _to_decimal(final_data.get("tax_amount")),
                        _to_decimal(final_data.get("total_amount")),
                        job["storage_bucket"],
                        job["storage_path"],
                        job["original_filename"],
                        job["mime_type"],
                        job["file_sha256"],
                        approved_by,
                        thread_id,
                        json.dumps(final_data.get("line_items") or []),
                        raw_payload_json,
                    ),
                )
                inserted_row = cur.fetchone()
                if not inserted_row:
                    raise RuntimeError("Failed to insert verified invoice: no id returned.")
                verified_id = inserted_row["id"]

                cur.execute(update_job_sql, (approved_by, job["job_id"]))
                logger.info(
                    "Committed verified_invoice [%s] for thread [%s].",
                    verified_id,
                    thread_id,
                )
                return verified_id

    except DatabaseConnectionError as exc:
        if isinstance(exc.original_error, UniqueViolation):
            logger.warning(
                "Duplicate invoice or file hash conflict on commit for thread [%s].",
                thread_id,
            )
            raise ValueError(
                "This invoice (same vendor and invoice number, or identical file) already exists in the verified ledger."
            ) from exc
        raise


def reject_document_job(thread_id: str, reviewed_by: str, reason: str) -> None:
    """
    MCP TOOL BACKEND (Rejection): Marks a PENDING_HITL job as REJECTED
    without touching the verified_invoices ledger.
    """
    query = """
        UPDATE document_jobs
        SET status = 'REJECTED',
            reviewed_by = %s,
            rejection_reason = %s
        WHERE thread_id = %s
          AND status = 'PENDING_HITL';
    """
    with neon_session() as conn:
        with conn.cursor() as cur:
            cur.execute(query, (reviewed_by, reason, thread_id))
            if cur.rowcount == 0:
                raise ValueError(f"No PENDING_HITL job found to reject for thread_id '{thread_id}'.")
            logger.info("Thread [%s] marked as REJECTED by [%s].", thread_id, reviewed_by)
