from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from src.multi_agents.schemas import SupervisorDecision 
from src.multi_agents.state import build_initial_state
from src.multi_agents.supervisor import supervisor_node


def _base_state(**overrides) -> dict:
    st = build_initial_state(
        job_id="job-sup-101",
        thread_id="thr-sup-101",
        storage_bucket="invoices-private",
        storage_path="2026/11/inv_101.pdf",
        original_filename="inv_101.pdf",
        mime_type="application/pdf",
        file_sha256="a" * 64,
    )
    st.update(overrides)
    return st


@pytest.mark.asyncio
async def test_supervisor_part_a_terminal_verified_generates_checklist() -> None:
    st = _base_state(
        job_status="VERIFIED",
        parser_attempts=1,
        extracted_invoice={
            "invoice_number": "INV-101",
            "vendor_name": "Koshi Tech Pvt Ltd",
            "currency": "NPR",
            "total_amount": 1130.0,
            "extraction_confidence": 0.97,
        },
        validation_report={
            "is_valid": True,
            "requires_hitl": False,
            "is_duplicate": False,
            "math_discrepancy": "0.00",
            "issues": [],
        },
        hitl_resume={"reviewed_by": "accountant@biratnagar.com"},
        ledger_result={"verified_invoice_id": "led-uuid-999"},
        route_history=["supervisor", "parser_worker", "validator_worker", "hitl_ledger_worker"],
    )

    out = await supervisor_node(st)

    assert out["supervisor_decision"]["next_node"] == "end"
    assert "final_audit_report" in out
    report = out["final_audit_report"]
    assert report["final_status"] == "VERIFIED"
    assert report["ledger_id"] == "led-uuid-999"
    assert report["reviewed_by"] == "accountant@biratnagar.com"
    assert len(report["checklist"]) == 5
    assert all(step["status"] == "PASS" for step in report["checklist"])
    assert report["route_trace"][-1] == "supervisor"


@pytest.mark.asyncio
async def test_supervisor_part_b_fast_paths() -> None:
    # 1. Fresh job -> parser_worker
    out_fresh = await supervisor_node(_base_state())
    assert out_fresh["supervisor_decision"]["next_node"] == "parser_worker"

    # 2. Extracted, unvalidated -> validator_worker
    out_val = await supervisor_node(
        _base_state(extracted_invoice={"invoice_number": "INV-1", "vendor_name": "ABC"})
    )
    assert out_val["supervisor_decision"]["next_node"] == "validator_worker"

    # 3. Confirmed duplicate -> hitl_ledger_worker (escalate to HITL)
    out_dup = await supervisor_node(
        _base_state(
            extracted_invoice={"invoice_number": "INV-1", "vendor_name": "ABC"},
            validation_report={"is_valid": False, "requires_hitl": True, "is_duplicate": True},
        )
    )
    assert out_dup["supervisor_decision"]["next_node"] == "hitl_ledger_worker"
    assert out_dup["supervisor_decision"]["mark_hitl"] is True
    assert out_dup["hitl_status"] == "AWAITING_REVIEW"

    # 4. Clean validation pass -> hitl_ledger_worker (auto-approve fast path)
    out_clean = await supervisor_node(
        _base_state(
            extracted_invoice={"invoice_number": "INV-1", "vendor_name": "ABC"},
            validation_report={"is_valid": True, "requires_hitl": False, "is_duplicate": False},
        )
    )
    assert out_clean["supervisor_decision"]["next_node"] == "hitl_ledger_worker"
    assert out_clean["supervisor_decision"]["mark_hitl"] is False

    # 5. Exhausted parser retries with no invoice -> FAILED + end
    with patch(
        "src.multi_agents.supervisor.fail_processing_job",
        new=AsyncMock(return_value={"status": "FAILED"}),
    ) as mock_fail:
        out_fail = await supervisor_node(
            _base_state(parser_attempts=3, max_parser_retries=2, last_error="Corrupt PDF")
        )
    mock_fail.assert_awaited_once_with("thr-sup-101", "Corrupt PDF")
    assert out_fail["job_status"] == "FAILED"
    assert out_fail["supervisor_decision"]["next_node"] == "end"
    assert out_fail["supervisor_decision"]["mark_failed"] is True


@pytest.mark.asyncio
async def test_supervisor_part_c_llm_self_correction_resets_stale_report() -> None:
    st = _base_state(
        parser_attempts=1,
        max_parser_retries=2,
        extracted_invoice={"invoice_number": "INV-1", "vendor_name": "ABC", "total_amount": 100.0},
        validation_report={"is_valid": False, "requires_hitl": True, "is_duplicate": False},
    )

    mock_decision = SupervisorDecision(
        next_node="parser_worker",
        reason="Retry extraction to reconcile tax mismatch.",
        mark_hitl=False,
        mark_failed=False,
    )

    with patch(
        "src.multi_agents.supervisor.llm_recovery_decision",
        new=AsyncMock(return_value=mock_decision),
    ):
        out = await supervisor_node(st)

    assert out["supervisor_decision"]["next_node"] == "parser_worker"
    assert out["validation_report"] is None
    assert out["last_error"] is None
    assert out["last_error_node"] is None


if __name__ == "__main__":
    async def _run_all() -> None:
        await test_supervisor_part_a_terminal_verified_generates_checklist()
        await test_supervisor_part_b_fast_paths()
        await test_supervisor_part_c_llm_self_correction_resets_stale_report()
        print("ALL_SUPERVISOR_TESTS_PASSED!")

    asyncio.run(_run_all())
