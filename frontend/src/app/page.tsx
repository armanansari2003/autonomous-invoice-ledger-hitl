"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { AlertOctagon, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { AuditReviewPanel } from "@/components/AuditReviewPanel";
import { DocumentViewer } from "@/components/DocumentViewer";
import { KpiHeader } from "@/components/KpiHeader";
import { PendingQueueSidebar } from "@/components/PendingQueueSidebar";
import { UploadModal } from "@/components/UploadModal";
import {
  getAnalyticsOverview,
  getChannelsStatus,
  getHealth,
  getHitlDetail,
  getPendingHitlJobs,
} from "@/lib/api";
import type {
  AnalyticsOverviewResponse,
  ChannelsStatusResponse,
  HealthResponse,
  HitlDetailResponse,
  PendingHitlJobSummary,
} from "@/types/invoice";

const AUTO_SYNC_INTERVAL_MS = 15_000;
const UPLOAD_WATCH_INTERVAL_MS = 3_000;
const UPLOAD_WATCH_MAX_ATTEMPTS = 15; // 45s safety cap
const THEME_STORAGE_KEY = "hitl_theme_mode";
const BACKEND_DISPLAY_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000";

export default function HitlDashboardPage() {
  // Core Telemetry & Queue State
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [channels, setChannels] = useState<ChannelsStatusResponse | null>(null);
  const [analytics, setAnalytics] = useState<AnalyticsOverviewResponse | null>(
    null
  );
  const [pendingJobs, setPendingJobs] = useState<PendingHitlJobSummary[]>([]);
  const [isBackendOffline, setIsBackendOffline] = useState<boolean>(false);
  const [isRefreshing, setIsRefreshing] = useState<boolean>(false);

  // Selected Document & Audit Detail State
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<HitlDetailResponse | null>(
    null
  );
  const [isDetailLoading, setIsDetailLoading] = useState<boolean>(false);

  // Controls & Background Watchers
  const [autoPollingEnabled, setAutoPollingEnabled] = useState<boolean>(true);
  const [darkMode, setDarkMode] = useState<boolean>(true);
  const [isUploadOpen, setIsUploadOpen] = useState<boolean>(false);
  const [watchingThreadId, setWatchingThreadId] = useState<string | null>(null);

  const initialBootDoneRef = useRef<boolean>(false);
  const prevPendingCountRef = useRef<number | null>(null);
  const detailReqSeqRef = useRef<number>(0);
  const lastResolvedThreadRef = useRef<string | null>(null);

  // Restore saved theme mode on mount
  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "light") {
        setDarkMode(false);
      } else if (saved === "dark") {
        setDarkMode(true);
      }
    } catch {
      // Ignore storage access restrictions
    }
  }, []);

  // Sync theme mode with <html> element and localStorage
  useEffect(() => {
    const root = document.documentElement;
    if (darkMode) {
      root.classList.add("dark");
    } else {
      root.classList.remove("dark");
    }
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, darkMode ? "dark" : "light");
    } catch {
      // Ignore storage access restrictions
    }
  }, [darkMode]);

  // Sync selected thread_id into URL query param (?thread=...) without full reload
  const selectThread = useCallback((threadId: string | null) => {
    setSelectedThreadId(threadId);
    try {
      const url = new URL(window.location.href);
      if (threadId) {
        url.searchParams.set("thread", threadId);
      } else {
        url.searchParams.delete("thread");
      }
      window.history.replaceState({}, "", url.toString());
    } catch {
      // Ignore history API restrictions
    }
  }, []);

  // Load selected invoice detail whenever selectedThreadId changes
  const loadSelectedDetail = useCallback(async (threadId: string) => {
    const seq = ++detailReqSeqRef.current;
    setIsDetailLoading(true);
    try {
      const detail = await getHitlDetail(threadId);
      if (seq === detailReqSeqRef.current) {
        setSelectedDetail(detail);
      }
    } catch (err) {
      if (seq === detailReqSeqRef.current) {
        setSelectedDetail(null);
        toast.error(
          err instanceof Error ? err.message : "Failed to load invoice details."
        );
      }
    } finally {
      if (seq === detailReqSeqRef.current) {
        setIsDetailLoading(false);
      }
    }
  }, []);

  // Parallel Dashboard Refresh
  const refreshDashboard = useCallback(
    async (opts?: { silent?: boolean; autoAdvanceAfterDecision?: boolean }) => {
      const silent = Boolean(opts?.silent);
      if (!silent) setIsRefreshing(true);

      const [healthRes, channelsRes, analyticsRes, pendingRes] =
        await Promise.allSettled([
          getHealth(),
          getChannelsStatus(),
          getAnalyticsOverview(12),
          getPendingHitlJobs(),
        ]);

      const allFailed =
        healthRes.status === "rejected" &&
        channelsRes.status === "rejected" &&
        analyticsRes.status === "rejected" &&
        pendingRes.status === "rejected";

      setIsBackendOffline(allFailed);

      if (healthRes.status === "fulfilled") setHealth(healthRes.value);
      if (channelsRes.status === "fulfilled") setChannels(channelsRes.value);
      if (analyticsRes.status === "fulfilled") setAnalytics(analyticsRes.value);

      if (pendingRes.status === "fulfilled") {
        const nextPending = Array.isArray(pendingRes.value)
          ? pendingRes.value
          : [];
        setPendingJobs(nextPending);

        // Notify accountant if new invoice arrived during background polling
        if (
          silent &&
          prevPendingCountRef.current !== null &&
          nextPending.length > prevPendingCountRef.current
        ) {
          const diff = nextPending.length - prevPendingCountRef.current;
          toast.info(
            `${diff} new invoice${diff > 1 ? "s" : ""} arrived in HITL queue.`
          );
        }
        prevPendingCountRef.current = nextPending.length;

        // First boot: honor ?thread= deep-link or auto-select first pending item
        if (!initialBootDoneRef.current) {
          initialBootDoneRef.current = true;
          let urlThread: string | null = null;
          try {
            urlThread = new URLSearchParams(window.location.search).get(
              "thread"
            );
          } catch {
            urlThread = null;
          }

          if (urlThread && urlThread.trim()) {
            selectThread(urlThread.trim());
          } else if (nextPending.length > 0) {
            selectThread(nextPending[0].thread_id);
          }
        } else if (opts?.autoAdvanceAfterDecision) {
          const justResolved = lastResolvedThreadRef.current;
          lastResolvedThreadRef.current = null;

          const candidate =
            nextPending.find((item) => item.thread_id !== justResolved) ??
            nextPending[0] ??
            null;

          if (candidate) {
            if (candidate.thread_id === selectedThreadId) {
              void loadSelectedDetail(candidate.thread_id);
            } else {
              selectThread(candidate.thread_id);
            }
          } else {
            selectThread(null);
            setSelectedDetail(null);
          }
        }
      }

      if (!silent) setIsRefreshing(false);
    },
    [selectThread, selectedThreadId, loadSelectedDetail]
  );

  // Initial boot load
  useEffect(() => {
    void refreshDashboard();
  }, [refreshDashboard]);

  // Fetch detail when selectedThreadId changes
  useEffect(() => {
    detailReqSeqRef.current += 1;
    if (!selectedThreadId) {
      setSelectedDetail(null);
      setIsDetailLoading(false);
      return;
    }
    void loadSelectedDetail(selectedThreadId);
  }, [selectedThreadId, loadSelectedDetail]);

  // Visibility-Aware 15s Background Auto-Sync
  useEffect(() => {
    if (!autoPollingEnabled || isUploadOpen) return;

    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void refreshDashboard({ silent: true });
      }
    }, AUTO_SYNC_INTERVAL_MS);

    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        void refreshDashboard({ silent: true });
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [autoPollingEnabled, isUploadOpen, refreshDashboard]);

  // Fast 3s Watcher for Newly Uploaded In-Flight Invoice
  useEffect(() => {
    if (!watchingThreadId) return;

    let attempts = 0;
    const interval = window.setInterval(async () => {
      attempts += 1;
      try {
        const latest = await getHitlDetail(watchingThreadId);
        const status = (latest.job_status || "").toUpperCase();

        if (status && status !== "PROCESSING") {
          setWatchingThreadId(null);
          if (selectedThreadId === watchingThreadId) {
            setSelectedDetail(latest);
          }
          if (status === "PENDING_HITL") {
            toast.warning(
              "AI Audit Complete — Invoice flagged for HITL review."
            );
          } else if (status === "VERIFIED") {
            toast.success(
              "AI Audit Complete — Invoice Auto-Verified & Posted!"
            );
          } else if (status === "REJECTED" || status === "FAILED") {
            toast.error(`Processing finished with status: ${status}`);
          }
          void refreshDashboard({ silent: true });
          return;
        }
      } catch {
        // Keep watching until safety cap
      }

      if (attempts >= UPLOAD_WATCH_MAX_ATTEMPTS) {
        setWatchingThreadId(null);
      }
    }, UPLOAD_WATCH_INTERVAL_MS);

    return () => window.clearInterval(interval);
  }, [watchingThreadId, selectedThreadId, refreshDashboard]);

  // Keyboard Shortcuts (Alt+R, Alt+U, Alt+ArrowDown/Up)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!e.altKey) return;

      const tag = (e.target as HTMLElement | null)?.tagName?.toLowerCase();
      const isTyping =
        tag === "input" || tag === "textarea" || tag === "select";

      if (e.key.toLowerCase() === "r") {
        e.preventDefault();
        void refreshDashboard();
        return;
      }

      if (e.key.toLowerCase() === "u") {
        e.preventDefault();
        setIsUploadOpen(true);
        return;
      }

      if (!isTyping && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
        if (pendingJobs.length === 0) return;
        e.preventDefault();
        const currIdx = pendingJobs.findIndex(
          (j) => j.thread_id === selectedThreadId
        );
        if (e.key === "ArrowDown") {
          const nextIdx = currIdx < 0 ? 0 : (currIdx + 1) % pendingJobs.length;
          selectThread(pendingJobs[nextIdx].thread_id);
        } else {
          const prevIdx =
            currIdx <= 0 ? pendingJobs.length - 1 : currIdx - 1;
          selectThread(pendingJobs[prevIdx].thread_id);
        }
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [pendingJobs, selectedThreadId, selectThread, refreshDashboard]);

  const handleUploadSuccess = (createdThreadId: string) => {
    selectThread(createdThreadId);
    setWatchingThreadId(createdThreadId);
    void refreshDashboard({ silent: true });
  };

  const handleDecisionSuccess = () => {
    lastResolvedThreadRef.current = selectedThreadId;
    void refreshDashboard({ autoAdvanceAfterDecision: true });
  };

  return (
    <div className="flex min-h-dvh flex-col bg-slate-100 transition-colors dark:bg-slate-950">
      {/* Top KPI & Telemetry Header */}
      <KpiHeader
        analytics={analytics}
        health={health}
        channels={channels}
        isRefreshing={isRefreshing}
        autoPollingEnabled={autoPollingEnabled}
        onToggleAutoPolling={() => setAutoPollingEnabled((prev) => !prev)}
        darkMode={darkMode}
        onToggleDarkMode={() => setDarkMode((prev) => !prev)}
        onRefresh={() => void refreshDashboard()}
        onOpenUpload={() => setIsUploadOpen(true)}
      />

      {/* Offline Connection Alert Banner */}
      {isBackendOffline && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 border-b border-rose-200 bg-rose-50 px-6 py-2.5 text-xs text-rose-800 dark:border-rose-500/30 dark:bg-rose-950/60 dark:text-rose-200"
        >
          <div className="flex items-center gap-2">
            <AlertOctagon className="h-4 w-4 shrink-0 text-rose-600" />
            <span>
              Backend Unreachable — Verify FastAPI server is running on{" "}
              <code className="rounded bg-rose-100 px-1.5 py-0.5 font-mono text-[11px]">
                {BACKEND_DISPLAY_URL}
              </code>
              .
            </span>
          </div>

          <button
            type="button"
            onClick={() => void refreshDashboard()}
            className="inline-flex items-center gap-1 rounded-md bg-rose-600 px-2.5 py-1 text-[11px] font-semibold text-white transition hover:bg-rose-500"
          >
            <RefreshCw className="h-3 w-3" />
            <span>Retry Connection</span>
          </button>
        </div>
      )}

      {/* Main 3-Pane Split Workspace */}
      <main
        id="main-workspace"
        className="flex flex-1 flex-col lg:min-h-0 lg:flex-row lg:overflow-hidden"
      >
        <PendingQueueSidebar
          pendingJobs={pendingJobs}
          recentJobs={analytics?.recent_jobs ?? []}
          selectedThreadId={selectedThreadId}
          onSelectThread={(tid) => selectThread(tid)}
        />

        <div className="flex min-h-[420px] flex-1 flex-col lg:min-h-0 lg:flex-row lg:overflow-hidden">
          <DocumentViewer threadId={selectedThreadId} />

          <AuditReviewPanel
            detail={selectedDetail}
            isLoading={isDetailLoading}
            onDecisionSuccess={handleDecisionSuccess}
          />
        </div>
      </main>

      {/* Manual Upload Modal */}
      <UploadModal
        isOpen={isUploadOpen}
        onClose={() => setIsUploadOpen(false)}
        onUploadSuccess={handleUploadSuccess}
      />
    </div>
  );
}