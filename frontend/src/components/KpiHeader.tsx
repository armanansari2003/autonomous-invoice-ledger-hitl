"use client";

import React from "react";
import {
  Activity,
  CheckCircle2,
  Clock,
  FileText,
  Mail,
  MessageSquare,
  Moon,
  RefreshCw,
  Send,
  Sun,
  Upload,
  Wallet,
} from "lucide-react";
import { LedgerExportMenu } from "@/components/LedgerExportMenu";
import type {
  AnalyticsOverviewResponse,
  ChannelsStatusResponse,
  HealthResponse,
} from "@/types/invoice";

interface KpiHeaderProps {
  analytics: AnalyticsOverviewResponse | null;
  health: HealthResponse | null;
  channels: ChannelsStatusResponse | null;
  isRefreshing: boolean;
  autoPollingEnabled?: boolean;
  onToggleAutoPolling?: () => void;
  darkMode?: boolean;
  onToggleDarkMode?: () => void;
  onRefresh: () => void;
  onOpenUpload: () => void;
}

function formatSafeNumber(value: unknown, fallback = 0): number {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value;
  }
  return fallback;
}

function formatAmount(amount: unknown): string {
  const safe = formatSafeNumber(amount, 0);
  return safe.toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

export function KpiHeader({
  analytics,
  health,
  channels,
  isRefreshing,
  autoPollingEnabled = true,
  onToggleAutoPolling,
  darkMode = false,
  onToggleDarkMode,
  onRefresh,
  onOpenUpload,
}: KpiHeaderProps) {
  const healthStatusRaw = health?.status?.toLowerCase() ?? "";
  const isCheckpointerDown = health?.checkpointer_healthy === false;
  const isHealthy = healthStatusRaw === "healthy" && !isCheckpointerDown;

  const healthLabel = !health
    ? "CONNECTING"
    : isCheckpointerDown
      ? "DEGRADED (DB)"
      : health.status.toUpperCase();

  const tgEnabled = Boolean(channels?.telegram?.enabled);
  const tgStatus = channels?.telegram?.status ?? "not_configured";
  const tgActive = tgEnabled && tgStatus.toLowerCase() === "active";

  const waEnabled = Boolean(channels?.whatsapp?.enabled);
  const waStatus = channels?.whatsapp?.status ?? "not_configured";
  const waActive = waEnabled && waStatus.toLowerCase() === "active";

  const emailEnabled = Boolean(channels?.email?.enabled);
  const emailStatus = channels?.email?.status ?? "not_configured";
  const emailActive = emailEnabled && emailStatus.toLowerCase() === "active";

  const breakdown = Array.isArray(analytics?.channel_breakdown)
    ? analytics.channel_breakdown
    : [];

  const telegramStats = breakdown.find(
    (c) => (c?.ingest_source ?? "").toUpperCase() === "TELEGRAM"
  );
  const apiStats = breakdown.find(
    (c) => (c?.ingest_source ?? "").toUpperCase() === "API_UPLOAD"
  );
  const emailStats = breakdown.find(
    (c) => (c?.ingest_source ?? "").toUpperCase() === "EMAIL"
  );

  const telegramTotal = formatSafeNumber(telegramStats?.total, 0);
  const apiTotal = formatSafeNumber(apiStats?.total, 0);
  const emailTotal = formatSafeNumber(emailStats?.total, 0);
  const otherTotal = Math.max(
    0,
    breakdown.reduce((sum, c) => sum + formatSafeNumber(c?.total, 0), 0) -
    (telegramTotal + apiTotal + emailTotal)
  );

  const totalJobs = formatSafeNumber(analytics?.total_jobs, 0);
  const verifiedCount = formatSafeNumber(analytics?.verified_count, 0);
  const rejectedCount = formatSafeNumber(analytics?.rejected_count, 0);
  const pendingHitlCount = formatSafeNumber(analytics?.pending_hitl_count, 0);
  const autoVerificationRate = formatSafeNumber(
    analytics?.auto_verification_rate,
    0
  );


  const currencyTotals = Array.isArray(analytics?.currency_totals)
    ? analytics.currency_totals.filter(
      (item) =>
        item &&
        typeof item.currency === "string" &&
        item.currency.trim().length > 0
    )
    : [];

  return (
    <header className="border-b border-slate-200 bg-white px-6 py-4 transition-colors dark:border-slate-800 dark:bg-slate-900">
      {/* Top Bar: Brand, System & Channel Pills, Primary Actions */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-indigo-600 text-white shadow-xs">
            <FileText className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-lg font-semibold tracking-tight text-slate-900 dark:text-slate-100">
              Autonomous Ledger &amp; HITL Console
            </h1>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Omnichannel Invoice Ingestion, Deterministic Audit &amp; Accountant Review
            </p>
          </div>
        </div>


        <div className="flex flex-wrap items-center gap-2">
          {/* System Health Pill */}
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium ${isHealthy
              ? "bg-emerald-50 text-emerald-700 ring-1 ring-inset ring-emerald-600/20 dark:bg-emerald-950/60 dark:text-emerald-300 dark:ring-emerald-500/30"
              : "bg-amber-50 text-amber-800 ring-1 ring-inset ring-amber-600/25 dark:bg-amber-950/60 dark:text-amber-300 dark:ring-amber-500/30"
              }`}
            title={
              health
                ? `Env: ${health.environment} | Checkpointer: ${health.checkpointer_healthy === null
                  ? "N/A"
                  : String(health.checkpointer_healthy)
                }`
                : "Checking backend health"
            }
          >
            <Activity className="h-3.5 w-3.5" />
            Engine: {healthLabel}
          </span>

          {/* Telegram Status Pill */}
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${tgActive
              ? "bg-sky-50 text-sky-700 ring-1 ring-inset ring-sky-600/20 dark:bg-sky-950/60 dark:text-sky-300 dark:ring-sky-500/30"
              : "bg-slate-100 text-slate-600 ring-1 ring-inset ring-slate-500/20 dark:bg-slate-800 dark:text-slate-400 dark:ring-slate-700"
              }`}
            title={channels?.telegram?.last_error || `Telegram status: ${tgStatus}`}
          >
            <Send className="h-3.5 w-3.5" />
            Telegram: {tgActive ? "Active" : tgStatus}
          </span>

          {/* WhatsApp Status Pill */}
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${waActive
              ? "bg-emerald-50 text-emerald-700 ring-1 ring-inset ring-emerald-600/20 dark:bg-emerald-950/60 dark:text-emerald-300 dark:ring-emerald-500/30"
              : "bg-slate-100 text-slate-500 ring-1 ring-inset ring-slate-400/20 dark:bg-slate-800 dark:text-slate-400 dark:ring-slate-700"
              }`}
            title={channels?.whatsapp?.last_error || `WhatsApp status: ${waStatus}`}
          >
            <MessageSquare className="h-3.5 w-3.5" />
            WhatsApp: {waActive ? "Active" : "Off"}
          </span>

          {/* Email Status Pill */}
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${emailActive
              ? "bg-violet-50 text-violet-700 ring-1 ring-inset ring-violet-600/20 dark:bg-violet-950/60 dark:text-violet-300 dark:ring-violet-500/30"
              : "bg-slate-100 text-slate-500 ring-1 ring-inset ring-slate-400/20 dark:bg-slate-800 dark:text-slate-400 dark:ring-slate-700"
              }`}
            title={channels?.email?.last_error || `Email status: ${emailStatus}`}
          >
            <Mail className="h-3.5 w-3.5" />
            Email: {emailActive ? "Active" : "Off"}
          </span>

          {onToggleAutoPolling && (
            <button
              type="button"
              onClick={onToggleAutoPolling}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-2 text-xs font-medium transition ${autoPollingEnabled
                ? "border-emerald-200 bg-emerald-50/70 text-emerald-700 hover:bg-emerald-50 dark:border-emerald-800/70 dark:bg-emerald-950/50 dark:text-emerald-300 dark:hover:bg-emerald-950/80"
                : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-slate-700"
                }`}
              title="Toggle 15-second silent background sync"
              aria-pressed={autoPollingEnabled}
            >
              <span
                className={`h-2 w-2 rounded-full ${autoPollingEnabled ? "bg-emerald-500" : "bg-slate-400"
                  }`}
              />
              Auto-Sync: {autoPollingEnabled ? "15s" : "Paused"}
            </button>
          )}

          {onToggleDarkMode && (
            <button
              type="button"
              onClick={onToggleDarkMode}
              aria-label={darkMode ? "Switch to light mode" : "Switch to dark mode"}
              aria-pressed={darkMode}
              title={darkMode ? "Switch to Light Mode" : "Switch to Dark Mode"}
              className="inline-flex items-center justify-center rounded-lg border border-slate-200 bg-white p-2 text-slate-700 shadow-2xs transition hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800 dark:text-amber-300 dark:hover:bg-slate-700"
            >
              {darkMode ? (
                <Sun className="h-4 w-4" />
              ) : (
                <Moon className="h-4 w-4" />
              )}
            </button>
          )}

          <button
            type="button"
            onClick={onRefresh}
            disabled={isRefreshing}
            aria-label="Refresh dashboard data"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 shadow-2xs transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${isRefreshing ? "animate-spin" : ""}`}
            />
            Refresh
          </button>
          {/* Export Button + Popover */}
          <LedgerExportMenu
            currencyTotals={currencyTotals}
            verifiedCount={verifiedCount}
          />

          <button
            type="button"
            onClick={onOpenUpload}
            aria-label="Upload Invoice"
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white shadow-2xs transition hover:bg-indigo-500"
          >
            <Upload className="h-3.5 w-3.5" />
            Upload Invoice
          </button>
        </div>
      </div>

      {/* 4 KPI Cards */}
      <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {/* Card 1: Total Processed + Channel Split */}
        <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-3.5 dark:border-slate-800 dark:bg-slate-950/60">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
              Total Processed
            </span>
            <FileText className="h-4 w-4 text-slate-400 dark:text-slate-500" />
          </div>
          <div className="mt-1.5 flex items-baseline justify-between gap-2">
            <span className="text-2xl font-bold tabular-nums text-slate-900 dark:text-slate-100">
              {totalJobs}
            </span>
            <span className="text-right text-[11px] text-slate-500 dark:text-slate-400">
              TG:{" "}
              <strong className="font-semibold text-slate-700 dark:text-slate-200">
                {telegramTotal}
              </strong>{" "}
              · Email:{" "}
              <strong className="font-semibold text-slate-700 dark:text-slate-200">
                {emailTotal}
              </strong>{" "}
              · Upload:{" "}
              <strong className="font-semibold text-slate-700 dark:text-slate-200">
                {apiTotal}
              </strong>
              {otherTotal > 0 && (
                <>
                  {" "}
                  · Other:{" "}
                  <strong className="font-semibold text-slate-700 dark:text-slate-200">
                    {otherTotal}
                  </strong>
                </>
              )}
            </span>
          </div>
        </div>

        {/* Card 2: Auto-Verification Rate */}
        <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-3.5 dark:border-slate-800 dark:bg-slate-950/60">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
              Auto-Verification Rate
            </span>
            <CheckCircle2 className="h-4 w-4 text-emerald-500" />
          </div>
          <div className="mt-1.5 flex items-baseline justify-between gap-2">
            <span className="text-2xl font-bold tabular-nums text-emerald-700 dark:text-emerald-400">
              {autoVerificationRate.toFixed(1)}%
            </span>
            <span className="text-[11px] text-slate-500 dark:text-slate-400">
              {verifiedCount} verified · {rejectedCount} rejected
            </span>
          </div>
        </div>

        {/* Card 3: Pending HITL Queue */}
        <div className="rounded-xl border border-amber-200/80 bg-amber-50/50 p-3.5 dark:border-amber-800/60 dark:bg-amber-950/35">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-amber-800 dark:text-amber-300">
              Pending HITL Queue
            </span>
            <Clock className="h-4 w-4 text-amber-600 dark:text-amber-400" />
          </div>
          <div className="mt-1.5 flex items-baseline justify-between gap-2">
            <span className="text-2xl font-bold tabular-nums text-amber-900 dark:text-amber-200">
              {pendingHitlCount}
            </span>
            <span className="text-[11px] font-medium text-amber-700 dark:text-amber-400">
              Awaiting accountant review
            </span>
          </div>
        </div>

        {/* Card 4: Currency-Isolated Verified Ledger Totals */}
        <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-3.5 dark:border-slate-800 dark:bg-slate-950/60">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
              Verified Ledger Totals
            </span>
            <Wallet className="h-4 w-4 text-indigo-500 dark:text-indigo-400" />
          </div>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {currencyTotals.length > 0 ? (
              currencyTotals.map((item) => {
                const code = item.currency.trim().toUpperCase();
                const count = formatSafeNumber(item.invoice_count, 0);
                return (
                  <span
                    key={code}
                    className="inline-flex items-center rounded-md bg-white px-2 py-0.5 text-xs font-semibold tabular-nums text-slate-800 ring-1 ring-inset ring-slate-200 dark:bg-slate-900 dark:text-slate-100 dark:ring-slate-700"
                    title={`${count} verified invoice(s) in ${code}`}
                  >
                    {code} {formatAmount(item.total_amount)}
                  </span>
                );
              })
            ) : (
              <span className="text-sm font-medium text-slate-400 dark:text-slate-500">
                No posted invoices yet
              </span>
            )}
          </div>
        </div>
      </div>
    </header>
  );
}