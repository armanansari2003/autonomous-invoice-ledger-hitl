"use client";

import React, { useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  FileSpreadsheet,
  Globe,
  Send,
  XCircle,
} from "lucide-react";
import type {
  JobStatus,
  PendingHitlJobSummary,
  RecentJobItem,
} from "@/types/invoice";

interface PendingQueueSidebarProps {
  pendingJobs: PendingHitlJobSummary[];
  recentJobs: RecentJobItem[];
  selectedThreadId: string | null;
  onSelectThread: (threadId: string) => void;
}

const COMPLETED_STATUSES = new Set<JobStatus>(["VERIFIED", "REJECTED", "FAILED"]);

function formatTimestamp(iso?: string | null): string {
  if (!iso) return "Just now";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatAmount(amount?: number | null): string | null {
  if (typeof amount !== "number" || !Number.isFinite(amount)) {
    return null;
  }
  return amount.toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function StatusBadge({ status }: { status: JobStatus }) {
  switch (status) {
    case "VERIFIED":
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700 ring-1 ring-inset ring-emerald-600/20 dark:bg-emerald-950/60 dark:text-emerald-300 dark:ring-emerald-500/30">
          <CheckCircle2 className="h-3 w-3" />
          VERIFIED
        </span>
      );
    case "REJECTED":
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-[10px] font-semibold text-rose-700 ring-1 ring-inset ring-rose-600/20 dark:bg-rose-950/60 dark:text-rose-300 dark:ring-rose-500/30">
          <XCircle className="h-3 w-3" />
          REJECTED
        </span>
      );
    case "FAILED":
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-red-50 px-2 py-0.5 text-[10px] font-semibold text-red-700 ring-1 ring-inset ring-red-600/20 dark:bg-red-950/60 dark:text-red-300 dark:ring-red-500/30">
          <AlertTriangle className="h-3 w-3" />
          FAILED
        </span>
      );
    default:
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-semibold text-amber-800 ring-1 ring-inset ring-amber-600/20 dark:bg-amber-950/60 dark:text-amber-300 dark:ring-amber-500/30">
          <Clock className="h-3 w-3" />
          {status}
        </span>
      );
  }
}

function SourcePill({ source }: { source?: string | null }) {
  const normalized = (source || "API_UPLOAD").trim().toUpperCase();
  const isTg = normalized === "TELEGRAM";

  return (
    <span
      className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold tracking-wide ${
        isTg
          ? "bg-sky-50 text-sky-700 ring-1 ring-inset ring-sky-600/25 dark:bg-sky-950/60 dark:text-sky-300 dark:ring-sky-500/30"
          : "bg-slate-100 text-slate-700 ring-1 ring-inset ring-slate-500/20 dark:bg-slate-800 dark:text-slate-300 dark:ring-slate-600/40"
      }`}
    >
      {isTg ? (
        <Send className="h-2.5 w-2.5" />
      ) : (
        <Globe className="h-2.5 w-2.5" />
      )}
      {isTg ? "TELEGRAM" : normalized || "API_UPLOAD"}
    </span>
  );
}

export function PendingQueueSidebar({
  pendingJobs,
  recentJobs,
  selectedThreadId,
  onSelectThread,
}: PendingQueueSidebarProps) {
  const [activeTab, setActiveTab] = useState<"pending" | "recent">("pending");

  const safePendingJobs = useMemo(
    () => (Array.isArray(pendingJobs) ? pendingJobs : []),
    [pendingJobs]
  );

  const historyJobs = useMemo(() => {
    if (!Array.isArray(recentJobs)) return [];
    return recentJobs.filter((job) => COMPLETED_STATUSES.has(job.status));
  }, [recentJobs]);

  const handleSelect = (threadId: string) => {
    if (threadId && threadId.trim().length > 0) {
      onSelectThread(threadId);
    }
  };

  return (
    <aside
      aria-label="HITL Queue and Recent Activity"
      className="flex h-full w-full flex-col border-r border-slate-200 bg-white transition-colors dark:border-slate-800 dark:bg-slate-900 lg:w-80 xl:w-96"
    >
      {/* Tab Switcher */}
      <div
        role="tablist"
        aria-label="Queue tabs"
        className="grid grid-cols-2 border-b border-slate-200 bg-slate-50/80 p-1.5 dark:border-slate-800 dark:bg-slate-950/60"
      >
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "pending"}
          onClick={() => setActiveTab("pending")}
          className={`flex items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-semibold transition ${
            activeTab === "pending"
              ? "bg-white text-indigo-700 shadow-2xs ring-1 ring-slate-200/80 dark:bg-slate-800 dark:text-indigo-300 dark:ring-slate-700"
              : "text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
          }`}
        >
          <span>Pending Review</span>
          <span className="rounded-full bg-amber-100 px-1.5 py-0.5 text-[10px] font-bold tabular-nums text-amber-800 dark:bg-amber-950 dark:text-amber-300">
            {safePendingJobs.length}
          </span>
        </button>

        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "recent"}
          onClick={() => setActiveTab("recent")}
          className={`flex items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-semibold transition ${
            activeTab === "recent"
              ? "bg-white text-indigo-700 shadow-2xs ring-1 ring-slate-200/80 dark:bg-slate-800 dark:text-indigo-300 dark:ring-slate-700"
              : "text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
          }`}
        >
          <span>Recent Activity</span>
          <span className="rounded-full bg-slate-200 px-1.5 py-0.5 text-[10px] font-bold tabular-nums text-slate-700 dark:bg-slate-800 dark:text-slate-300">
            {historyJobs.length}
          </span>
        </button>
      </div>

      {/* Scrollable Job List */}
      <div className="flex-1 divide-y divide-slate-100 overflow-y-auto dark:divide-slate-800">
        {activeTab === "pending" ? (
          safePendingJobs.length === 0 ? (
            <div className="flex flex-col items-center justify-center px-6 py-12 text-center">
              <CheckCircle2 className="h-9 w-9 text-emerald-500" />
              <p className="mt-2.5 text-sm font-semibold text-slate-800 dark:text-slate-200">
                All Caught Up
              </p>
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                Zero pending invoices waiting for accountant review.
              </p>
            </div>
          ) : (
            safePendingJobs.map((job, idx) => {
              const isSelected =
                Boolean(selectedThreadId) && job.thread_id === selectedThreadId;
              const formattedAmount = formatAmount(job.total_amount);

              return (
                <button
                  key={`${job.job_id}-${job.thread_id}-${idx}`}
                  type="button"
                  aria-current={isSelected ? "true" : undefined}
                  onClick={() => handleSelect(job.thread_id)}
                  className={`w-full px-4 py-3.5 text-left transition ${
                    isSelected
                      ? "bg-indigo-50/90 ring-2 ring-inset ring-indigo-600 dark:bg-indigo-950/50 dark:ring-indigo-500"
                      : "hover:bg-slate-50 dark:hover:bg-slate-800/60"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <SourcePill source={job.ingest_source} />
                    <span className="text-[11px] text-slate-400 dark:text-slate-500">
                      {formatTimestamp(job.created_at)}
                    </span>
                  </div>

                  <p className="mt-1.5 truncate text-sm font-semibold text-slate-900 dark:text-slate-100">
                    {job.vendor_name?.trim() ||
                      job.original_filename ||
                      "Untitled Invoice"}
                  </p>

                  <div className="mt-1 flex items-center justify-between gap-2 text-xs text-slate-500 dark:text-slate-400">
                    <span className="truncate font-mono text-[11px]">
                      {job.original_filename || job.thread_id}
                    </span>
                    {formattedAmount && (
                      <span className="shrink-0 font-semibold tabular-nums text-slate-800 dark:text-slate-200">
                        {job.currency ? `${job.currency.trim().toUpperCase()} ` : ""}
                        {formattedAmount}
                      </span>
                    )}
                  </div>
                </button>
              );
            })
          )
        ) : historyJobs.length === 0 ? (
          <div className="flex flex-col items-center justify-center px-6 py-12 text-center">
            <FileSpreadsheet className="h-8 w-8 text-slate-400 dark:text-slate-500" />
            <p className="mt-2 text-xs font-medium text-slate-600 dark:text-slate-300">
              No completed documents yet.
            </p>
            <p className="mt-1 text-[11px] text-slate-400 dark:text-slate-500">
              Verified, rejected, and failed jobs appear here for audit.
            </p>
          </div>
        ) : (
          historyJobs.map((job, idx) => {
            const isSelected =
              Boolean(selectedThreadId) && job.thread_id === selectedThreadId;

            return (
              <button
                key={`${job.job_id}-${job.thread_id}-${idx}`}
                type="button"
                aria-current={isSelected ? "true" : undefined}
                onClick={() => handleSelect(job.thread_id)}
                className={`w-full px-4 py-3 text-left transition ${
                  isSelected
                    ? "bg-indigo-50/90 ring-2 ring-inset ring-indigo-600 dark:bg-indigo-950/50 dark:ring-indigo-500"
                    : "hover:bg-slate-50 dark:hover:bg-slate-800/60"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <StatusBadge status={job.status} />
                  <SourcePill source={job.ingest_source} />
                </div>

                <p className="mt-1.5 truncate text-xs font-semibold text-slate-800 dark:text-slate-200">
                  {job.original_filename || job.thread_id}
                </p>

                <div className="mt-1 flex items-center justify-between text-[11px] text-slate-400 dark:text-slate-500">
                  <span className="truncate font-mono">{job.thread_id}</span>
                  <span className="shrink-0">{formatTimestamp(job.created_at)}</span>
                </div>
              </button>
            );
          })
        )}
      </div>
    </aside>
  );
}