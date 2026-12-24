-- ==============================================================================
-- PostgreSQL DDL Schema for Autonomous Document & Invoice Engine
-- Architecture:
--   1. document_jobs     -> Live workflow state tracker (PROCESSING -> PENDING_HITL -> VERIFIED/REJECTED)
--   2. verified_invoices -> Immutable accounting ledger for approved documents only
-- ==============================================================================

-- 1. LIVE WORKFLOW & HITL QUEUE TABLE
CREATE TABLE IF NOT EXISTS document_jobs (
    job_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id VARCHAR(150) NOT NULL UNIQUE,          -- Links directly to LangGraph HITL thread
    
    -- State Machine Status
    status VARCHAR(30) NOT NULL DEFAULT 'PROCESSING',
    CONSTRAINT chk_job_status CHECK (
        status IN ('PROCESSING', 'PENDING_HITL', 'VERIFIED', 'REJECTED', 'FAILED')
    ),
    
    -- File & Supabase Storage Metadata (Uploaded immediately on API ingest)
    storage_bucket VARCHAR(100) NOT NULL,
    storage_path TEXT NOT NULL UNIQUE,
    original_filename VARCHAR(255) NOT NULL,
    mime_type VARCHAR(100) NOT NULL,
    file_sha256 VARCHAR(64) NOT NULL,
    visual_phash BIT(64),
    ingest_source VARCHAR(30) NOT NULL DEFAULT 'API_UPLOAD',
    source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,


    -- Agent Outputs & Validation Diagnostics (For Accountant Review UI)
    extracted_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    validation_report JSONB NOT NULL DEFAULT '{}'::jsonb, -- Math check & duplicate warnings
    
    -- HITL Decision Metadata
    reviewed_by VARCHAR(150),
    rejection_reason TEXT,
    
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON document_jobs(status);
-- Purana normal index hata kar yeh Partial Unique Index lagayein:
DROP INDEX IF EXISTS idx_jobs_sha256;
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_jobs_sha256 
    ON document_jobs(file_sha256) 
    WHERE status IN ('PROCESSING', 'PENDING_HITL', 'VERIFIED');
CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON document_jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_ingest_source ON document_jobs(ingest_source);


-- 2. IMMUTABLE VERIFIED FINANCIAL LEDGER
CREATE TABLE IF NOT EXISTS verified_invoices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id UUID NOT NULL UNIQUE REFERENCES document_jobs(job_id) ON DELETE RESTRICT,
    
    -- Document Classification & Core Identifiers
    document_type VARCHAR(20) NOT NULL DEFAULT 'INVOICE', -- 'INVOICE' or 'RECEIPT'
    invoice_number VARCHAR(100) NOT NULL,
    vendor_name VARCHAR(255) NOT NULL,
    vendor_tax_id VARCHAR(100),
    invoice_date DATE NOT NULL,
    due_date DATE,
    
    -- Financial Math Fields
    currency VARCHAR(10) NOT NULL DEFAULT 'USD',
    subtotal NUMERIC(12, 2) NOT NULL,
    discount_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    tax_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    total_amount NUMERIC(12, 2) NOT NULL,
    
    -- Supabase Private Bucket Reference
    storage_bucket VARCHAR(100) NOT NULL,
    storage_path TEXT NOT NULL UNIQUE,
    original_filename VARCHAR(255) NOT NULL,
    mime_type VARCHAR(100) NOT NULL,
    file_sha256 VARCHAR(64) NOT NULL UNIQUE,
    
    -- HITL & Audit Trail
    approved_by VARCHAR(150) NOT NULL,
    thread_id VARCHAR(150) NOT NULL,
    line_items JSONB NOT NULL DEFAULT '[]'::jsonb,
    raw_extracted_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Duplicate Prevention Guardrail
    CONSTRAINT uq_vendor_invoice UNIQUE (vendor_name, invoice_number)

);
-- Safe migration for already existing Neon DB tables
ALTER TABLE verified_invoices
    ADD COLUMN IF NOT EXISTS exported_at TIMESTAMPTZ NULL,
    ADD COLUMN IF NOT EXISTS export_batch_id VARCHAR(64) NULL;

CREATE INDEX IF NOT EXISTS idx_invoices_unexported
    ON verified_invoices (created_at DESC)
    WHERE exported_at IS NULL;

-- === YAHAN PAR CHANGE KARNA HAI ===
DROP INDEX IF EXISTS idx_invoices_vendor_num;
CREATE UNIQUE INDEX IF NOT EXISTS uq_verified_vendor_invoice_ci 
    ON verified_invoices (LOWER(TRIM(vendor_name)), LOWER(TRIM(invoice_number)));
-- =================================

CREATE INDEX IF NOT EXISTS idx_invoices_sha256 ON verified_invoices(file_sha256);
CREATE INDEX IF NOT EXISTS idx_invoices_created_at ON verified_invoices(created_at DESC);

-- ==============================================================================
-- Automatic Timestamp Trigger for 'document_jobs'
-- ==============================================================================
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_document_jobs_updated_at ON document_jobs;

CREATE TRIGGER trg_document_jobs_updated_at
    BEFORE UPDATE ON document_jobs
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

