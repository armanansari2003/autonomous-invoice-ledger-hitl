from __future__ import annotations

import logging
import re
from typing import Any
import asyncio

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import ValidationError

from src.api.schemas import (
    ErrorResponse,
    HitlResumeRequest,
    WorkflowStatusResponse,
)
from src.api.schemas import DocumentPreviewUrlResponse
from src.database.hitl_queries import get_job_storage_metadata
from src.db_providers.supabase_bucket import get_fresh_signed_url
from src.core.exceptions import DatabaseConnectionError, InfrastructureError
from src.multi_agents.hitl_state_sync import fetch_pending_hitl_queue
from src.services.document_workflow_service import (
    get_workflow_state_snapshot,
    resume_document_workflow,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/hitl", tags=["Stage 3: Human-in-the-Loop & Audit"])

_THREAD_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,128}$")
_CONFLICT_PHRASES = (
    "not paused for hitl",
    "already completed",
    "already resumed",
    "not in paused state",
)


def _clean_thread_id(thread_id: str) -> str:
    cleaned = (thread_id or "").strip()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="`thread_id` must not be empty.",
        )
    if not _THREAD_ID_PATTERN.match(cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="`thread_id` contains invalid characters or length.",
        )
    return cleaned


def _is_workflow_state_conflict(message: str) -> bool:
    lowered = (message or "").strip().lower()
    return any(phrase in lowered for phrase in _CONFLICT_PHRASES)


@router.get(
    "/{thread_id}/document-url",
    response_model=DocumentPreviewUrlResponse,
    summary="Generate Temporary Signed URL for Invoice Image/PDF Preview",
)
async def get_hitl_document_preview_url(
    thread_id: str,
) -> DocumentPreviewUrlResponse:
    """
    Generates a short-lived signed URL from private Supabase storage so the accountant
    review UI can display the original invoice photo or PDF side-by-side without making
    the storage bucket public.
    """
    clean_thread_id = (thread_id or "").strip()
    if not clean_thread_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="`thread_id` cannot be empty.",
        )

    storage_meta = await asyncio.to_thread(get_job_storage_metadata, clean_thread_id)
    if not storage_meta:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No document job found for thread_id='{clean_thread_id}'.",
        )

    path = str(storage_meta.get("storage_path") or "").strip()
    if not path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Storage object path missing for thread_id='{clean_thread_id}'.",
        )

    try:
        signed_url = await asyncio.to_thread(get_fresh_signed_url, path)
    except Exception as exc:
        logger.warning(
            "Failed generating signed URL for thread_id=%s path=%s: %s",
            clean_thread_id,
            path,
            exc,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document storage is temporarily unavailable.",
        ) from exc

    clean_signed_url = str(signed_url or "").strip()
    if not clean_signed_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Empty signed URL returned by storage provider.",
        )

    return DocumentPreviewUrlResponse(
        thread_id=clean_thread_id,
        job_id=str(storage_meta.get("job_id") or ""),
        original_filename=str(storage_meta.get("original_filename") or "document"),
        mime_type=str(storage_meta.get("mime_type") or "application/octet-stream"),
        signed_url=clean_signed_url,
    )


@router.get(
    "/pending",
    response_model=list[dict[str, Any]],
    responses={
        503: {"model": ErrorResponse, "description": "Neon PostgreSQL database error"},
    },
    summary="List Pending HITL Review Queue",
)
async def list_pending_hitl_endpoint(
    limit: int = Query(default=50, ge=1, le=200, description="Maximum number of pending jobs to return"),
) -> list[dict[str, Any]]:
    """Fetches all document jobs currently in 'PENDING_HITL' waiting for accountant review."""
    try:
        items = await fetch_pending_hitl_queue(limit=limit)
        return list(items) if items else []
    except DatabaseConnectionError as exc:
        logger.error("Database error fetching pending HITL queue: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable while fetching pending HITL queue.",
        ) from exc
    except Exception as exc:
        logger.exception("Unexpected error fetching pending HITL queue: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unexpected error while fetching pending HITL queue.",
        ) from exc


@router.get(
    "/{thread_id}",
    response_model=WorkflowStatusResponse,
    responses={
        400: {"model": ErrorResponse, "description": "Invalid thread_id"},
        404: {"model": ErrorResponse, "description": "Workflow checkpoint not found"},
        503: {"model": ErrorResponse, "description": "Neon PostgreSQL database error"},
    },
    summary="Get Live Workflow State Snapshot & Final Audit Checklist",
)
async def get_workflow_status_endpoint(thread_id: str) -> WorkflowStatusResponse:
    """
    Inspects the persisted LangGraph checkpoint for `thread_id`, including extracted fields,
    validation report, active HITL prompt (if paused), and Final Audit Checklist (if completed).
    """
    clean_id = _clean_thread_id(thread_id)

    try:
        snapshot = await get_workflow_state_snapshot(clean_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except DatabaseConnectionError as exc:
        logger.error("Database error fetching workflow snapshot for thread_id=%s: %s", clean_id, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable while fetching workflow status.",
        ) from exc
    except Exception as exc:
        logger.exception("Unexpected error fetching workflow snapshot for thread_id=%s: %s", clean_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unexpected error while fetching workflow status.",
        ) from exc

    if snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No workflow found for thread_id='{clean_id}'.",
        )

    return WorkflowStatusResponse(**snapshot)


@router.post(
    "/{thread_id}/resume",
    response_model=dict[str, Any],
    responses={
        400: {"model": ErrorResponse, "description": "Invalid resume request payload"},
        404: {"model": ErrorResponse, "description": "Workflow checkpoint not found"},
        409: {"model": ErrorResponse, "description": "Workflow is not paused (already completed or active)"},
        503: {"model": ErrorResponse, "description": "Neon PostgreSQL database error"},
    },
    summary="Resume Paused HITL Workflow (Accountant Approve / Reject)",
)
async def resume_hitl_workflow_endpoint(
    thread_id: str,
    payload: HitlResumeRequest,
) -> dict[str, Any]:
    """
    Resumes a paused HITL workflow using LangGraph `Command(resume=...)`:
    - Applies optional accountant field edits (`corrected_invoice`).
    - Executes atomic MCP ledger commit (`APPROVE`) or job rejection (`REJECT`).
    - Runs Supervisor to generate the 5-step `final_audit_report`.
    """
    clean_id = _clean_thread_id(thread_id)

    try:
        return await resume_document_workflow(
            thread_id=clean_id,
            resume_payload=payload.model_dump(mode="json"),
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        msg = str(exc)
        code = (
            status.HTTP_409_CONFLICT
            if _is_workflow_state_conflict(msg)
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=msg) from exc
    except ValidationError as exc:
        logger.warning("Invalid HITL resume payload for thread_id=%s: %s", clean_id, exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid HITL resume payload. Please check your input fields.",
        ) from exc
    except DatabaseConnectionError as exc:
        logger.error("Database error resuming HITL workflow for thread_id=%s: %s", clean_id, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable while resuming HITL workflow.",
        ) from exc
    except InfrastructureError:
        raise
    except Exception as exc:
        logger.exception("Unexpected error resuming HITL workflow for thread_id=%s: %s", clean_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unexpected error while resuming HITL workflow.",
        ) from exc
