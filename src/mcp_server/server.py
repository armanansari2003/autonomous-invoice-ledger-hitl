import asyncio
import logging
from typing import Any
from fastmcp import FastMCP
from src.core.exceptions import DatabaseConnectionError
from src.database.mcp_ledger_queries import check_business_duplicate
from src.database.mcp_ledger_queries import commit_verified_invoice
from src.database.mcp_ledger_queries import reject_document_job

logger = logging.getLogger(__name__)

# Initialize isolated MCP Security Firewall Server
mcp = FastMCP(
    name="AutonomousLedgerFirewall",
    instructions=(
        "Secure database gateway for Document Processing Agents. "
        "Only exposes strictly scoped, audited ledger operations."
    ),
)


# =========================================================================
# TOOL 1: VALIDATOR WORKER TOOL (Read-Only Gate 2 Duplicate Check)
# =========================================================================
@mcp.tool()
async def check_business_duplicate_tool(
    vendor_name: str,
    invoice_number: str,
) -> dict[str, Any]:
    """
    Checks whether an invoice with the same vendor_name and invoice_number
    already exists in the verified_invoices ledger (case-insensitive).

    Args:
        vendor_name: Extracted vendor or supplier name from the document.
        invoice_number: Extracted unique invoice/receipt number.

    Returns:
        Structured dict indicating duplicate status and existing record metadata if found.
    """
    if not vendor_name or not vendor_name.strip() or not invoice_number or not invoice_number.strip():
        return {
            "status": "INVALID_INPUT",
            "is_duplicate": False,
            "message": "Both vendor_name and invoice_number are required for duplicate verification.",
        }

    try:
        # Run sync Neon Postgres query in a worker thread to prevent blocking async event loop
        existing_record = await asyncio.to_thread(
            check_business_duplicate,
            vendor_name.strip(),
            invoice_number.strip(),
        )

        if existing_record:
            logger.warning(
                "Business duplicate detected via MCP: Vendor='%s', Invoice='%s' (Existing ID: %s)",
                vendor_name,
                invoice_number,
                existing_record.get("invoice_id"),
            )
            return {
                "status": "DUPLICATE_FOUND",
                "is_duplicate": True,
                "existing_record": existing_record,
                "message": (
                    f"Invoice '{invoice_number}' from '{vendor_name}' already exists "
                    f"in verified ledger (ID: {existing_record.get('invoice_id')})."
                ),
            }

        logger.info(
            "Business duplicate check passed via MCP: Vendor='%s', Invoice='%s'",
            vendor_name,
            invoice_number,
        )
        return {
            "status": "CLEAR",
            "is_duplicate": False,
            "existing_record": None,
            "message": "No existing verified invoice found for this vendor and invoice number.",
        }

    except DatabaseConnectionError as exc:
        logger.error("DB connection error in check_business_duplicate_tool: %s", exc)
        return {
            "status": "RETRYABLE_ERROR",
            "is_duplicate": False,
            "message": "Temporary database error during duplicate check. Supervisor may retry.",
        }
    except Exception as exc:
        logger.exception("Unexpected error in check_business_duplicate_tool")
        return {
            "status": "FATAL_ERROR",
            "is_duplicate": False,
            "message": f"Unexpected failure during duplicate check: {type(exc).__name__}",
        }


# =========================================================================
# TOOL 2: LEDGER / HITL WORKER TOOL (Atomic Final Commit Gate)
# =========================================================================
@mcp.tool()
async def commit_verified_invoice_tool(
    thread_id: str,
    approved_by: str,
    final_data: dict[str, Any],
) -> dict[str, Any]:
    """
    Atomically commits a verified invoice into the 'verified_invoices' ledger
    and transitions the 'document_jobs' status from 'PENDING_HITL' to 'VERIFIED'.

    Args:
        thread_id: Unique LangGraph thread_id tied to the document job.
        approved_by: Identifier of the approver (e.g., 'AUTONOMOUS_ENGINE' or reviewer user ID/email).
        final_data: Validated invoice dictionary containing invoice_number, vendor_name,
                    invoice_date, total_amount, line_items, etc.

    Returns:
        Structured dict with commit status and newly generated verified_invoice UUID.
    """
    if not thread_id or not thread_id.strip():
        return {
            "status": "INVALID_INPUT",
            "message": "thread_id is required to commit a verified invoice.",
        }

    if not approved_by or not approved_by.strip():
        return {
            "status": "INVALID_INPUT",
            "message": "approved_by audit identifier is required.",
        }

    required_keys = ("invoice_number", "vendor_name", "invoice_date", "total_amount")
    missing_keys = [k for k in required_keys if not final_data or final_data.get(k) in (None, "")]
    if missing_keys:
        return {
            "status": "INVALID_INPUT",
            "message": f"Missing required invoice fields for ledger commit: {', '.join(missing_keys)}",
        }

    try:
        verified_invoice_id = await asyncio.to_thread(
            commit_verified_invoice,
            thread_id.strip(),
            approved_by.strip(),
            final_data,
        )

        logger.info(
            "Invoice committed via MCP: thread_id='%s', verified_id='%s', approved_by='%s'",
            thread_id,
            verified_invoice_id,
            approved_by,
        )
        return {
            "status": "VERIFIED",
            "verified_invoice_id": verified_invoice_id,
            "thread_id": thread_id.strip(),
            "message": f"Invoice successfully committed to verified ledger (ID: {verified_invoice_id}).",
        }

    except ValueError as exc:
        # Handles non-PENDING_HITL state or UniqueViolation business duplicate conflicts
        logger.warning("Commit rejected by ledger guard for thread '%s': %s", thread_id, exc)
        return {
            "status": "CONFLICT_OR_INVALID_STATE",
            "message": str(exc),
        }
    except DatabaseConnectionError as exc:
        logger.error("DB connection error in commit_verified_invoice_tool: %s", exc)
        return {
            "status": "RETRYABLE_ERROR",
            "message": "Temporary database error during ledger commit. Supervisor may retry.",
        }
    except Exception as exc:
        logger.exception("Unexpected error in commit_verified_invoice_tool")
        return {
            "status": "FATAL_ERROR",
            "message": f"Unexpected failure during ledger commit: {type(exc).__name__}",
        }


# =========================================================================
# TOOL 3: REJECT DOCUMENT JOB TOOL (ACCOUNTANT REJECTION GATE)
# =========================================================================
@mcp.tool()
async def reject_document_job_tool(
    thread_id: str,
    reviewed_by: str,
    reason: str,
) -> dict[str, Any]:
    """
    Marks a PENDING_HITL document job as REJECTED with an audit reason,
    without writing anything to the verified_invoices ledger.
    """
    if not thread_id or not thread_id.strip():
        return {"status": "INVALID_INPUT", "message": "thread_id is required."}

    if not reviewed_by or not reviewed_by.strip():
        return {"status": "INVALID_INPUT", "message": "reviewed_by identifier is required."}

    if not reason or not reason.strip():
        return {"status": "INVALID_INPUT", "message": "Rejection reason is required for audit logs."}

    try:
        await asyncio.to_thread(
            reject_document_job,
            thread_id.strip(),
            reviewed_by.strip(),
            reason.strip(),
        )
        logger.info(
            "Document job rejected via MCP: thread_id='%s', reviewed_by='%s'",
            thread_id,
            reviewed_by,
        )
        return {
            "status": "REJECTED",
            "thread_id": thread_id.strip(),
            "message": "Document job marked as REJECTED cleanly.",
        }

    except ValueError as exc:
        logger.warning("Rejection state conflict for thread '%s': %s", thread_id, exc)
        return {"status": "CONFLICT_OR_INVALID_STATE", "message": str(exc)}

    except DatabaseConnectionError as exc:
        logger.error("DB connection error in reject_document_job_tool: %s", exc)
        return {"status": "RETRYABLE_ERROR", "message": "Temporary database error. Supervisor may retry."}

    except Exception as exc:
        logger.exception("Unexpected error in reject_document_job_tool")
        return {"status": "FATAL_ERROR", "message": f"Unexpected failure: {type(exc).__name__}"}


if __name__ == "__main__":
    mcp.run()