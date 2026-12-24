import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from src.multi_agents.schemas import ExtractedInvoice, LineItem
from src.multi_agents.state import build_initial_state
from src.multi_agents.validator_worker import validator_worker


async def run():
    # 1. Clean pass with Nepali VAT line-item tax + MCP CLEAR
    st_pass = build_initial_state(
        job_id="j1", thread_id="t1", storage_bucket="b", storage_path="2026/11/a.pdf",
        original_filename="a.pdf", mime_type="application/pdf", file_sha256="h1",
    )
    inv_ok = ExtractedInvoice(
        invoice_number="VAT-101", vendor_name="Biratnagar Hardware", currency="NPR",
        subtotal=1130.0, tax_amount=0.0, total_amount=1130.0,
        line_items=[LineItem(description="Pipe", quantity=10, unit_price=100.0, line_total=1130.0, tax_rate=13.0)],
        extraction_confidence=0.96,
    )
    st_pass["extracted_invoice"] = inv_ok.model_dump(mode="json")

    mock_mgr = MagicMock()
    mock_mgr.execute_tool = AsyncMock(return_value={"status": "CLEAR", "is_duplicate": False, "existing_record": None})

    with patch("src.multi_agents.validator_worker.get_mcp_manager", return_value=mock_mgr):
        res_ok = await validator_worker(st_pass)
        rep_ok = res_ok["validation_report"]
        assert rep_ok["is_valid"] is True and rep_ok["requires_hitl"] is False

    # 2. Zero-total blurry scan + UNKNOWN fields check
    st_zero = build_initial_state(
        job_id="j2", thread_id="t2", storage_bucket="b", storage_path="2026/11/b.pdf",
        original_filename="b.pdf", mime_type="application/pdf", file_sha256="h2",
    )
    inv_zero = ExtractedInvoice(
        invoice_number="UNKNOWN", vendor_name="UNKNOWN", currency="NPR",
        subtotal=0.0, total_amount=0.0, extraction_confidence=0.40,
    )
    st_zero["extracted_invoice"] = inv_zero.model_dump(mode="json")
    res_zero = await validator_worker(st_zero)
    codes = [i["code"] for i in res_zero["validation_report"]["issues"]]
    assert "ZERO_OR_NEGATIVE_TOTAL" in codes and "UNREADABLE_VENDOR_NAME" in codes

    # 3. Transient MCP RETRYABLE_ERROR check
    mock_mgr_retry = MagicMock()
    mock_mgr_retry.execute_tool = AsyncMock(return_value={"status": "RETRYABLE_ERROR", "message": "Pool timeout"})
    with patch("src.multi_agents.validator_worker.get_mcp_manager", return_value=mock_mgr_retry):
        res_retry = await validator_worker(st_pass)
        assert res_retry["last_error_node"] == "validator_worker"
        assert "Pool timeout" in res_retry["last_error"]

    print("VALIDATOR_WORKER_OK:", rep_ok["is_valid"], codes)


if __name__ == "__main__":
    asyncio.run(run())
