from __future__ import annotations

import json
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from src.db_providers.neon_postgres import neon_session

logger = logging.getLogger(__name__)


def _to_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    cleaned = str(value).strip()
    return cleaned or None


def _to_float(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, Decimal):
        return round(float(value), 2)
    try:
        parsed = float(value)
        return round(parsed, 2) if parsed == parsed else 0.0
    except (TypeError, ValueError):
        return 0.0


def _normalize_line_items(raw: Any) -> list[dict[str, Any]]:
    items: list[Any] = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            decoded = json.loads(raw)
            if isinstance(decoded, list):
                items = decoded
        except json.JSONDecodeError:
            logger.warning("Failed decoding line_items JSON during export.")
            return []

    normalized: list[dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        desc = str(entry.get("description") or entry.get("name") or "").strip()
        qty = _to_float(entry.get("quantity", 0.0))
        unit_price = _to_float(entry.get("unit_price", 0.0))
        raw_amount = entry.get("amount")
        if raw_amount is None or str(raw_amount).strip() == "":
            amount = round(qty * unit_price, 2)
        else:
            amount = _to_float(raw_amount)

        normalized.append(
            {
                "description": desc,
                "quantity": qty,
                "unit_price": unit_price,
                "amount": amount,
            }
        )
    return normalized


def fetch_verified_invoices_for_export(
    *,
    currency: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    only_unexported: bool = False,
    limit: int = 5000,
) -> list[dict[str, Any]]:
    """
    Fetches verified financial ledger records joined with `document_jobs` channel metadata
    for CSV, Excel, and Tally XML export, supporting idempotent `only_unexported` filtering.
    """
    safe_limit = max(1, min(int(limit or 5000), 10000))
    conditions: list[str] = []
    params: list[Any] = []

    if only_unexported:
        conditions.append("vi.exported_at IS NULL")

    clean_currency = (currency or "").strip().upper()
    if clean_currency:
        conditions.append("UPPER(TRIM(COALESCE(vi.currency, ''))) = %s")
        params.append(clean_currency)

    if date_from is not None:
        conditions.append("COALESCE(vi.invoice_date, vi.created_at::date) >= %s")
        params.append(date_from)

    if date_to is not None:
        conditions.append("COALESCE(vi.invoice_date, vi.created_at::date) <= %s")
        params.append(date_to)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    inner_query = f"""
        SELECT DISTINCT ON (vi.id)
            vi.id::text AS ledger_id,
            vi.job_id::text AS job_id,
            vi.thread_id,
            vi.document_type,
            vi.invoice_number,
            vi.vendor_name,
            vi.vendor_tax_id,
            vi.invoice_date,
            vi.due_date,
            NULLIF(UPPER(TRIM(COALESCE(vi.currency, ''))), '') AS currency,
            vi.subtotal,
            vi.discount_amount,
            vi.tax_amount,
            vi.total_amount,
            vi.approved_by,
            vi.original_filename,
            COALESCE(NULLIF(TRIM(dj.ingest_source), ''), 'API_UPLOAD') AS ingest_source,
            vi.line_items,
            vi.created_at,
            vi.exported_at,
            vi.export_batch_id,
            COALESCE(vi.invoice_date, vi.created_at::date) AS sort_date
        FROM verified_invoices vi
        LEFT JOIN document_jobs dj ON dj.job_id = vi.job_id
        {where_clause}
        ORDER BY vi.id, sort_date DESC, vi.created_at DESC
    """

    outer_query = f"""
        SELECT
            ledger_id,
            job_id,
            thread_id,
            document_type,
            invoice_number,
            vendor_name,
            vendor_tax_id,
            invoice_date,
            due_date,
            currency,
            subtotal,
            discount_amount,
            tax_amount,
            total_amount,
            approved_by,
            original_filename,
            ingest_source,
            line_items,
            created_at,
            exported_at,
            export_batch_id
        FROM ({inner_query}) AS deduped_invoices
        ORDER BY sort_date DESC, created_at DESC
        LIMIT %s;
    """
    params.append(safe_limit)

    records: list[dict[str, Any]] = []
    with neon_session() as conn:
        with conn.cursor() as cur:
            cur.execute(outer_query, tuple(params))
            for row in cur.fetchall() or []:
                records.append(
                    {
                        "ledger_id": str(row[0]),
                        "job_id": str(row[1]),
                        "thread_id": str(row[2] or ""),
                        "document_type": str(row[3] or "INVOICE").strip().upper(),
                        "invoice_number": str(row[4] or "").strip(),
                        "vendor_name": str(row[5] or "").strip(),
                        "vendor_tax_id": str(row[6]).strip() if row[6] else None,
                        "invoice_date": _to_iso(row[7]),
                        "due_date": _to_iso(row[8]),
                        "currency": str(row[9]).strip().upper() if row[9] else "",
                        "subtotal": _to_float(row[10]),
                        "discount_amount": _to_float(row[11]),
                        "tax_amount": _to_float(row[12]),
                        "total_amount": _to_float(row[13]),
                        "approved_by": str(row[14] or "").strip(),
                        "original_filename": str(row[15] or "").strip(),
                        "ingest_source": str(row[16] or "API_UPLOAD").strip().upper(),
                        "line_items": _normalize_line_items(row[17]),
                        "verified_at": _to_iso(row[18]),
                        "exported_at": _to_iso(row[19]),
                        "export_batch_id": str(row[20]).strip() if row[20] else None,
                    }
                )

    return records


def mark_invoices_exported(
    ledger_ids: list[str],
    export_batch_id: str,
    *,
    chunk_size: int = 500,
) -> int:
    """
    Idempotently stamps `exported_at = NOW()` and `export_batch_id` on newly exported
    invoices (`WHERE exported_at IS NULL`) so original export audit trails are never overwritten.
    """
    clean_batch = (export_batch_id or "").strip()
    if not clean_batch or not ledger_ids:
        return 0

    deduped_ids = list(
        dict.fromkeys(str(lid).strip() for lid in ledger_ids if lid and str(lid).strip())
    )
    if not deduped_ids:
        return 0

    safe_chunk = max(1, min(int(chunk_size or 500), 2000))
    query = """
        UPDATE verified_invoices
        SET exported_at = COALESCE(exported_at, NOW()),
            export_batch_id = COALESCE(export_batch_id, %s)
        WHERE id::text = ANY(%s)
          AND exported_at IS NULL;
    """

    total_updated = 0
    with neon_session() as conn:
        with conn.cursor() as cur:
            for idx in range(0, len(deduped_ids), safe_chunk):
                batch_ids = deduped_ids[idx : idx + safe_chunk]
                cur.execute(query, (clean_batch, batch_ids))
                total_updated += int(cur.rowcount or 0)
        conn.commit()

    return total_updated