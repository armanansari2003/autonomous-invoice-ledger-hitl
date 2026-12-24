from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

_CURRENCY_SYMBOL_MAP: dict[str, str] = {
    "₹": "INR",
    "INR": "INR",
    "रू": "NPR",
    "रु": "NPR",
    "रु.": "NPR",
    "NPR": "NPR",
    "NRS": "NPR",
    "NRS.": "NPR",
    "N.RS.": "NPR",
    "$": "USD",
    "USD": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "RS": "NPR",
    "RS.": "NPR",
}


def _to_decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    """Safely convert numeric/string inputs into Decimal without float binary noise."""
    if value is None:
        return default
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal value: {value!r}") from exc


class LineItem(BaseModel):
    """Individual invoice or document line item."""

    description: str = Field(..., min_length=1, description="Item description or service name")
    quantity: float = Field(default=1.0, ge=0.0, description="Item quantity")
    unit_price: float = Field(default=0.0, ge=0.0, description="Price per unit")
    line_total: float = Field(default=0.0, ge=0.0, description="Total for this line item")
    tax_rate: float | None = Field(default=None, ge=0.0, description="Optional tax percentage")
    sku: str | None = Field(default=None, description="Optional item code or SKU")

    @field_validator("quantity", "unit_price", "line_total", mode="before")
    @classmethod
    def _coerce_required_amounts(cls, value: Any) -> Decimal:
        return _to_decimal(value, Decimal("0"))

    @field_validator("tax_rate", mode="before")
    @classmethod
    def _coerce_optional_tax_rate(cls, value: Any) -> Decimal | None:
        if value is None:
            return None
        return _to_decimal(value)

    @model_validator(mode="after")
    def _compute_line_total_if_missing(self) -> LineItem:
        qty = _to_decimal(self.quantity)
        price = _to_decimal(self.unit_price)
        total = _to_decimal(self.line_total)
        if total == Decimal("0") and qty > Decimal("0") and price > Decimal("0"):
            self.line_total = float((qty * price).quantize(Decimal("0.01")))
        return self


class ExtractedInvoice(BaseModel):
    """Structured output contract returned by Parser Worker via Gemini Vision."""

    document_type: str = Field(default="invoice", min_length=1, description="e.g. invoice, receipt, credit_note")
    invoice_number: str = Field(..., min_length=1, description="Invoice or document reference number")
    vendor_name: str = Field(..., min_length=1, description="Supplier or vendor legal/trading name")
    vendor_tax_id: str | None = Field(default=None, description="GST/VAT/PAN/TIN or tax ID if present")
    invoice_date: str | None = Field(default=None, description="ISO date YYYY-MM-DD or raw date string")
    due_date: str | None = Field(default=None, description="Due date YYYY-MM-DD or raw date string")
    currency: str = Field(default="USD", min_length=1, max_length=10, description="Currency code or symbol like USD, INR, NPR, ₹, $")

    subtotal: float = Field(default=0.0, ge=0.0, description="Amount before discount and tax")
    discount_amount: float = Field(default=0.0, ge=0.0, description="Total discount applied")
    tax_amount: float = Field(default=0.0, ge=0.0, description="Total tax amount")
    total_amount: float = Field(..., ge=0.0, description="Final payable total amount")

    line_items: list[LineItem] = Field(default_factory=list, description="Extracted line items")
    extraction_confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Model confidence score 0.0-1.0")
    extraction_notes: list[str] = Field(default_factory=list, description="Warnings or ambiguities noticed during parsing")

    @field_validator("subtotal", "discount_amount", "tax_amount", "total_amount", mode="before")
    @classmethod
    def _coerce_invoice_amounts(cls, value: Any) -> Decimal:
        return _to_decimal(value, Decimal("0"))

    @field_validator("currency", mode="before")
    @classmethod
    def _normalize_currency(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("Currency must be a string")
        cleaned = value.strip().upper()
        if cleaned in _CURRENCY_SYMBOL_MAP:
            return _CURRENCY_SYMBOL_MAP[cleaned]
        for symbol, code in _CURRENCY_SYMBOL_MAP.items():
            if symbol in cleaned:
                return code
        return cleaned

    def to_ledger_payload(self) -> dict[str, Any]:
        """Convert validated/approved invoice fields into JSON-safe dict for MCP commit_verified_invoice_tool."""
        return {
            "document_type": self.document_type,
            "invoice_number": self.invoice_number,
            "vendor_name": self.vendor_name,
            "vendor_tax_id": self.vendor_tax_id,
            "invoice_date": self.invoice_date,
            "due_date": self.due_date,
            "currency": self.currency,
            "subtotal": str(_to_decimal(self.subtotal)),
            "discount_amount": str(_to_decimal(self.discount_amount)),
            "tax_amount": str(_to_decimal(self.tax_amount)),
            "total_amount": str(_to_decimal(self.total_amount)),
            "line_items": [
                {
                    "description": item.description,
                    "quantity": str(_to_decimal(item.quantity)),
                    "unit_price": str(_to_decimal(item.unit_price)),
                    "line_total": str(_to_decimal(item.line_total)),
                    "tax_rate": str(_to_decimal(item.tax_rate)) if item.tax_rate is not None else None,
                    "sku": item.sku,
                }
                for item in self.line_items
            ],
        }


class ValidationIssue(BaseModel):
    """Single deterministic or duplicate check finding."""

    code: str = Field(..., description="e.g. MATH_MISMATCH, LINE_ITEMS_SUM_MISMATCH, DUPLICATE_INVOICE, MISSING_FIELD")
    severity: Literal["INFO", "WARNING", "ERROR"] = Field(default="ERROR")
    message: str = Field(..., description="Human-readable explanation of the issue")
    field_name: str | None = Field(default=None, description="Affected field if applicable")


class ValidationReport(BaseModel):
    """Result produced by Validator Worker (math checks + MCP duplicate check)."""

    is_valid: bool = Field(..., description="True only when math is consistent and no blocking errors exist")
    requires_hitl: bool = Field(..., description="True when human review is needed (duplicate, math mismatch, low confidence)")
    is_duplicate: bool = Field(default=False, description="True if MCP duplicate check found an existing record")
    duplicate_status: str = Field(default="CLEAR", description="Status returned by check_business_duplicate_tool")
    existing_record: dict[str, Any] | None = Field(default=None, description="Existing duplicate record summary if found")

    line_items_sum: float = Field(default=0.0)
    expected_total: float = Field(default=0.0)
    actual_total: float = Field(default=0.0)
    math_discrepancy: float = Field(default=0.0)

    issues: list[ValidationIssue] = Field(default_factory=list)
    summary: str = Field(default="", description="Concise validation summary")

    @field_validator("line_items_sum", "expected_total", "actual_total", "math_discrepancy", mode="before")
    @classmethod
    def _coerce_report_amounts(cls, value: Any) -> Decimal:
        return _to_decimal(value, Decimal("0"))


class SupervisorDecision(BaseModel):
    """Routing decision made by Hybrid Supervisor (deterministic fast-path or Gemini LLM fallback)."""

    next_node: Literal["parser_worker", "validator_worker", "hitl_ledger_worker", "end"] = Field(
        ..., description="Next graph node to execute"
    )
    reason: str = Field(..., min_length=1, description="Why this route was selected")
    mark_hitl: bool = Field(default=False, description="Whether job should enter PENDING_HITL before interrupt/action")
    mark_failed: bool = Field(default=False, description="Whether job should transition to FAILED")
    failure_reason: str | None = Field(default=None, description="Failure reason if mark_failed is True")
    used_llm_fallback: bool = Field(default=False, description="True if Gemini supervisor LLM was invoked")


class HitlResumeDecision(BaseModel):
    """Payload provided when resuming a paused HITL graph run."""

    action: Literal["APPROVE", "REJECT"] = Field(..., description="Approve and commit to ledger, or reject job")
    reviewed_by: str = Field(..., min_length=1, description="Reviewer user ID or email")
    reason: str = Field(default="", description="Approval note or rejection reason")
    corrected_invoice: dict[str, Any] | None = Field(
        default=None, description="Optional edited invoice fields before committing"
    )