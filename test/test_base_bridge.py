from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.channels import base_bridge
from src.core.exceptions import DuplicateDocumentError, InvalidDocumentError


def _sample_ingest_result() -> dict[str, Any]:
    return {
        "job_id": "job_123",
        "thread_id": "thr_abc123",
        "status": "PROCESSING",
        "ingest_source": "telegram",
        "file_sha256": "a" * 64,
        "visual_phash": "0" * 64,
        "storage_bucket": "invoices-private",
        "storage_path": "2026/12/thr_abc123_invoice.pdf",
        "signed_url": "https://example.test/signed.pdf",
    }


def test_dispatch_success_runs_background_workflow_and_on_complete() -> None:
    async def _run() -> None:
        base_bridge._ACTIVE_CHANNEL_TASKS.clear()
        completed_outcomes: list[dict[str, Any]] = []
        source_meta: dict[str, Any] = {"chat_id": 998877, "message_id": 42}

        async def _on_complete(outcome: dict[str, Any]) -> None:
            completed_outcomes.append(outcome)

        mock_ingest = MagicMock(return_value=_sample_ingest_result())
        mock_workflow = AsyncMock(return_value={"status": "PENDING_HITL", "thread_id": "thr_abc123"})

        with (
            patch.object(base_bridge, "ingest_inbound_document", mock_ingest),
            patch.object(base_bridge, "run_document_workflow", mock_workflow),
        ):
            result = await base_bridge.ingest_and_dispatch_channel_document(
                file_bytes=b"%PDF-1.4 sample invoice",
                original_filename="invoice.pdf",
                mime_type="application/pdf",
                ingest_source="  telegram  ",
                source_metadata=source_meta,
                on_complete=_on_complete,
            )

            assert result["job_id"] == "job_123"
            assert result["thread_id"] == "thr_abc123"
            assert len(base_bridge._ACTIVE_CHANNEL_TASKS) == 1

            # Let scheduled background task finish
            await asyncio.gather(*list(base_bridge._ACTIVE_CHANNEL_TASKS))
            await asyncio.sleep(0)

        mock_ingest.assert_called_once_with(
            file_bytes=b"%PDF-1.4 sample invoice",
            original_filename="invoice.pdf",
            mime_type="application/pdf",
            ingest_source="telegram",
            source_metadata={"chat_id": 998877, "message_id": 42},
        )
        mock_workflow.assert_awaited_once()
        assert completed_outcomes == [{"status": "PENDING_HITL", "thread_id": "thr_abc123"}]
        assert len(base_bridge._ACTIVE_CHANNEL_TASKS) == 0

    asyncio.run(_run())


def test_dispatch_propagates_duplicate_error_without_spawning_task() -> None:
    async def _run() -> None:
        base_bridge._ACTIVE_CHANNEL_TASKS.clear()
        dup_error = DuplicateDocumentError(
            message="Duplicate file detected",
            existing_record={"source": "VERIFIED_LEDGER", "document_ref": "INV-001"},
        )
        mock_ingest = MagicMock(side_effect=dup_error)
        mock_workflow = AsyncMock()

        with (
            patch.object(base_bridge, "ingest_inbound_document", mock_ingest),
            patch.object(base_bridge, "run_document_workflow", mock_workflow),
        ):
            with pytest.raises(DuplicateDocumentError) as exc_info:
                await base_bridge.ingest_and_dispatch_channel_document(
                    file_bytes=b"%PDF-1.4 duplicate",
                    original_filename="dup.pdf",
                    mime_type="application/pdf",
                    ingest_source="telegram",
                )

        assert exc_info.value.existing_record == {
            "source": "VERIFIED_LEDGER",
            "document_ref": "INV-001",
        }
        mock_workflow.assert_not_awaited()
        assert len(base_bridge._ACTIVE_CHANNEL_TASKS) == 0

    asyncio.run(_run())


def test_dispatch_propagates_invalid_document_error() -> None:
    async def _run() -> None:
        base_bridge._ACTIVE_CHANNEL_TASKS.clear()
        mock_ingest = MagicMock(side_effect=InvalidDocumentError("Unsupported file type"))
        mock_workflow = AsyncMock()

        with (
            patch.object(base_bridge, "ingest_inbound_document", mock_ingest),
            patch.object(base_bridge, "run_document_workflow", mock_workflow),
        ):
            with pytest.raises(InvalidDocumentError):
                await base_bridge.ingest_and_dispatch_channel_document(
                    file_bytes=b"bad",
                    original_filename="bad.exe",
                    mime_type="application/x-msdownload",
                    ingest_source="telegram",
                )

        mock_workflow.assert_not_awaited()
        assert len(base_bridge._ACTIVE_CHANNEL_TASKS) == 0

    asyncio.run(_run())


def test_background_workflow_error_triggers_on_error_callback() -> None:
    async def _run() -> None:
        base_bridge._ACTIVE_CHANNEL_TASKS.clear()
        error_events: list[tuple[str, dict[str, Any]]] = []

        async def _on_error(exc: Exception, ctx: dict[str, Any]) -> None:
            error_events.append((type(exc).__name__, ctx))

        mock_ingest = MagicMock(return_value=_sample_ingest_result())
        mock_workflow = AsyncMock(side_effect=RuntimeError("Graph node boom"))

        with (
            patch.object(base_bridge, "ingest_inbound_document", mock_ingest),
            patch.object(base_bridge, "run_document_workflow", mock_workflow),
        ):
            await base_bridge.ingest_and_dispatch_channel_document(
                file_bytes=b"%PDF-1.4 invoice",
                original_filename="invoice.pdf",
                mime_type="application/pdf",
                ingest_source="telegram",
                source_metadata={"chat_id": 12345},
                on_error=_on_error,
            )
            await asyncio.gather(*list(base_bridge._ACTIVE_CHANNEL_TASKS))
            await asyncio.sleep(0)

        assert len(error_events) == 1
        assert error_events[0][0] == "RuntimeError"
        assert error_events[0][1]["job_id"] == "job_123"
        assert error_events[0][1]["thread_id"] == "thr_abc123"
        assert error_events[0][1]["ingest_source"] == "telegram"
        assert len(base_bridge._ACTIVE_CHANNEL_TASKS) == 0

    asyncio.run(_run())


def test_cancel_active_channel_tasks_drains_running_tasks() -> None:
    async def _run() -> None:
        base_bridge._ACTIVE_CHANNEL_TASKS.clear()
        started = asyncio.Event()

        async def _hanging_workflow(_state: dict[str, Any]) -> dict[str, Any]:
            started.set()
            await asyncio.sleep(60)
            return {}

        mock_ingest = MagicMock(return_value=_sample_ingest_result())

        with (
            patch.object(base_bridge, "ingest_inbound_document", mock_ingest),
            patch.object(base_bridge, "run_document_workflow", side_effect=_hanging_workflow),
        ):
            await base_bridge.ingest_and_dispatch_channel_document(
                file_bytes=b"%PDF-1.4 slow",
                original_filename="slow.pdf",
                mime_type="application/pdf",
                ingest_source="telegram",
            )
            await started.wait()
            assert len(base_bridge._ACTIVE_CHANNEL_TASKS) == 1

            await base_bridge.cancel_active_channel_tasks()
            await asyncio.sleep(0)

        assert len(base_bridge._ACTIVE_CHANNEL_TASKS) == 0

    asyncio.run(_run())