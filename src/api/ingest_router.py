from __future__ import annotations

import logging
import asyncio
from typing import Any
from fastapi import APIRouter, BackgroundTasks, File, UploadFile, status

from src.api.schemas import ErrorResponse, IngestResponse, BatchIngestResponse
from src.core.exceptions import InvalidDocumentError
from src.multi_agents.state import DocumentProcessingState, build_initial_state
from src.services.document_workflow_service import run_document_workflow
from src.services.ingestion_service import MAX_FILE_SIZE_BYTES, ingest_inbound_document

from src.services.batch_ingest_service import BatchFileItem, MAX_BATCH_ITEMS, ingest_document_batch

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["Stage 1: Ingestion"])


async def _trigger_workflow_background(initial_state: DocumentProcessingState) -> None:
    """Safely executes the multi-agent LangGraph workflow in a FastAPI background task."""
    thread_id = str(initial_state.get("thread_id") or "unknown")
    try:
        await run_document_workflow(initial_state)
    except Exception:
        logger.exception("Background multi-agent workflow failed for thread_id=%s", thread_id)


@router.post(
    "/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        400: {
            "model": ErrorResponse,
            "description": "Invalid, empty, oversized, or unsupported file format",
        },
        409: {
            "model": ErrorResponse,
            "description": "Duplicate file detected via SHA-256 or visual pHash",
        },
        502: {
            "model": ErrorResponse,
            "description": "Supabase Storage vault error",
        },
        503: {
            "model": ErrorResponse,
            "description": "Neon PostgreSQL database error",
        },
    },
    summary="Ingest Raw Invoice or Receipt (PDF, PNG, JPEG, WEBP)",
)
def ingest_document_endpoint(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
) -> IngestResponse:
    """
    Deterministic Stage 1 Ingestion Gateway + Background Agent Dispatch:
    1. Reads up to MAX_FILE_SIZE_BYTES + 1 bytes to protect RAM from oversized uploads.
    2. Validates format, checks SHA-256 / pHash duplicates, stores file, and creates PROCESSING job.
    3. Schedules the LangGraph workflow via FastAPI BackgroundTasks.
    """
    try:
        file_bytes = file.file.read(MAX_FILE_SIZE_BYTES + 1)
    except OSError as exc:
        raise InvalidDocumentError("Failed to read uploaded file stream.") from exc
    finally:
        try:
            file.file.close()
        except Exception:
            pass

    filename = (file.filename or "uploaded_document.bin").strip() or "uploaded_document.bin"
    content_type = (
        file.content_type or "application/octet-stream"
    ).strip() or "application/octet-stream"

    logger.info(
        "Received inbound document '%s' (%s, %d bytes)",
        filename,
        content_type,
        len(file_bytes),
    )

    result = ingest_inbound_document(
        file_bytes=file_bytes,
        original_filename=filename,
        mime_type=content_type,
    )

    initial_state = build_initial_state(
        job_id=result["job_id"],
        thread_id=result["thread_id"],
        storage_bucket=result["storage_bucket"],
        storage_path=result["storage_path"],
        original_filename=filename,
        mime_type=content_type,
        file_sha256=result["file_sha256"],
    )
    background_tasks.add_task(_trigger_workflow_background, initial_state)

    return IngestResponse(**result)


@router.post(
    "/ingest/batch",
    response_model=BatchIngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        400: {
            "model": ErrorResponse,
            "description": "Empty batch or batch exceeds 50 files limit",
        },
        503: {
            "model": ErrorResponse,
            "description": "Neon PostgreSQL database error",
        },
    },
    summary="Bulk Batch Ingest Multiple Invoices/Receipts (Up to 50 Files)",
)

async def ingest_document_batch_endpoint(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
) -> BatchIngestResponse:
    """
    Omnichannel Bulk Batch Ingestion Endpoint:
    - Reads up to 50 uploaded files safely (capped at MAX_FILE_SIZE_BYTES + 1 per file).
    - Runs Gate 1 duplicate & magic-byte checks concurrently via `ingest_document_batch`.
    - Schedules Stage 2 multi-agent LangGraph workflows for every QUEUED document.
    """
    if not files:
        raise InvalidDocumentError("At least one file must be uploaded in `files`.")

    if len(files) > MAX_BATCH_ITEMS:
        raise InvalidDocumentError(
            f"Batch upload supports at most {MAX_BATCH_ITEMS} files per request (got {len(files)})."
        )

    batch_items: list[BatchFileItem] = []
    for idx, upload in enumerate(files):
        filename = (
            (upload.filename or f"batch_document_{idx + 1}.bin").strip()
            or f"batch_document_{idx + 1}.bin"
        )
        content_type = (
            (upload.content_type or "application/octet-stream").strip()
            or "application/octet-stream"
        )
        try:
            file_bytes = await asyncio.to_thread(
                upload.file.read, MAX_FILE_SIZE_BYTES + 1
            )
        except OSError as exc:
            logger.warning("Failed reading batch file stream '%s': %s", filename, exc)
            file_bytes = b""
        finally:
            try:
                await asyncio.to_thread(upload.file.close)
            except Exception:
                pass

        batch_items.append(
            BatchFileItem(
                filename=filename,
                file_bytes=file_bytes,
                mime_type=content_type,
            )
        )

    def _schedule_agent_for_queued(ingest_res: dict[str, Any]) -> None:
        storage_path = str(ingest_res.get("storage_path") or "")
        storage_bucket = str(ingest_res.get("storage_bucket") or "")
        job_id = str(ingest_res.get("job_id") or "")
        thread_id = str(ingest_res.get("thread_id") or "")
        file_sha256 = str(ingest_res.get("file_sha256") or "")

        if not job_id or not thread_id or not storage_path:
            logger.warning(
                "Skipping workflow scheduling due to incomplete ingest result: %s",
                ingest_res.get("job_id"),
            )
            return

        resolved_filename = str(
            ingest_res.get("original_filename")
            or storage_path.rsplit("/", 1)[-1]
            or "document"
        )
        resolved_mime = str(
            ingest_res.get("mime_type") or "application/octet-stream"
        )
        initial_state = build_initial_state(
            job_id=job_id,
            thread_id=thread_id,
            storage_bucket=storage_bucket,
            storage_path=storage_path,
            original_filename=resolved_filename,
            mime_type=resolved_mime,
            file_sha256=file_sha256,
        )
        background_tasks.add_task(_trigger_workflow_background, initial_state)

    summary = await ingest_document_batch(
        batch_items,
        ingest_source="API_UPLOAD",
        on_item_queued=_schedule_agent_for_queued,
    )

    return BatchIngestResponse(**summary)