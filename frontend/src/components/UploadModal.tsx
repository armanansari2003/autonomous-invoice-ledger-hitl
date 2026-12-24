"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  FileUp,
  Loader2,
  ShieldBan,
  Trash2,
  X,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { BatchOutcomeSummary } from "@/components/BatchOutcomeSummary";
import { ingestInvoiceBatch, ingestInvoiceFile } from "@/lib/api";
import {
  inspectSingleFile,
  MAX_BATCH_FILES,
  type QueuedFileEntry,
} from "@/lib/fileValidation";
import { ApiError, type BatchIngestResponse } from "@/types/invoice";

interface UploadModalProps {
  isOpen: boolean;
  onClose: () => void;
  onUploadSuccess: (threadId: string) => void;
}

interface DuplicateBannerState {
  message: string;
  existingStatus?: string;
  existingThreadId?: string;
}

export function UploadModal({
  isOpen,
  onClose,
  onUploadSuccess,
}: UploadModalProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const [queue, setQueue] = useState<QueuedFileEntry[]>([]);
  const [capWarning, setCapWarning] = useState<string | null>(null);
  const [isDragging, setIsDragging] = useState<boolean>(false);
  const [isValidating, setIsValidating] = useState<boolean>(false);
  const [isUploading, setIsUploading] = useState<boolean>(false);
  const [singleDuplicateAlert, setSingleDuplicateAlert] =
    useState<DuplicateBannerState | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [batchResult, setBatchResult] = useState<BatchIngestResponse | null>(
    null
  );

  const resetState = useCallback(() => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    setQueue([]);
    setCapWarning(null);
    setIsDragging(false);
    setIsValidating(false);
    setIsUploading(false);
    setSingleDuplicateAlert(null);
    setErrorMsg(null);
    setBatchResult(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  }, []);

  const handleClose = useCallback(() => {
    if (isUploading) {
      abortRef.current?.abort();
      abortRef.current = null;
      setIsUploading(false);
      toast.info("Upload cancelled.");
    }
    if (isValidating) return;
    resetState();
    onClose();
  }, [isUploading, isValidating, onClose, resetState]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        handleClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isOpen, handleClose]);

  const validEntries = useMemo(
    () => queue.filter((item) => item.isValid),
    [queue]
  );

  const invalidCount = useMemo(
    () => queue.filter((item) => !item.isValid).length,
    [queue]
  );

  const duplicateNameSet = useMemo(() => {
    const counts = new Map<string, number>();
    for (const entry of queue) {
      const key = entry.file.name.toLowerCase();
      counts.set(key, (counts.get(key) ?? 0) + 1);
    }
    const dupes = new Set<string>();
    for (const [name, count] of counts.entries()) {
      if (count > 1) dupes.add(name);
    }
    return dupes;
  }, [queue]);

  const appendFiles = useCallback(
    async (incoming: FileList | File[] | null | undefined) => {
      if (isUploading || isValidating || batchResult) return;
      if (!incoming) return;

      const list = Array.from(incoming);
      if (list.length === 0) return;

      setSingleDuplicateAlert(null);
      setErrorMsg(null);

      const remainingSlots = Math.max(0, MAX_BATCH_FILES - queue.length);
      if (remainingSlots <= 0) {
        setCapWarning(
          `Maximum ${MAX_BATCH_FILES} files allowed per batch. All ${list.length} new files were skipped.`
        );
        return;
      }

      const accepted = list.slice(0, remainingSlots);
      const skippedCount = list.length - accepted.length;
      if (skippedCount > 0) {
        setCapWarning(
          `Maximum ${MAX_BATCH_FILES} files allowed per batch. ${skippedCount} extra file(s) skipped.`
        );
      } else {
        setCapWarning(null);
      }

      setIsValidating(true);
      try {
        const inspected = await Promise.all(
          accepted.map((file) => inspectSingleFile(file))
        );
        setQueue((prev) => [...prev, ...inspected]);
      } finally {
        setIsValidating(false);
        if (fileInputRef.current) {
          fileInputRef.current.value = "";
        }
      }
    },
    [batchResult, isUploading, isValidating, queue.length]
  );

  const removeItem = (id: string) => {
    if (isUploading || isValidating) return;
    setQueue((prev) => prev.filter((item) => item.id !== id));
    setSingleDuplicateAlert(null);
    setErrorMsg(null);
  };

  const removeInvalidItems = () => {
    if (isUploading || isValidating) return;
    setQueue((prev) => prev.filter((item) => item.isValid));
    setErrorMsg(null);
  };

  const clearAllItems = () => {
    if (isUploading || isValidating) return;
    setQueue([]);
    setCapWarning(null);
    setSingleDuplicateAlert(null);
    setErrorMsg(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  };

  const handleUpload = async () => {
    if (validEntries.length === 0 || isUploading || isValidating) return;

    setIsUploading(true);
    setSingleDuplicateAlert(null);
    setErrorMsg(null);
    setBatchResult(null);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      if (validEntries.length === 1) {
        const singleFile = validEntries[0].file;
        const res = await ingestInvoiceFile(singleFile);
        toast.success(`Invoice ingested (${res.status}) — AI audit running.`);
        const createdThreadId = res.thread_id;
        resetState();
        onClose();
        onUploadSuccess(createdThreadId);
        return;
      }

      const filesToSend = validEntries.map((entry) => entry.file);
      const summary = await ingestInvoiceBatch(filesToSend, controller.signal);
      setBatchResult(summary);
      toast.success(
        `Batch complete: ${summary.queued_count} queued, ${summary.duplicate_count} duplicates, ${summary.invalid_count} invalid.`
      );
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        setErrorMsg("Upload cancelled.");
        return;
      }

      if (err instanceof ApiError && err.status === 409 && validEntries.length === 1) {
        const payload =
          typeof err.payload === "object" && err.payload !== null
            ? (err.payload as {
              detail?: unknown;
              existing_record?: {
                status?: unknown;
                thread_id?: unknown;
              } | null;
            })
            : null;

        const existingStatus =
          typeof payload?.existing_record?.status === "string"
            ? payload.existing_record.status
            : undefined;

        const existingThreadId =
          typeof payload?.existing_record?.thread_id === "string"
            ? payload.existing_record.thread_id
            : undefined;

        setSingleDuplicateAlert({
          message:
            typeof payload?.detail === "string" && payload.detail.trim()
              ? payload.detail
              : "Duplicate document detected. Existing record already exists.",
          existingStatus,
          existingThreadId,
        });
        toast.warning("Duplicate Blocked — Existing invoice already on file.");
      } else {
        const msg =
          err instanceof Error ? err.message : "Failed to upload invoice(s).";
        setErrorMsg(msg);
        toast.error(msg);
      }
    } finally {
      abortRef.current = null;
      setIsUploading(false);
    }
  };

  const handleFinishBatch = () => {
    const firstQueuedThreadId =
      batchResult?.results.find(
        (r) => r.status === "QUEUED" && Boolean(r.thread_id)
      )?.thread_id ?? "";

    resetState();
    onClose();
    onUploadSuccess(firstQueuedThreadId);
  };

  if (!isOpen) return null;

  const isBusy = isUploading || isValidating;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Upload Invoice Documents"
      onClick={handleClose}
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-2xs"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl dark:border-slate-800 dark:bg-slate-900"
      >
        {/* Modal Header */}
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4 dark:border-slate-800">
          <div>
            <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
              {batchResult ? "Batch Ingestion Summary" : "Upload Invoice Documents"}
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              {batchResult
                ? `Batch ID: ${batchResult.batch_id}`
                : `Up to ${MAX_BATCH_FILES} files · Signature check, 15 MB limit & duplicate protection`}
            </p>
          </div>
          <button
            type="button"
            onClick={handleClose}
            disabled={isValidating}
            aria-label="Close upload modal"
            className="rounded-lg p-1.5 text-slate-400 transition hover:bg-slate-100 hover:text-slate-700 disabled:cursor-not-allowed disabled:opacity-40 dark:hover:bg-slate-800 dark:hover:text-slate-200"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Modal Body */}
        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {batchResult ? (
            <BatchOutcomeSummary batchResult={batchResult} />
          ) : (
            <>
              {/* Drag & Drop Zone */}
              <div
                role="button"
                tabIndex={isBusy ? -1 : 0}
                aria-disabled={isBusy}
                onDragOver={(e) => {
                  e.preventDefault();
                  if (!isBusy) setIsDragging(true);
                }}
                onDragLeave={() => setIsDragging(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setIsDragging(false);
                  void appendFiles(e.dataTransfer.files);
                }}
                onClick={() => {
                  if (!isBusy) fileInputRef.current?.click();
                }}
                onKeyDown={(e) => {
                  if (!isBusy && (e.key === "Enter" || e.key === " ")) {
                    e.preventDefault();
                    fileInputRef.current?.click();
                  }
                }}
                className={`rounded-xl border-2 border-dashed p-6 text-center transition ${isBusy
                  ? "cursor-not-allowed border-slate-200 bg-slate-50/50 opacity-60 dark:border-slate-800 dark:bg-slate-800/30"
                  : isDragging
                    ? "cursor-pointer border-indigo-500 bg-indigo-50/70 dark:bg-indigo-950/40"
                    : "cursor-pointer border-slate-300 bg-slate-50/60 hover:border-indigo-400 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800/40 dark:hover:border-indigo-400 dark:hover:bg-slate-800/70"
                  }`}
              >
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  disabled={isBusy}
                  accept=".pdf,.png,.jpg,.jpeg,.webp,application/pdf,image/png,image/jpeg,image/webp"
                  className="hidden"
                  onChange={(e) => void appendFiles(e.target.files)}
                />
                <FileUp className="mx-auto h-7 w-7 text-indigo-500" />
                <p className="mt-2 text-xs font-semibold text-slate-800 dark:text-slate-200">
                  Click to browse or drag &amp; drop 1 to {MAX_BATCH_FILES} invoices
                </p>
                <p className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
                  Supports .pdf, .png, .jpg, .jpeg, .webp up to 15 MB per file
                </p>
              </div>

              {/* Validating Spinner */}
              {isValidating && (
                <div className="flex items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
                  <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
                  <span>Validating file signatures &amp; sizes...</span>
                </div>
              )}

              {/* Cap Warning Banner */}
              {capWarning && (
                <div
                  role="status"
                  className="flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 dark:border-amber-700/70 dark:bg-amber-950/50 dark:text-amber-200"
                >
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
                  <span>{capWarning}</span>
                </div>
              )}

              {/* Queue List & Bulk Actions */}
              {queue.length > 0 && (
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="font-medium text-slate-700 dark:text-slate-300">
                      Selected: {queue.length}/{MAX_BATCH_FILES} ({validEntries.length}{" "}
                      valid)
                    </span>
                    <div className="flex items-center gap-2">
                      {invalidCount > 0 && (
                        <button
                          type="button"
                          onClick={removeInvalidItems}
                          disabled={isBusy}
                          className="rounded-md bg-rose-50 px-2 py-1 text-[11px] font-medium text-rose-700 transition hover:bg-rose-100 disabled:opacity-40 dark:bg-rose-950/60 dark:text-rose-300"
                        >
                          Remove Invalid ({invalidCount})
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={clearAllItems}
                        disabled={isBusy}
                        className="inline-flex items-center gap-1 rounded-md bg-slate-100 px-2 py-1 text-[11px] font-medium text-slate-700 transition hover:bg-slate-200 disabled:opacity-40 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-slate-700"
                      >
                        <Trash2 className="h-3 w-3" />
                        <span>Clear All</span>
                      </button>
                    </div>
                  </div>

                  <div className="max-h-48 divide-y divide-slate-100 overflow-y-auto rounded-xl border border-slate-200 dark:divide-slate-800 dark:border-slate-800">
                    {queue.map((entry) => {
                      const hasSameName = duplicateNameSet.has(
                        entry.file.name.toLowerCase()
                      );
                      return (
                        <div
                          key={entry.id}
                          className="flex items-center justify-between gap-3 px-3 py-2 text-xs"
                        >
                          <div className="flex min-w-0 flex-1 items-center gap-2">
                            {entry.isValid ? (
                              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                            ) : (
                              <XCircle className="h-4 w-4 shrink-0 text-rose-600 dark:text-rose-400" />
                            )}
                            <div className="min-w-0 flex-1">
                              <p className="truncate font-medium text-slate-900 dark:text-slate-100">
                                {entry.file.name}
                              </p>
                              {!entry.isValid && entry.errorReason && (
                                <p className="text-[11px] text-rose-600 dark:text-rose-400">
                                  {entry.errorReason}
                                </p>
                              )}
                              {entry.isValid && hasSameName && (
                                <p className="text-[11px] text-amber-600 dark:text-amber-400">
                                  Same filename in queue (will still upload)
                                </p>
                              )}
                            </div>
                          </div>

                          <div className="flex shrink-0 items-center gap-2">
                            <span className="font-mono text-[11px] tabular-nums text-slate-500 dark:text-slate-400">
                              {(entry.file.size / (1024 * 1024)).toFixed(2)} MB
                            </span>
                            <button
                              type="button"
                              onClick={() => removeItem(entry.id)}
                              disabled={isBusy}
                              aria-label={`Remove ${entry.file.name}`}
                              className="rounded p-1 text-slate-400 transition hover:bg-slate-100 hover:text-rose-600 disabled:opacity-40 dark:hover:bg-slate-800"
                            >
                              <X className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>

                  {queue.length > 0 && validEntries.length === 0 && (
                    <p className="text-xs text-rose-600 dark:text-rose-400">
                      Remove invalid files or add valid PDF/Image invoices to upload.
                    </p>
                  )}
                </div>
              )}

              {/* Single-File 409 Duplicate Banner */}
              {singleDuplicateAlert && (
                <div
                  role="alert"
                  className="rounded-xl border border-amber-300 bg-amber-50 p-3.5 text-xs text-amber-950 dark:border-amber-700/70 dark:bg-amber-950/50 dark:text-amber-200"
                >
                  <div className="flex items-center gap-2 font-semibold text-amber-900 dark:text-amber-300">
                    <ShieldBan className="h-4 w-4 shrink-0 text-amber-700 dark:text-amber-400" />
                    <span>Duplicate Blocked (409)</span>
                  </div>
                  <p className="mt-1 text-amber-900 dark:text-amber-200/90">
                    {singleDuplicateAlert.message}
                  </p>
                  {(singleDuplicateAlert.existingStatus ||
                    singleDuplicateAlert.existingThreadId) && (
                      <p className="mt-1.5 font-mono text-[11px] text-amber-800 dark:text-amber-300/90">
                        {singleDuplicateAlert.existingStatus
                          ? `Existing Status: ${singleDuplicateAlert.existingStatus}`
                          : ""}
                        {singleDuplicateAlert.existingThreadId
                          ? ` · Thread: ${singleDuplicateAlert.existingThreadId}`
                          : ""}
                      </p>
                    )}
                </div>
              )}

              {/* Error Banner */}
              {errorMsg && (
                <div
                  role="alert"
                  className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-xs text-rose-800 dark:border-rose-800/70 dark:bg-rose-950/50 dark:text-rose-200"
                >
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600 dark:text-rose-400" />
                  <span>{errorMsg}</span>
                </div>
              )}
            </>
          )}
        </div>

        {/* Modal Footer */}
        <div className="flex items-center justify-end gap-2 border-t border-slate-200 bg-slate-50/70 px-5 py-3.5 dark:border-slate-800 dark:bg-slate-950/60">
          {batchResult ? (
            <button
              type="button"
              onClick={handleFinishBatch}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white shadow-2xs transition hover:bg-indigo-500"
            >
              <span>
                {batchResult.queued_count > 0
                  ? "Done & Open First Queued"
                  : "Done"}
              </span>
            </button>
          ) : (
            <>
              <button
                type="button"
                onClick={handleClose}
                disabled={isValidating}
                className="rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
              >
                {isUploading ? "Cancel Upload" : "Cancel"}
              </button>

              <button
                type="button"
                onClick={() => void handleUpload()}
                disabled={validEntries.length === 0 || isBusy}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white shadow-2xs transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isUploading && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                <span>
                  {isUploading
                    ? `Uploading ${validEntries.length} ${validEntries.length === 1 ? "invoice" : "invoices"
                    }...`
                    : validEntries.length > 1
                      ? `Upload ${validEntries.length} Invoices`
                      : "Upload Invoice"}
                </span>
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}