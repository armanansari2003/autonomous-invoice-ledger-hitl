import {
  AnalyticsOverviewResponse,
  ApiError,
  ChannelsStatusResponse,
  DocumentUrlResponse,
  HealthResponse,
  HitlDetailResponse,
  HitlResumeRequest,
  HitlResumeResponse,
  IngestResponse,
  PendingHitlJobSummary,
  LedgerExportFormat,
  LedgerExportOptions,
  LedgerExportResult,
  BatchIngestResponse,
} from "@/types/invoice";

const RAW_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000";
const API_BASE_URL = RAW_BASE_URL.replace(/\/+$/, "");

async function parseJsonSafe(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

async function requestJson<T>(
  path: string,
  init?: RequestInit
): Promise<T> {
  const url = `${API_BASE_URL}${path}`;
  let res: Response;

  try {
    res = await fetch(url, {
      ...init,
      cache: "no-store",
      headers: {
        Accept: "application/json",
        ...(init?.body instanceof FormData
          ? {}
          : { "Content-Type": "application/json" }),
        ...init?.headers,
      },
    });
  } catch (err) {
    throw new ApiError(
      `Network error reaching backend (${API_BASE_URL}): ${err instanceof Error ? err.message : "Unknown error"
      }`,
      0
    );
  }

  const data = await parseJsonSafe(res);

  if (!res.ok) {
    const detailMessage =
      typeof data === "object" &&
        data !== null &&
        "detail" in data &&
        typeof (data as { detail?: unknown }).detail === "string"
        ? (data as { detail: string }).detail
        : `Request failed with status ${res.status}`;

    throw new ApiError(detailMessage, res.status, data);
  }

  return data as T;
}

export function getHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/health");
}

export function getChannelsStatus(): Promise<ChannelsStatusResponse> {
  return requestJson<ChannelsStatusResponse>("/api/v1/channels/status");
}

export function getAnalyticsOverview(
  recentLimit = 10
): Promise<AnalyticsOverviewResponse> {
  const clamped = Math.max(1, Math.min(50, recentLimit));
  return requestJson<AnalyticsOverviewResponse>(
    `/api/v1/analytics/overview?recent_limit=${clamped}`
  );
}

export function getPendingHitlJobs(): Promise<PendingHitlJobSummary[]> {
  return requestJson<PendingHitlJobSummary[]>("/api/v1/hitl/pending");
}

export function getHitlDetail(threadId: string): Promise<HitlDetailResponse> {
  return requestJson<HitlDetailResponse>(
    `/api/v1/hitl/${encodeURIComponent(threadId)}`
  );
}

export function getDocumentUrl(threadId: string): Promise<DocumentUrlResponse> {
  return requestJson<DocumentUrlResponse>(
    `/api/v1/hitl/${encodeURIComponent(threadId)}/document-url`
  );
}

export function resumeHitlJob(
  threadId: string,
  payload: HitlResumeRequest
): Promise<HitlResumeResponse> {
  return requestJson<HitlResumeResponse>(
    `/api/v1/hitl/${encodeURIComponent(threadId)}/resume`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export function ingestInvoiceFile(file: File): Promise<IngestResponse> {
  const formData = new FormData();
  formData.append("file", file);

  return requestJson<IngestResponse>("/api/v1/ingest", {
    method: "POST",
    body: formData,
  });
}
// Utility function to extract the filename from the Content-Disposition header
//export code here
const EXPORT_EXT_MAP: Record<LedgerExportFormat, string> = {
  csv: "csv",
  xlsx: "xlsx",
  tally_xml: "xml",
};

function sanitizeFilename(raw: string, fallback: string): string {
  const base = raw
    .split(/[/\\]/)
    .pop()
    ?.replace(/[\x00-\x1f\x7f]/g, "")
    .trim() ?? "";
  return base || fallback;
}

function extractDownloadFilename(
  disposition: string | null,
  format: LedgerExportFormat
): string {
  const fallback = `verified_ledger_export.${EXPORT_EXT_MAP[format]}`;
  if (!disposition) return fallback;
  // Support RFC 5987 filename*=UTF-8''... and standard filename="..."
  const utf8Match = disposition.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
  if (utf8Match?.[1]) {
    try {
      return sanitizeFilename(decodeURIComponent(utf8Match[1].trim()), fallback);
    } catch {
      return sanitizeFilename(utf8Match[1].trim(), fallback);
    }
  }

  const asciiMatch = disposition.match(/filename\s*=\s*"?([^";]+)"?/i);
  if (asciiMatch?.[1]?.trim()) {
    return sanitizeFilename(asciiMatch[1].trim(), fallback);
  }

  return fallback;
}

function parseOptionalHeaderInt(value: string | null): number | null {
  if (value === null || value.trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function extractErrorDetail(payload: unknown, status: number): string {
  const fallback = `Export failed with status ${status}`;
  if (typeof payload !== "object" || payload === null || !("detail" in payload)) {
    return fallback;
  }

  const detail = (payload as { detail?: unknown }).detail;
  if (typeof detail === "string" && detail.trim()) {
    return detail.trim();
  }

  if (Array.isArray(detail) && detail.length > 0) {
    const joined = detail
      .map((item) =>
        typeof item === "object" && item !== null && "msg" in item
          ? String((item as { msg?: unknown }).msg ?? "").trim()
          : ""
      )
      .filter(Boolean)
      .join("; ");
    if (joined) return joined;
  }

  return fallback;
}

export async function downloadLedgerExport(
  options: LedgerExportOptions
): Promise<LedgerExportResult> {
  const params = new URLSearchParams();
  params.set("format", options.format);

  const cleanCurrency = options.currency?.trim().toUpperCase();
  if (cleanCurrency) {
    params.set("currency", cleanCurrency);
  }

  const cleanDateFrom = options.date_from?.trim();
  if (cleanDateFrom) {
    params.set("date_from", cleanDateFrom);
  }

  const cleanDateTo = options.date_to?.trim();
  if (cleanDateTo) {
    params.set("date_to", cleanDateTo);
  }

  if (typeof options.only_unexported === "boolean") {
    params.set("only_unexported", String(options.only_unexported));
  }

  if (typeof options.mark_as_exported === "boolean") {
    params.set("mark_as_exported", String(options.mark_as_exported));
  }

  const url = `${API_BASE_URL}/api/v1/analytics/export?${params.toString()}`;
  let res: Response;

  try {
    res = await fetch(url, {
      method: "GET",
      cache: "no-store",
      signal: options.signal,
      headers: {
        Accept:
          "text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, application/xml, application/json",
      },
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new ApiError(
      `Network error downloading export (${API_BASE_URL}): ${err instanceof Error ? err.message : "Unknown error"
      }`,
      0
    );
  }
  // Step 2: Error Response Protection (!res.ok -> never download corrupt file)
  if (!res.ok) {
    const errPayload = await parseJsonSafe(res);
    throw new ApiError(
      extractErrorDetail(errPayload, res.status),
      res.status,
      errPayload
    );
  }
  // Step 3: Resilient CORS Header Extraction & Fallbacks
  const filename = extractDownloadFilename(
    res.headers.get("Content-Disposition"),
    options.format
  );
  const rawBatch = res.headers.get("X-Export-Batch-Id");
  const batchId = rawBatch && rawBatch.trim() ? rawBatch.trim() : null;
  const recordCount = parseOptionalHeaderInt(
    res.headers.get("X-Export-Record-Count")
  );
  const stampedCount = parseOptionalHeaderInt(
    res.headers.get("X-Export-Stamped-Count")
  );

  const blob = await res.blob();
  if (blob.size === 0) {
    throw new ApiError("Downloaded export file is empty.", 500);
  }
  // Step 4 & 5: Safe Browser Blob Trigger + Delayed Cleanup
  if (typeof document !== "undefined") {
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);

    window.setTimeout(() => {
      URL.revokeObjectURL(objectUrl);
    }, 1000);
  }

  return {
    filename,
    batchId,
    recordCount,
    stampedCount,
  };
}

// Step 6: Batch Ingest API Call
export async function ingestInvoiceBatch(
  files: File[],
  signal?: AbortSignal
): Promise<BatchIngestResponse> {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }

  return requestJson<BatchIngestResponse>("/api/v1/ingest/batch", {
    method: "POST",
    body: formData,
    signal,
  });
}
