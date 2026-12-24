from __future__ import annotations

import asyncio
import inspect
import logging
import mimetypes
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Sequence

from src.core.exceptions import DuplicateDocumentError, InvalidDocumentError
from src.services.ingestion_service import ingest_inbound_document

logger = logging.getLogger(__name__)

MAX_BATCH_ITEMS = 50
DEFAULT_BATCH_CONCURRENCY = 4
MAX_BATCH_CONCURRENCY = 8

OnItemQueuedCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


@dataclass(slots=True)
class BatchFileItem:
    """Channel-agnostic file container for Web API, Email, Telegram, or WhatsApp batches."""

    filename: str
    file_bytes: bytes
    mime_type: str | None = None
    item_metadata: dict[str, Any] = field(default_factory=dict)


def generate_ingest_batch_id() -> str:
    """Generates a unique batch identifier (e.g., BATCH-20261213-A1B2C3)."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:6].upper()
    return f"BATCH-{stamp}-{suffix}"


def _resolve_mime_type(filename: str, declared_mime: str | None) -> str:
    clean = (declared_mime or "").strip().lower()
    if clean and clean != "application/octet-stream":
        return clean
    guessed, _ = mimetypes.guess_type(filename or "")
    return (guessed or clean or "application/octet-stream").lower()


def _sanitize_filename(filename: str | None, index: int) -> str:
    raw = (filename or "").strip()
    cleaned = os.path.basename(raw.replace("\\", "/"))
    return cleaned or f"document_{index + 1}"


def _normalize_concurrency(value: int | None) -> int:
    if value is None or isinstance(value, bool):
        return DEFAULT_BATCH_CONCURRENCY
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_BATCH_CONCURRENCY
    return max(1, min(parsed, MAX_BATCH_CONCURRENCY))


async def _invoke_queued_hook(
    callback: OnItemQueuedCallback | None,
    ingest_res: dict[str, Any],
    batch_id: str,
    index: int,
) -> None:
    if callback is None:
        return
    try:
        outcome = callback(ingest_res)
        if inspect.isawaitable(outcome):
            await outcome
    except Exception:
        logger.exception(
            "on_item_queued hook failed for batch %s item %s (job_id=%s)",
            batch_id,
            index,
            ingest_res.get("job_id"),
        )


async def ingest_document_batch(
    items: Sequence[BatchFileItem],
    *,
    ingest_source: str = "API_UPLOAD",
    shared_metadata: dict[str, Any] | None = None,
    max_concurrency: int = DEFAULT_BATCH_CONCURRENCY,
    on_item_queued: OnItemQueuedCallback | None = None,
) -> dict[str, Any]:
    """
    Shared Omnichannel Batch Ingestion Engine:
    - Processes up to 50 files concurrently with bounded semaphore (`max_concurrency`).
    - Isolates per-file errors (`QUEUED`, `DUPLICATE_BLOCKED`, `INVALID_FILE`, `FAILED`)
      so one bad or duplicate file never aborts the rest of the batch.
    - Optionally invokes `on_item_queued(ingest_result)` to trigger Stage 2 AI workflow.
    """
    if not items:
        raise InvalidDocumentError("Batch upload must contain at least 1 file.")

    if len(items) > MAX_BATCH_ITEMS:
        raise InvalidDocumentError(
            f"Batch exceeds maximum limit of {MAX_BATCH_ITEMS} files (received {len(items)})."
        )

    batch_id = generate_ingest_batch_id()
    clean_source = (ingest_source or "API_UPLOAD").strip().upper()[:30] or "API_UPLOAD"
    base_meta = dict(shared_metadata) if isinstance(shared_metadata, dict) else {}
    safe_concurrency = _normalize_concurrency(max_concurrency)
    semaphore = asyncio.Semaphore(safe_concurrency)
    total_items = len(items)

    async def _process_single(index: int, item: BatchFileItem) -> dict[str, Any]:
        safe_filename = _sanitize_filename(item.filename, index)
        resolved_mime = _resolve_mime_type(safe_filename, item.mime_type)

        per_item_meta = (
            dict(item.item_metadata) if isinstance(item.item_metadata, dict) else {}
        )
        merged_metadata: dict[str, Any] = {
            **base_meta,
            **per_item_meta,
            "batch_id": batch_id,
            "batch_index": index,
            "batch_total": total_items,
        }

        raw_bytes = (
            bytes(item.file_bytes)
            if isinstance(item.file_bytes, (bytes, bytearray, memoryview))
            else b""
        )

        async with semaphore:
            try:
                ingest_res = await asyncio.to_thread(
                    ingest_inbound_document,
                    file_bytes=raw_bytes,
                    original_filename=safe_filename,
                    mime_type=resolved_mime,
                    ingest_source=clean_source,
                    source_metadata=merged_metadata,
                )
            except DuplicateDocumentError as dup_exc:
                existing = getattr(dup_exc, "existing_record", None)
                dup_sha = (
                    existing.get("file_sha256")
                    if isinstance(existing, dict)
                    else getattr(dup_exc, "file_sha256", None)
                )
                return {
                    "index": index,
                    "filename": safe_filename,
                    "status": "DUPLICATE_BLOCKED",
                    "job_id": None,
                    "thread_id": None,
                    "file_sha256": dup_sha,
                    "detail": getattr(dup_exc, "message", str(dup_exc)),
                    "existing_record": existing,
                }
            except InvalidDocumentError as inv_exc:
                return {
                    "index": index,
                    "filename": safe_filename,
                    "status": "INVALID_FILE",
                    "job_id": None,
                    "thread_id": None,
                    "file_sha256": None,
                    "detail": getattr(inv_exc, "message", str(inv_exc)),
                    "existing_record": None,
                }
            except Exception as exc:
                logger.exception(
                    "Unexpected failure processing batch item %s (%s) in batch %s",
                    index,
                    safe_filename,
                    batch_id,
                )
                return {
                    "index": index,
                    "filename": safe_filename,
                    "status": "FAILED",
                    "job_id": None,
                    "thread_id": None,
                    "file_sha256": None,
                    "detail": f"Internal ingestion error: {type(exc).__name__}",
                    "existing_record": None,
                }

        await _invoke_queued_hook(on_item_queued, ingest_res, batch_id, index)

        return {
            "index": index,
            "filename": safe_filename,
            "status": "QUEUED",
            "job_id": ingest_res.get("job_id"),
            "thread_id": ingest_res.get("thread_id"),
            "file_sha256": ingest_res.get("file_sha256"),
            "detail": "Ingested and queued for AI extraction & audit.",
            "existing_record": None,
        }

    gathered = await asyncio.gather(
        *(_process_single(idx, item) for idx, item in enumerate(items)),
        return_exceptions=True,
    )

    results: list[dict[str, Any]] = []
    for idx, entry in enumerate(gathered):
        if isinstance(entry, dict):
            results.append(entry)
        else:
            fallback_name = _sanitize_filename(items[idx].filename, idx)
            logger.error(
                "Gather fallback triggered for batch %s item %s (%s): %r",
                batch_id,
                idx,
                fallback_name,
                entry,
            )
            results.append(
                {
                    "index": idx,
                    "filename": fallback_name,
                    "status": "FAILED",
                    "job_id": None,
                    "thread_id": None,
                    "file_sha256": None,
                    "detail": f"Internal batch worker error: {type(entry).__name__}",
                    "existing_record": None,
                }
            )

    queued_count = sum(1 for r in results if r["status"] == "QUEUED")
    duplicate_count = sum(1 for r in results if r["status"] == "DUPLICATE_BLOCKED")
    invalid_count = sum(1 for r in results if r["status"] == "INVALID_FILE")
    failed_count = sum(1 for r in results if r["status"] == "FAILED")

    logger.info(
        "Batch %s (%s) finished: total=%d | queued=%d | duplicates=%d | invalid=%d | failed=%d",
        batch_id,
        clean_source,
        total_items,
        queued_count,
        duplicate_count,
        invalid_count,
        failed_count,
    )

    return {
        "batch_id": batch_id,
        "ingest_source": clean_source,
        "total_received": total_items,
        "queued_count": queued_count,
        "duplicate_count": duplicate_count,
        "invalid_count": invalid_count,
        "failed_count": failed_count,
        "results": results,
    }