"use client";

import React, { useEffect, useMemo, useState } from "react";
import {
    AlertTriangle,
    CheckCircle2,
    FileCheck2,
    Loader2,
    Plus,
    Save,
    ShieldAlert,
    Trash2,
    XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { resumeHitlJob } from "@/lib/api";
import type {
    ExtractedInvoice,
    HitlDetailResponse,
    LineItem,
} from "@/types/invoice";

interface AuditReviewPanelProps {
    detail: HitlDetailResponse | null;
    isLoading: boolean;
    onDecisionSuccess: (nextSuggestedAction?: "next") => void;
}

const REVIEWER_STORAGE_KEY = "hitl_reviewer_identity";

function safeNum(val: unknown, fallback = 0): number {
    if (typeof val === "number" && Number.isFinite(val)) return val;
    if (typeof val === "string" && val.trim() !== "") {
        const parsed = Number(val);
        if (Number.isFinite(parsed)) return parsed;
    }
    return fallback;
}

function toEditableInvoice(raw?: ExtractedInvoice | null): ExtractedInvoice {
    return {
        vendor_name: raw?.vendor_name ?? "",
        invoice_number: raw?.invoice_number ?? "",
        invoice_date: raw?.invoice_date ?? "",
        currency: (raw?.currency ?? "NPR").trim().toUpperCase(),
        subtotal: safeNum(raw?.subtotal, 0),
        tax_amount: safeNum(raw?.tax_amount, 0),
        total_amount: safeNum(raw?.total_amount, 0),
        line_items: Array.isArray(raw?.line_items)
            ? raw.line_items.map((item) => {
                const rec = item as unknown as Record<string, unknown>;
                const qty = safeNum(item?.quantity, 1);
                const price = safeNum(item?.unit_price, 0);
                const resolvedAmount =
                    item?.amount != null
                        ? safeNum(item.amount, 0)
                        : rec?.line_total != null
                            ? safeNum(rec.line_total, 0)
                            : rec?.total != null
                                ? safeNum(rec.total, 0)
                                : Number((qty * price).toFixed(2));

                return {
                    description: item?.description ?? "",
                    quantity: qty,
                    unit_price: price,
                    amount: resolvedAmount,
                };
            })
            : [],
    };
}
function formatAuditIssue(raw: unknown): string {
    if (typeof raw === "string") {
        return raw.trim();
    }
    if (raw && typeof raw === "object") {
        const obj = raw as Record<string, unknown>;
        const text =
            obj.message ?? obj.reason ?? obj.detail ?? obj.description;
        const prefixParts = [obj.severity, obj.code, obj.field ?? obj.field_name]
            .filter(
                (part): part is string =>
                    typeof part === "string" && part.trim().length > 0
            )
            .map((part) => part.trim());

        if (typeof text === "string" && text.trim().length > 0) {
            return prefixParts.length > 0
                ? `[${prefixParts.join(" · ")}] ${text.trim()}`
                : text.trim();
        }
        try {
            return JSON.stringify(raw);
        } catch {
            return "";
        }
    }
    return raw == null ? "" : String(raw).trim();
}


export function AuditReviewPanel({
    detail,
    isLoading,
    onDecisionSuccess,
}: AuditReviewPanelProps) {
    const [form, setForm] = useState<ExtractedInvoice>(() =>
        toEditableInvoice(null)
    );
    const [initialSnapshot, setInitialSnapshot] = useState<string>("");
    const [reviewedBy, setReviewedBy] = useState<string>("Senior Accountant");
    const [reason, setReason] = useState<string>("");
    const [isSubmitting, setIsSubmitting] = useState<boolean>(false);

    useEffect(() => {
        try {
            const saved = window.localStorage.getItem(REVIEWER_STORAGE_KEY);
            if (saved && saved.trim()) {
                setReviewedBy(saved.trim());
            }
        } catch {
            // Ignore storage access errors
        }
    }, []);

    useEffect(() => {
        const editable = toEditableInvoice(detail?.extracted_invoice);
        setForm(editable);
        setInitialSnapshot(JSON.stringify(editable));
        setReason("");
    }, [detail]);

    const isDirty = useMemo(
        () => JSON.stringify(form) !== initialSnapshot,
        [form, initialSnapshot]
    );

    const mathStatus = useMemo(() => {
        const sub = safeNum(form.subtotal, 0);
        const tax = safeNum(form.tax_amount, 0);
        const tot = safeNum(form.total_amount, 0);
        const expected = Number((sub + tax).toFixed(2));
        const diff = Math.abs(Number((expected - tot).toFixed(2)));
        const isZero = tot <= 0;
        return {
            isBalanced: !isZero && diff <= 0.02,
            isZero,
            expected,
            diff: Number(diff.toFixed(2)),
        };
    }, [form.subtotal, form.tax_amount, form.total_amount]);

    const auditIssues = useMemo(() => {
        const items: string[] = [];
        const pushUnique = (value: unknown) => {
            const formatted = formatAuditIssue(value);
            if (formatted && !items.includes(formatted)) {
                items.push(formatted);
            }
        };

        pushUnique(detail?.pending_hitl_prompt?.reason);
        if (Array.isArray(detail?.pending_hitl_prompt?.issues)) {
            for (const iss of detail.pending_hitl_prompt.issues) {
                pushUnique(iss);
            }
        }
        if (Array.isArray(detail?.validation_report?.issues)) {
            for (const iss of detail.validation_report.issues) {
                pushUnique(iss);
            }
        }
        return items;
    }, [detail]);


    const updateField = <K extends keyof ExtractedInvoice>(
        key: K,
        value: ExtractedInvoice[K]
    ) => {
        setForm((prev) => ({ ...prev, [key]: value }));
    };

    const updateLineItem = (
        idx: number,
        key: keyof LineItem,
        value: string | number
    ) => {
        setForm((prev) => {
            if (idx < 0 || idx >= prev.line_items.length) return prev;
            const nextItems = [...prev.line_items];
            const current = { ...nextItems[idx], [key]: value };

            if (key === "quantity" || key === "unit_price") {
                const q = safeNum(key === "quantity" ? value : current.quantity, 0);
                const p = safeNum(key === "unit_price" ? value : current.unit_price, 0);
                current.amount = Number((q * p).toFixed(2));
            }

            nextItems[idx] = current;
            return { ...prev, line_items: nextItems };
        });
    };

    const addLineItem = () => {
        setForm((prev) => ({
            ...prev,
            line_items: [
                ...prev.line_items,
                { description: "", quantity: 1, unit_price: 0, amount: 0 },
            ],
        }));
    };

    const removeLineItem = (idx: number) => {
        setForm((prev) => ({
            ...prev,
            line_items: prev.line_items.filter((_, i) => i !== idx),
        }));
    };

    const handleSubmitDecision = async (
        action: "APPROVE" | "REJECT",
        withEdits: boolean
    ) => {
        if (!detail?.thread_id || isSubmitting) return;

        const cleanReviewer = reviewedBy.trim();
        if (!cleanReviewer) {
            toast.error("Please enter Reviewer Name / Email before submitting.");
            return;
        }

        const cleanReason = reason.trim();
        if (action === "REJECT" && !cleanReason) {
            toast.error("Rejection reason is mandatory before rejecting an invoice.");
            return;
        }

        if (action === "APPROVE" && !withEdits && isDirty) {
            toast.warning(
                "You have unsaved edits. Use 'Save Edits & Approve' so changes are posted."
            );
            return;
        }

        try {
            window.localStorage.setItem(REVIEWER_STORAGE_KEY, cleanReviewer);
        } catch {
            // Ignore storage error
        }

        const normalizedInvoice: ExtractedInvoice = {
            ...form,
            vendor_name: (form.vendor_name ?? "").trim() || null,
            invoice_number: (form.invoice_number ?? "").trim() || null,
            invoice_date: (form.invoice_date ?? "").trim() || null,
            currency: (form.currency ?? "NPR").trim().toUpperCase() || "NPR",
            subtotal: safeNum(form.subtotal, 0),
            tax_amount: safeNum(form.tax_amount, 0),
            total_amount: safeNum(form.total_amount, 0),
            line_items: form.line_items.map((li) => ({
                description: li.description.trim(),
                quantity: safeNum(li.quantity, 0),
                unit_price: safeNum(li.unit_price, 0),
                amount: safeNum(li.amount, 0),
            })),
        };

        setIsSubmitting(true);
        try {
            await resumeHitlJob(detail.thread_id, {
                action,
                reviewed_by: cleanReviewer,
                reason: cleanReason || undefined,
                corrected_invoice: action === "APPROVE" && withEdits ? normalizedInvoice : null,
            });

            const isTelegram =
                (detail.ingest_source || "").trim().toUpperCase() === "TELEGRAM";

            if (action === "APPROVE") {
                toast.success(
                    isTelegram
                        ? "Invoice Approved & Posted! Telegram sender notified."
                        : "Invoice Approved & Posted to Ledger!"
                );
            } else {
                toast.success(
                    isTelegram
                        ? "Rejected & Telegram sender notified"
                        : "Invoice Rejected."
                );
            }

            onDecisionSuccess("next");
        } catch (err) {
            toast.error(
                err instanceof Error ? err.message : "Failed to submit HITL decision."
            );
        } finally {
            setIsSubmitting(false);
        }
    };

    if (isLoading) {
        return (
            <section className="flex h-full w-full items-center justify-center border-l border-slate-200 bg-white transition-colors dark:border-slate-800 dark:bg-slate-900 lg:w-[460px] xl:w-[520px]">
                <div className="flex flex-col items-center gap-2 text-slate-500 dark:text-slate-400">
                    <Loader2 className="h-6 w-6 animate-spin text-indigo-600" />
                    <p className="text-xs font-medium">
                        Loading AI extraction &amp; audit report...
                    </p>
                </div>
            </section>
        );
    }

    if (!detail) {
        return (
            <section className="flex h-full w-full flex-col items-center justify-center border-l border-slate-200 bg-white p-8 text-center transition-colors dark:border-slate-800 dark:bg-slate-900 lg:w-[460px] xl:w-[520px]">
                <ShieldAlert className="h-9 w-9 text-slate-300 dark:text-slate-600" />
                <p className="mt-3 text-sm font-semibold text-slate-800 dark:text-slate-200">
                    Audit Inspector Ready
                </p>
                <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                    Select a document on the left to inspect extracted fields, line items,
                    and validation flags.
                </p>
            </section>
        );
    }

    const isReviewable =
        detail.job_status === "PENDING_HITL" || detail.is_interrupted;

    return (
        <section
            aria-label="Invoice Audit and Decision Controls"
            className="flex h-full w-full flex-col border-l border-slate-200 bg-white transition-colors dark:border-slate-800 dark:bg-slate-900 lg:w-[460px] xl:w-[520px]"
        >
            {/* Panel Header */}
            <div className="flex items-center justify-between gap-2 border-b border-slate-200 px-5 py-3.5 dark:border-slate-800">
                <div className="min-w-0">
                    <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                        {isReviewable ? "Accountant HITL Review" : "Read-Only Audit Mode"}
                    </h2>
                    <p className="truncate font-mono text-[11px] text-slate-400 dark:text-slate-500">
                        {detail.thread_id}
                    </p>
                </div>

                <span
                    className={`shrink-0 rounded-full px-2.5 py-1 text-[11px] font-semibold ${detail.job_status === "VERIFIED"
                        ? "bg-emerald-50 text-emerald-700 ring-1 ring-inset ring-emerald-600/20 dark:bg-emerald-950/60 dark:text-emerald-300 dark:ring-emerald-500/30"
                        : detail.job_status === "REJECTED"
                            ? "bg-rose-50 text-rose-700 ring-1 ring-inset ring-rose-600/20 dark:bg-rose-950/60 dark:text-rose-300 dark:ring-rose-500/30"
                            : "bg-amber-50 text-amber-800 ring-1 ring-inset ring-amber-600/20 dark:bg-amber-950/60 dark:text-amber-300 dark:ring-amber-500/30"
                        }`}
                >
                    {detail.job_status}
                </span>
            </div>

            {/* Scrollable Body */}
            <div className="flex-1 space-y-4 overflow-y-auto p-5">
                {/* AI Audit Alert Banner */}
                {auditIssues.length > 0 && (
                    <div
                        role="alert"
                        className="rounded-xl border border-amber-300/90 bg-amber-50/90 p-3.5 dark:border-amber-700/70 dark:bg-amber-950/50"
                    >
                        <div className="flex items-center gap-2 text-xs font-semibold text-amber-950 dark:text-amber-200">
                            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
                            <span>AI Validation Flags ({auditIssues.length})</span>
                        </div>
                        <ul className="mt-1.5 list-disc space-y-1 pl-5 text-xs text-amber-900 dark:text-amber-200/90">
                            {auditIssues.map((issue, idx) => (
                                <li key={`${idx}-${issue}`}>{issue}</li>
                            ))}
                        </ul>
                    </div>
                )}

                {/* Header Fields Grid */}
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <div className="sm:col-span-2">
                        <label
                            htmlFor="inv-vendor"
                            className="block text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400"
                        >
                            Vendor Name
                        </label>
                        <input
                            id="inv-vendor"
                            type="text"
                            disabled={!isReviewable || isSubmitting}
                            value={form.vendor_name ?? ""}
                            onChange={(e) => updateField("vendor_name", e.target.value)}
                            className={`mt-1 w-full rounded-lg border bg-white px-3 py-2 text-xs font-medium focus:border-indigo-500 focus:outline-none disabled:bg-slate-50 dark:bg-slate-800 dark:disabled:bg-slate-800/50 ${(form.vendor_name ?? "").trim().toUpperCase() === "UNKNOWN"
                                ? "border-amber-400 text-amber-900 disabled:text-amber-800 dark:border-amber-500/80 dark:text-amber-200 dark:disabled:text-amber-300"
                                : "border-slate-200 text-slate-900 disabled:text-slate-600 dark:border-slate-700 dark:text-slate-100 dark:disabled:text-slate-400"
                                }`}
                        />

                    </div>

                    <div>
                        <label
                            htmlFor="inv-number"
                            className="block text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400"
                        >
                            Invoice Number
                        </label>
                        <input
                            id="inv-number"
                            type="text"
                            disabled={!isReviewable || isSubmitting}
                            value={form.invoice_number ?? ""}
                            onChange={(e) => updateField("invoice_number", e.target.value)}
                            className={`mt-1 w-full rounded-lg border bg-white px-3 py-2 font-mono text-xs focus:border-indigo-500 focus:outline-none disabled:bg-slate-50 dark:bg-slate-800 dark:disabled:bg-slate-800/50 ${(form.invoice_number ?? "").trim().toUpperCase() === "UNKNOWN"
                                ? "border-amber-400 text-amber-900 disabled:text-amber-800 dark:border-amber-500/80 dark:text-amber-200 dark:disabled:text-amber-300"
                                : "border-slate-200 text-slate-900 disabled:text-slate-600 dark:border-slate-700 dark:text-slate-100 dark:disabled:text-slate-400"
                                }`}
                        />

                    </div>

                    <div>
                        <label
                            htmlFor="inv-date"
                            className="block text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400"
                        >
                            Invoice Date
                        </label>
                        <input
                            id="inv-date"
                            type="text"
                            placeholder="YYYY-MM-DD"
                            disabled={!isReviewable || isSubmitting}
                            value={form.invoice_date ?? ""}
                            onChange={(e) => updateField("invoice_date", e.target.value)}
                            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none disabled:bg-slate-50 disabled:text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:disabled:bg-slate-800/50 dark:disabled:text-slate-400"
                        />
                    </div>

                    <div>
                        <label
                            htmlFor="inv-currency"
                            className="block text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400"
                        >
                            Currency
                        </label>
                        <input
                            id="inv-currency"
                            type="text"
                            disabled={!isReviewable || isSubmitting}
                            value={form.currency ?? ""}
                            onChange={(e) =>
                                updateField("currency", e.target.value.toUpperCase())
                            }
                            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-xs uppercase text-slate-900 focus:border-indigo-500 focus:outline-none disabled:bg-slate-50 disabled:text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:disabled:bg-slate-800/50 dark:disabled:text-slate-400"
                        />
                    </div>

                    <div>
                        <label
                            htmlFor="inv-subtotal"
                            className="block text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400"
                        >
                            Subtotal
                        </label>
                        <input
                            id="inv-subtotal"
                            type="number"
                            step="0.01"
                            disabled={!isReviewable || isSubmitting}
                            value={form.subtotal ?? 0}
                            onChange={(e) =>
                                updateField("subtotal", safeNum(e.target.value, 0))
                            }
                            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs tabular-nums text-slate-900 focus:border-indigo-500 focus:outline-none disabled:bg-slate-50 disabled:text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:disabled:bg-slate-800/50 dark:disabled:text-slate-400"
                        />
                    </div>

                    <div>
                        <label
                            htmlFor="inv-tax"
                            className="block text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400"
                        >
                            Tax Amount
                        </label>
                        <input
                            id="inv-tax"
                            type="number"
                            step="0.01"
                            disabled={!isReviewable || isSubmitting}
                            value={form.tax_amount ?? 0}
                            onChange={(e) =>
                                updateField("tax_amount", safeNum(e.target.value, 0))
                            }
                            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs tabular-nums text-slate-900 focus:border-indigo-500 focus:outline-none disabled:bg-slate-50 disabled:text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:disabled:bg-slate-800/50 dark:disabled:text-slate-400"
                        />
                    </div>

                    <div>
                        <label
                            htmlFor="inv-total"
                            className="block text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400"
                        >
                            Grand Total
                        </label>
                        <input
                            id="inv-total"
                            type="number"
                            step="0.01"
                            disabled={!isReviewable || isSubmitting}
                            value={form.total_amount ?? 0}
                            onChange={(e) =>
                                updateField("total_amount", safeNum(e.target.value, 0))
                            }
                            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-bold tabular-nums text-slate-900 focus:border-indigo-500 focus:outline-none disabled:bg-slate-50 disabled:text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:disabled:bg-slate-800/50 dark:disabled:text-slate-400"
                        />
                    </div>
                </div>

                {/* Deterministic Math Integrity Banner */}
                <div
                    className={`flex items-center justify-between rounded-lg px-3 py-2 text-xs font-medium ${mathStatus.isBalanced
                        ? "bg-emerald-50 text-emerald-800 ring-1 ring-inset ring-emerald-600/20 dark:bg-emerald-950/60 dark:text-emerald-300 dark:ring-emerald-500/30"
                        : "bg-rose-50 text-rose-800 ring-1 ring-inset ring-rose-600/20 dark:bg-rose-950/60 dark:text-rose-300 dark:ring-rose-500/30"
                        }`}
                >
                    <span>
                        Math Check: Subtotal + Tax ={" "}
                        <strong className="tabular-nums">{mathStatus.expected.toFixed(2)}</strong>
                    </span>
                    <span className="font-semibold tabular-nums">
                        {mathStatus.isZero
                            ? "Zero Total"
                            : mathStatus.isBalanced
                                ? "Balanced ✓"
                                : `Diff: ${mathStatus.diff.toFixed(2)}`}
                    </span>

                </div>

                {/* Editable Line Items Table */}
                <div className="space-y-2">
                    <div className="flex items-center justify-between">
                        <h3 className="text-xs font-semibold text-slate-800 dark:text-slate-200">
                            Line Items ({form.line_items.length})
                        </h3>
                        {isReviewable && (
                            <button
                                type="button"
                                disabled={isSubmitting}
                                onClick={addLineItem}
                                className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] font-semibold text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
                            >
                                <Plus className="h-3 w-3" />
                                Add Row
                            </button>
                        )}
                    </div>

                    {form.line_items.length === 0 ? (
                        <div className="rounded-lg border border-dashed border-slate-200 p-4 text-center text-xs text-slate-400 dark:border-slate-800 dark:text-slate-500">
                            No line items extracted.
                        </div>
                    ) : (
                        <div className="space-y-2">
                            {form.line_items.map((item, idx) => (
                                <div
                                    key={idx}
                                    className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5 dark:border-slate-800 dark:bg-slate-800/40"
                                >
                                    <div className="flex items-center gap-2">
                                        <input
                                            type="text"
                                            aria-label={`Line item ${idx + 1} description`}
                                            placeholder="Item description"
                                            disabled={!isReviewable || isSubmitting}
                                            value={item.description}
                                            onChange={(e) =>
                                                updateLineItem(idx, "description", e.target.value)
                                            }
                                            className="flex-1 rounded border border-slate-200 bg-white px-2 py-1 text-xs text-slate-900 disabled:bg-slate-100 disabled:text-slate-600 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:disabled:bg-slate-800/60 dark:disabled:text-slate-400"
                                        />
                                        {isReviewable && (
                                            <button
                                                type="button"
                                                disabled={isSubmitting}
                                                onClick={() => removeLineItem(idx)}
                                                aria-label={`Remove line item ${idx + 1}`}
                                                className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-50 dark:hover:bg-rose-950/60 dark:hover:text-rose-400"
                                            >
                                                <Trash2 className="h-3.5 w-3.5" />
                                            </button>
                                        )}
                                    </div>

                                    <div className="mt-2 grid grid-cols-3 gap-2">
                                        <div>
                                            <span className="block text-[10px] text-slate-500 dark:text-slate-400">Qty</span>
                                            <input
                                                type="number"
                                                step="0.01"
                                                aria-label={`Line item ${idx + 1} quantity`}
                                                disabled={!isReviewable || isSubmitting}
                                                value={item.quantity}
                                                onChange={(e) =>
                                                    updateLineItem(
                                                        idx,
                                                        "quantity",
                                                        safeNum(e.target.value, 0)
                                                    )
                                                }
                                                className="mt-0.5 w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs tabular-nums text-slate-900 disabled:bg-slate-100 disabled:text-slate-600 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:disabled:bg-slate-800/60 dark:disabled:text-slate-400"
                                            />
                                        </div>

                                        <div>
                                            <span className="block text-[10px] text-slate-500 dark:text-slate-400">
                                                Unit Price
                                            </span>
                                            <input
                                                type="number"
                                                step="0.01"
                                                aria-label={`Line item ${idx + 1} unit price`}
                                                disabled={!isReviewable || isSubmitting}
                                                value={item.unit_price}
                                                onChange={(e) =>
                                                    updateLineItem(
                                                        idx,
                                                        "unit_price",
                                                        safeNum(e.target.value, 0)
                                                    )
                                                }
                                                className="mt-0.5 w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs tabular-nums text-slate-900 disabled:bg-slate-100 disabled:text-slate-600 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:disabled:bg-slate-800/60 dark:disabled:text-slate-400"
                                            />
                                        </div>

                                        <div>
                                            <span className="block text-[10px] text-slate-500 dark:text-slate-400">
                                                Amount
                                            </span>
                                            <input
                                                type="number"
                                                step="0.01"
                                                aria-label={`Line item ${idx + 1} amount`}
                                                disabled={!isReviewable || isSubmitting}
                                                value={item.amount}
                                                onChange={(e) =>
                                                    updateLineItem(
                                                        idx,
                                                        "amount",
                                                        safeNum(e.target.value, 0)
                                                    )
                                                }
                                                className="mt-0.5 w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs font-semibold tabular-nums text-slate-900 disabled:bg-slate-100 disabled:text-slate-600 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:disabled:bg-slate-800/60 dark:disabled:text-slate-400"
                                            />
                                        </div>
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}
                </div>

                {/* Read-Only Audit Details for Completed Jobs */}
                {!isReviewable && (
                    <div className="space-y-3 rounded-xl border border-slate-200 bg-slate-50/80 p-3.5 dark:border-slate-800 dark:bg-slate-800/40">
                        <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-800 dark:text-slate-200">
                            <FileCheck2 className="h-4 w-4 text-indigo-600 dark:text-indigo-400" />
                            <span>Audit &amp; Ledger Record</span>
                        </div>

                        {detail.last_error && (
                            <div className="rounded-lg bg-rose-50 p-2.5 text-xs text-rose-700 dark:bg-rose-950/60 dark:text-rose-300">
                                <strong>Error:</strong> {detail.last_error}
                            </div>
                        )}

                        <div>
                            <p className="text-[11px] font-semibold text-slate-600 dark:text-slate-300">
                                Ledger Result
                            </p>
                            <pre className="mt-1 max-h-40 overflow-auto rounded-lg border border-slate-200 bg-white p-2.5 font-mono text-[11px] text-slate-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200">
                                {detail.ledger_result
                                    ? JSON.stringify(detail.ledger_result, null, 2)
                                    : "No ledger entry recorded."}
                            </pre>
                        </div>

                        <div>
                            <p className="text-[11px] font-semibold text-slate-600 dark:text-slate-300">
                                Final Audit Report
                            </p>
                            <pre className="mt-1 max-h-40 overflow-auto rounded-lg border border-slate-200 bg-white p-2.5 font-mono text-[11px] text-slate-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200">
                                {detail.final_audit_report
                                    ? JSON.stringify(detail.final_audit_report, null, 2)
                                    : "No final audit report recorded."}
                            </pre>
                        </div>
                    </div>
                )}
            </div>

            {/* Bottom Decision Bar (Only when PENDING_HITL / Interrupted) */}
            {isReviewable && (
                <div className="space-y-3 border-t border-slate-200 bg-slate-50/90 p-4 dark:border-slate-800 dark:bg-slate-950/80">
                    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                        <div>
                            <label
                                htmlFor="reviewer-name"
                                className="block text-[11px] font-semibold text-slate-700 dark:text-slate-300"
                            >
                                Reviewed By
                            </label>
                            <input
                                id="reviewer-name"
                                type="text"
                                disabled={isSubmitting}
                                value={reviewedBy}
                                onChange={(e) => setReviewedBy(e.target.value)}
                                placeholder="accountant@company.com"
                                className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none disabled:opacity-60 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
                            />
                        </div>

                        <div>
                            <label
                                htmlFor="decision-reason"
                                className="block text-[11px] font-semibold text-slate-700 dark:text-slate-300"
                            >
                                Reason / Note{" "}
                                <span className="font-normal text-rose-600 dark:text-rose-400">(Required for Reject)</span>
                            </label>
                            <input
                                id="decision-reason"
                                type="text"
                                disabled={isSubmitting}
                                value={reason}
                                onChange={(e) => setReason(e.target.value)}
                                placeholder="Required for Reject..."
                                className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none disabled:opacity-60 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
                            />
                        </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                        <button
                            type="button"
                            disabled={isSubmitting || isDirty}
                            title={
                                isDirty
                                    ? "Use 'Save Edits & Approve' to post edited values"
                                    : "Approve extracted invoice without edits"
                            }
                            onClick={() => void handleSubmitDecision("APPROVE", false)}
                            className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-2 text-xs font-semibold text-white shadow-2xs transition hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            {isSubmitting ? (
                                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                                <CheckCircle2 className="h-3.5 w-3.5" />
                            )}
                            <span>Approve &amp; Post</span>
                        </button>

                        {isDirty && (
                            <button
                                type="button"
                                disabled={isSubmitting}
                                onClick={() => void handleSubmitDecision("APPROVE", true)}
                                className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white shadow-2xs transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                {isSubmitting ? (
                                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                ) : (
                                    <Save className="h-3.5 w-3.5" />
                                )}
                                <span>Save Edits &amp; Approve</span>
                            </button>
                        )}

                        <button
                            type="button"
                            disabled={isSubmitting}
                            onClick={() => void handleSubmitDecision("REJECT", false)}
                            className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-rose-600 px-3 py-2 text-xs font-semibold text-white shadow-2xs transition hover:bg-rose-500 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            {isSubmitting ? (
                                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                                <XCircle className="h-3.5 w-3.5" />
                            )}
                            <span>Reject</span>
                        </button>
                    </div>
                </div>
            )}
        </section>
    );
}