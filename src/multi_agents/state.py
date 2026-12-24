from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

JobPipelineStatus = Literal[
    "PROCESSING",
    "VALIDATED",
    "PENDING_HITL",
    "VERIFIED",
    "REJECTED",
    "FAILED",
]

HitlStatus = Literal[
    "NOT_REQUIRED",
    "AWAITING_REVIEW",
    "APPROVED",
    "REJECTED",
]


class DocumentProcessingState(TypedDict, total=False):
    """Shared LangGraph state persisted across Neon PostgresSaver checkpoints.

    Architectural rules:
    1. Keep all state values strictly JSON/MsgPack-serializable (no raw Pydantic
       objects or raw file bytes). Reconstruct Pydantic models inside nodes via
       `Model.model_validate(...)` when needed.
    2. Download document bytes transiently inside Parser Worker via
       `download_document_bytes(storage_path)` and delete them immediately
       after extraction.
    """

    # Identity & ingestion metadata
    job_id: str
    thread_id: str
    storage_bucket: str
    storage_path: str
    original_filename: str
    mime_type: str
    file_sha256: str

    # Pipeline & retry tracking
    job_status: JobPipelineStatus
    parser_attempts: int
    validator_attempts: int
    max_parser_retries: int
    max_validator_retries: int
    last_error: str | None
    last_error_node: str | None

    # Extraction & validation outputs (JSON-serializable dicts)
    extracted_invoice: dict[str, Any] | None
    raw_extracted_payload: dict[str, Any] | None
    validation_report: dict[str, Any] | None

    # Supervisor routing trace
    supervisor_decision: dict[str, Any] | None
    route_history: Annotated[list[str], operator.add]

    # HITL & final ledger outcome
    hitl_status: HitlStatus
    hitl_prompt: dict[str, Any] | None
    hitl_resume: dict[str, Any] | None
    ledger_result: dict[str, Any] | None
    final_audit_report: dict[str, Any] | None



def build_initial_state(
    *,
    job_id: str,
    thread_id: str,
    storage_bucket: str,
    storage_path: str,
    original_filename: str,
    mime_type: str,
    file_sha256: str,
    max_parser_retries: int = 2,
    max_validator_retries: int = 1,
) -> DocumentProcessingState:
    """Create a clean initial state dictionary for a newly ingested document job."""
    return {
        "job_id": job_id,
        "thread_id": thread_id,
        "storage_bucket": storage_bucket,
        "storage_path": storage_path,
        "original_filename": original_filename,
        "mime_type": mime_type,
        "file_sha256": file_sha256,
        "job_status": "PROCESSING",
        "parser_attempts": 0,
        "validator_attempts": 0,
        "max_parser_retries": max_parser_retries,
        "max_validator_retries": max_validator_retries,
        "last_error": None,
        "last_error_node": None,
        "extracted_invoice": None,
        "raw_extracted_payload": None,
        "validation_report": None,
        "supervisor_decision": None,
        "route_history": [],
        "hitl_status": "NOT_REQUIRED",
        "hitl_prompt": None,
        "hitl_resume": None,
        "ledger_result": None,
        "final_audit_report": None,
    }