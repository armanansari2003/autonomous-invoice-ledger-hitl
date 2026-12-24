from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from src.multi_agents.state import DocumentProcessingState
import src.multi_agents.graph as graph_mod
import src.services.document_workflow_service as svc_mod
from src.services.document_workflow_service import (
    get_workflow_state_snapshot,
    resume_document_workflow,
    run_document_workflow,
)


def _make_initial_state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "thread_id": "thread-svc-001",
        "job_id": "job-svc-001",
        "job_status": "PROCESSING",
        "extracted_invoice": None,
        "validation_report": None,
        "last_error": None,
        "last_error_node": None,
        "parser_attempts": 0,
        "validator_attempts": 0,
        "max_parser_retries": 2,
        "max_validator_retries": 1,
        "route_history": [],
        "supervisor_decision": None,
        "final_audit_report": None,
        "hitl_status": None,
        "ledger_result": None,
    }
    state.update(overrides)
    return state


async def _parser_ok(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "extracted_invoice": {
            "invoice_number": "INV-SVC-101",
            "vendor_name": "Everest Trade Link",
            "currency": "NPR",
            "total_amount": "4200.00",
            "extraction_confidence": 0.97,
        },
        "parser_attempts": int(state.get("parser_attempts") or 0) + 1,
        "route_history": ["parser_worker"],
    }


async def _validator_requires_hitl(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "validation_report": {
            "is_valid": False,
            "requires_hitl": True,
            "is_duplicate": False,
            "math_discrepancy": "15.00",
        },
        "validator_attempts": int(state.get("validator_attempts") or 0) + 1,
        "route_history": ["validator_worker"],
    }


async def _hitl_with_interrupt(state: dict[str, Any]) -> dict[str, Any]:
    decision = interrupt(
        {
            "reason": "Math discrepancy requires accountant review",
            "invoice_number": (state.get("extracted_invoice") or {}).get("invoice_number"),
        }
    )

    if isinstance(decision, Command):
        decision = decision.resume or {}

    action = str((decision or {}).get("action") or "APPROVE").upper()
    if action == "REJECT":
        return {
            "job_status": "REJECTED",
            "hitl_status": "REJECTED",
            "route_history": ["hitl_ledger_worker"],
        }

    return {
        "job_status": "VERIFIED",
        "hitl_status": "APPROVED",
        "ledger_result": {"ledger_id": "LDG-SVC-909", "approved_by": "ACCOUNTANT_01"},
        "route_history": ["hitl_ledger_worker"],
    }


def _build_test_graph_with_hitl(checkpointer: MemorySaver):
    def _route(state: DocumentProcessingState) -> str:
        dec = state.get("supervisor_decision") or {}
        return str(dec.get("next_node") or "end")

    wf = StateGraph(DocumentProcessingState)
    wf.add_node("supervisor", graph_mod.supervisor_node)
    wf.add_node("parser_worker", _parser_ok)
    wf.add_node("validator_worker", _validator_requires_hitl)
    wf.add_node("hitl_ledger_worker", _hitl_with_interrupt)

    wf.add_edge(START, "supervisor")
    wf.add_conditional_edges(
        "supervisor",
        _route,
        {
            "parser_worker": "parser_worker",
            "validator_worker": "validator_worker",
            "hitl_ledger_worker": "hitl_ledger_worker",
            "end": END,
        },
    )
    wf.add_edge("parser_worker", "supervisor")
    wf.add_edge("validator_worker", "supervisor")
    wf.add_edge("hitl_ledger_worker", "supervisor")
    return wf.compile(checkpointer=checkpointer)


async def run_all_service_tests() -> None:
    mem = MemorySaver()
    compiled_hitl_graph = _build_test_graph_with_hitl(mem)

    # 1. Missing thread_id raises ValueError
    try:
        await run_document_workflow(_make_initial_state(thread_id=""), custom_checkpointer=mem)
        assert False, "Expected ValueError for empty thread_id"
    except ValueError:
        pass
    print("[PASS] 1. Empty thread_id validation")

    # 2. Snapshot returns None for unknown thread
    snap_missing = await get_workflow_state_snapshot("unknown-thread-xyz", custom_checkpointer=mem)
    assert snap_missing is None
    print("[PASS] 2. get_workflow_state_snapshot returns None for unknown thread")

    # 3. Workflow pauses at PENDING_HITL + snapshot shows interrupted
    with patch.object(svc_mod, "get_compiled_graph", new=AsyncMock(return_value=compiled_hitl_graph)):
        paused = await run_document_workflow(
            _make_initial_state(thread_id="thread-hitl-101"),
            custom_checkpointer=mem,
        )
        assert paused["status"] == "PENDING_HITL"
        assert paused["is_interrupted"] is True
        assert paused["interrupt_payload"] is not None

        snap_paused = await get_workflow_state_snapshot("thread-hitl-101", custom_checkpointer=mem)
        assert snap_paused is not None
        assert snap_paused["is_interrupted"] is True
        print("[PASS] 3. run_document_workflow pauses at PENDING_HITL & snapshot reflects pause")

        # 4. Resume HITL workflow -> VERIFIED + Final Audit Report
        resumed = await resume_document_workflow(
            thread_id="thread-hitl-101",
            resume_payload={
                "action": "APPROVE",
                "reviewed_by": "accountant@company.com",
                "notes": "Verified manual rounding",
            },
            custom_checkpointer=mem,
        )
        assert resumed["status"] == "VERIFIED"
        assert resumed["final_audit_report"] is not None
        assert resumed["final_audit_report"]["final_status"] == "VERIFIED"
        print("[PASS] 4. resume_document_workflow completes -> VERIFIED + Final Audit Report")

        # 5. Double resume on completed workflow raises ValueError
        try:
            await resume_document_workflow(
                thread_id="thread-hitl-101",
                resume_payload={
                    "action": "APPROVE",
                    "reviewed_by": "accountant@company.com",
                    "notes": "Duplicate resume check",
                },
                custom_checkpointer=mem,
            )
            assert False, "Expected ValueError when resuming non-paused workflow"
        except ValueError:
            pass
        print("[PASS] 5. Duplicate/invalid resume on completed workflow raises ValueError")

    # 6. Crash marks job FAILED via fail_processing_job and re-raises
    crashing_graph = AsyncMock()
    crashing_graph.ainvoke = AsyncMock(side_effect=RuntimeError("Simulated boom"))
    with (
        patch.object(svc_mod, "get_compiled_graph", new=AsyncMock(return_value=crashing_graph)),
        patch.object(svc_mod, "fail_processing_job", new=AsyncMock()) as mock_fail_job,
    ):
        try:
            await run_document_workflow(
                _make_initial_state(thread_id="thread-crash-102"),
                custom_checkpointer=mem,
            )
            assert False, "Expected RuntimeError on crash"
        except RuntimeError:
            mock_fail_job.assert_awaited_once()
    print("[PASS] 6. Unhandled crash calls fail_processing_job and re-raises")

    print("\nALL WORKFLOW SERVICE TESTS PASSED - SAB OK HAI!")


if __name__ == "__main__":
    asyncio.run(run_all_service_tests())