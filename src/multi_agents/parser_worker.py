from __future__ import annotations

import asyncio
import base64
import gc
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from src.db_providers.supabase_bucket import download_document_bytes
from src.llm_providers.gemini_clusters import get_robust_llm_cluster
from src.multi_agents.schemas import ExtractedInvoice
from src.multi_agents.state import DocumentProcessingState

_LARGE_DOC_GC_THRESHOLD_BYTES = 2 * 1024 * 1024

_SYSTEM_PROMPT = (
    "You are a precision financial document and invoice parser. "
    "Extract all fields strictly according to the requested schema without fabricating or guessing values. "
    "Rules for missing, blurry, or unreadable data:\n"
    "1. If 'invoice_number' or 'vendor_name' is missing, blurry, cut off, or unreadable, "
    "you MUST return the exact string 'UNKNOWN' (never return an empty string) and lower 'extraction_confidence' accordingly.\n"
    "2. Normalize dates ('invoice_date', 'due_date') to ISO format YYYY-MM-DD when clearly readable; otherwise return null.\n"
    "3. Preserve exact printed numbers for 'subtotal', 'discount_amount', 'tax_amount', 'total_amount', and 'line_items', "
    "verifying arithmetic consistency without altering printed totals.\n"
    "4. Normalize currency symbols accurately (e.g., रू/NRs -> NPR, ₹ -> INR, $ -> USD).\n"
    "5. Log every blurry field, handwritten note, tax ambiguity, or unreadable section in 'extraction_notes'."
)


def _has_nonzero_discrepancy(discrepancy: Any) -> bool:
    if discrepancy in (None, "", 0, 0.0, False):
        return False
    try:
        return abs(float(discrepancy)) > 1e-9
    except (TypeError, ValueError):
        return bool(str(discrepancy).strip())


def _build_self_correction_context(state: DocumentProcessingState, attempt: int) -> str:
    """Extract previous validation issues, supervisor routing notes, or errors for retry attempts."""
    if attempt <= 1:
        return ""

    notes: list[str] = [
        f"This is retry attempt #{attempt}. Review the previous extraction issues carefully and fix them:"
    ]

    prior_invoice = state.get("extracted_invoice")
    if isinstance(prior_invoice, dict) and prior_invoice:
        notes.append(f"- Previous extracted summary: {prior_invoice}")

    validation_report = state.get("validation_report")
    if isinstance(validation_report, dict) and validation_report:
        summary = validation_report.get("summary")
        if summary:
            notes.append(f"- Validation summary: {summary}")

        issues = validation_report.get("issues")
        if isinstance(issues, list) and issues:
            formatted_issues = "; ".join(
                f"[{item.get('code', 'ISSUE')}] {item.get('message', '')}"
                for item in issues
                if isinstance(item, dict)
            )
            if formatted_issues:
                notes.append(f"- Detected validation issues: {formatted_issues}")

        expected_total = validation_report.get("expected_total")
        actual_total = validation_report.get("actual_total")
        discrepancy = validation_report.get("math_discrepancy")
        if _has_nonzero_discrepancy(discrepancy):
            notes.append(
                f"- Math check detail: expected_total={expected_total}, "
                f"actual_total={actual_total}, discrepancy={discrepancy}"
            )

    supervisor_decision = state.get("supervisor_decision")
    if isinstance(supervisor_decision, dict) and supervisor_decision:
        reason = supervisor_decision.get("reason")
        if reason:
            notes.append(f"- Supervisor routing feedback: {reason}")

    last_error = state.get("last_error")
    if last_error:
        notes.append(f"- Previous error: {last_error}")

    return "\n".join(notes)


async def parser_worker(state: DocumentProcessingState) -> dict[str, Any]:
    """Parser Worker: non-blocking download, Gemini extraction with retry self-correction, strict cleanup.

    Strict boundary: 0 MCP tools. Never stores raw file bytes or base64 strings in LangGraph state.
    """
    attempts = int(state.get("parser_attempts") or 0) + 1
    storage_path = str(state.get("storage_path") or "").strip()
    mime_type = str(state.get("mime_type") or "").strip() or "application/pdf"
    filename = str(state.get("original_filename") or "").strip() or "document"

    if not storage_path:
        return {
            "parser_attempts": attempts,
            "last_error": "Missing storage_path in DocumentProcessingState",
            "last_error_node": "parser_worker",
            "route_history": ["parser_worker"],
        }

    file_bytes: bytes | bytearray | None = None
    raw_bytes: bytes | None = None
    encoded_b64: str | None = None
    downloaded_size = 0

    try:
        file_bytes = await asyncio.to_thread(download_document_bytes, storage_path)
        if not isinstance(file_bytes, (bytes, bytearray)) or len(file_bytes) == 0:
            raise ValueError(f"Downloaded empty byte stream from storage_path={storage_path!r}")

        raw_bytes = bytes(file_bytes)
        downloaded_size = len(raw_bytes)
        encoded_b64 = base64.b64encode(raw_bytes).decode("utf-8")

        llm = get_robust_llm_cluster(structured_schema=ExtractedInvoice)

        correction_block = _build_self_correction_context(state, attempts)
        user_prompt = (
            f"Parse this document ({filename}, mime_type={mime_type}) "
            "and return structured invoice data."
        )
        if correction_block:
            user_prompt = f"{user_prompt}\n\n{correction_block}"

        messages = [
            SystemMessage(content=_SYSTEM_PROMPT),
            HumanMessage(
                content=[
                    {"type": "text", "text": user_prompt},
                    {
                        "type": "media",
                        "mime_type": mime_type,
                        "data": encoded_b64,
                    },
                ]
            ),
        ]

        parsed: ExtractedInvoice = await llm.ainvoke(messages)
        if not isinstance(parsed, ExtractedInvoice):
            parsed = ExtractedInvoice.model_validate(parsed)

        serialized = parsed.model_dump(mode="json")
        return {
            "parser_attempts": attempts,
            "extracted_invoice": serialized,
            "raw_extracted_payload": serialized,
            "last_error": None,
            "last_error_node": None,
            "job_status": "PROCESSING",
            "route_history": ["parser_worker"],
        }

    except Exception as exc:
        return {
            "parser_attempts": attempts,
            "last_error": f"Parser error on attempt {attempts}: {exc}",
            "last_error_node": "parser_worker",
            "route_history": ["parser_worker"],
        }
    finally:
        encoded_b64 = None
        raw_bytes = None
        file_bytes = None
        del encoded_b64, raw_bytes, file_bytes
        if downloaded_size > _LARGE_DOC_GC_THRESHOLD_BYTES:
            gc.collect()