# Autonomous Invoice & Ledger Engine (HITL + Review Dashboard)

Omnichannel autonomous invoice and receipt processing engine built with **FastAPI**, **LangGraph**, **Neon PostgreSQL**, **Supabase Storage**, **MCP**, and a **Next.js** Human-in-the-Loop (HITL) review dashboard.

It ingests invoices from single or bulk web uploads (up to 50 files), Telegram, and Gmail IMAP, blocks exact and visual duplicates before any LLM tokens are spent, extracts and validates structured line items using multi-agent workflows, routes exceptions to human review, replies back to originating channels, and exports verified entries to **CSV**, **Excel (`.xlsx`)**, and **Tally Prime XML**.

## Architecture

```mermaid
flowchart TB
    subgraph IN["1. Omnichannel Ingestion"]
        Web["Next.js Web Upload<br/>Single or Bulk Batch (up to 50 files)"]
        TG["Telegram Bot<br/>Polling or Webhook"]
        Email["Gmail IMAP Poller<br/>BODY.PEEK + Inline Logo Filter"]
    end

    subgraph GATE["2. Shared Batch Engine & Gate 1 Defense"]
        Batch["ingest_document_batch<br/>Bounded Concurrency & Fault Isolation"]
        Validate["Magic Bytes & 15 MB Check<br/>PDF, PNG, JPEG, WEBP"]
        Dedup{"SHA-256 or BIT(64)<br/>Visual pHash Match?"}
        Blocked["Reject Duplicate<br/>Zero Storage / Zero LLM Tokens"]
    end

    subgraph STORE["3. Storage & State Persistence"]
        Bucket[("Supabase Private Bucket<br/>Signed-URL Preview")]
        Neon[("Neon PostgreSQL<br/>document_jobs, verified_invoices & Checkpoints")]
    end

    subgraph AGENT["4. LangGraph Multi-Agent Pipeline"]
        Sup["supervisor"]
        Parser["parser_worker<br/>Structured Vision Extraction"]
        Val["validator_worker<br/>Deterministic Math & Audit Rules"]
        Ledger["hitl_ledger_worker<br/>FastMCP Ledger Tools"]
    end

    subgraph OUT["5. Human Review, Replies & Accounting Exports"]
        HITL["Next.js HITL Dashboard<br/>Light/Dark UI, Editable Lines & KPIs"]
        Notify["Outbound Channel Notifier<br/>Telegram & Threaded SMTP Replies"]
        Export["Idempotent Ledger Exports<br/>CSV, 2-Sheet XLSX & Tally Prime XML"]
    end

    Web --> Batch
    TG --> Batch
    Email --> Batch
    Batch --> Validate --> Dedup
    Dedup -- "Yes" --> Blocked
    Dedup -- "No" --> Bucket
    Dedup -- "No" --> Neon
    Neon <--> Sup
    Bucket -. "In-memory bytes" .-> Parser
    Sup --> Parser --> Val
    Val -- "Retry needed" --> Sup
    Val -- "Exception / Review" --> Ledger
    Val -- "Clean Pass" --> Ledger
    Ledger <-- "Interrupt / Approve / Reject" --> HITL
    HITL -- "Approve / Reject" --> Notify
    Ledger --> Neon
    Neon --> Export

```

## Key Capabilities

- **Omnichannel & Shared Batch Ingestion:** Accepts invoices and receipts via single or bulk REST API upload (`POST /api/v1/ingest` and `POST /api/v1/ingest/batch`, up to 50 files per batch), Telegram bot (`polling` or `webhook`), and Gmail IMAP polling (`BODY.PEEK[]`) with sender allowlists, subject keyword filters, `EMAIL_NON_MATCH_POLICY`, and `< 10 KB` inline signature-image filtering.
- **Zero-Waste Duplicate & Security Checks:** Validates binary magic bytes (`PDF`, `PNG`, `JPEG`, `WEBP`, up to 15 MB per file) and blocks duplicates using exact `SHA-256` matching plus PostgreSQL `BIT(64)` visual perceptual hash (`ImageHash`) Hamming distance before storage or LLM calls.
- **Multi-Agent Orchestration (LangGraph):** Coordinates `supervisor`, `parser_worker`, `validator_worker`, and `hitl_ledger_worker` with deterministic arithmetic verification, self-correction retries, and persistent PostgreSQL checkpointing (`Neon.tech`).
- **Two-Way Outbound Channel Notifications:** Routes accountant `VERIFIED` and `REJECTED` decisions back to Telegram or threaded SMTP email replies (`In-Reply-To` and `References` headers) via `src/channels/notifier.py`.
- **HITL Review Dashboard (Next.js):** Light and dark mode accountant console featuring live KPIs, currency-isolated ledger totals, 15-second auto-sync, side-by-side signed-URL document preview (Supabase Storage), editable line items, bulk upload outcome filtering (`All`, `Queued`, `Attention Needed`), and audit flags.
- **Idempotent Accounting Exports:** Streams verified ledger records as formula-safe UTF-8 BOM **CSV**, 2-sheet styled **Excel (`.xlsx` — `Verified_Ledger` + `Line_Items_Detail`)**, and double-entry balanced **Tally Prime Purchase Voucher XML** with configurable ledger mapping and `exported_at` / `export_batch_id` batch stamping.
- **MCP Server Integration & Observability:** Exposes ledger tools and resources via FastMCP (`src/mcp_server/`) alongside optional LangSmith execution tracing.

## Core API Endpoints

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/health` | Liveness and Neon checkpointer health check |
| `POST` | `/api/v1/ingest` | Single document ingestion with duplicate gate and background audit |
| `POST` | `/api/v1/ingest/batch` | Bulk ingestion of up to 50 files with per-file outcome summary |
| `GET` | `/api/v1/channels/status` | Live status of Telegram, WhatsApp, and Email channels |
| `GET` | `/api/v1/analytics/overview` | Pipeline KPIs, channel breakdown, and currency-isolated totals |
| `GET` | `/api/v1/analytics/export` | Download verified ledger (`format=csv`, `xlsx`, or `tally_xml`, `only_unexported`) |

Interactive OpenAPI documentation is available at `/docs` when the backend is running.

## Project Structure

```text
.
├── .github/workflows/ci.yml   # Automated backend pytest & frontend typecheck/build CI
├── Dockerfile                 # Backend container (Python 3.13-slim, non-root, /health check)
├── docker-compose.yml         # Local multi-container runner with health-gated startup
├── .dockerignore              # Root Docker build context exclusions
├── .env.example               # Backend environment variable template
├── requirements.txt           # Pinned Linux-safe backend dependencies
├── src/
│   ├── api/                   # FastAPI routers (ingest, hitl, analytics, channels) & schemas
│   ├── channels/              # Telegram adapter, Gmail IMAP poller, parser, SMTP notifier, lifecycle
│   ├── config/                # Pydantic BaseSettings modules (DB, LLM, email, Telegram, export)
│   ├── core/                  # Exceptions and SHA-256 / visual pHash fingerprinting
│   ├── database/              # SQL schema and Neon PostgreSQL query modules
│   ├── db_providers/          # Neon connection pool and Supabase Storage bucket client
│   ├── llm_providers/         # Primary, backup, and optional Tier-3 LLM configuration
│   ├── mcp_server/            # FastMCP server, config, and manager
│   ├── multi_agents/          # LangGraph state, graph, checkpointer, and worker nodes
│   ├── services/              # Single/batch ingestion, workflow orchestration, and ledger export
│   └── main.py                # FastAPI entrypoint and /health endpoint
├── test/                      # Pytest unit and integration test suite
└── frontend/
    ├── Dockerfile             # Multi-stage Next.js standalone container (Node 22-alpine)
    ├── .env.example           # Frontend environment variable template
    ├── next.config.ts         # Standalone output + Turbopack configuration
    └── src/                   # App Router dashboard, viewers, modals, export menu, and API client
```

## Quick Start with Docker Compose

1. **Create environment files** from the templates and fill in your credentials:

   ```bash
   cp .env.example .env
   cp frontend/.env.example frontend/.env.local
   ```

2. **Initialize Neon PostgreSQL schema:**

   Apply the SQL schema in `src/database/` (including `document_jobs`, `verified_invoices`, and `exported_at` / `export_batch_id` columns with `idx_invoices_unexported`) to your Neon database before first run.

3. **Build and start both containers:**

   ```bash
   docker compose up --build -d
   docker compose ps
   ```

   `docker-compose.yml` waits until `autonomous-ledger-backend` passes `GET /health` (`200 OK`) before starting `autonomous-ledger-frontend`.

4. **Verify locally:**

   - Backend health check: `http://localhost:8000/health`
   - Backend Swagger docs: `http://localhost:8000/docs`
   - Review dashboard: `http://localhost:3000`

5. **Inspect logs or stop containers:**

   ```bash
   docker compose logs -f --tail=30 backend
   docker compose down
   ```

## Local Development (Without Docker)

- **Backend (Python 3.13):**

  ```bash
  pip install -r requirements.txt
  uvicorn src.main:app --reload
  ```

- **Frontend (Node.js 22):**

  ```bash
  cd frontend
  npm ci
  npm run dev
  ```

## Environment Variables

See `.env.example` and `frontend/.env.example` for the complete list:

- **Supabase Storage:** `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET`, `SUPABASE_ARCHIVE_BUCKET`, `SUPABASE_SIGNED_URL_TTL`
- **Neon PostgreSQL:** `NEON_DATABASE_URL` (pooled), `NEON_DIRECT_URL` (direct for checkpointer/migrations), `DB_POOL_MIN_SIZE`, `DB_POOL_MAX_SIZE`, `DB_COMMAND_TIMEOUT`
- **LLM Routing:** `SUPERVISOR_API_KEY`, `MODEL_NAME_SUPERVISOR`, `SUPERVISOR_BACKUP_API_KEY`, `MODEL_NAME_SUPERVISOR_BACKUP`, `GOOGLE_API_KEY`, `MODEL_NAME`, `BACKUP_API_KEY`, `MODEL_NAME_BACKUP`, plus optional `TERTIARY_API_KEY`, `TERTIARY_BASE_URL`, `MODEL_NAME_TERTIARY`
- **Channels & Export:** `TELEGRAM_*`, `EMAIL_*` (use plain hostnames such as `https://gmail.com` and `https://gmail.com` with an App Password), `TALLY_*` (`TALLY_COMPANY_NAME`, `TALLY_PURCHASE_LEDGER`, `TALLY_TAX_LEDGER`, `TALLY_DISCOUNT_LEDGER`), and optional `LANGSMITH_*`
- **Frontend Build Argument:** `NEXT_PUBLIC_API_BASE_URL` (defaults to `http://localhost:8000` locally; set to your deployed HTTPS backend URL in production)

## Running Tests & CI Checks

GitHub Actions (`.github/workflows/ci.yml`) runs on every push and pull request to `main` and `master`:

- **Backend (`python -m pytest`):** Installs `requirements.txt`, `pytest`, and `pytest-asyncio` on Python 3.13 with dummy test environment variables and runs the full test suite.
- **Frontend:** Runs `npm ci`, `npx tsc --noEmit`, and `npm run build` on Node.js 22 inside `frontend/`.

## Production Deployment Notes

- Deploy the root `Dockerfile` as the backend service with all required secrets set in your cloud provider's environment settings (dynamic `PORT` is supported automatically).
- Deploy `frontend/Dockerfile` with build context `./frontend` and pass `NEXT_PUBLIC_API_BASE_URL` as a build argument pointing to the live backend HTTPS URL.
- Ensure backend CORS `expose_headers` includes `Content-Disposition`, `X-Export-Batch-Id`, `X-Export-Record-Count`, and `X-Export-Stamped-Count` so cross-origin downloads display batch metadata.
- Run Telegram polling on a single active instance at a time (stop local polling before enabling polling in the cloud) and rotate any token exposed in logs.
