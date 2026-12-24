"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronDown,
  Download,
  FileCode2,
  FileSpreadsheet,
  FileText,
  Loader2,
} from "lucide-react";
import { toast } from "sonner";
import { downloadLedgerExport } from "@/lib/api";
import type {
  CurrencyTotalItem,
  LedgerExportFormat,
} from "@/types/invoice";

interface LedgerExportMenuProps {
  currencyTotals?: CurrencyTotalItem[];
  verifiedCount?: number;
}

export function LedgerExportMenu({
  currencyTotals = [],
  verifiedCount = 0,
}: LedgerExportMenuProps) {
  const [isOpen, setIsOpen] = useState<boolean>(false);
  const [selectedCurrency, setSelectedCurrency] = useState<string>("");
  const [onlyUnexported, setOnlyUnexported] = useState<boolean>(true);
  const [exportingFormat, setExportingFormat] =
    useState<LedgerExportFormat | null>(null);

  const menuRef = useRef<HTMLDivElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  // Close popover on outside click or Escape key
  useEffect(() => {
    if (!isOpen) return;

    const handleClickOutside = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setIsOpen(false);
      }
    };

    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setIsOpen(false);
      }
    };

    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleEscape);
    };
  }, [isOpen]);

  // Cancel any in-flight export on unmount
  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const availableCurrencies = useMemo(() => {
    const unique = new Set<string>();
    for (const item of currencyTotals) {
      const code = (item?.currency || "").trim().toUpperCase();
      if (code && code !== "UNKNOWN") {
        unique.add(code);
      }
    }
    return Array.from(unique).sort();
  }, [currencyTotals]);

  const handleExport = async (format: LedgerExportFormat) => {
    if (exportingFormat) return;

    if (verifiedCount === 0) {
      toast.warning("No verified invoices available to export yet.");
      return;
    }

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setExportingFormat(format);
    try {
      // Always stamp export batch ID so every generated file is traceable in audit logs
      const result = await downloadLedgerExport({
        format,
        currency: selectedCurrency || null,
        only_unexported: onlyUnexported,
        mark_as_exported: true,
        signal: controller.signal,
      });

      const countLabel =
        result.recordCount !== null
          ? `${result.recordCount} invoice(s)`
          : "Ledger";
      const batchLabel = result.batchId ? ` · Batch ${result.batchId}` : "";
      const stampedLabel =
        result.stampedCount !== null ? ` (${result.stampedCount} stamped)` : "";

      toast.success(`Exported ${countLabel}${batchLabel}${stampedLabel}`);
      setIsOpen(false);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      toast.error(
        err instanceof Error ? err.message : "Failed to export verified ledger."
      );
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setExportingFormat(null);
      }
    }
  };

  return (
    <div ref={menuRef} className="relative">
      <button
        type="button"
        onClick={() => setIsOpen((prev) => !prev)}
        disabled={Boolean(exportingFormat)}
        aria-expanded={isOpen}
        aria-haspopup="menu"
        aria-label="Export Verified Ledger"
        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 shadow-2xs transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
      >
        {exportingFormat ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin text-indigo-500" />
        ) : (
          <Download className="h-3.5 w-3.5" />
        )}
        <span>Export</span>
        <ChevronDown className="h-3 w-3 opacity-70" />
      </button>

      {isOpen && (
        <div
          role="menu"
          className="absolute right-0 z-40 mt-2 w-72 rounded-xl border border-slate-200 bg-white p-3.5 shadow-xl dark:border-slate-800 dark:bg-slate-900"
        >
          <p className="text-xs font-semibold text-slate-900 dark:text-slate-100">
            Export Verified Ledger
          </p>
          <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">
            Download approved records for Tally or Excel
          </p>

          {/* Pre-Export Filters */}
          <div className="mt-3 space-y-2.5 border-y border-slate-100 py-2.5 dark:border-slate-800">
            <div>
              <label
                htmlFor="export-currency-select"
                className="block text-[10px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400"
              >
                Currency Filter
              </label>
              <select
                id="export-currency-select"
                value={selectedCurrency}
                onChange={(e) => setSelectedCurrency(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs text-slate-800 focus:border-indigo-500 focus:outline-none dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
              >
                <option value="">All Currencies</option>
                {availableCurrencies.map((curr) => (
                  <option key={curr} value={curr}>
                    {curr} Only
                  </option>
                ))}
              </select>
            </div>

            <label className="flex cursor-pointer items-start gap-2 text-xs text-slate-700 dark:text-slate-300">
              <input
                type="checkbox"
                checked={onlyUnexported}
                onChange={(e) => setOnlyUnexported(e.target.checked)}
                className="mt-0.5 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500 dark:border-slate-600 dark:bg-slate-800"
              />
              <span>
                <strong className="font-medium">Unexported only</strong>
                <span className="block text-[10px] text-slate-400">
                  Prevents duplicate Tally imports &amp; stamps batch ID
                </span>
              </span>
            </label>
          </div>

          {/* 3 Format Download Buttons */}
          <div className="mt-2.5 space-y-1">
            <button
              type="button"
              disabled={Boolean(exportingFormat)}
              onClick={() => void handleExport("xlsx")}
              className="flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-xs font-medium text-slate-800 transition hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50 dark:text-slate-200 dark:hover:bg-slate-800 dark:hover:text-indigo-300"
            >
              <span className="flex items-center gap-2">
                <FileSpreadsheet className="h-4 w-4 text-emerald-600" />
                Excel Workbook (.xlsx)
              </span>
              <span className="text-[10px] text-slate-400">2 Sheets</span>
            </button>

            <button
              type="button"
              disabled={Boolean(exportingFormat)}
              onClick={() => void handleExport("tally_xml")}
              className="flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-xs font-medium text-slate-800 transition hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50 dark:text-slate-200 dark:hover:bg-slate-800 dark:hover:text-indigo-300"
            >
              <span className="flex items-center gap-2">
                <FileCode2 className="h-4 w-4 text-indigo-500" />
                Tally Prime XML (.xml)
              </span>
              <span className="text-[10px] text-slate-400">Purchase Vch</span>
            </button>

            <button
              type="button"
              disabled={Boolean(exportingFormat)}
              onClick={() => void handleExport("csv")}
              className="flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-xs font-medium text-slate-800 transition hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50 dark:text-slate-200 dark:hover:bg-slate-800 dark:hover:text-indigo-300"
            >
              <span className="flex items-center gap-2">
                <FileText className="h-4 w-4 text-slate-500" />
                Standard CSV (.csv)
              </span>
              <span className="text-[10px] text-slate-400">UTF-8 BOM</span>
            </button>
          </div>
        </div>
      )}
    </div>
  );
}