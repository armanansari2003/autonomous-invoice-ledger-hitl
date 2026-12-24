from __future__ import annotations

import logging
from typing import Any

from src.multi_agents.supervisor_audit_report import build_final_audit_report
from src.multi_agents.hitl_state_sync import fail_processing_job
from src.multi_agents.schemas import SupervisorDecision
from src.multi_agents.state import DocumentProcessingState
from src.multi_agents.supervisor_routing import llm_recovery_decision

logger = logging.getLogger(__name__)


async def supervisor_node(state: DocumentProcessingState) -> dict[str, Any]:
    """
    Hybrid Supervisor & Final Audit Checklist Generator:
    - Part A: Terminal state ('VERIFIED' / 'REJECTED') -> next_node='end' + final_audit_report;
              also terminates immediately when job_status == 'FAILED'.
    - Part B: 0ms deterministic fast-path in strict priority order.
    - Part C: LLM recovery router within retry budgets + state cleanup on retry.
    """
    thread_id = str(state.get("thread_id") or "").strip()
    job_status = str(state.get("job_status") or "PROCESSING").upper()
    extracted_invoice = state.get("extracted_invoice")
    validation_report = state.get("validation_report")
    last_error = state.get("last_error")
    last_error_node = state.get("last_error_node")

    parser_attempts = int(state.get("parser_attempts") or 0)
    validator_attempts = int(state.get("validator_attempts") or 0)
    max_parser_retries = int(state.get("max_parser_retries") or 2)
    max_validator_retries = int(state.get("max_validator_retries") or 1)

    # -------------------------------------------------------------------------
    # Part A: Terminal States & Final Audit Checklist
    # -------------------------------------------------------------------------
    if job_status in ("VERIFIED", "REJECTED"):
        audit_report = build_final_audit_report(state, job_status)
        decision = SupervisorDecision(
            next_node="end",
            reason=f"Job reached terminal status {job_status}; audit report generated.",
            mark_hitl=False,
            mark_failed=False,
        )
        return {
            "supervisor_decision": decision.model_dump(mode="json"),
            "final_audit_report": audit_report,
            "route_history": ["supervisor"],
        }

    if job_status == "FAILED":
        decision = SupervisorDecision(
            next_node="end",
            reason=str(last_error or "Job is already in FAILED state."),
            mark_hitl=False,
            mark_failed=True,
        )
        return {
            "supervisor_decision": decision.model_dump(mode="json"),
            "route_history": ["supervisor"],
        }

    # -------------------------------------------------------------------------
    # Part B: 0ms Deterministic Fast-Path (Strict Priority Order)
    # -------------------------------------------------------------------------
    # 1. Fresh Job
    if extracted_invoice is None and last_error is None:
        decision = SupervisorDecision(
            next_node="parser_worker",
            reason="Fresh job with no extracted invoice; starting extraction.",
            mark_hitl=False,
            mark_failed=False,
        )
        return {
            "supervisor_decision": decision.model_dump(mode="json"),
            "route_history": ["supervisor"],
        }

    # 2. Extracted, Unvalidated
    if extracted_invoice is not None and validation_report is None and last_error is None:
        decision = SupervisorDecision(
            next_node="validator_worker",
            reason="Invoice extracted; routing to deterministic validator.",
            mark_hitl=False,
            mark_failed=False,
        )
        return {
            "supervisor_decision": decision.model_dump(mode="json"),
            "route_history": ["supervisor"],
        }

    # 3. Confirmed Business Duplicate (checked before auto-approve for safety)
    if isinstance(validation_report, dict) and validation_report.get("is_duplicate") is True:
        decision = SupervisorDecision(
            next_node="hitl_ledger_worker",
            reason="Confirmed duplicate invoice; routing to HITL review.",
            mark_hitl=True,
            mark_failed=False,
        )
        return {
            "supervisor_decision": decision.model_dump(mode="json"),
            "hitl_status": "AWAITING_REVIEW",
            "route_history": ["supervisor"],
        }

    # 4. Clean Validation Pass
    if (
        isinstance(validation_report, dict)
        and validation_report.get("is_valid") is True
        and validation_report.get("requires_hitl") is False
        and last_error is None
    ):
        decision = SupervisorDecision(
            next_node="hitl_ledger_worker",
            reason="Validation passed with no HITL required; auto-approve fast path.",
            mark_hitl=False,
            mark_failed=False,
        )
        return {
            "supervisor_decision": decision.model_dump(mode="json"),
            "route_history": ["supervisor"],
        }

    # 5. Unrecoverable Extraction Failure
    if extracted_invoice is None and parser_attempts > max_parser_retries:
        err_msg = str(last_error or "Unrecoverable extraction failure: parser retries exhausted.")
        if thread_id:
            await fail_processing_job(thread_id, err_msg)
        decision = SupervisorDecision(
            next_node="end",
            reason=err_msg,
            mark_hitl=False,
            mark_failed=True,
        )
        return {
            "job_status": "FAILED",
            "supervisor_decision": decision.model_dump(mode="json"),
            "last_error": err_msg,
            "route_history": ["supervisor"],
        }

    # 6. HITL/Ledger MCP Error
    if last_error_node == "hitl_ledger_worker" and last_error:
        decision = SupervisorDecision(
            next_node="end",
            reason=f"HITL/Ledger MCP error: {last_error}",
            mark_hitl=True,
            mark_failed=False,
        )
        return {
            "job_status": "PENDING_HITL",
            "hitl_status": "AWAITING_REVIEW",
            "supervisor_decision": decision.model_dump(mode="json"),
            "route_history": ["supervisor"],
        }

    # 7. Flagged Invoice with Exhausted Parser Retries
    if (
        extracted_invoice is not None
        and validation_report is not None
        and parser_attempts > max_parser_retries
        and last_error_node != "validator_worker"
    ):
        decision = SupervisorDecision(
            next_node="hitl_ledger_worker",
            reason="Parser retry budget exhausted on flagged invoice; escalating to HITL.",
            mark_hitl=True,
            mark_failed=False,
        )
        return {
            "supervisor_decision": decision.model_dump(mode="json"),
            "hitl_status": "AWAITING_REVIEW",
            "route_history": ["supervisor"],
        }

    # -------------------------------------------------------------------------
    # Part C: Hybrid LLM Recovery Router
    # -------------------------------------------------------------------------
    decision = await llm_recovery_decision(
        state=state,
        max_parser_retries=max_parser_retries,
        max_validator_retries=max_validator_retries,
    )

    if decision.next_node == "end" and decision.mark_failed:
        err_msg = str(last_error or decision.reason or "Job marked FAILED by Supervisor.")
        if thread_id:
            await fail_processing_job(thread_id, err_msg)
        return {
            "job_status": "FAILED",
            "supervisor_decision": decision.model_dump(mode="json"),
            "last_error": err_msg,
            "route_history": ["supervisor"],
        }

    updates: dict[str, Any] = {
        "supervisor_decision": decision.model_dump(mode="json"),
        "route_history": ["supervisor"],
    }

    if decision.next_node == "parser_worker":
        updates["validation_report"] = None
        updates["last_error"] = None
        updates["last_error_node"] = None
    elif decision.next_node == "validator_worker":
        updates["last_error"] = None
        updates["last_error_node"] = None
    elif decision.next_node == "hitl_ledger_worker":
        updates["hitl_status"] = "AWAITING_REVIEW"

    return updates