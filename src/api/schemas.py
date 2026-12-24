from __future__ import annotations

from typing import Any, Literal
from datetime import date
from pydantic import BaseModel, Field, field_validator, model_validator


class IngestResponse(BaseModel):
    """Response returned when a document passes Stage 1 validation, deduplication, and storage."""

    job_id: str = Field(..., description="Unique UUID of the job in Neon document_jobs table")
    thread_id: str = Field(..., description="Execution thread ID for downstream LangGraph HITL tracking")
    status: str = Field(default="PROCESSING", description="Current pipeline state")
    file_sha256: str = Field(..., description="Deterministic SHA-256 fingerprint of the uploaded file")
    storage_bucket: str = Field(..., description="Private Supabase bucket where the file is archived")
    storage_path: str = Field(..., description="Object path inside the Supabase bucket")
    signed_url: str = Field(..., description="Temporary time-limited URL for secure preview/OCR")
    ingest_source: str = Field(default="API_UPLOAD", description="Inbound channel source (API_UPLOAD, TELEGRAM, etc.)")


class ErrorResponse(BaseModel):
    """Standardized error payload for 400, 409, 502, and 503 responses."""

    detail: str = Field(..., description="Human-readable error explanation")
    existing_record: dict[str, Any] | None = Field(
        default=None,
        description="Included on 409 Conflict when an identical file already exists",
    )


class HealthResponse(BaseModel):
    """System liveness check response."""

    status: str = Field(default="healthy")
    environment: str
    checkpointer_healthy: bool | None = Field(
        default=None,
        description="Optional Neon checkpointer pool health status",
    )


class HitlResumeRequest(BaseModel):
    """Accountant approval/rejection payload for resuming a paused HITL workflow."""

    action: Literal["APPROVE", "REJECT"] = Field(
        ...,
        description="Accountant decision: APPROVE to post to ledger or REJECT to discard",
    )
    reviewed_by: str = Field(
        ...,
        min_length=2,
        description="Identifier or email of the reviewing accountant",
    )
    reason: str = Field(
        default="",
        description="Approval note or mandatory rejection reason",
    )
    corrected_invoice: dict[str, Any] | None = Field(
        default=None,
        description="Optional corrected invoice fields edited by the accountant prior to commit",
    )

    @field_validator("action", mode="before")
    @classmethod
    def _normalize_action(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("reviewed_by", mode="before")
    @classmethod
    def _strip_reviewer(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @model_validator(mode="after")
    def _validate_rejection_reason(self) -> HitlResumeRequest:
        if self.action == "REJECT" and not self.reason.strip():
            raise ValueError("`reason` is required when `action` is 'REJECT'.")
        return self


class WorkflowStatusResponse(BaseModel):
    """Live workflow state snapshot, pending HITL review prompt, and Final Audit Checklist."""

    thread_id: str = Field(..., description="LangGraph checkpoint thread ID")
    job_id: str | None = Field(default=None, description="Neon document_jobs UUID")
    job_status: str | None = Field(
        default=None,
        description="PROCESSING, PENDING_HITL, VERIFIED, REJECTED, or FAILED",
    )
    hitl_status: str | None = Field(
        default=None,
        description="NOT_REQUIRED, AWAITING_REVIEW, APPROVED, or REJECTED",
    )
    is_interrupted: bool = Field(
        default=False,
        description="True if graph is currently paused waiting for human review",
    )
    next_nodes: list[str] = Field(
        default_factory=list,
        description="Next pending LangGraph node(s) if paused",
    )
    pending_hitl_prompt: dict[str, Any] | None = Field(
        default=None,
        description="Structured review payload shown to the accountant when is_interrupted=True",
    )
    extracted_invoice: dict[str, Any] | None = Field(
        default=None,
        description="Latest extracted/corrected invoice data",
    )
    validation_report: dict[str, Any] | None = Field(
        default=None,
        description="Deterministic math & duplicate report",
    )
    ledger_result: dict[str, Any] | None = Field(
        default=None,
        description="MCP ledger commit/reject outcome",
    )
    final_audit_report: dict[str, Any] | None = Field(
        default=None,
        description="Final executive summary and 5-step verification checklist upon completion",
    )
    route_history: list[str] = Field(
        default_factory=list,
        description="Agent execution audit trail",
    )
    last_error: str | None = Field(default=None, description="Latest error message if any")

class ChannelInfo(BaseModel):
    """Status and configuration details for a single ingestion channel."""

    enabled: bool = Field(default=False, description="Whether this channel is active")
    status: str = Field(
        default="not_configured",
        description="active, disabled, startup_error, config_error, or not_configured",
    )
    mode: str | None = Field(default=None, description="Delivery mode (e.g., polling or webhook)")
    allowed_users_count: int | None = Field(
        default=None,
        description="Number of whitelisted senders for this channel",
    )
    last_error: str | None = Field(
        default=None,
        description="Latest startup or runtime error if status is startup_error",
    )


class ChannelsStatusResponse(BaseModel):
    """Omnichannel ingestion readiness status across Telegram, WhatsApp, and Email."""

    telegram: ChannelInfo
    whatsapp: ChannelInfo
    email: ChannelInfo


class DocumentPreviewUrlResponse(BaseModel):
    """Temporary time-limited signed URL for rendering original invoice image/PDF in the UI."""

    thread_id: str = Field(..., description="LangGraph checkpoint thread ID")
    job_id: str = Field(..., description="Neon document_jobs UUID")
    original_filename: str = Field(default="document", description="Original uploaded file name")
    mime_type: str = Field(
        default="application/octet-stream",
        description="MIME type (e.g., image/jpeg, application/pdf)",
    )
    signed_url: str = Field(..., description="Temporary Supabase signed URL for secure browser preview")
    expires_in_seconds: int = Field(
        default=900,
        ge=1,
        description="Validity window of the signed URL in seconds",
    )

#===============================================================================================
class ChannelBreakdownItem(BaseModel):
    """Per-channel ingestion metrics (API_UPLOAD, TELEGRAM, etc.)."""

    ingest_source: str = Field(..., description="Channel identifier (API_UPLOAD, TELEGRAM, etc.)")
    total: int = Field(default=0, ge=0, description="Total documents ingested via this channel")
    verified: int = Field(default=0, description="Auto-verified or HITL-approved count")
    pending: int = Field(default=0, description="Currently awaiting accountant review")
    rejected: int = Field(default=0, description="Rejected count")


class CurrencyTotalItem(BaseModel):
    """Currency-isolated ledger total from verified_invoices."""

    currency: str = Field(..., description="ISO currency code (e.g., USD, NPR, INR)")
    invoice_count: int = Field(default=0, description="Number of verified invoices in this currency")
    total_amount: float = Field(default=0.0, ge=0.0, description="Total verified monetary amount")


class RecentJobActivityItem(BaseModel):
    """Recent document processing entry for the dashboard activity feed."""

    job_id: str = Field(..., description="Neon document_jobs UUID")
    thread_id: str = Field(..., description="LangGraph checkpoint thread ID")
    original_filename: str = Field(..., description="Original uploaded file name")
    status: str = Field(..., description="PROCESSING, PENDING_HITL, VERIFIED, REJECTED, or FAILED")
    ingest_source: str = Field(..., description="Originating ingestion channel")
    created_at: str | None = Field(default=None, description="ISO-8601 creation timestamp")


class AnalyticsOverviewResponse(BaseModel):
    """Executive KPI snapshot, omnichannel breakdown, and recent activity feed."""

    total_jobs: int = Field(default=0)
    verified_count: int = Field(default=0)
    pending_hitl_count: int = Field(default=0)
    rejected_count: int = Field(default=0)
    failed_count: int = Field(default=0)
    processing_count: int = Field(default=0)
    auto_verification_rate: float = Field(
        default=0.0,
        description="Percentage of terminal jobs approved (verified / terminal * 100)",
    )
    channel_breakdown: list[ChannelBreakdownItem] = Field(default_factory=list)
    currency_totals: list[CurrencyTotalItem] = Field(default_factory=list)
    recent_jobs: list[RecentJobActivityItem] = Field(default_factory=list)

#===============================================================================================
#ledger export query params
class LedgerExportQueryParams(BaseModel):
    """Typed & self-validating query parameters for verified ledger export."""

    format: Literal["csv", "xlsx", "tally_xml"] = Field(
        default="csv",
        description="Export file format: csv, xlsx, or tally_xml",
    )
    currency: str | None = Field(
        default=None,
        min_length=2,
        max_length=10,
        description="Optional ISO currency filter (e.g., NPR, USD, INR)",
    )
    date_from: date | None = Field(
        default=None,
        description="Optional start invoice date filter (YYYY-MM-DD)",
    )
    date_to: date | None = Field(
        default=None,
        description="Optional end invoice date filter (YYYY-MM-DD)",
    )
    only_unexported: bool = Field(
        default=False,
        description="Export only invoices where exported_at is NULL",
    )
    mark_as_exported: bool = Field(
        default=True,
        description="Idempotently stamp exported_at and export_batch_id on exported rows",
    )
    purchase_ledger: str | None = Field(
        default=None,
        max_length=120,
        description="Optional Tally Purchase Debit ledger override",
    )
    tax_ledger: str | None = Field(
        default=None,
        max_length=120,
        description="Optional Tally Tax/VAT Debit ledger override",
    )
    discount_ledger: str | None = Field(
        default=None,
        max_length=120,
        description="Optional Tally Discount Credit ledger override",
    )
    company_name: str | None = Field(
        default=None,
        max_length=150,
        description="Optional Tally target company name override",
    )

    @field_validator("currency", mode="before")
    @classmethod
    def _normalize_currency(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = str(v).strip().upper()
        if not cleaned:
            return None
        if not cleaned.isalpha():
            raise ValueError("`currency` must contain only alphabetic characters (e.g., NPR, USD, INR).")
        return cleaned

    @field_validator(
        "purchase_ledger",
        "tax_ledger",
        "discount_ledger",
        "company_name",
        mode="before",
    )
    @classmethod
    def _normalize_optional_text(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = str(v).strip()
        return cleaned or None

    @model_validator(mode="after")
    def _validate_date_range(self) -> "LedgerExportQueryParams":
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("`date_from` cannot be after `date_to`.")
        return self

#===============================================================================================
#batch ingestion request/response models
class BatchIngestItemResult(BaseModel):
    """Per-file outcome inside a bulk batch ingestion request."""

    index: int = Field(..., ge=0, description="0-based file index in the uploaded batch")
    filename: str = Field(..., description="Sanitized/original uploaded file name")
    status: Literal["QUEUED", "DUPLICATE_BLOCKED", "INVALID_FILE", "FAILED"] = Field(
        ...,
        description="Per-file ingestion outcome",
    )
    job_id: str | None = Field(default=None, description="Neon document_jobs UUID if queued")
    thread_id: str | None = Field(default=None, description="LangGraph thread_id if queued")
    file_sha256: str | None = Field(default=None, description="SHA-256 fingerprint if available")
    detail: str = Field(..., description="Human-readable status or error message")
    existing_record: dict[str, Any] | None = Field(
        default=None,
        description="Existing duplicate record metadata when status is DUPLICATE_BLOCKED",
    )


class BatchIngestResponse(BaseModel):
    """Summary and per-file breakdown returned by POST /api/v1/ingest/batch."""

    batch_id: str = Field(..., description="Unique batch identifier (e.g., BATCH-20261213-XXXXXX)")
    ingest_source: str = Field(..., description="Ingestion channel (API_UPLOAD, EMAIL, etc.)")
    total_received: int = Field(..., ge=1)
    queued_count: int = Field(default=0, ge=0)
    duplicate_count: int = Field(default=0, ge=0)
    invalid_count: int = Field(default=0, ge=0)
    failed_count: int = Field(default=0, ge=0)
    results: list[BatchIngestItemResult] = Field(default_factory=list)
