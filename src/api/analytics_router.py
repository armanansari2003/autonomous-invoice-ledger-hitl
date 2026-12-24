from __future__ import annotations

import asyncio
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from pydantic import ValidationError

from src.api.schemas import AnalyticsOverviewResponse, ErrorResponse, LedgerExportQueryParams
from src.database.analytics_queries import get_system_analytics_overview
from src.database.export_queries import fetch_verified_invoices_for_export, mark_invoices_exported
from src.services.ledger_export_service import generate_export_batch_id, generate_ledger_export


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/analytics", tags=["Analytics & KPIs"])


def parse_export_query_params(request: Request) -> LedgerExportQueryParams:
    try:
        params = LedgerExportQueryParams(**dict(request.query_params))
    except ValidationError as exc:
        errors = exc.errors(include_url=False)
        message = errors[0].get("msg", "Invalid export query parameters.") if errors else "Invalid export query parameters."
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=message,
        ) from exc

    if params.date_from and params.date_to and params.date_from > params.date_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="date_from cannot be after date_to",
        )
    return params



@router.get(
    "/overview",
    response_model=AnalyticsOverviewResponse,
    responses={
        503: {
            "model": ErrorResponse,
            "description": "Neon PostgreSQL database or analytics query unavailable",
        }
    },
    summary="Fetch Live Pipeline KPIs, Omnichannel Breakdown & Ledger Totals",
)
async def analytics_overview_endpoint(
    recent_limit: int = Query(
        default=10,
        ge=1,
        le=50,
        description="Number of recent document jobs to include in the activity feed",
    ),
) -> AnalyticsOverviewResponse:
    """Returns real-time dashboard KPIs aggregated from Neon PostgreSQL."""
    try:
        data = await asyncio.to_thread(get_system_analytics_overview, recent_limit)
    except Exception as exc:
        logger.warning("Failed to fetch analytics overview: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Analytics service is temporarily unavailable.",
        ) from exc

    try:
        return AnalyticsOverviewResponse(**(data or {}))
    except ValidationError as exc:
        logger.exception("Invalid analytics payload shape returned by query layer: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Analytics data formatting error.",
        ) from exc


@router.get(
    "/export",
    responses={
        404: {"model": ErrorResponse, "description": "No verified invoices found"},
        422: {"model": ErrorResponse, "description": "Invalid export query parameters"},
        503: {"model": ErrorResponse, "description": "Database temporarily unavailable"},
    },
    summary="Export Verified Ledger as CSV, Excel (.xlsx), or Tally Prime XML",
)
async def export_verified_ledger_endpoint(
    params: LedgerExportQueryParams = Depends(parse_export_query_params),
) -> Response:
    """Streams verified invoices as a downloadable CSV, Excel, or Tally Prime XML file."""
    try:
        records = await asyncio.to_thread(
            fetch_verified_invoices_for_export,
            currency=params.currency,
            date_from=params.date_from,
            date_to=params.date_to,
            only_unexported=params.only_unexported,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Failed fetching verified invoices for export: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ledger export database query is temporarily unavailable.",
        ) from exc

    if not records:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No verified invoices found matching the export criteria.",
        )

    export_batch_id = generate_export_batch_id()
    try:
        file_bytes, media_type, filename = await asyncio.to_thread(
            generate_ledger_export,
            records=records,
            export_format=params.format,
            export_batch_id=export_batch_id,
            purchase_ledger=params.purchase_ledger,
            tax_ledger=params.tax_ledger,
            discount_ledger=params.discount_ledger,
            company_name=params.company_name,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    stamped_count = 0
    if params.mark_as_exported:
        ledger_ids = [str(rec["ledger_id"]) for rec in records if rec.get("ledger_id")]
        try:
            stamped_count = int(
                await asyncio.to_thread(mark_invoices_exported, ledger_ids, export_batch_id)
                or 0
            )
        except Exception as exc:
            logger.warning(
                "Export generated (batch=%s) but failed stamping exported_at: %s",
                export_batch_id,
                exc,
            )

    safe_filename = (
        os.path.basename(filename)
        .replace('"', "")
        .replace("\r", "")
        .replace("\n", "")
    )

    return Response(
        content=file_bytes,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_filename}"',
            "X-Export-Batch-Id": export_batch_id,
            "X-Export-Record-Count": str(len(records)),
            "X-Export-Stamped-Count": str(stamped_count),
        },
    )
