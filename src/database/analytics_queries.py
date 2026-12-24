from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from src.db_providers.neon_postgres import neon_session

logger = logging.getLogger(__name__)


def _to_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def get_system_analytics_overview(recent_limit: int = 10) -> dict[str, Any]:
    """
    Aggregates real-time pipeline KPIs, omnichannel breakdown, per-currency verified
    ledger totals, and recent job activity from Neon PostgreSQL.
    """
    safe_limit = max(1, min(int(recent_limit or 10), 50))

    with neon_session() as conn:
        with conn.cursor() as cur:
            # 1. Pipeline Status Counts
            cur.execute(
                """
                SELECT
                    COUNT(*) AS total_jobs,
                    COUNT(*) FILTER (WHERE status = 'VERIFIED') AS verified_count,
                    COUNT(*) FILTER (WHERE status = 'PENDING_HITL') AS pending_hitl_count,
                    COUNT(*) FILTER (WHERE status = 'REJECTED') AS rejected_count,
                    COUNT(*) FILTER (WHERE status = 'FAILED') AS failed_count,
                    COUNT(*) FILTER (WHERE status = 'PROCESSING') AS processing_count
                FROM document_jobs;
                """
            )
            counts_row = cur.fetchone() or (0, 0, 0, 0, 0, 0)
            total_jobs = int(counts_row[0] or 0)
            verified_count = int(counts_row[1] or 0)
            pending_hitl_count = int(counts_row[2] or 0)
            rejected_count = int(counts_row[3] or 0)
            failed_count = int(counts_row[4] or 0)
            processing_count = int(counts_row[5] or 0)

            terminal_jobs = verified_count + rejected_count + failed_count
            auto_verification_rate = (
                round((verified_count / terminal_jobs) * 100.0, 1)
                if terminal_jobs > 0
                else 0.0
            )

            # 2. Omnichannel Source Breakdown
            cur.execute(
                """
                SELECT
                    COALESCE(NULLIF(TRIM(ingest_source), ''), 'API_UPLOAD') AS source,
                    COUNT(*) AS total,
                    COUNT(*) FILTER (WHERE status = 'VERIFIED') AS verified,
                    COUNT(*) FILTER (WHERE status = 'PENDING_HITL') AS pending,
                    COUNT(*) FILTER (WHERE status = 'REJECTED') AS rejected
                FROM document_jobs
                GROUP BY source
                ORDER BY total DESC, source ASC;
                """
            )
            channel_breakdown: list[dict[str, Any]] = []
            for row in cur.fetchall() or []:
                channel_breakdown.append(
                    {
                        "ingest_source": str(row[0]),
                        "total": int(row[1] or 0),
                        "verified": int(row[2] or 0),
                        "pending": int(row[3] or 0),
                        "rejected": int(row[4] or 0),
                    }
                )

            # 3. Currency-Safe Verified Ledger Totals
            currency_totals: list[dict[str, Any]] = []
            try:
                cur.execute(
                    """
                    SELECT
                        COALESCE(NULLIF(UPPER(TRIM(currency)), ''), 'UNKNOWN') AS curr,
                        COUNT(*) AS invoice_count,
                        COALESCE(SUM(total_amount), 0) AS total_amount
                    FROM verified_invoices
                    GROUP BY curr
                    ORDER BY total_amount DESC, curr ASC;
                    """
                )
                for row in cur.fetchall() or []:
                    currency_totals.append(
                        {
                            "currency": str(row[0]),
                            "invoice_count": int(row[1] or 0),
                            "total_amount": round(float(row[2] or 0.0), 2),
                        }
                    )
            except Exception as exc:
                logger.warning("Skipping verified_invoices currency aggregation: %s", exc)
                conn.rollback()

            # 4. Recent Activity Feed
            cur.execute(
                """
                SELECT
                    job_id::text,
                    thread_id,
                    original_filename,
                    status,
                    COALESCE(NULLIF(TRIM(ingest_source), ''), 'API_UPLOAD') AS ingest_source,
                    created_at
                FROM document_jobs
                ORDER BY created_at DESC NULLS LAST, job_id DESC
                LIMIT %s;
                """,
                (safe_limit,),
            )
            recent_jobs: list[dict[str, Any]] = []
            for row in cur.fetchall() or []:
                recent_jobs.append(
                    {
                        "job_id": str(row[0]),
                        "thread_id": str(row[1]),
                        "original_filename": str(row[2] or "document"),
                        "status": str(row[3] or "UNKNOWN"),
                        "ingest_source": str(row[4]),
                        "created_at": _to_iso(row[5]),
                    }
                )

    return {
        "total_jobs": total_jobs,
        "verified_count": verified_count,
        "pending_hitl_count": pending_hitl_count,
        "rejected_count": rejected_count,
        "failed_count": failed_count,
        "processing_count": processing_count,
        "auto_verification_rate": auto_verification_rate,
        "channel_breakdown": channel_breakdown,
        "currency_totals": currency_totals,
        "recent_jobs": recent_jobs,
    }