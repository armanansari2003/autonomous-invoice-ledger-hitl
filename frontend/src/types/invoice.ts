export type JobStatus =
  | "VERIFIED"
  | "PENDING_HITL"
  | "REJECTED"
  | "FAILED"
  | "PROCESSING";

export type HitlStatus =
  | "AWAITING_REVIEW"
  | "APPROVED"
  | "REJECTED"
  | "NOT_REQUIRED";

export type IngestSource = "TELEGRAM" | "API_UPLOAD" | string;

export type HitlDecisionAction = "APPROVE" | "REJECT";

export interface ChannelItemStatus {
  enabled: boolean;
  status: string;
  mode: string | null;
  allowed_users_count: number | null;
  last_error: string | null;
}

export interface ChannelsStatusResponse {
  telegram: ChannelItemStatus;
  whatsapp: ChannelItemStatus;
  email: ChannelItemStatus;
}

export interface HealthResponse {
  status: "healthy" | "degraded" | string;
  environment: string;
  checkpointer_healthy: boolean | null;
}

export interface ChannelBreakdownItem {
  ingest_source: string;
  total: number;
  verified: number;
  pending: number;
  rejected: number;
}

export interface CurrencyTotalItem {
  currency: string;
  invoice_count: number;
  total_amount: number;
}

export interface RecentJobItem {
  job_id: string;
  thread_id: string;
  original_filename: string;
  status: JobStatus;
  ingest_source: IngestSource;
  created_at: string | null;
}

export interface AnalyticsOverviewResponse {
  total_jobs: number;
  verified_count: number;
  pending_hitl_count: number;
  rejected_count: number;
  failed_count: number;
  processing_count: number;
  auto_verification_rate: number;
  channel_breakdown: ChannelBreakdownItem[];
  currency_totals: CurrencyTotalItem[];
  recent_jobs: RecentJobItem[];
}

export interface PendingHitlJobSummary {
  job_id: string;
  thread_id: string;
  status: JobStatus;
  original_filename: string;
  ingest_source: IngestSource;
  created_at: string | null;
  vendor_name?: string | null;
  total_amount?: number | null;
  currency?: string | null;
}

export interface LineItem {
  description: string;
  quantity: number;
  unit_price: number;
  amount: number;
}

export interface ExtractedInvoice {
  vendor_name: string | null;
  invoice_number: string | null;
  invoice_date: string | null;
  currency: string | null;
  subtotal: number | null;
  tax_amount: number | null;
  total_amount: number | null;
  line_items: LineItem[];
}

export interface PendingHitlPrompt {
  reason?: string;
  issues?: string[];
  [key: string]: unknown;
}

export interface ValidationReport {
  is_valid?: boolean;
  issues?: string[];
  [key: string]: unknown;
}

export interface HitlDetailResponse {
  thread_id: string;
  job_id: string;
  job_status: JobStatus;
  hitl_status: HitlStatus;
  is_interrupted: boolean;
  next_nodes: string[];
  pending_hitl_prompt: PendingHitlPrompt | null;
  extracted_invoice: ExtractedInvoice | null;
  validation_report: ValidationReport | null;
  ledger_result: Record<string, unknown> | null;
  final_audit_report: Record<string, unknown> | null;
  route_history: string[];
  last_error: string | null;
  ingest_source?: IngestSource;
  original_filename?: string;
}

export interface DocumentUrlResponse {
  thread_id: string;
  job_id: string;
  original_filename: string;
  mime_type: string;
  signed_url: string;
  expires_in_seconds: number;
}

export interface HitlResumeRequest {
  action: HitlDecisionAction;
  reviewed_by: string;
  reason?: string;
  corrected_invoice?: ExtractedInvoice | null;
}

export interface HitlResumeResponse {
  thread_id: string;
  job_id: string;
  status: string;
  message?: string;
  [key: string]: unknown;
}

export interface IngestResponse {
  job_id: string;
  thread_id: string;
  status: string;
  file_sha256: string;
  signed_url?: string | null;
  ingest_source: IngestSource;
}

export interface DuplicateConflictDetail {
  detail: string;
  existing_record?: Record<string, unknown> | null;
}

export class ApiError extends Error {
  readonly status: number;
  readonly payload: unknown;

  constructor(message: string, status: number, payload: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}


export type LedgerExportFormat = "csv" | "xlsx" | "tally_xml";

export interface LedgerExportOptions {
  format: LedgerExportFormat;
  currency?: string | null;
  date_from?: string | null;
  date_to?: string | null;
  only_unexported?: boolean;
  mark_as_exported?: boolean;
  signal?: AbortSignal;
}

export interface LedgerExportResult {
  filename: string;
  batchId: string | null;
  recordCount: number | null;
  stampedCount: number | null;
}


export type BatchItemStatus =
  | "QUEUED"
  | "DUPLICATE_BLOCKED"
  | "INVALID_FILE"
  | "FAILED";

export interface BatchIngestItemResult {
  index: number;
  filename: string;
  status: BatchItemStatus;
  job_id: string | null;
  thread_id: string | null;
  file_sha256: string | null;
  detail: string;
  existing_record?: Record<string, unknown> | null;
}

export interface BatchIngestResponse {
  batch_id: string;
  ingest_source: string;
  total_received: number;
  queued_count: number;
  duplicate_count: number;
  invalid_count: number;
  failed_count: number;
  results: BatchIngestItemResult[];
}
