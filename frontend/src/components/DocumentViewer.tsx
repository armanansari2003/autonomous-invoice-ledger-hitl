"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
    AlertCircle,
    Clock,
    ExternalLink,
    FileText,
    Loader2,
    RefreshCw,
    RotateCw,
    ZoomIn,
    ZoomOut,
} from "lucide-react";
import { getDocumentUrl } from "@/lib/api";
import type { DocumentUrlResponse } from "@/types/invoice";

interface DocumentViewerProps {
    threadId: string | null;
}

const MIN_ZOOM = 0.5;
const MAX_ZOOM = 2.5;
const ZOOM_STEP = 0.25;

function isSafePreviewUrl(rawUrl?: string | null): boolean {
    if (!rawUrl || typeof rawUrl !== "string") return false;
    const trimmed = rawUrl.trim();
    if (trimmed.startsWith("blob:")) return true;
    try {
        const parsed = new URL(trimmed);
        return parsed.protocol === "https:" || parsed.protocol === "http:";
    } catch {
        return false;
    }
}

export function DocumentViewer({ threadId }: DocumentViewerProps) {
    const [docMeta, setDocMeta] = useState<DocumentUrlResponse | null>(null);
    const [isLoading, setIsLoading] = useState<boolean>(false);
    const [errorMsg, setErrorMsg] = useState<string | null>(null);
    const [zoom, setZoom] = useState<number>(1);
    const [rotation, setRotation] = useState<number>(0);

    const requestSeqRef = useRef<number>(0);

    const loadSignedUrl = useCallback(async (targetThreadId: string) => {
        const seq = ++requestSeqRef.current;
        setIsLoading(true);
        setErrorMsg(null);

        try {
            const res = await getDocumentUrl(targetThreadId);
            if (seq !== requestSeqRef.current) return;

            if (!isSafePreviewUrl(res.signed_url)) {
                setDocMeta(null);
                setErrorMsg("Received an invalid or unsafe document preview URL.");
                return;
            }

            setDocMeta(res);
        } catch (err) {
            if (seq !== requestSeqRef.current) return;
            setDocMeta(null);
            setErrorMsg(
                err instanceof Error ? err.message : "Failed to load document preview URL."
            );
        } finally {
            if (seq === requestSeqRef.current) {
                setIsLoading(false);
            }
        }
    }, []);

    useEffect(() => {
        requestSeqRef.current += 1;
        setZoom(1);
        setRotation(0);

        if (!threadId) {
            setDocMeta(null);
            setErrorMsg(null);
            setIsLoading(false);
            return;
        }

        void loadSignedUrl(threadId);
    }, [threadId, loadSignedUrl]);

    const handleZoomIn = () =>
        setZoom((prev) => Math.min(MAX_ZOOM, Number((prev + ZOOM_STEP).toFixed(2))));

    const handleZoomOut = () =>
        setZoom((prev) => Math.max(MIN_ZOOM, Number((prev - ZOOM_STEP).toFixed(2))));

    const handleRotate = () => setRotation((prev) => (prev + 90) % 360);

    const handleReset = () => {
        setZoom(1);
        setRotation(0);
    };

    if (!threadId) {
        return (
            <section
                aria-label="Document Preview"
                className="flex h-full min-h-0 flex-1 flex-col items-center justify-center bg-slate-100/70 p-8 text-center transition-colors dark:bg-slate-950"
            >
                <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-white text-slate-400 shadow-2xs ring-1 ring-slate-200 dark:bg-slate-900 dark:text-slate-500 dark:ring-slate-800">
                    <FileText className="h-7 w-7" />
                </div>
                <h2 className="mt-4 text-sm font-semibold text-slate-800 dark:text-slate-200">
                    No Document Selected
                </h2>
                <p className="mt-1 max-w-xs text-xs text-slate-500 dark:text-slate-400">
                    Select an invoice from the left queue to inspect its original image or PDF
                    side-by-side with AI extracted data.
                </p>
            </section>
        );
    }

    const mime = (docMeta?.mime_type || "").toLowerCase();
    const filenameLower = (docMeta?.original_filename || "").toLowerCase();
    const isImage = mime.startsWith("image/");
    const isPdf = mime === "application/pdf" || filenameLower.endsWith(".pdf");
    const hasValidUrl = Boolean(
        docMeta?.signed_url && isSafePreviewUrl(docMeta.signed_url)
    );
    const ttlMinutes =
        typeof docMeta?.expires_in_seconds === "number" &&
            docMeta.expires_in_seconds > 0
            ? Math.max(1, Math.round(docMeta.expires_in_seconds / 60))
            : null;

    return (
        <section
            aria-label="Document Preview"
            className="flex h-full min-h-0 flex-1 flex-col overflow-hidden bg-white text-slate-900 transition-colors dark:bg-slate-900 dark:text-slate-100"
        >
            {/* Viewer Toolbar */}
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50/90 px-4 py-2.5 transition-colors dark:border-slate-800 dark:bg-slate-950/90">
                <div className="min-w-0 flex-1">
                    <p className="truncate text-xs font-semibold text-slate-900 dark:text-slate-100">
                        {docMeta?.original_filename || "Loading document..."}
                    </p>
                    <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[10px] text-slate-500 dark:text-slate-400">
                        <span className="truncate font-mono">
                            {docMeta?.mime_type || threadId}
                        </span>
                        {ttlMinutes !== null && (
                            <span className="inline-flex items-center gap-1 rounded bg-slate-200/80 px-1.5 py-0.5 text-slate-700 dark:bg-slate-800/90 dark:text-slate-300">
                                <Clock className="h-2.5 w-2.5 text-amber-600 dark:text-amber-400" />
                                Link TTL ~{ttlMinutes}m
                            </span>
                        )}
                    </div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                    {isImage && hasValidUrl && (
                        <>
                            <button
                                type="button"
                                onClick={handleZoomOut}
                                disabled={zoom <= MIN_ZOOM}
                                title="Zoom Out"
                                aria-label="Zoom Out"
                                className="rounded-md bg-white p-1.5 text-slate-700 ring-1 ring-inset ring-slate-200 transition hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-40 dark:bg-slate-800 dark:text-slate-200 dark:ring-0 dark:hover:bg-slate-700"
                            >
                                <ZoomOut className="h-3.5 w-3.5" />
                            </button>

                            <span className="min-w-[3.2rem] text-center font-mono text-[11px] tabular-nums text-slate-700 dark:text-slate-300">
                                {Math.round(zoom * 100)}%
                            </span>

                            <button
                                type="button"
                                onClick={handleZoomIn}
                                disabled={zoom >= MAX_ZOOM}
                                title="Zoom In"
                                aria-label="Zoom In"
                                className="rounded-md bg-white p-1.5 text-slate-700 ring-1 ring-inset ring-slate-200 transition hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-40 dark:bg-slate-800 dark:text-slate-200 dark:ring-0 dark:hover:bg-slate-700"
                            >
                                <ZoomIn className="h-3.5 w-3.5" />
                            </button>

                            <button
                                type="button"
                                onClick={handleRotate}
                                title="Rotate 90°"
                                aria-label="Rotate 90 degrees"
                                className="rounded-md bg-white p-1.5 text-slate-700 ring-1 ring-inset ring-slate-200 transition hover:bg-slate-100 dark:bg-slate-800 dark:text-slate-200 dark:ring-0 dark:hover:bg-slate-700"
                            >
                                <RotateCw className="h-3.5 w-3.5" />
                            </button>

                            <button
                                type="button"
                                onClick={handleReset}
                                className="rounded-md bg-white px-2 py-1 text-[11px] font-medium text-slate-700 ring-1 ring-inset ring-slate-200 transition hover:bg-slate-100 dark:bg-slate-800 dark:text-slate-200 dark:ring-0 dark:hover:bg-slate-700"
                            >
                                Reset
                            </button>
                        </>
                    )}

                    <button
                        type="button"
                        onClick={() => void loadSignedUrl(threadId)}
                        disabled={isLoading}
                        title="Refresh signed preview URL"
                        className="inline-flex items-center gap-1 rounded-md bg-white px-2.5 py-1.5 text-[11px] font-medium text-slate-700 ring-1 ring-inset ring-slate-200 transition hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-slate-800 dark:text-slate-200 dark:ring-0 dark:hover:bg-slate-700"
                    >
                        <RefreshCw className={`h-3 w-3 ${isLoading ? "animate-spin" : ""}`} />
                        Refresh Preview
                    </button>

                    {hasValidUrl && docMeta?.signed_url && (
                        <a
                            href={docMeta.signed_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            title={
                                isPdf ? "Open PDF in New Tab" : "Open original file in new tab"
                            }
                            className="inline-flex items-center gap-1 rounded-md bg-indigo-600 px-2.5 py-1.5 text-[11px] font-semibold text-white transition hover:bg-indigo-500"
                        >
                            <ExternalLink className="h-3 w-3" />
                            {isPdf ? "Open PDF in New Tab" : "Open"}
                        </a>
                    )}
                </div>
            </div>

            {/* Main Preview Canvas (Scrolls independently when zoomed/tall) */}
            <div className="relative min-h-0 flex-1 overflow-auto bg-white p-4 transition-colors dark:bg-slate-900">
                {isLoading ? (
                    <div className="flex h-full min-h-[240px] flex-col items-center justify-center gap-2 text-slate-600 dark:text-slate-300">
                        <Loader2 className="h-7 w-7 animate-spin text-indigo-600 dark:text-indigo-400" />
                        <p className="text-xs">Generating secure preview link...</p>
                    </div>
                ) : errorMsg ? (
                    <div className="flex h-full min-h-[240px] items-center justify-center">
                        <div className="max-w-sm rounded-xl border border-rose-200 bg-rose-50 p-5 text-center dark:border-rose-500/30 dark:bg-rose-950/40">
                            <AlertCircle className="mx-auto h-7 w-7 text-rose-600 dark:text-rose-400" />
                            <p className="mt-2 text-xs font-semibold text-rose-900 dark:text-rose-200">
                                Preview Unavailable or Expired
                            </p>
                            <p className="mt-1 text-[11px] text-rose-700 dark:text-rose-300/90">
                                {errorMsg}
                            </p>
                            <button
                                type="button"
                                onClick={() => void loadSignedUrl(threadId)}
                                className="mt-3 rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-rose-500"
                            >
                                Refresh Preview
                            </button>
                        </div>
                    </div>
                ) : hasValidUrl && docMeta?.signed_url ? (
                    isImage ? (
                        <div className="flex min-h-full w-max min-w-full items-start justify-center p-4">
                            {/* eslint-disable-next-line @next/next/no-img-element */}
                            <img
                                src={docMeta.signed_url}
                                alt={docMeta.original_filename || "Invoice document"}
                                onError={() =>
                                    setErrorMsg(
                                        "Signed preview link may have expired or failed to load. Click Refresh Preview."
                                    )
                                }
                                style={{
                                    transform: `scale(${zoom}) rotate(${rotation}deg)`,
                                    transformOrigin: "top center",
                                }}
                                className="max-w-none shrink-0 rounded-lg border border-slate-200/80 shadow-md transition-transform duration-150 dark:border-slate-800 dark:shadow-2xl"
                            />
                        </div>
                    ) : isPdf ? (
                        <iframe
                            src={docMeta.signed_url}
                            title={docMeta.original_filename || "Invoice PDF"}
                            className="h-full min-h-[600px] w-full rounded-lg border border-slate-200 bg-white dark:border-slate-700"
                        />
                    ) : (
                        <div className="flex h-full min-h-[240px] items-center justify-center">
                            <div className="max-w-sm rounded-xl border border-slate-200 bg-slate-50 p-5 text-center dark:border-slate-700 dark:bg-slate-800/70">
                                <p className="text-xs text-slate-700 dark:text-slate-300">
                                    Inline preview not supported for{" "}
                                    <code className="rounded bg-slate-200 px-1.5 py-0.5 text-[11px] dark:bg-slate-900">
                                        {docMeta.mime_type || "unknown"}
                                    </code>
                                    .
                                </p>
                                <a
                                    href={docMeta.signed_url}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    className="mt-3 inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-indigo-500"
                                >
                                    <ExternalLink className="h-3.5 w-3.5" />
                                    Open in New Tab
                                </a>
                            </div>
                        </div>
                    )
                ) : null}
            </div>
        </section>
    );
}