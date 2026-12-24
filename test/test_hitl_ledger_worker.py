from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.multi_agents.hitl_ledger_worker import hitl_ledger_worker


def _base_state(**overrides) -> dict:
    state = {
        "thread_id": "thread-worker-101",
        "job_id": "job-uuid-101",
        "original_filename": "invoice_101.pdf",
        "storage_path": "2026/11/invoice_101.pdf",
        "job_status": "PROCESSING",
        "extracted_invoice": {
            "document_type": "invoice",
            "invoice_number": "INV-101",
            "vendor_name": "Globex Corp",
            "vendor_tax_id": "TAX-999",
            "invoice_date": "2026-11-20",
            "due_date": "2026-12-05",
            "currency": "$",
            "subtotal": 100.0,
            "discount_amount": 0.0,
            "tax_amount": 13.0,
            "total_amount": 113.0,
            "line_items": [
                {
                    "description": "Cloud Seat",
                    "quantity": 1,
                    "unit_price": 100.0,
                    "line_total": 100.0,
                    "tax_rate": 13.0,
                    "sku": "CS-1",
                }
            ],
            "extraction_confidence": 0.98,
            "extraction_notes": [],
        },
        "validation_report": {
            "is_valid": True,
            "requires_hitl": False,
            "summary": "All deterministic checks passed.",
            "issues": [],
            "is_duplicate": False,
            "existing_record": None,
        },
    }
    state.update(overrides)
    return state


@pytest.mark.asyncio
async def test_hitl_ledger_worker_auto_approve_commits_to_ledger() -> None:
    mock_mcp = MagicMock()
    mock_mcp.execute_tool = AsyncMock(
        return_value={"status": "VERIFIED", "ledger_id": "led-777"}
    )

    with (
        patch(
            "src.multi_agents.hitl_ledger_worker.move_job_to_pending_hitl",
            new=AsyncMock(return_value={"status": "PENDING_HITL", "idempotent_skip": False}),
        ) as mock_move,
        patch(
            "src.multi_agents.hitl_ledger_worker.interrupt",
        ) as mock_interrupt,
        patch(
            "src.multi_agents.hitl_ledger_worker.get_mcp_manager",
            return_value=mock_mcp,
        ),
    ):
        result = await hitl_ledger_worker(_base_state())

    assert result["job_status"] == "VERIFIED"
    assert result["hitl_status"] == "APPROVED"
    assert result["last_error"] is None
    assert result["ledger_result"]["ledger_id"] == "led-777"
    mock_move.assert_awaited_once()
    mock_interrupt.assert_not_called()

    mock_mcp.execute_tool.assert_awaited_once()
    call_kwargs = mock_mcp.execute_tool.await_args.kwargs
    assert call_kwargs["role"] == "hitl_ledger"
    assert call_kwargs["tool_name"] == "commit_verified_invoice_tool"
    assert call_kwargs["arguments"]["approved_by"] == "AUTONOMOUS_ENGINE"
    assert call_kwargs["arguments"]["final_data"]["currency"] == "USD"
    assert call_kwargs["arguments"]["final_data"]["total_amount"] == "113.0"


@pytest.mark.asyncio
async def test_hitl_ledger_worker_interrupt_and_approve_with_corrected_invoice() -> None:
    state = _base_state(
        validation_report={
            "is_valid": True,
            "requires_hitl": True,
            "summary": "High value invoice requires human review.",
            "issues": ["Amount above auto-approve threshold"],
            "is_duplicate": False,
            "existing_record": None,
        }
    )
    resume_payload = {
        "action": "APPROVE",
        "reviewed_by": "armaan@ops",
        "reason": "Verified vendor and corrected total.",
        "corrected_invoice": {
            "total_amount": 115.0,
            "tax_amount": 15.0,
        },
    }

    mock_mcp = MagicMock()
    mock_mcp.execute_tool = AsyncMock(
        return_value={"status": "VERIFIED", "ledger_id": "led-888"}
    )

    with (
        patch(
            "src.multi_agents.hitl_ledger_worker.move_job_to_pending_hitl",
            new=AsyncMock(return_value={"status": "PENDING_HITL", "idempotent_skip": False}),
        ),
        patch(
            "src.multi_agents.hitl_ledger_worker.interrupt",
            return_value=resume_payload,
        ) as mock_interrupt,
        patch(
            "src.multi_agents.hitl_ledger_worker.get_mcp_manager",
            return_value=mock_mcp,
        ),
    ):
        result = await hitl_ledger_worker(state)

    assert result["job_status"] == "VERIFIED"
    assert result["hitl_status"] == "APPROVED"
    assert result["extracted_invoice"]["total_amount"] == "115.0" or result["extracted_invoice"]["total_amount"] == 115.0
    mock_interrupt.assert_called_once()

    sent_data = mock_mcp.execute_tool.await_args.kwargs["arguments"]["final_data"]
    assert sent_data["tax_amount"] == "15.0"
    assert sent_data["total_amount"] == "115.0"
    assert mock_mcp.execute_tool.await_args.kwargs["arguments"]["approved_by"] == "armaan@ops"


@pytest.mark.asyncio
async def test_hitl_ledger_worker_interrupt_and_reject_calls_reject_tool() -> None:
    state = _base_state(
        validation_report={
            "is_valid": False,
            "requires_hitl": True,
            "summary": "Possible duplicate invoice.",
            "issues": ["Duplicate invoice number"],
            "is_duplicate": True,
            "existing_record": {"invoice_number": "INV-101"},
        }
    )
    resume_payload = {
        "action": "REJECT",
        "reviewed_by": "armaan@ops",
        "reason": "",
    }

    mock_mcp = MagicMock()
    mock_mcp.execute_tool = AsyncMock(
        return_value={"status": "REJECTED", "job_id": "job-uuid-101"}
    )

    with (
        patch(
            "src.multi_agents.hitl_ledger_worker.move_job_to_pending_hitl",
            new=AsyncMock(return_value={"status": "PENDING_HITL", "idempotent_skip": True}),
        ),
        patch(
            "src.multi_agents.hitl_ledger_worker.interrupt",
            return_value=resume_payload,
        ),
        patch(
            "src.multi_agents.hitl_ledger_worker.get_mcp_manager",
            return_value=mock_mcp,
        ),
    ):
        result = await hitl_ledger_worker(state)

    assert result["job_status"] == "REJECTED"
    assert result["hitl_status"] == "REJECTED"
    assert result["last_error"] is None

    call_kwargs = mock_mcp.execute_tool.await_args.kwargs
    assert call_kwargs["tool_name"] == "reject_document_job_tool"
    assert call_kwargs["arguments"]["reason"] == "Possible duplicate invoice."


@pytest.mark.asyncio
async def test_hitl_ledger_worker_returns_error_when_missing_invoice() -> None:
    result = await hitl_ledger_worker(_base_state(extracted_invoice=None))

    assert result["last_error_node"] == "hitl_ledger_worker"
    assert "Missing extracted_invoice" in result["last_error"]


if __name__ == "__main__":
    import asyncio

    async def _run_all() -> None:
        await test_hitl_ledger_worker_auto_approve_commits_to_ledger()
        await test_hitl_ledger_worker_interrupt_and_approve_with_corrected_invoice()
        await test_hitl_ledger_worker_interrupt_and_reject_calls_reject_tool()
        await test_hitl_ledger_worker_returns_error_when_missing_invoice()
        print("ALL_4_HITL_LEDGER_WORKER_TESTS_PASSED!")

    asyncio.run(_run_all())
