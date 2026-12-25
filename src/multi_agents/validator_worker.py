from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from src.mcp_server.mcp_manager import get_mcp_manager
from src.multi_agents.schemas import (
    ExtractedInvoice,
    ValidationIssue,
    ValidationReport,
)
from src.multi_agents.state import DocumentProcessingState

_MATH_TOLERANCE = Decimal("0.05")
_MIN_CONFIDENCE_THRESHOLD = 0.80


def _to_dec(val: Any, default: Decimal = Decimal("0")) -> Decimal:
    if val is None:
        return default
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return default


async def validator_worker(state: DocumentProcessingState) -> dict[str, Any]:
    """Validator Worker: deterministic Python math checks + RBAC-enforced MCP duplicate check.

    Strict boundary: routes MCP call through `get_mcp_manager()` with role='validator'.
    """
    attempts = int(state.get("validator_attempts", 0)) + 1
    raw_invoice = state.get("extracted_invoice")

    if not raw_invoice:
        return {
            "validator_attempts": attempts,
            "last_error": "Cannot validate: extracted_invoice is missing from state",
            "last_error_node": "validator_worker",
            "route_history": ["validator_worker"],
        }

    try:
        invoice = ExtractedInvoice.model_validate(raw_invoice)
        issues: list[ValidationIssue] = []

        # 0. Check for blurry/unreadable critical fields ('UNKNOWN' fallback from Parser)
        if invoice.vendor_name.strip().upper() == "UNKNOWN":
            issues.append(
                ValidationIssue(
                    code="UNREADABLE_VENDOR_NAME",
                    severity="ERROR",
                    field_name="vendor_name",
                    message="Vendor name could not be read clearly from the document.",
                )
            )
        if invoice.invoice_number.strip().upper() == "UNKNOWN":
            issues.append(
                ValidationIssue(
                    code="UNREADABLE_INVOICE_NUMBER",
                    severity="ERROR",
                    field_name="invoice_number",
                    message="Invoice number could not be read clearly from the document.",
                )
            )

        
        # 1. Line-item level and sum math checks (discount & tax-rate aware)
        line_items_sum = Decimal("0")
        for idx, item in enumerate(invoice.line_items):
         qty = _to_dec(item.quantity)
         price = _to_dec(item.unit_price)
         line_tot = _to_dec(item.line_total)

         if qty > Decimal("0") and price > Decimal("0") and line_tot > Decimal("0"):
             base_line = (qty * price).quantize(Decimal("0.01"))
             candidates = {base_line}

             line_disc = _to_dec(getattr(item, "discount_amount", None) or 0)
             net_base = max(Decimal("0.00"), (base_line - line_disc).quantize(Decimal("0.01")))
             candidates.add(net_base)

             line_disc_rate = getattr(item, "discount_rate", None)
             pct_base = net_base
             if line_disc_rate is not None:
                 d_rate = _to_dec(line_disc_rate)
                 pct_base = (base_line * (Decimal("1") - (d_rate / Decimal("100")))).quantize(
                     Decimal("0.01")
                 )
                 candidates.add(pct_base)

             if item.tax_rate is not None:
                 rate = _to_dec(item.tax_rate)
                 tax_mult = Decimal("1") + (rate / Decimal("100"))
                 for taxable in (base_line, net_base, pct_base):
                     candidates.add((taxable * tax_mult).quantize(Decimal("0.01")))

             if min(abs(line_tot - cand) for cand in candidates) > _MATH_TOLERANCE:
                 issues.append(
                     ValidationIssue(
                         code="LINE_ITEM_CALC_MISMATCH",
                         severity="WARNING",
                         field_name=f"line_items[{idx}].line_total",
                         message=(
                             f"Line {idx + 1} ({item.description}): total {line_tot} differs "
                             f"from expected line total ({base_line})"
                         ),
                     )
                 )
         line_items_sum += line_tot

        subtotal = _to_dec(invoice.subtotal)
        discount = _to_dec(invoice.discount_amount)
        tax = _to_dec(invoice.tax_amount)
        actual_total = _to_dec(invoice.total_amount)

        base_amount = subtotal if subtotal > Decimal("0") else line_items_sum
        if subtotal > Decimal("0") and invoice.line_items:
         sum_candidates = {
             subtotal,
             max(Decimal("0.00"), subtotal - discount),
             subtotal + tax,
             max(Decimal("0.00"), subtotal - discount + tax),
         }
         if min(abs(line_items_sum - cand) for cand in sum_candidates) > _MATH_TOLERANCE:
             issues.append(
                 ValidationIssue(
                     code="LINE_ITEMS_SUM_MISMATCH",
                     severity="WARNING",
                     field_name="subtotal",
                     message=(
                         f"Line items sum ({line_items_sum}) differs from "
                         f"subtotal ({subtotal})"
                     ),
                 )
             )

        # 2. Invoice total check + zero/non-positive total guard for non-credit documents
        expected_total = (base_amount - discount + tax).quantize(Decimal("0.01"))
        discrepancy = abs(actual_total - expected_total)
        math_ok = discrepancy <= _MATH_TOLERANCE

        doc_type = invoice.document_type.strip().lower()
        if actual_total <= Decimal("0") and doc_type not in ("credit_note", "debit_note"):
            math_ok = False
            issues.append(
                ValidationIssue(
                    code="ZERO_OR_NEGATIVE_TOTAL",
                    severity="ERROR",
                    field_name="total_amount",
                    message=f"Non-positive total_amount ({actual_total}) on document_type={invoice.document_type!r}.",
                )
            )
        elif not math_ok:
            issues.append(
                ValidationIssue(
                    code="MATH_MISMATCH",
                    severity="ERROR",
                    field_name="total_amount",
                    message=(
                        f"Actual total ({actual_total}) != expected ({expected_total}) "
                        f"[base={base_amount}, discount={discount}, tax={tax}]"
                    ),
                )
            )

        # 3. Extraction confidence check
        if invoice.extraction_confidence < _MIN_CONFIDENCE_THRESHOLD:
            issues.append(
                ValidationIssue(
                    code="LOW_EXTRACTION_CONFIDENCE",
                    severity="WARNING",
                    field_name="extraction_confidence",
                    message=(
                        f"Extraction confidence {invoice.extraction_confidence:.2f} is below "
                        f"threshold {_MIN_CONFIDENCE_THRESHOLD:.2f}"
                    ),
                )
            )

        # 4. Duplicate check via Zero-Trust MCPToolManager (role='validator')
        dup_status = "SKIPPED_UNREADABLE"
        is_duplicate = False
        existing_record: dict[str, Any] | None = None

        if (
            invoice.vendor_name.strip().upper() != "UNKNOWN"
            and invoice.invoice_number.strip().upper() != "UNKNOWN"
        ):
            mcp_mgr = get_mcp_manager()
            dup_resp = await mcp_mgr.execute_tool(
                role="validator",
                tool_name="check_business_duplicate_tool",
                arguments={
                    "vendor_name": invoice.vendor_name,
                    "invoice_number": invoice.invoice_number,
                },
            )
            dup_status = str(dup_resp.get("status", "CLEAR"))

            # Transient MCP error -> surface in last_error so Supervisor can retry validator_worker
            if dup_status == "RETRYABLE_ERROR":
                err_msg = str(dup_resp.get("message", "Retryable MCP error during duplicate check"))
                return {
                    "validator_attempts": attempts,
                    "last_error": f"Validator MCP retryable error on attempt {attempts}: {err_msg}",
                    "last_error_node": "validator_worker",
                    "route_history": ["validator_worker"],
                }

            is_duplicate = bool(dup_resp.get("is_duplicate", False))
            existing_record = dup_resp.get("existing_record")

            if is_duplicate or dup_status == "DUPLICATE_FOUND":
                issues.append(
                    ValidationIssue(
                        code="DUPLICATE_INVOICE",
                        severity="ERROR",
                        field_name="invoice_number",
                        message=(
                            f"Duplicate invoice detected for vendor={invoice.vendor_name!r}, "
                            f"invoice_number={invoice.invoice_number!r}"
                        ),
                    )
                )
            elif dup_status in ("FATAL_ERROR", "INVALID_INPUT", "SECURITY_DENIED"):
                issues.append(
                    ValidationIssue(
                        code=f"MCP_{dup_status}",
                        severity="ERROR",
                        field_name="invoice_number",
                        message=str(dup_resp.get("message", "Duplicate check failed")),
                    )
                )

        has_error = any(issue.severity == "ERROR" for issue in issues)
        has_warning = any(issue.severity == "WARNING" for issue in issues)
        is_valid = math_ok and not has_error and not is_duplicate
        requires_hitl = not is_valid or has_warning or is_duplicate

        summary = (
            "Validation passed with no blocking issues."
            if is_valid and not requires_hitl
            else f"Validation flagged {len(issues)} issue(s); requires_hitl={requires_hitl}."
        )

        report = ValidationReport(
            is_valid=is_valid,
            requires_hitl=requires_hitl,
            is_duplicate=is_duplicate,
            duplicate_status=dup_status,
            existing_record=existing_record,
            line_items_sum=line_items_sum,
            expected_total=expected_total,
            actual_total=actual_total,
            math_discrepancy=discrepancy,
            issues=issues,
            summary=summary,
        )

        return {
            "validator_attempts": attempts,
            "validation_report": report.model_dump(mode="json"),
            "job_status": "VALIDATED" if is_valid else "PROCESSING",
            "last_error": None,
            "last_error_node": None,
            "route_history": ["validator_worker"],
        }

    except Exception as exc:
        return {
            "validator_attempts": attempts,
            "last_error": f"Validator error on attempt {attempts}: {exc}",
            "last_error_node": "validator_worker",
            "route_history": ["validator_worker"],
        }