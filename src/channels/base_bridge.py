from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from src.multi_agents.state import DocumentProcessingState, build_initial_state
from src.services.document_workflow_service import run_document_workflow
from src.services.ingestion_service import ingest_inbound_document

logger = logging.getLogger(__name__)

# Strong reference set prevents Python GC from cancelling active background tasks
_ACTIVE_CHANNEL_TASKS: set[asyncio.Task[Any]] = set()
# Limits concurrent LangGraph AI executions across all channels (prevents 429 rate limits)
_MAX_CONCURRENT_CHANNEL_WORKFLOWS = 3
_WORKFLOW_SEMAPHORE = asyncio.Semaphore(_MAX_CONCURRENT_CHANNEL_WORKFLOWS)


CompletionCallback = Callable[[dict[str, Any]], Awaitable[None] | None]
ErrorCallback = Callable[[Exception, dict[str, Any]], Awaitable[None] | None]


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _run_channel_workflow_background(
    initial_state: DocumentProcessingState,
    *,
    job_context: dict[str, Any],
    on_complete: CompletionCallback | None = None,
    on_error: ErrorCallback | None = None,
) -> None:
    """Executes LangGraph workflow in background with bounded concurrency."""
    thread_id = str(initial_state.get("thread_id") or "unknown")
    try:
        async with _WORKFLOW_SEMAPHORE:
            outcome = await run_document_workflow(initial_state)

        if on_complete is not None:
            try:
                await _maybe_await(on_complete(outcome))
            except Exception:
                logger.exception(
                    "Channel completion callback failed for thread_id=%s",
                    thread_id,
                )
    except asyncio.CancelledError:
        logger.info("Background channel workflow cancelled for thread_id=%s", thread_id)
        raise
    except Exception as exc:
        logger.exception(
            "Background channel workflow failed for thread_id=%s",
            thread_id,
        )
        if on_error is not None:
            try:
                await _maybe_await(on_error(exc, job_context))
            except Exception:
                logger.exception(
                    "Channel error callback failed for thread_id=%s",
                    thread_id,
                )


async def ingest_and_dispatch_channel_document(
    *,
    file_bytes: bytes,
    original_filename: str,
    mime_type: str,
    ingest_source: str,
    source_metadata: dict[str, Any] | None = None,
    on_complete: CompletionCallback | None = None,
    on_error: ErrorCallback | None = None,
) -> dict[str, Any]:
    """
    Universal Multi-Channel Ingestion & Workflow Dispatch Bridge:
    1. Runs Stage 1 deterministic validation, SHA-256 + visual pHash deduplication,
       Supabase upload, and Neon DB job creation off the event loop (`to_thread`).
    2. Dispatches the LangGraph multi-agent workflow as a tracked background task.
    3. Propagates `DuplicateDocumentError` / `InvalidDocumentError` directly to caller.
    """
    clean_source = (ingest_source or "unknown_channel").strip() or "unknown_channel"
    meta = dict(source_metadata) if source_metadata else {}

    ingest_result = await asyncio.to_thread(
        ingest_inbound_document,
        file_bytes=file_bytes,
        original_filename=original_filename,
        mime_type=mime_type,
        ingest_source=clean_source,
        source_metadata=meta,
    )

    initial_state = build_initial_state(
        job_id=ingest_result["job_id"],
        thread_id=ingest_result["thread_id"],
        storage_bucket=ingest_result["storage_bucket"],
        storage_path=ingest_result["storage_path"],
        original_filename=original_filename,
        mime_type=mime_type,
        file_sha256=ingest_result["file_sha256"],
    )

    job_context: dict[str, Any] = {
        "job_id": ingest_result["job_id"],
        "thread_id": ingest_result["thread_id"],
        "ingest_source": ingest_result.get("ingest_source", clean_source),
        "source_metadata": meta,
    }

    task = asyncio.create_task(
        _run_channel_workflow_background(
            initial_state,
            job_context=job_context,
            on_complete=on_complete,
            on_error=on_error,
        ),
        name=f"channel-wf-{ingest_result['thread_id']}",
    )
    _ACTIVE_CHANNEL_TASKS.add(task)
    task.add_done_callback(_ACTIVE_CHANNEL_TASKS.discard)

    logger.info(
        "Dispatched background workflow from channel=%s | job_id=%s | thread_id=%s",
        job_context["ingest_source"],
        ingest_result["job_id"],
        ingest_result["thread_id"],
    )

    return ingest_result


async def cancel_active_channel_tasks() -> None:
    """Cancels and awaits any in-flight background channel tasks during shutdown."""
    tasks = list(_ACTIVE_CHANNEL_TASKS)
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)