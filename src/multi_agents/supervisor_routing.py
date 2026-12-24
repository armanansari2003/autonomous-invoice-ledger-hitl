from __future__ import annotations

import logging

from src.llm_providers.gemini_clusters import get_supervisor_llm_cluster
from src.multi_agents.schemas import SupervisorDecision
from src.multi_agents.state import DocumentProcessingState

logger = logging.getLogger(__name__)

_TERMINAL_JOB_STATUSES = {"VERIFIED", "REJECTED", "FAILED"}
_TERMINAL_HITL_STATUSES = {"APPROVED", "REJECTED"}


def deterministic_recovery_fallback(
    state: DocumentProcessingState,
    max_parser_retries: int,
    max_validator_retries: int,
) -> SupervisorDecision:
    """Safe deterministic fallback when LLM cluster fails or is unavailable."""
    job_status = str(state.get("job_status") or "").upper()
    hitl_status = str(state.get("hitl_status") or "").upper()
    if job_status in _TERMINAL_JOB_STATUSES or hitl_status in _TERMINAL_HITL_STATUSES:
        return SupervisorDecision(
            next_node="end",
            reason=f"Job is in terminal/reviewed state (job_status={job_status}, hitl_status={hitl_status}).",
            mark_hitl=False,
            mark_failed=(job_status == "FAILED"),
        )

    parser_attempts = int(state.get("parser_attempts") or 0)
    validator_attempts = int(state.get("validator_attempts") or 0)
    last_error_node = state.get("last_error_node")
    has_invoice = bool(state.get("extracted_invoice"))
    validation_report = state.get("validation_report") or {}
    requires_hitl = bool(validation_report.get("requires_hitl", False))

    if last_error_node == "parser_worker":
        if parser_attempts <= max_parser_retries:
            return SupervisorDecision(
                next_node="parser_worker",
                reason="Fallback retry for parser_worker within retry budget.",
                mark_hitl=False,
                mark_failed=False,
            )
        if has_invoice:
            return SupervisorDecision(
                next_node="hitl_ledger_worker",
                reason="Parser retries exhausted with extracted invoice; routing to HITL.",
                mark_hitl=True,
                mark_failed=False,
            )
        return SupervisorDecision(
            next_node="end",
            reason="Parser retries exhausted with no extracted invoice; marking FAILED.",
            mark_hitl=False,
            mark_failed=True,
        )

    if last_error_node == "validator_worker":
        if has_invoice and validator_attempts <= max_validator_retries:
            return SupervisorDecision(
                next_node="validator_worker",
                reason="Fallback retry for validator_worker within retry budget.",
                mark_hitl=False,
                mark_failed=False,
            )
        if has_invoice:
            return SupervisorDecision(
                next_node="hitl_ledger_worker",
                reason="Validator retries exhausted; routing to HITL.",
                mark_hitl=True,
                mark_failed=False,
            )
        return SupervisorDecision(
            next_node="end",
            reason="Validator failed with no extracted invoice; marking FAILED.",
            mark_hitl=False,
            mark_failed=True,
        )

    if requires_hitl and has_invoice:
        return SupervisorDecision(
            next_node="hitl_ledger_worker",
            reason="Validation requires HITL review; routing to hitl_ledger_worker.",
            mark_hitl=True,
            mark_failed=False,
        )

    if parser_attempts <= max_parser_retries:
        return SupervisorDecision(
            next_node="parser_worker",
            reason="Fallback self-correction retry on validation mismatch.",
            mark_hitl=False,
            mark_failed=False,
        )

    return SupervisorDecision(
        next_node="hitl_ledger_worker",
        reason="Retry budget exhausted on validation mismatch; routing to HITL.",
        mark_hitl=True,
        mark_failed=False,
    )


async def llm_recovery_decision(
    state: DocumentProcessingState,
    max_parser_retries: int,
    max_validator_retries: int,
) -> SupervisorDecision:
    """Calls Gemini cluster for structured recovery routing and enforces retry caps."""
    job_status = str(state.get("job_status") or "").upper()
    hitl_status = str(state.get("hitl_status") or "").upper()
    if job_status in _TERMINAL_JOB_STATUSES or hitl_status in _TERMINAL_HITL_STATUSES:
        return SupervisorDecision(
            next_node="end",
            reason=f"Job is already terminal/reviewed (job_status={job_status}, hitl_status={hitl_status}).",
            mark_hitl=False,
            mark_failed=(job_status == "FAILED"),
        )

    parser_attempts = int(state.get("parser_attempts") or 0)
    validator_attempts = int(state.get("validator_attempts") or 0)
    last_error_node = state.get("last_error_node")
    last_error = state.get("last_error")
    validation_report = state.get("validation_report") or {}
    has_invoice = bool(state.get("extracted_invoice"))

    prompt = (
        "You are the Hybrid Supervisor for an autonomous invoice processing engine.\n"
        "Choose next_node from ['parser_worker', 'validator_worker', 'hitl_ledger_worker', 'end'].\n"
        "Set mark_hitl=True when human review is required, and mark_failed=True only when unrecoverable.\n"
        "Never loop infinitely: if validation_report.requires_hitl is True and has_extracted_invoice is True, prefer 'hitl_ledger_worker'.\n"
        "Telemetry:\n"
        f"- job_status: {job_status or 'PROCESSING'}\n"
        f"- hitl_status: {hitl_status or 'NONE'}\n"
        f"- parser_attempts: {parser_attempts} / max {max_parser_retries}\n"
        f"- validator_attempts: {validator_attempts} / max {max_validator_retries}\n"
        f"- last_error_node: {last_error_node}\n"
        f"- last_error: {last_error}\n"
        f"- has_extracted_invoice: {has_invoice}\n"
        f"- validation_report: {validation_report}\n"
    )

    try:
        llm = get_supervisor_llm_cluster(structured_schema=SupervisorDecision)
        raw_decision = await llm.ainvoke(prompt)
        decision = (
            raw_decision
            if isinstance(raw_decision, SupervisorDecision)
            else SupervisorDecision.model_validate(raw_decision)
        )

        # Hard Python guardrails against exceeding retry budgets
        if decision.next_node == "parser_worker" and parser_attempts > max_parser_retries:
            if has_invoice:
                return SupervisorDecision(
                    next_node="hitl_ledger_worker",
                    reason="Clamped parser retry to HITL because parser retry budget is exhausted.",
                    mark_hitl=True,
                    mark_failed=False,
                )
            return SupervisorDecision(
                next_node="end",
                reason=(
                    "Clamped parser retry to end because parser retry budget is exhausted "
                    "without invoice."
                ),
                mark_hitl=False,
                mark_failed=True,
            )

        if decision.next_node == "validator_worker" and (
            not has_invoice or validator_attempts > max_validator_retries
        ):
            if has_invoice:
                return SupervisorDecision(
                    next_node="hitl_ledger_worker",
                    reason="Clamped validator retry to HITL because validator retry budget is exhausted.",
                    mark_hitl=True,
                    mark_failed=False,
                )
            return SupervisorDecision(
                next_node="end",
                reason="Clamped validator route to end because no extracted invoice exists.",
                mark_hitl=False,
                mark_failed=True,
            )

        if decision.next_node == "hitl_ledger_worker":
            return SupervisorDecision(
                next_node="hitl_ledger_worker",
                reason=decision.reason,
                mark_hitl=True,
                mark_failed=False,
            )

        if decision.next_node == "end":
            return SupervisorDecision(
                next_node="end",
                reason=decision.reason,
                mark_hitl=False,
                mark_failed=bool(decision.mark_failed),
            )

        return decision

    except Exception as exc:
        logger.warning(
            "LLM recovery router failed for thread [%s]; using deterministic fallback: %s",
            state.get("thread_id"),
            exc,
        )
        return deterministic_recovery_fallback(state, max_parser_retries, max_validator_retries)