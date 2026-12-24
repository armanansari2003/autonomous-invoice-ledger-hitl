from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from src.core.exceptions import DatabaseConnectionError
from src.multi_agents.hitl_state_sync import (
    fail_processing_job,
    fetch_pending_hitl_queue,
    move_job_to_pending_hitl,
)


@pytest.mark.asyncio
async def test_move_job_to_pending_hitl_transitions_processing_job() -> None:
    payload = {"invoice_number": "INV-2026-01", "total_amount": "250.00"}
    report = {"math_valid": True, "duplicates": []}

    with patch("src.multi_agents.hitl_state_sync.mark_job_pending_hitl") as mock_mark_hitl:
        result = await move_job_to_pending_hitl(
            thread_id="  thread-001  ",
            extracted_payload=payload,
            validation_report=report,
            current_job_status="PROCESSING",
        )

    assert result == {
        "thread_id": "thread-001",
        "status": "PENDING_HITL",
        "idempotent_skip": False,
    }
    mock_mark_hitl.assert_called_once_with("thread-001", payload, report)


@pytest.mark.asyncio
async def test_move_job_to_pending_hitl_skips_when_already_pending_hitl() -> None:
    with patch("src.multi_agents.hitl_state_sync.mark_job_pending_hitl") as mock_mark_hitl:
        result = await move_job_to_pending_hitl(
            thread_id="thread-002",
            extracted_payload={},
            validation_report={},
            current_job_status="PENDING_HITL",
        )

    assert result == {
        "thread_id": "thread-002",
        "status": "PENDING_HITL",
        "idempotent_skip": True,
    }
    mock_mark_hitl.assert_not_called()


@pytest.mark.asyncio
async def test_move_job_to_pending_hitl_handles_value_error_idempotently_on_resume() -> None:
    with patch(
        "src.multi_agents.hitl_state_sync.mark_job_pending_hitl",
        side_effect=ValueError("Active PROCESSING job not found for thread_id: thread-003"),
    ) as mock_mark_hitl:
        result = await move_job_to_pending_hitl(
            thread_id="thread-003",
            extracted_payload={"vendor_name": "Acme"},
            validation_report={"math_valid": True},
            current_job_status="PROCESSING",
        )

    assert result["thread_id"] == "thread-003"
    assert result["status"] == "PENDING_HITL"
    assert result["idempotent_skip"] is True
    assert "Active PROCESSING job not found" in result["detail"]
    mock_mark_hitl.assert_called_once()


@pytest.mark.asyncio
async def test_move_job_to_pending_hitl_raises_on_empty_thread_id() -> None:
    with pytest.raises(ValueError, match="`thread_id` is required"):
        await move_job_to_pending_hitl(
            thread_id="   ",
            extracted_payload={},
            validation_report={},
        )


@pytest.mark.asyncio
async def test_move_job_to_pending_hitl_propagates_db_connection_error() -> None:
    with patch(
        "src.multi_agents.hitl_state_sync.mark_job_pending_hitl",
        side_effect=DatabaseConnectionError(message="Pool exhausted"),
    ):
        with pytest.raises(DatabaseConnectionError):
            await move_job_to_pending_hitl(
                thread_id="thread-004",
                extracted_payload={},
                validation_report={},
            )


@pytest.mark.asyncio
async def test_fetch_pending_hitl_queue_returns_jobs_and_validates_limit() -> None:
    sample_jobs = [{"job_id": "j-1", "thread_id": "t-1"}]

    with patch(
        "src.multi_agents.hitl_state_sync.get_pending_hitl_jobs",
        return_value=sample_jobs,
    ) as mock_fetch:
        jobs = await fetch_pending_hitl_queue(limit=25)

    assert jobs == sample_jobs
    mock_fetch.assert_called_once_with(25)

    with pytest.raises(ValueError, match="`limit` must be greater than 0"):
        await fetch_pending_hitl_queue(limit=0)


@pytest.mark.asyncio
async def test_fail_processing_job_marks_failed_with_default_message_if_blank() -> None:
    with patch("src.multi_agents.hitl_state_sync.mark_job_failed", MagicMock()) as mock_fail:
        result = await fail_processing_job(
            thread_id=" thread-009 ",
            error_message="   ",
        )

    assert result == {
        "thread_id": "thread-009",
        "status": "FAILED",
        "error": "Unrecoverable processing error.",
    }
    mock_fail.assert_called_once_with("thread-009", "Unrecoverable processing error.")

if __name__ == "__main__":
    import asyncio

    async def _run_all() -> None:
        await test_move_job_to_pending_hitl_transitions_processing_job()
        await test_move_job_to_pending_hitl_skips_when_already_pending_hitl()
        await test_move_job_to_pending_hitl_handles_value_error_idempotently_on_resume()
        await test_move_job_to_pending_hitl_raises_on_empty_thread_id()
        await test_move_job_to_pending_hitl_propagates_db_connection_error()
        await test_fetch_pending_hitl_queue_returns_jobs_and_validates_limit()
        await test_fail_processing_job_marks_failed_with_default_message_if_blank()
        print("ALL_7_HITL_STATE_SYNC_TESTS_PASSED!")

    asyncio.run(_run_all())
