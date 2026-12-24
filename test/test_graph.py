from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import MemorySaver

import src.multi_agents.graph as graph_mod
from src.multi_agents.graph import (
    build_document_graph,
    get_compiled_graph,
    reset_compiled_graph_cache,
    route_from_supervisor,
)


def _make_state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "thread_id": "thread-graph-001",
        "job_id": "job-graph-001",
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


async def _mock_parser_worker(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "extracted_invoice": {
            "invoice_number": "INV-2026-01",
            "vendor_name": "Koshi Supplies",
            "currency": "NPR",
            "total_amount": "1500.00",
            "extraction_confidence": 0.99,
        },
        "parser_attempts": int(state.get("parser_attempts") or 0) + 1,
        "route_history": ["parser_worker"],
    }


async def _mock_validator_worker(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "validation_report": {
            "is_valid": True,
            "requires_hitl": False,
            "is_duplicate": False,
            "math_discrepancy": "0.00",
        },
        "validator_attempts": int(state.get("validator_attempts") or 0) + 1,
        "route_history": ["validator_worker"],
    }


async def _mock_hitl_ledger_worker(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "job_status": "VERIFIED",
        "hitl_status": "APPROVED",
        "ledger_result": {"ledger_id": "LED-2026-88", "approved_by": "AUTONOMOUS_ENGINE"},
        "route_history": ["hitl_ledger_worker"],
    }


async def run_all_graph_tests() -> None:
    # 1. route_from_supervisor validation & fallback
    assert route_from_supervisor(_make_state(supervisor_decision={"next_node": "parser_worker"})) == "parser_worker"
    assert route_from_supervisor(_make_state(supervisor_decision={"next_node": "END"})) == "end"
    assert route_from_supervisor(_make_state(supervisor_decision={"next_node": "invalid_node"})) == "end"
    assert route_from_supervisor(_make_state(supervisor_decision=None)) == "end"
    print("[PASS] 1. route_from_supervisor targets & safe fallback")

    # 2. build_document_graph with custom MemorySaver checkpointer
    mem = MemorySaver()
    graph = build_document_graph(checkpointer=mem)
    assert graph is not None
    print("[PASS] 2. build_document_graph compiles with MemorySaver")

    # 3. Full end-to-end graph execution with mocked workers
    with (
        patch.object(graph_mod, "parser_worker", new=AsyncMock(side_effect=_mock_parser_worker)),
        patch.object(graph_mod, "validator_worker", new=AsyncMock(side_effect=_mock_validator_worker)),
        patch.object(graph_mod, "hitl_ledger_worker", new=AsyncMock(side_effect=_mock_hitl_ledger_worker)),
    ):
        compiled = build_document_graph(checkpointer=MemorySaver())
        config = {"configurable": {"thread_id": "thread-graph-e2e-1"}, "recursion_limit": 20}
        final_state = await compiled.ainvoke(_make_state(), config=config)

        assert final_state["job_status"] == "VERIFIED"
        assert final_state["supervisor_decision"]["next_node"] == "end"
        assert final_state["final_audit_report"]["final_status"] == "VERIFIED"
        assert "parser_worker" in final_state["route_history"]
        assert "validator_worker" in final_state["route_history"]
        assert "hitl_ledger_worker" in final_state["route_history"]
        assert final_state["route_history"][-1] == "supervisor"
    print("[PASS] 3. Full end-to-end graph flow -> VERIFIED + Final Audit Report")

    # 4. get_compiled_graph custom override + cache reset
    reset_compiled_graph_cache()
    override_saver = MemorySaver()
    g_custom = await get_compiled_graph(custom_checkpointer=override_saver)
    assert g_custom is not None
    print("[PASS] 4. get_compiled_graph custom checkpointer override")

    print("\nALL GRAPH TESTS PASSED - SAB OK HAI!")


if __name__ == "__main__":
    asyncio.run(run_all_graph_tests())