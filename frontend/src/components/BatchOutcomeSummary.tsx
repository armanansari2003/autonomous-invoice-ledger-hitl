"use client";

import React, { useMemo, useState } from "react";
import type { BatchIngestResponse } from "@/types/invoice";

interface BatchOutcomeSummaryProps {
  batchResult: BatchIngestResponse;
}

export function BatchOutcomeSummary({ batchResult }: BatchOutcomeSummaryProps) {
  const [filter, setFilter] = useState<"all" | "queued" | "attention">("all");

  const filteredResults = useMemo(() => {
    if (filter === "queued") {
      return batchResult.results.filter((r) => r.status === "QUEUED");
    }
    if (filter === "attention") {
      return batchResult.results.filter((r) => r.status !== "QUEUED");
    }
    return batchResult.results;
  }, [batchResult, filter]);

  const attentionCount =
    batchResult.duplicate_count +
    batchResult.invalid_count +
    batchResult.failed_count;

  return (
    <div className="space-y-4">
      {/* 4-Pill Summary Header */}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 p-2.5 text-center dark:border-emerald-500/30 dark:bg-emerald-950/40">
          <p className="text-[10px] font-semibold uppercase text-emerald-700 dark:text-emerald-300">
            Queued for AI
          </p>
          <p className="mt-0.5 text-lg font-bold tabular-nums text-emerald-900 dark:text-emerald-100">
            {batchResult.queued_count}
          </p>
        </div>

        <div className="rounded-xl border border-amber-200 bg-amber-50/70 p-2.5 text-center dark:border-amber-500/30 dark:bg-amber-950/40">
          <p className="text-[10px] font-semibold uppercase text-amber-700 dark:text-amber-300">
            Duplicates
          </p>
          <p className="mt-0.5 text-lg font-bold tabular-nums text-amber-900 dark:text-amber-100">
            {batchResult.duplicate_count}
          </p>
        </div>

        <div className="rounded-xl border border-rose-200 bg-rose-50/70 p-2.5 text-center dark:border-rose-500/30 dark:bg-rose-950/40">
          <p className="text-[10px] font-semibold uppercase text-rose-700 dark:text-rose-300">
            Invalid
          </p>
          <p className="mt-0.5 text-lg font-bold tabular-nums text-rose-900 dark:text-rose-100">
            {batchResult.invalid_count}
          </p>
        </div>

        <div className="rounded-xl border border-slate-200 bg-slate-50 p-2.5 text-center dark:border-slate-700 dark:bg-slate-800/60">
          <p className="text-[10px] font-semibold uppercase text-slate-600 dark:text-slate-400">
            Failed
          </p>
          <p className="mt-0.5 text-lg font-bold tabular-nums text-slate-900 dark:text-slate-100">
            {batchResult.failed_count}
          </p>
        </div>
      </div>

      {/* Filter Tabs */}
      <div className="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          onClick={() => setFilter("all")}
          className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
            filter === "all"
              ? "bg-indigo-600 text-white"
              : "bg-slate-100 text-slate-600 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300"
          }`}
        >
          All ({batchResult.results.length})
        </button>

        <button
          type="button"
          onClick={() => setFilter("queued")}
          className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
            filter === "queued"
              ? "bg-emerald-600 text-white"
              : "bg-slate-100 text-slate-600 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300"
          }`}
        >
          Queued ({batchResult.queued_count})
        </button>

        <button
          type="button"
          onClick={() => setFilter("attention")}
          className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
            filter === "attention"
              ? "bg-amber-600 text-white"
              : "bg-slate-100 text-slate-600 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300"
          }`}
        >
          Attention Needed ({attentionCount})
        </button>
      </div>

      {/* Scrollable Per-File Outcome List */}
      <div className="max-h-60 divide-y divide-slate-100 overflow-y-auto rounded-xl border border-slate-200 dark:divide-slate-800 dark:border-slate-800">
        {filteredResults.length === 0 ? (
          <p className="p-4 text-center text-xs text-slate-500">
            No files in this filter category.
          </p>
        ) : (
          filteredResults.map((item) => (
            <div
              key={`${item.index}-${item.filename}`}
              className="flex items-start justify-between gap-3 px-3.5 py-2.5 text-xs"
            >
              <div className="min-w-0 flex-1">
                <p className="truncate font-semibold text-slate-900 dark:text-slate-100">
                  {item.filename}
                </p>
                <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">
                  {item.detail}
                </p>
              </div>
              <span
                className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                  item.status === "QUEUED"
                    ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300"
                    : item.status === "DUPLICATE_BLOCKED"
                      ? "bg-amber-50 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300"
                      : "bg-rose-50 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300"
                }`}
              >
                {item.status}
              </span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
