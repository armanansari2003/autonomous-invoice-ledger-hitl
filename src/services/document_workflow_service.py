from __future__ import annotations

import logging
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from src.multi_agents.graph import get_compiled_graph
from src.multi_agents.hitl_state_sync import fail_processing_job
from src.multi_agents.schemas import HitlResumeDecision
from src.multi_agents.state import DocumentProcessingState
from src.config import get_db_settings

logger = logging.getLogger(__name__)

_DEFAULT_RECURSION_LIMIT = 20

## LangGraph + LangSmith Workflow Utilities
def _build_langgraph_run_config(
    *,
    thread_id: str,
    recursion_limit: int,
    run_type: str,
    extra_tags: list[str] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Production-grade RunnableConfig builder for LangGraph + LangSmith tracing.
    Standardizes thread checkpointing, environment tags, and searchable trace metadata.
    """
    env_name = str(getattr(get_db_settings(), "app_env", "local") or "local").strip()
    clean_run_type = (run_type or "run").strip()
    raw_tags = ["autonomous-invoice-engine", f"env:{env_name}", clean_run_type]
    if extra_tags:
        raw_tags.extend(str(t).strip() for t in extra_tags if t and str(t).strip())
    tags = list(dict.fromkeys(raw_tags))

    metadata: dict[str, Any] = {
        "thread_id": thread_id,
        "environment": env_name,
        "run_type": clean_run_type,
    }
    if extra_metadata:
        metadata.update({k: v for k, v in extra_metadata.items() if v is not None})

    return {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": recursion_limit,
        "run_name": f"invoice-{clean_run_type}:{thread_id}",
        "tags": tags,
        "metadata": metadata,
    }

def _extract_interrupt_payload(raw_result: dict[str, Any]) -> Any:
    """Safely extracts the payload from LangGraph's `__interrupt__` tuple/list."""
    interrupts = raw_result.get("__interrupt__")
    if not interrupts:
        return None
    first = interrupts[0]
    return getattr(first, "value", first)
#=====================================================================================================

async def run_document_workflow(
    initial_state: DocumentProcessingState,
    custom_checkpointer: BaseCheckpointSaver | None = None,
    recursion_limit: int = _DEFAULT_RECURSION_LIMIT,
) -> dict[str, Any]:
    """
    Starts a newly ingested document job through the LangGraph multi-agent workflow.
    Returns `PENDING_HITL` if paused for human review, or terminal status otherwise.
    """
    thread_id = str(initial_state.get("thread_id") or "").strip()
    if not thread_id:
        raise ValueError("`initial_state['thread_id']` is required to run workflow.")

    config = _build_langgraph_run_config(
        thread_id=thread_id,
        recursion_limit=recursion_limit,
        run_type="ingest",
        extra_metadata={
           "job_id": initial_state.get("job_id"),
           "original_filename": initial_state.get("original_filename"),
           "mime_type": initial_state.get("mime_type"),
        },
    )

    try:
        graph = await get_compiled_graph(custom_checkpointer=custom_checkpointer)
        result: dict[str, Any] = await graph.ainvoke(initial_state, config=config)

        interrupt_payload = _extract_interrupt_payload(result)
        if interrupt_payload is not None:
            logger.info("Workflow paused for HITL review on thread_id=%s", thread_id)
            return {
                "thread_id": thread_id,
                "job_id": result.get("job_id") or initial_state.get("job_id"),
                "status": "PENDING_HITL",
                "is_interrupted": True,
                "interrupt_payload": interrupt_payload,
                "extracted_invoice": result.get("extracted_invoice"),
                "validation_report": result.get("validation_report"),
                "final_audit_report": None,
            }

        final_status = str(result.get("job_status") or "FAILED")
        logger.info("Workflow completed on thread_id=%s with status=%s", thread_id, final_status)
        return {
            "thread_id": thread_id,
            "job_id": result.get("job_id") or initial_state.get("job_id"),
            "status": final_status,
            "is_interrupted": False,
            "interrupt_payload": None,
            "extracted_invoice": result.get("extracted_invoice"),
            "validation_report": result.get("validation_report"),
            "ledger_result": result.get("ledger_result"),
            "final_audit_report": result.get("final_audit_report"),
            "last_error": result.get("last_error"),
        }

    except Exception as exc:
        logger.exception("Unhandled crash in run_document_workflow for thread_id=%s", thread_id)
        try:
            await fail_processing_job(thread_id, f"Workflow execution crash: {exc}")
        except Exception as db_exc:
            logger.error("Failed to mark thread_id=%s as FAILED in DB: %s", thread_id, db_exc)
        raise


async def resume_document_workflow(
    thread_id: str,
    resume_payload: dict[str, Any],
    custom_checkpointer: BaseCheckpointSaver | None = None,
    recursion_limit: int = _DEFAULT_RECURSION_LIMIT,
) -> dict[str, Any]:
    """
    Resumes a paused HITL workflow using LangGraph `Command(resume=...)`.
    Validates decision, verifies active pause state, and executes resume flow.
    """
    clean_thread_id = (thread_id or "").strip()
    if not clean_thread_id:
        raise ValueError("`thread_id` is required to resume workflow.")

    decision = HitlResumeDecision.model_validate(resume_payload)

    config = _build_langgraph_run_config(
        thread_id=clean_thread_id,
        recursion_limit=recursion_limit,
        run_type="hitl-resume",
        extra_tags=[f"action:{decision.action.lower()}"],
        extra_metadata={
            "reviewed_by": decision.reviewed_by,
            "action": decision.action,
            "has_corrections": bool(decision.corrected_invoice),
        },
    )


    graph = await get_compiled_graph(custom_checkpointer=custom_checkpointer)
    snapshot = await graph.aget_state(config)

    if snapshot is None or not snapshot.values:
        raise LookupError(f"No workflow checkpoint found for thread_id={clean_thread_id!r}.")

    if not snapshot.next:
        current_status = snapshot.values.get("job_status", "UNKNOWN")
        raise ValueError(
            f"Workflow for thread_id={clean_thread_id!r} is not paused for HITL "
            f"(current status={current_status!r})."
        )

    try:
        result: dict[str, Any] = await graph.ainvoke(
            Command(resume=decision.model_dump(mode="json")),
            config=config,
        )
    except Exception as exc:
        logger.exception("Unhandled crash in resume_document_workflow for thread_id=%s", clean_thread_id)
        try:
            await fail_processing_job(clean_thread_id, f"Workflow resume crash: {exc}")
        except Exception as db_exc:
            logger.error("Failed to mark thread_id=%s as FAILED in DB: %s", clean_thread_id, db_exc)
        raise

    safe_result: dict[str, Any] = result if isinstance(result, dict) else {}

    raw_action = str(getattr(decision, "action", "") or "").strip().upper()
    raw_job_status = str(safe_result.get("job_status") or "").strip().upper()

    if raw_job_status in {"VERIFIED", "REJECTED"}:
        final_status = raw_job_status
    elif raw_job_status:
        final_status = raw_job_status
    elif raw_action == "APPROVE":
        final_status = "VERIFIED"
    elif raw_action == "REJECT":
        final_status = "REJECTED"
    else:
        final_status = "PENDING_HITL"

    logger.info(
        "Resumed workflow on thread_id=%s -> final status=%s (action=%s, by=%s)",
        clean_thread_id,
        final_status,
        raw_action or decision.action,
        decision.reviewed_by,
    )

    if final_status in {"VERIFIED", "REJECTED"}:
        try:
            from src.channels.notifier import notify_channel_hitl_decision

            invoice_payload = safe_result.get("extracted_invoice")
            await notify_channel_hitl_decision(
                thread_id=clean_thread_id,
                final_status=final_status,
                reviewed_by=decision.reviewed_by,
                reason=decision.reason,
                extracted_invoice=invoice_payload if isinstance(invoice_payload, dict) else None,
            )
        except Exception as notify_exc:
            logger.warning(
                "Post-HITL channel notification skipped for thread_id=%s: %s",
                clean_thread_id,
                notify_exc,
            )

    return {
        "thread_id": clean_thread_id,
        "job_id": safe_result.get("job_id"),
        "status": final_status,
        "hitl_status": safe_result.get("hitl_status"),
        "extracted_invoice": safe_result.get("extracted_invoice"),
        "ledger_result": safe_result.get("ledger_result"),
        "final_audit_report": safe_result.get("final_audit_report"),
        "last_error": safe_result.get("last_error"),
    }

async def get_workflow_state_snapshot(
    thread_id: str,
    custom_checkpointer: BaseCheckpointSaver | None = None,
) -> dict[str, Any] | None:
    """
    Reads the current persisted checkpoint state for UI/status inspection.
    Returns `None` if no checkpoint exists for `thread_id`.
    """
    clean_thread_id = (thread_id or "").strip()
    if not clean_thread_id:
        raise ValueError("`thread_id` is required to fetch workflow state.")

    config: dict[str, Any] = {"configurable": {"thread_id": clean_thread_id}}
    graph = await get_compiled_graph(custom_checkpointer=custom_checkpointer)
    snapshot = await graph.aget_state(config)

    if snapshot is None or not snapshot.values:
        return None

    values: dict[str, Any] = dict(snapshot.values)
    pending_interrupt = None
    if snapshot.tasks:
        for task in snapshot.tasks:
            if getattr(task, "interrupts", None):
                first_int = task.interrupts[0]
                pending_interrupt = getattr(first_int, "value", first_int)
                break

    is_interrupted = bool(snapshot.next)
    raw_job_status = values.get("job_status")
    hitl_status = values.get("hitl_status")

    effective_job_status = (
        "PENDING_HITL"
        if is_interrupted and (raw_job_status == "PROCESSING" or hitl_status == "AWAITING_REVIEW")
        else raw_job_status
    )

    return {
        "thread_id": clean_thread_id,
        "job_id": values.get("job_id"),
        "job_status": effective_job_status,
        "hitl_status": hitl_status,
        "is_interrupted": is_interrupted,
        "next_nodes": list(snapshot.next or ()),
        "pending_hitl_prompt": pending_interrupt or values.get("hitl_prompt"),
        "extracted_invoice": values.get("extracted_invoice"),
        "validation_report": values.get("validation_report"),
        "ledger_result": values.get("ledger_result"),
        "final_audit_report": values.get("final_audit_report"),
        "route_history": values.get("route_history", []),
        "last_error": values.get("last_error"),
    }