from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from src.multi_agents.state import DocumentProcessingState

_MATH_TOLERANCE = Decimal("0.05")


def _to_decimal_or_none(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None


def build_final_audit_report(state: DocumentProcessingState, final_status: str) -> dict[str, Any]:
    """Generates executive summary, 5-item verification checklist, and route trace."""
    invoice = state.get("extracted_invoice") or {}
    validation = state.get("validation_report") or {}
    resume = state.get("hitl_resume") or {}
    ledger = state.get("ledger_result") or {}
    route_history = list(state.get("route_history") or [])

    thread_id = str(state.get("thread_id") or "")
    job_id = state.get("job_id")
    invoice_number = str(invoice.get("invoice_number") or "N/A")
    vendor_name = str(invoice.get("vendor_name") or "Unknown Vendor")
    currency = str(invoice.get("currency") or "USD").upper()
    total_amount = invoice.get("total_amount", "0.00")

    reviewed_by = (
        resume.get("reviewed_by")
        or ledger.get("approved_by")
        or ("AUTONOMOUS_ENGINE" if final_status == "VERIFIED" else "REVIEWER")
    )
    ledger_id = ledger.get("verified_invoice_id") or ledger.get("ledger_id") or ledger.get("id")
    issues = validation.get("issues") or []
    flagged_issues_count = (
        len(issues)
        if isinstance(issues, list)
        else int(validation.get("flagged_issues_count") or 0)
    )

    summary = (
        f"[{final_status}] Invoice {invoice_number} from {vendor_name} "
        f"({currency} {total_amount}) — handled by {reviewed_by}."
    )

    # 1. SHA-256 Ingestion & Private Vault Storage
    has_vault = bool(state.get("storage_path") and state.get("file_sha256"))
    step_1 = {
        "step": "SHA-256 Ingestion & Private Vault Storage",
        "status": "PASS" if has_vault else "WARN",
        "detail": (
            f"Bucket={state.get('storage_bucket') or 'N/A'}, "
            f"Path={state.get('storage_path') or 'N/A'}, "
            f"SHA256={'present' if state.get('file_sha256') else 'missing'}"
        ),
    }

    # 2. Structured Vision Extraction
    attempts = int(state.get("parser_attempts") or 0)
    confidence = invoice.get("extraction_confidence", "N/A")
    if invoice and attempts >= 1:
        step_2_status = "PASS"
    elif invoice:
        step_2_status = "WARN"
    else:
        step_2_status = "FAIL"
    step_2 = {
        "step": "Structured Vision Extraction",
        "status": step_2_status,
        "detail": f"Attempts={attempts}, Confidence={confidence}",
    }

    # 3. Deterministic Arithmetic Audit (math_discrepancy <= 0.05)
    discrepancy_dec = _to_decimal_or_none(validation.get("math_discrepancy"))
    if discrepancy_dec is None:
        expected_dec = _to_decimal_or_none(validation.get("expected_total"))
        actual_dec = _to_decimal_or_none(
            validation.get("actual_total")
            if validation.get("actual_total") is not None
            else total_amount
        )
        if expected_dec is not None and actual_dec is not None:
            discrepancy_dec = abs(expected_dec - actual_dec)

    if discrepancy_dec is not None:
        math_ok = discrepancy_dec <= _MATH_TOLERANCE
        step_3 = {
            "step": "Deterministic Arithmetic Audit",
            "status": "PASS" if math_ok else "WARN",
            "detail": f"Discrepancy={discrepancy_dec} (tolerance <= {_MATH_TOLERANCE})",
        }
    else:
        math_valid = validation.get("math_valid")
        step_3 = {
            "step": "Deterministic Arithmetic Audit",
            "status": "PASS" if math_valid is True else "WARN",
            "detail": f"math_valid={math_valid}",
        }

    # 4. Business Duplicate Gate
    is_duplicate = bool(validation.get("is_duplicate", False))
    step_4 = {
        "step": "Business Duplicate Gate",
        "status": "FAIL" if is_duplicate else "PASS",
        "detail": (
            f"Duplicate match: {validation.get('existing_record')}"
            if is_duplicate
            else "No duplicate invoice or SHA-256 match found."
        ),
    }

    # 5. Final Ledger & Reviewer Sign-Off
    if final_status == "VERIFIED":
        step_5 = {
            "step": "Final Ledger & Reviewer Sign-Off",
            "status": "PASS",
            "detail": f"Verified by {reviewed_by} (ledger_id={ledger_id or 'N/A'})",
        }
    else:
        reason = resume.get("reason") or ledger.get("rejection_reason") or "Rejected during review."
        step_5 = {
            "step": "Final Ledger & Reviewer Sign-Off",
            "status": "FAIL",
            "detail": f"Rejected by {reviewed_by}: {reason}",
        }

    return {
        "final_status": final_status,
        "thread_id": thread_id,
        "job_id": job_id,
        "reviewed_by": reviewed_by,
        "ledger_id": ledger_id,
        "flagged_issues_count": flagged_issues_count,
        "summary": summary,
        "checklist": [step_1, step_2, step_3, step_4, step_5],
        "route_trace": route_history + ["supervisor"],
    }