from __future__ import annotations

import logging
from typing import Any

from langgraph.errors import GraphInterrupt
from langgraph.types import interrupt

from src.mcp_server.mcp_manager import get_mcp_manager
from src.multi_agents.hitl_state_sync import move_job_to_pending_hitl
from src.multi_agents.schemas import ExtractedInvoice, HitlResumeDecision
from src.multi_agents.state import DocumentProcessingState

logger = logging.getLogger(__name__)


def _to_plain_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_none=True)
    return {}


async def hitl_ledger_worker(state: DocumentProcessingState) -> dict[str, Any]:
    """
    HITL & Atomic Ledger Worker:
    1. Transitions job to 'PENDING_HITL' idempotently via `move_job_to_pending_hitl`.
    2. Path A (Auto-Approve): If `is_valid=True` and `requires_hitl=False`, commits immediately
       via MCP `commit_verified_invoice_tool` with `approved_by='AUTONOMOUS_ENGINE'`.
    3. Path B (Human Review): Pauses via LangGraph `interrupt()` with structured review payload,
       validates `HitlResumeDecision` on resume, merges accountant edits, and invokes
       MCP `commit_verified_invoice_tool` or `reject_document_job_tool`.
    """
    thread_id = (state.get("thread_id") or "").strip()
    raw_invoice = state.get("extracted_invoice")
    validation_report = state.get("validation_report") or {}

    if not thread_id:
        return {
            "last_error": "Missing thread_id in DocumentProcessingState",
            "last_error_node": "hitl_ledger_worker",
            "route_history": ["hitl_ledger_worker"],
        }

    if not raw_invoice:
        return {
            "last_error": "Missing extracted_invoice for ledger/HITL processing",
            "last_error_node": "hitl_ledger_worker",
            "route_history": ["hitl_ledger_worker"],
        }

    try:
        # Step 1: Satisfy MCP PENDING_HITL precondition idempotently (skip if already awaiting review)
                # Step 1: Always sync Neon DB 'document_jobs' to 'PENDING_HITL' before pausing or MCP commit
        await move_job_to_pending_hitl(
            thread_id=thread_id,
            extracted_payload=_to_plain_dict(raw_invoice),
            validation_report=validation_report,
            current_job_status=state.get("job_status"),
        )

        is_valid = bool(validation_report.get("is_valid", False))
        requires_hitl = bool(validation_report.get("requires_hitl", True))

        # Step 2: Auto-Approve Fast Path vs. Human-in-the-Loop Pause (interrupt)
        if is_valid and not requires_hitl:
            decision = HitlResumeDecision(
                action="APPROVE",
                reviewed_by="AUTONOMOUS_ENGINE",
                reason="Auto-approved: passed all deterministic math, confidence, and duplicate checks.",
                corrected_invoice=None,
            )
            hitl_prompt_payload = None
        else:
            hitl_prompt_payload = {
                "thread_id": thread_id,
                "job_id": state.get("job_id"),
                "original_filename": state.get("original_filename"),
                "storage_path": state.get("storage_path"),
                "extracted_invoice": _to_plain_dict(raw_invoice),
                "validation_summary": validation_report.get("summary", "Human review required."),
                "issues": validation_report.get("issues", []),
                "is_duplicate": validation_report.get("is_duplicate", False),
                "existing_record": validation_report.get("existing_record"),
            }
            raw_resume = interrupt(hitl_prompt_payload)
            decision = HitlResumeDecision.model_validate(raw_resume)

        mcp_mgr = get_mcp_manager()

        # Step 3A: Human or Autonomous Rejection -> MCP reject_document_job_tool
        if decision.action == "REJECT":
            reject_reason = (
                (decision.reason or "").strip()
                or str(validation_report.get("summary") or "").strip()
                or "Rejected during human-in-the-loop review."
            )
            mcp_resp = await mcp_mgr.execute_tool(
                role="hitl_ledger",
                tool_name="reject_document_job_tool",
                arguments={
                    "thread_id": thread_id,
                    "reviewed_by": decision.reviewed_by,
                    "reason": reject_reason,
                },
            )
            status = str(mcp_resp.get("status", "FATAL_ERROR"))

            if status == "REJECTED":
                return {
                    "job_status": "REJECTED",
                    "hitl_status": "REJECTED",
                    "hitl_prompt": hitl_prompt_payload,
                    "hitl_resume": decision.model_dump(mode="json"),
                    "ledger_result": mcp_resp,
                    "last_error": None,
                    "last_error_node": None,
                    "route_history": ["hitl_ledger_worker"],
                }

            return {
                "job_status": "PENDING_HITL",
                "hitl_status": "AWAITING_REVIEW",
                "hitl_prompt": hitl_prompt_payload,
                "ledger_result": mcp_resp,
                "last_error": f"MCP reject failed [{status}]: {mcp_resp.get('message')}",
                "last_error_node": "hitl_ledger_worker",
                "route_history": ["hitl_ledger_worker"],
            }

        # Step 3B: Merge optional accountant field edits & Commit -> MCP commit_verified_invoice_tool
        merged_invoice_dict = _to_plain_dict(raw_invoice).copy()
        corrected_dict = _to_plain_dict(decision.corrected_invoice)
        if corrected_dict:
            merged_invoice_dict.update(
                {k: v for k, v in corrected_dict.items() if v is not None}
            )

        validated_invoice = ExtractedInvoice.model_validate(merged_invoice_dict)
        ledger_payload = validated_invoice.to_ledger_payload()

        mcp_resp = await mcp_mgr.execute_tool(
            role="hitl_ledger",
            tool_name="commit_verified_invoice_tool",
            arguments={
                "thread_id": thread_id,
                "approved_by": decision.reviewed_by,
                "final_data": ledger_payload,
            },
        )
        status = str(mcp_resp.get("status", "FATAL_ERROR"))

        if status == "VERIFIED":
            return {
                "extracted_invoice": validated_invoice.model_dump(mode="json"),
                "job_status": "VERIFIED",
                "hitl_status": "APPROVED",
                "hitl_prompt": hitl_prompt_payload,
                "hitl_resume": decision.model_dump(mode="json"),
                "ledger_result": mcp_resp,
                "last_error": None,
                "last_error_node": None,
                "route_history": ["hitl_ledger_worker"],
            }

        return {
            "job_status": "PENDING_HITL",
            "hitl_status": "AWAITING_REVIEW",
            "hitl_prompt": hitl_prompt_payload,
            "ledger_result": mcp_resp,
            "last_error": f"MCP commit failed [{status}]: {mcp_resp.get('message')}",
            "last_error_node": "hitl_ledger_worker",
            "route_history": ["hitl_ledger_worker"],
        }

    except GraphInterrupt:
        # Must re-raise so LangGraph can cleanly suspend execution and checkpoint state
        raise
    except Exception as exc:
        logger.exception("Error in hitl_ledger_worker for thread_id=%s", thread_id)
        return {
            "last_error": f"HITL/Ledger worker error: {exc}",
            "last_error_node": "hitl_ledger_worker",
            "route_history": ["hitl_ledger_worker"],
        }